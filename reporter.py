#!/usr/bin/env python3
"""AgentBoard reporter: reads this machine's Claude / Codex (GPT) / Gemini session
logs and posts a summary to the hub every few seconds.

Standard library only.  Config: reporter.json next to this file
  {"hub": "http://100.x.y.z:8787", "token": "", "interval": 15, "name": "", "hours": 24}
Debug:  python reporter.py --once     (print the report instead of sending it)
"""
import argparse
import base64
import calendar
import ctypes
import getpass
import hashlib
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

STALE_SEC = 20 * 60      # "working" with no log write for this long -> "stalled"
SETTLE_SEC = 45          # an ambiguous last line counts as done after this long
MAX_SESSIONS = 25
TEXT_LIMIT = 1500
WATCH_PROCS = ("claude.exe", "codex.exe", "antigravity.exe", "gemini.exe",
               "unrealeditor.exe", "unrealeditor-cmd.exe", "unrealbuildtool.exe",
               "shadercompileworker.exe", "unrealpak.exe", "cl.exe", "link.exe")

_cache = {}        # path -> (mtime, size, parsed)
_title_cache = {}  # path -> title


# ---------------------------------------------------------------- file helpers
def tail_lines(path, nbytes):
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        start = max(0, size - nbytes)
        f.seek(start)
        data = f.read()
    lines = data.split(b"\n")
    if start > 0:
        lines = lines[1:]
    return [l for l in lines if l.strip()], start == 0


def head_lines(path, nbytes=400_000):
    with open(path, "rb") as f:
        data = f.read(nbytes)
    lines = data.split(b"\n")
    if len(data) == nbytes:
        lines = lines[:-1]
    return [l for l in lines if l.strip()]


def loads(raw):
    try:
        o = json.loads(raw.decode("utf-8", "replace"))
        return o if isinstance(o, dict) else None
    except ValueError:
        return None


def clip(text, n=TEXT_LIMIT):
    text = (text or "").strip()
    return text if len(text) <= n else text[:n] + "…"


def one_line(text, n=90):
    return clip(re.sub(r"\s+", " ", text or ""), n)


def text_of(content):
    """Text from a message content that may be a string or a list of blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, str):
                parts.append(c)
            elif isinstance(c, dict) and isinstance(c.get("text"), str):
                parts.append(c["text"])
        return "\n".join(parts)
    return ""


def recent_files(root, suffix, cutoff, depth):
    """Files under root ending in suffix modified after cutoff, at most `depth` levels down."""
    out = []
    stack = [(root, 0)]
    while stack:
        d, lvl = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        if lvl < depth:
                            stack.append((e.path, lvl + 1))
                    elif e.name.endswith(suffix):
                        st = e.stat()
                        if st.st_mtime >= cutoff:
                            out.append((e.path, st.st_mtime, st.st_size))
                except OSError:
                    pass
    return out


def cached(path, mtime, size, parser):
    hit = _cache.get(path)
    if hit and hit[0] == mtime and hit[1] == size:
        return dict(hit[2])
    try:
        parsed = parser(path)
    except Exception as e:  # one bad file must not stop the report
        parsed = {"state": "unknown", "detail": "parse error: %s" % e}
    _cache[path] = (mtime, size, parsed)
    return dict(parsed)


# ---------------------------------------------------------------- Claude Code
def tool_brief(name, inp):
    if not isinstance(inp, dict):
        return name
    for k in ("description", "command", "file_path", "pattern", "url", "query", "prompt", "skill"):
        v = inp.get(k)
        if isinstance(v, str) and v.strip():
            return "%s: %s" % (name, one_line(v, 110))
    return name


def claude_title(path, tail):
    for raw in reversed(tail):
        if len(raw) < 3000 and b"itle" in raw:
            o = loads(raw)
            if o:
                t = o.get("customTitle") or o.get("aiTitle") or o.get("title")
                if isinstance(t, str) and t.strip():
                    return one_line(t)
    if path in _title_cache:
        return _title_cache[path]
    title = ""
    for raw in head_lines(path):
        o = loads(raw)
        if not o or o.get("type") != "user" or o.get("isSidechain") or o.get("isMeta"):
            continue
        t = text_of((o.get("message") or {}).get("content")).strip()
        if t and not t.startswith("<") and not t.startswith("Caveat"):
            title = one_line(t)
            break
    _title_cache[path] = title
    return title


def parse_claude(path, sidechain=False):
    info = {"state": None, "detail": "", "last_text": "", "cwd": "", "branch": "", "model": "", "app": ""}
    for nbytes in (800_000, 8_000_000):
        lines, whole = tail_lines(path, nbytes)
        resolved = set()
        for raw in reversed(lines):
            o = loads(raw)
            if not o or (o.get("isSidechain") and not sidechain):
                continue
            if not info["cwd"] and o.get("cwd"):
                info["cwd"] = o.get("cwd") or ""
                info["branch"] = o.get("gitBranch") or ""
                info["app"] = o.get("entrypoint") or ""
            t = o.get("type")
            msg = o.get("message") if isinstance(o.get("message"), dict) else {}
            content = msg.get("content")
            if t == "assistant":
                blocks = content if isinstance(content, list) else []
                tools = [c for c in blocks if isinstance(c, dict) and c.get("type") == "tool_use"]
                had_tools = bool(tools)
                text = text_of([c for c in blocks if isinstance(c, dict) and c.get("type") == "text"])
                if not info["model"]:
                    info["model"] = msg.get("model") or ""
                usage = msg.get("usage")
                if "ctx_used" not in info and isinstance(usage, dict):
                    # tokens the model read on its latest request = how full the context is
                    info["ctx_used"] = sum(int(usage.get(k) or 0) for k in
                                           ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                if info["state"] is None:
                    tools = [c for c in tools if c.get("id") not in resolved]
                    if resolved and not tools:
                        # every call seen so far has returned; with parallel calls a sibling
                        # on an earlier line may still be running, so keep looking past tool lines
                        if not had_tools:
                            info["state"] = "working"
                            info["detail"] = "思考中"
                    elif tools:
                        name = tools[-1].get("name") or "tool"
                        if name in ("AskUserQuestion", "ExitPlanMode"):
                            info["state"] = "waiting"
                            info["detail"] = "等你回答" if name == "AskUserQuestion" else "等你核准計畫"
                        else:
                            info["state"] = "working"
                            info["detail"] = tool_brief(name, tools[-1].get("input"))
                    elif msg.get("stop_reason") in ("end_turn", "stop_sequence"):
                        info["state"] = "done"
                    elif text:
                        info["state"] = "settling"   # text with no stop reason yet
                if text and not info["last_text"]:
                    info["last_text"] = clip(text)
            elif t == "user" and info["state"] is None:
                txt = text_of(content)
                results = [c.get("tool_use_id") for c in content
                           if isinstance(c, dict) and c.get("type") == "tool_result"] \
                    if isinstance(content, list) else []
                if "Request interrupted" in txt:
                    info["state"] = "interrupted"
                elif results:
                    resolved.update(results)   # keep looking for a sibling call still running
                else:
                    info["state"] = "working"
                    info["detail"] = "思考中"
            if info["state"] and info["last_text"] and info["cwd"]:
                break
        if (info["state"] and info["cwd"]) or whole:
            break
    info["title"] = "" if sidechain else claude_title(path, lines)
    return info


def scan_claude(cutoff):
    out = []
    root = os.path.join(HOME, ".claude", "projects")
    for path, mtime, size in recent_files(root, ".jsonl", cutoff, 3):
        parent = os.path.dirname(path)
        if os.path.basename(parent) == "subagents":
            # <project>/<session id>/subagents/agent-<id>.jsonl, with agent-<id>.meta.json beside it
            meta = read_json(path[:-6] + ".meta.json") or {}
            if meta.get("finished"):
                continue
            s = cached(path, mtime, size, lambda p: parse_claude(p, sidechain=True))
            kind = meta.get("agentType") or "subagent"
            s.update(tool="claude", id=os.path.basename(path)[:-6], updated=mtime, subagent=True,
                     parent=os.path.basename(os.path.dirname(parent)),
                     title=one_line("%s：%s" % (kind, meta.get("description") or "")).rstrip("："))
            out.append(s)
        elif os.path.dirname(parent) == root:
            s = cached(path, mtime, size, parse_claude)
            s.update(tool="claude", id=os.path.basename(path)[:-6], updated=mtime)
            out.append(s)
    return out


# ---------------------------------------------------------------- Codex (GPT)
_codex_names = {"mtime": 0, "names": {}}


def codex_thread_names():
    """Thread id -> the name Codex itself shows, from ~/.codex/session_index.jsonl."""
    path = os.path.join(HOME, ".codex", "session_index.jsonl")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    if mtime != _codex_names["mtime"]:
        names = {}
        try:
            with open(path, "rb") as f:
                for raw in f:
                    o = loads(raw)
                    if o and o.get("id") and isinstance(o.get("thread_name"), str) and o["thread_name"].strip():
                        names[o["id"]] = o["thread_name"].strip()
        except OSError:
            pass
        _codex_names.update(mtime=mtime, names=names)
    return _codex_names["names"]


def is_injected(text):
    """Context that Codex puts in front of the real prompt as a user message."""
    return text.startswith("<") or text.startswith("# AGENTS.md") or "<INSTRUCTIONS>" in text[:400]


def codex_title(path):
    if path in _title_cache:
        return _title_cache[path]
    title = ""
    for raw in head_lines(path, 1_500_000):
        o = loads(raw)
        if not o:
            continue
        p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        t = ""
        if o.get("type") == "event_msg" and p.get("type") == "user_message":
            t = p.get("message") if isinstance(p.get("message"), str) else text_of(p.get("content"))
        elif o.get("type") == "response_item" and p.get("type") == "message" and p.get("role") == "user":
            t = text_of(p.get("content"))
        t = (t or "").strip()
        if t and not is_injected(t):
            title = one_line(t)
            break
    if title:
        _title_cache[path] = title
    return title


def parse_codex(path):
    info = {"state": None, "detail": "", "last_text": "", "cwd": "", "branch": "", "model": "", "app": "",
            "limits": None}
    for nbytes in (800_000, 8_000_000):
        lines, whole = tail_lines(path, nbytes)
        for raw in reversed(lines):
            o = loads(raw)
            if not o:
                continue
            t = o.get("type")
            p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
            pt = p.get("type") or ""
            if t == "turn_context":
                if not info["cwd"]:
                    info["cwd"] = p.get("cwd") or ""
                    info["model"] = p.get("model") or ""
            elif t == "session_meta":
                info["cwd"] = info["cwd"] or p.get("cwd") or ""
                info["app"] = p.get("originator") or ""
            elif t == "event_msg":
                if pt == "token_count":
                    if info["limits"] is None and isinstance(p.get("rate_limits"), dict):
                        rl = p["rate_limits"]
                        info["limits"] = {k: rl.get(k) for k in ("primary", "secondary", "plan_type", "credits")}
                        info["limits"]["at"] = iso_epoch(o.get("timestamp"))
                    usage = p.get("info") if isinstance(p.get("info"), dict) else {}
                    if "ctx_used" not in info and isinstance(usage.get("last_token_usage"), dict):
                        info["ctx_used"] = int(usage["last_token_usage"].get("input_tokens") or 0)
                        info["ctx_window"] = int(usage.get("model_context_window") or 0)
                elif info["state"] is None:
                    if pt == "task_complete":
                        info["state"] = "done"
                        if isinstance(p.get("last_agent_message"), str):
                            info["last_text"] = clip(p["last_agent_message"])
                    elif pt in ("turn_aborted", "task_aborted"):
                        info["state"] = "interrupted"
                    elif pt in ("error", "stream_error"):
                        info["state"] = "error"
                        info["detail"] = one_line(str(p.get("message") or ""), 160)
                    elif "approval" in pt or pt in ("request_user_input", "elicitation_request"):
                        info["state"] = "waiting"
                        info["detail"] = "等你核准"
                    elif pt in ("task_started", "user_message", "agent_reasoning", "agent_message",
                                "item_started", "item_completed", "exec_command_begin", "exec_command_end"):
                        info["state"] = "working"
            elif t == "response_item":
                if pt == "message" and p.get("role") == "assistant" and not info["last_text"]:
                    info["last_text"] = clip(text_of(p.get("content")))
                if info["state"] is None and (pt in ("message", "reasoning") or "_call" in pt):
                    info["state"] = "working"
                    if pt.endswith("_call"):
                        info["detail"] = one_line("%s: %s" % (p.get("name") or pt,
                                                              p.get("input") or p.get("arguments") or ""), 130)
            if info["state"] and info["cwd"] and info["last_text"] and info["limits"] is not None:
                break
        if (info["state"] and info["cwd"]) or whole:
            break
    if info["state"] == "working" and not info["detail"]:
        info["detail"] = "思考中"
    # sessions spawned by another session (subagents, guardian reviews) are not the user's tasks
    with open(path, "rb") as f:
        meta = loads(f.readline()) or {}
    mp = meta.get("payload") if isinstance(meta.get("payload"), dict) else {}
    if meta.get("type") == "session_meta" and (mp.get("parent_thread_id") or isinstance(mp.get("source"), dict)
                                               or mp.get("thread_source") in ("subagent", "guardian_review")):
        info["subagent"] = True
        info["parent"] = mp.get("parent_thread_id") or ""
    info["title"] = codex_title(path)
    return info


def scan_codex(cutoff):
    out = []
    root = os.path.join(HOME, ".codex", "sessions")
    for path, mtime, size in recent_files(root, ".jsonl", cutoff, 4):
        s = cached(path, mtime, size, parse_codex)
        name = os.path.basename(path)[:-6]
        s.update(tool="codex", id=name[-36:], updated=mtime)
        s["title"] = one_line(codex_thread_names().get(name[-36:]) or s.get("title") or "")
        out.append(s)
    return out


_aeon_cache = {"mtime": 0, "rows": []}


def iso_epoch(text):
    try:
        return float(calendar.timegm(time.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S")))
    except (ValueError, TypeError):
        return 0.0


def scan_codex_cloud_agents():
    """Codex cloud agents (e.g. "Dot") run on OpenAI's servers and keep no transcript here.
    All this machine has is the desktop app's cached profile: status and last check-in."""
    path = os.path.join(HOME, ".codex", ".codex-global-state.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return []
    if mtime != _aeon_cache["mtime"]:
        best, names = {}, {}

        def walk(v):
            if isinstance(v, dict):
                if "aeon_kind" in v and v.get("id"):
                    room = v.get("messaging_room_preview")
                    if isinstance(room, dict) and room.get("name"):
                        names[v["id"]] = room["name"]
                    if v["id"] not in best or str(v.get("updated_at")) > str(best[v["id"]].get("updated_at")):
                        best[v["id"]] = v
                for x in v.values():
                    walk(x)
            elif isinstance(v, list):
                for x in v:
                    walk(x)

        walk(read_json(path) or {})
        rows = []
        for aid, v in best.items():
            name = v.get("display_name") or names.get(aid) or "cloud agent"
            paused = v.get("is_paused") or v.get("is_admin_paused")
            seen = iso_epoch(v.get("last_check_in_at")) or iso_epoch(v.get("updated_at"))
            rows.append({
                "tool": "codex", "id": "aeon-" + aid[-12:], "state": "cloud", "app": "Codex cloud agent",
                "title": "%s（Codex 雲端代理）" % name,
                "detail": "已暫停" if paused else "狀態 %s，上次簽到時間見右側" % (v.get("status") or "?"),
                "last_text": "這個代理在 OpenAI 雲端執行，本機沒有對話紀錄，只讀得到 Codex 桌面版快取的狀態與上次簽到時間。",
                "cwd": "", "branch": "", "model": "", "updated": seen,
            })
        _aeon_cache.update(mtime=mtime, rows=rows)
    return [dict(r) for r in _aeon_cache["rows"]]


# ---------------------------------------------------------------- Gemini (Antigravity + CLI)
def strip_request(text):
    m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", text or "", re.S)
    return (m.group(1) if m else text or "").strip()


def pb_fields(data):
    """Top-level fields of a protobuf message, without a schema: [(number, value)].
    value is an int for varints and bytes for length-delimited fields; None if not a message."""
    out, i, n = [], 0, len(data)
    try:
        while i < n:
            key = shift = 0
            while True:
                c = data[i]; i += 1
                key |= (c & 0x7F) << shift; shift += 7
                if not c & 0x80:
                    break
            field, wire = key >> 3, key & 7
            if wire == 0:
                val = shift = 0
                while True:
                    c = data[i]; i += 1
                    val |= (c & 0x7F) << shift; shift += 7
                    if not c & 0x80:
                        break
                out.append((field, val))
            elif wire == 2:
                size = shift = 0
                while True:
                    c = data[i]; i += 1
                    size |= (c & 0x7F) << shift; shift += 7
                    if not c & 0x80:
                        break
                if i + size > n:
                    return None
                out.append((field, data[i:i + size])); i += size
            elif wire == 1:
                i += 8
            elif wire == 5:
                i += 4
            else:
                return None
    except IndexError:
        return None
    return out


def pb_get(data, *path):
    """First value at a path of field numbers, e.g. pb_get(blob, 1, 9, 10)."""
    for number in path:
        if not isinstance(data, (bytes, bytearray)):
            return None
        data = next((v for f, v in (pb_fields(data) or []) if f == number), None)
    return data


def sqlite_ro(path):
    return sqlite3.connect("file:%s?mode=ro" % path.replace(os.sep, "/").replace("?", "%3f"), uri=True, timeout=1)


def antigravity_extras(home, sid):
    """Title / parent from conversation_summaries.db and context use from the conversation's own db.
    The per-generation record is an unlabelled protobuf; field numbers were read off real data:
    1.9.10.1 = tokens in context, 1.9.10.4 = context window, 1.19 = model name."""
    extra = {}
    try:
        con = sqlite_ro(os.path.join(home, "conversation_summaries.db"))
        try:
            row = con.execute("select title, parent_conversation_id, nesting_depth from conversation_summaries "
                              "where conversation_id=?", (sid,)).fetchone()
        finally:
            con.close()
        if row:
            extra["known"] = True
            if row[0]:
                extra["title"] = one_line(strip_request(row[0]))
            if row[1] or (row[2] or 0) > 0:
                extra["subagent"] = True
                extra["parent"] = row[1] or ""
    except (sqlite3.Error, OSError):
        pass
    try:
        con = sqlite_ro(os.path.join(home, "conversations", sid + ".db"))
        try:
            rows = con.execute("select data from gen_metadata where size < 200000 order by idx desc limit 4").fetchall()
        finally:
            con.close()
        for (blob,) in rows:
            ctx = pb_get(blob, 1, 9, 10)
            used, window = pb_get(ctx, 1), pb_get(ctx, 4)
            if isinstance(used, int) and isinstance(window, int) and 0 < used <= window * 2 and window >= 1000:
                extra["ctx_used"], extra["ctx_window"] = used, window
                model = pb_get(blob, 1, 19)
                if isinstance(model, (bytes, bytearray)):
                    extra["model"] = model.decode("utf-8", "replace")[:60]
                break
    except (sqlite3.Error, OSError):
        pass
    return extra


def parse_antigravity(path):
    info = {"state": None, "detail": "", "last_text": "", "cwd": "", "branch": "", "model": "", "app": "Antigravity"}
    lines, _ = tail_lines(path, 1_500_000)
    last = None
    for raw in reversed(lines):
        o = loads(raw)
        if not o:
            continue
        if last is None:
            last = o
        if o.get("type") == "PLANNER_RESPONSE" and not info["last_text"]:
            info["last_text"] = clip(o.get("content") or "")
            break
    if last:
        typ, status = last.get("type"), last.get("status")
        if status == "RUNNING":
            info["state"] = "working"
            info["detail"] = one_line(str(last.get("content") or ""), 130)
        elif typ == "PLANNER_RESPONSE":
            info["state"] = "settling"
        elif status in ("ERROR", "FAILED"):
            info["state"] = "error"
        else:
            info["state"] = "working"
    title = _title_cache.get(path, "")
    if not title:
        seen_user = False
        for raw in head_lines(path):
            o = loads(raw)
            if o and o.get("type") == "USER_INPUT":
                seen_user = True
                title = one_line(strip_request(o.get("content")))
                break
        if title:
            _title_cache[path] = title
        elif not seen_user:
            # a conversation nobody typed into was started by another agent
            info["subagent"] = True
    info["title"] = title
    # <home>/brain/<id>/.system_generated/logs/transcript.jsonl
    brain = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(path))))
    extra = antigravity_extras(os.path.dirname(brain), os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(path)))))
    if extra.pop("known", False):
        info.pop("subagent", None)      # the app's own record decides, not the guess above
    for k, v in extra.items():
        if v or k != "title":
            info[k] = v
    return info


def parse_gemini_cli(path):
    info = {"state": None, "detail": "", "last_text": "", "cwd": "", "branch": "", "model": "", "app": "Gemini CLI",
            "title": ""}
    msgs = []
    if path.endswith(".jsonl"):
        lines, _ = tail_lines(path, 4_000_000)
        msgs = [o for o in (loads(r) for r in lines) if o]
    else:
        with open(path, encoding="utf-8", errors="replace") as f:
            doc = json.load(f)
        msgs = doc.get("messages") if isinstance(doc, dict) else doc
        msgs = [m for m in (msgs or []) if isinstance(m, dict)]

    def role(m):
        return str(m.get("type") or m.get("role") or "").lower()

    def body(m):
        return text_of(m.get("content")) or text_of(m.get("parts")) or text_of(m.get("text"))

    msgs = [m for m in msgs if role(m) in ("user", "gemini", "model", "assistant")]
    for m in msgs:
        if role(m) == "user" and body(m).strip():
            info["title"] = one_line(body(m))
            break
    for m in reversed(msgs):
        if role(m) != "user":
            info["last_text"] = clip(body(m))
            info["model"] = m.get("model") or ""
            break
    if msgs:
        info["state"] = "working" if role(msgs[-1]) == "user" else "settling"
    return info


def antigravity_run_status(home):
    """{conversation id: (status, killed, not_fully_idle)} as the app itself records it. This is what its own
    list shows as running or not, and it changes without the transcript being written."""
    try:
        con = sqlite_ro(os.path.join(home, "conversation_summaries.db"))
        try:
            return {r[0]: (r[1] or "", bool(r[2]), bool(r[3])) for r in con.execute(
                "select conversation_id, status, killed, not_fully_idle from conversation_summaries")}
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return {}


def scan_gemini(cutoff):
    out = []
    base = os.path.join(HOME, ".gemini")
    for sub in ("antigravity", "antigravity-cli"):
        root = os.path.join(base, sub, "brain")
        status = None
        for path, mtime, size in recent_files(root, "transcript.jsonl", cutoff, 3):
            s = dict(cached(path, mtime, size, parse_antigravity))
            sid = path[len(root):].strip("\\/").split(os.sep)[0]
            s.update(tool="gemini", id=sid, updated=mtime)
            if status is None:
                # a CLI conversation can be listed in the desktop app's database, so read both
                status = {}
                for other in ("antigravity", "antigravity-cli"):
                    for k, v in antigravity_run_status(os.path.join(base, other)).items():
                        if v[0] or k not in status:
                            status[k] = v
            run, killed, busy = status.get(sid, ("", False, False))
            run = run.replace("CASCADE_RUN_STATUS_", "")
            # what the decision was made from, so a wrong state can be traced from the hub
            s["raw"] = "db=%s killed=%d not_fully_idle=%d transcript=%s" % (
                run or ("(empty)" if sid in status else "(no row)"), killed, busy, s.get("state"))
            if run == "IDLE" and busy and not killed:
                # the turn is over but something it started (a terminal command) is still going
                s["state"], s["detail"] = "working", "背景指令執行中"
            elif run == "IDLE":
                # the transcript's last line can still say RUNNING after the run has ended
                if killed:
                    s["state"] = "interrupted"
                elif s.get("state") in ("working", None):
                    s["state"], s["detail"] = "done", ""
            elif run and run != "UNSPECIFIED":
                if s.get("state") != "working":
                    s["state"], s["detail"] = "working", ""
            out.append(s)
    root = os.path.join(base, "tmp")
    for suffix in (".json", ".jsonl"):
        for path, mtime, size in recent_files(root, suffix, cutoff, 2):
            if os.path.basename(os.path.dirname(path)) != "chats":
                continue
            s = cached(path, mtime, size, parse_gemini_cli)
            s.update(tool="gemini", id=os.path.basename(path).rsplit(".", 1)[0], updated=mtime)
            out.append(s)
    return out


# ---------------------------------------------------------------- machine info
def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


_acct_cache = {"at": 0, "value": {}}


def accounts():
    if time.time() - _acct_cache["at"] < 300:
        return _acct_cache["value"]
    acc = {}
    o = read_json(os.path.join(HOME, ".claude.json")) or {}
    oa = o.get("oauthAccount") if isinstance(o.get("oauthAccount"), dict) else {}
    if oa.get("emailAddress"):
        acc["claude"] = oa["emailAddress"]
    o = read_json(os.path.join(HOME, ".codex", "auth.json")) or {}
    tok = (o.get("tokens") or {}).get("id_token") if isinstance(o.get("tokens"), dict) else None
    if isinstance(tok, str) and tok.count(".") == 2:
        try:
            part = tok.split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
            if claims.get("email"):
                acc["codex"] = claims["email"]
        except Exception:
            pass
    elif o.get("OPENAI_API_KEY"):
        acc["codex"] = "API key"
    o = read_json(os.path.join(HOME, ".gemini", "google_accounts.json")) or {}
    if isinstance(o.get("active"), str) and o["active"]:
        acc["gemini"] = o["active"]
    _acct_cache.update(at=time.time(), value=acc)
    return acc


class FILETIME(ctypes.Structure):
    _fields_ = [("lo", ctypes.c_uint32), ("hi", ctypes.c_uint32)]


class MEMSTATUS(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32)] + \
               [(n, ctypes.c_uint64) for n in ("a", "b", "c", "d", "e", "f", "g")]


_cpu_prev = None


def cpu_percent():
    global _cpu_prev
    try:
        i, k, u = FILETIME(), FILETIME(), FILETIME()
        ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u))
        cur = tuple((x.hi << 32) | x.lo for x in (i, k, u))
    except Exception:
        return None
    prev, _cpu_prev = _cpu_prev, cur
    if not prev:
        return None
    idle, total = cur[0] - prev[0], (cur[1] - prev[1]) + (cur[2] - prev[2])
    return round(100.0 * (1 - idle / total), 1) if total > 0 else None


def mem_percent():
    try:
        m = MEMSTATUS()
        m.dwLength = ctypes.sizeof(m)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return int(m.dwMemoryLoad)
    except Exception:
        return None


def watched_processes():
    counts = {}
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, timeout=20,
                             creationflags=NO_WINDOW).stdout.decode("mbcs", "replace")
    except Exception:
        return counts
    for line in out.splitlines():
        name = line.split('","')[0].strip('"')
        if name.lower() in WATCH_PROCS:
            counts[name] = counts.get(name, 0) + 1
    return counts


_ip = None


def tailscale_ip():
    global _ip
    if _ip is None:
        try:
            out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5,
                                 creationflags=NO_WINDOW).stdout
            _ip = out.strip().splitlines()[0].strip()
        except Exception:
            _ip = ""
    return _ip


# ---------------------------------------------------------------- report
def build_report(cfg):
    now = time.time()
    cutoff = now - float(cfg.get("hours", 24)) * 3600
    sessions = []
    for scan in (scan_claude, scan_codex, scan_gemini):
        try:
            sessions.extend(scan(cutoff))
        except Exception as e:
            sessions.append({"tool": scan.__name__[5:], "id": "error", "state": "unknown",
                             "title": "scan error: %s" % e, "updated": now})
    try:
        sessions.extend(scan_codex_cloud_agents())
    except Exception:
        pass
    for s in sessions:
        age = now - s["updated"]
        if s.get("state") == "settling":
            s["state"] = "done" if age > SETTLE_SEC else "working"
        if s.get("state") == "working" and age > STALE_SEC:
            s["state"] = "stalled"
        if not s.get("state"):
            s["state"] = "unknown"
    sessions = [s for s in sessions if not s.get("subagent") or s["state"] in ("working", "waiting")]
    for s in sessions:
        if s.get("subagent") and not s.get("title"):
            s["title"] = "子代理"
    order = {"waiting": 0, "working": 1, "stalled": 2}
    sessions.sort(key=lambda s: (order.get(s["state"], 3), -s["updated"]))
    return {
        "host": cfg.get("name") or socket.gethostname(),
        "ip": tailscale_ip(),
        "user": getpass.getuser(),
        "time": now,
        "cpu": cpu_percent(),
        "mem": mem_percent(),
        "accounts": accounts(),
        "procs": watched_processes(),
        "sessions": sessions[:MAX_SESSIONS],
        "version": 1,
        "reporter": SELF_SHA,
    }


def own_sha():
    try:
        with open(os.path.abspath(__file__), encoding="utf-8") as f:
            return hashlib.sha256(f.read().encode("utf-8")).hexdigest()
    except OSError:
        return ""


SELF_SHA = own_sha()


def self_update(cfg, want):
    """Replace this file with the hub's copy. True when the new file is in place."""
    req = urllib.request.Request(cfg["hub"].rstrip("/") + "/reporter.py")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=20) as r:
        data = r.read(4_000_000)
    text = data.decode("utf-8")
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != want:
        raise ValueError("download does not match the hash the hub announced")
    compile(text, "reporter.py", "exec")
    path = os.path.abspath(__file__)
    with open(path + ".new", "w", encoding="utf-8", newline=chr(10)) as f:
        f.write(text)
    try:
        os.replace(path, path + ".old")      # kept as the way back
    except OSError:
        pass
    os.replace(path + ".new", path)
    return True


def post(cfg, report):
    data = json.dumps(report, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(cfg["hub"].rstrip("/") + "/api/report", data=data,
                                 headers={"Content-Type": "application/json", "X-Token": cfg.get("token") or ""})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=10) as r:
        try:
            return json.loads(r.read().decode("utf-8"))
        except ValueError:
            return {}


def log(msg):
    path = os.path.join(HERE, "reporter.log")
    try:
        if os.path.exists(path) and os.path.getsize(path) > 500_000:
            os.replace(path, path + ".1")
        with open(path, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except OSError:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hub")
    ap.add_argument("--once", action="store_true", help="print one report and exit")
    a = ap.parse_args()
    cfg = read_json(os.path.join(HERE, "reporter.json")) or {}
    if a.hub:
        cfg["hub"] = a.hub
    if a.once:
        cpu_percent()
        time.sleep(0.5)
        sys.stdout.buffer.write(json.dumps(build_report(cfg), ensure_ascii=False, indent=1).encode("utf-8"))
        return
    if not cfg.get("hub"):
        sys.exit("no hub configured (reporter.json or --hub)")
    interval = max(5, int(cfg.get("interval", 15)))
    failing = False
    update_failed = ""
    while True:
        try:
            answer = post(cfg, build_report(cfg)) or {}
            want = answer.get("reporter") or ""
            if want and SELF_SHA and want != SELF_SHA and want != update_failed and cfg.get("auto_update", True):
                try:
                    self_update(cfg, want)
                except Exception as e:
                    update_failed = want         # do not retry the same version every 15 s
                    log("self-update to %s failed: %r" % (want[:12], e))
                else:
                    log("updated %s -> %s, restarting" % (SELF_SHA[:12], want[:12]))
                    import runpy
                    runpy.run_path(os.path.abspath(__file__), run_name="__main__")   # same process, new code
                    return
            if failing:
                log("hub reachable again")
            failing = False
        except Exception as e:
            if not failing:
                log("report failed: %r" % e)
            failing = True
        time.sleep(interval)


if __name__ == "__main__":
    main()
