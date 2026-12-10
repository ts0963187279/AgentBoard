#!/usr/bin/env python3
"""AgentBoard hub: collects reports from each machine and serves the dashboard.

Standard library only.  Run:  python hub.py [--port 8787] [--bind IP ...] [--token SECRET]
By default it listens on this machine's Tailscale address and on 127.0.0.1.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "state.json")
HIDDEN_FILE = os.path.join(HERE, "hidden.json")
EVENTS_FILE = os.path.join(HERE, "events.json")
UNREAD_FILE = os.path.join(HERE, "unread.json")
TITLES_FILE = os.path.join(HERE, "titles.json")     # {"host|tool|id": "task name set on the dashboard"}
ALIASES_FILE = os.path.join(HERE, "aliases.json")   # {"HOSTNAME": "display name"}, read on every request
MAX_EVENTS = 100
BUSY_STATES = ("working", "stalled")
END_STATES = ("done", "waiting", "error", "interrupted")
MAX_BODY = 4 * 1024 * 1024
OFFLINE_AFTER = 60          # seconds without a report -> offline
FORGET_AFTER = 14 * 86400   # drop machines unseen this long

lock = threading.Lock()
machines = {}               # host -> {"report": {...}, "received": epoch, "addr": str}
hidden = {}                 # "host|tool|id" -> session "updated" time when it was hidden
events = []                 # newest last: {"seq", "ts", "host", "tool", "id", "title", "state", "text"}
unread = {}                 # "host|tool|id" -> time it finished; cleared when opened on the dashboard
args = None
_last_save = 0.0


def load_state():
    global machines
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            machines = json.load(f)
    except (OSError, ValueError):
        machines = {}


def load_hidden():
    global hidden
    try:
        with open(HIDDEN_FILE, encoding="utf-8") as f:
            hidden = json.load(f)
    except (OSError, ValueError):
        hidden = {}


def save_hidden():
    try:
        with open(HIDDEN_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump(hidden, f, ensure_ascii=False)
        os.replace(HIDDEN_FILE + ".tmp", HIDDEN_FILE)
    except OSError:
        pass


def load_unread():
    global unread
    try:
        with open(UNREAD_FILE, encoding="utf-8") as f:
            unread = json.load(f)
    except (OSError, ValueError):
        unread = {}


def save_unread():
    try:
        with open(UNREAD_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump(unread, f, ensure_ascii=False)
        os.replace(UNREAD_FILE + ".tmp", UNREAD_FILE)
    except OSError:
        pass


def load_events():
    global events
    try:
        with open(EVENTS_FILE, encoding="utf-8") as f:
            events = json.load(f)
    except (OSError, ValueError):
        events = []


def record_transitions(host, old_report, new_report):
    """A session that was running and now is finished / waiting for the user becomes an event."""
    before = {session_key(host, x): x.get("state") for x in (old_report or {}).get("sessions") or []}
    added = False
    present = set()
    marks = len(unread)
    for sess in new_report.get("sessions") or []:
        present.add(session_key(host, sess))
        if sess.get("state") in BUSY_STATES:
            unread.pop(session_key(host, sess), None)      # running again: the old result is stale
    for key in [k for k in unread if k.startswith(host + "|") and k not in present]:
        del unread[key]                                    # no longer reported
    for sess in new_report.get("sessions") or []:
        if before.get(session_key(host, sess)) in BUSY_STATES and sess.get("state") in END_STATES:
            seq = (events[-1]["seq"] + 1) if events else 1
            events.append({"seq": seq, "ts": time.time(), "host": host, "tool": sess.get("tool"),
                           "id": sess.get("id"), "title": sess.get("title") or "", "state": sess.get("state"),
                           "text": (sess.get("last_text") or sess.get("detail") or "")[:300]})
            unread[session_key(host, sess)] = time.time()
            added = True
    if added or len(unread) != marks:
        save_unread()
    if added:
        del events[:-MAX_EVENTS]
        try:
            with open(EVENTS_FILE + ".tmp", "w", encoding="utf-8") as f:
                json.dump(events, f, ensure_ascii=False)
            os.replace(EVENTS_FILE + ".tmp", EVENTS_FILE)
        except OSError:
            pass


def session_key(host, s):
    return "%s|%s|%s" % (host, s.get("tool"), s.get("id"))


def save_state(force=False):
    global _last_save
    now = time.time()
    if not force and now - _last_save < 5:
        return
    _last_save = now
    tmp = STATE_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(machines, f, ensure_ascii=False)
        os.replace(tmp, STATE_FILE)
    except OSError:
        pass


def load_aliases(path=None):
    try:
        with open(path or ALIASES_FILE, encoding="utf-8") as f:
            o = json.load(f)
        return o if isinstance(o, dict) else {}
    except (OSError, ValueError):
        return {}


def snapshot():
    now = time.time()
    out = []
    aliases = load_aliases()
    titles = load_aliases(TITLES_FILE)
    with lock:
        for host in [h for h, m in machines.items() if now - m["received"] > FORGET_AFTER]:
            del machines[host]
        for host, m in machines.items():
            r = dict(m["report"])
            sessions, changed = [], False
            for sess in r.get("sessions") or []:
                key = session_key(host, sess)
                if key in hidden:
                    # hidden until the session writes something new (new input or output)
                    if (sess.get("updated") or 0) > hidden[key] + 1:
                        del hidden[key]
                        changed = True
                    else:
                        sess = dict(sess, hidden=True)
                if key in unread:
                    sess = dict(sess, unread=True)
                if key in titles:
                    sess = dict(sess, title=titles[key], auto_title=sess.get("title") or "")
                sessions.append(sess)
            if changed:
                save_hidden()
            r["sessions"] = sessions
            r["name"] = aliases.get(host) or host
            r["age"] = round(now - m["received"], 1)
            r["online"] = r["age"] <= OFFLINE_AFTER
            r["addr"] = m.get("addr", "")
            out.append(r)
        recent = [dict(e, name=aliases.get(e.get("host")) or e.get("host"),
                       title=titles.get(session_key(e.get("host"), e)) or e.get("title") or "") for e in events[-30:]]
    return {"now": now, "machines": out, "events": recent, "reporter": reporter_sha()}


def tailscale_ip():
    try:
        out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        ip = out.strip().splitlines()[0].strip()
        return ip or None
    except Exception:
        return None


_reporter_sha = {"mtime": None, "sha": ""}


def reporter_sha():
    """Hash of the reporter this hub serves, or "" while the file does not compile, so a
    half-saved edit is never handed out to the other machines."""
    path = os.path.join(HERE, "reporter.py")
    try:
        mtime = os.path.getmtime(path)
        if mtime != _reporter_sha["mtime"]:
            with open(path, encoding="utf-8") as f:
                text = f.read()
            try:
                compile(text, "reporter.py", "exec")
                sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
            except (SyntaxError, ValueError):
                sha = ""
            _reporter_sha.update(mtime=mtime, sha=sha)
    except OSError:
        return ""
    return _reporter_sha["sha"]


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentBoard/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, name, ctype, replace=None):
        try:
            with open(os.path.join(HERE, name), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            return self._send(404, {"error": "missing " + name})
        for k, v in (replace or {}).items():
            text = text.replace(k, v)
        self._send(200, text, ctype)

    def _hub_url(self):
        host = self.headers.get("Host") or "%s:%d" % (self.server.server_address[0], args.port)
        return "http://" + host

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            self._file("dashboard.html", "text/html; charset=utf-8")
        elif path == "/api/state":
            self._send(200, snapshot())
        elif path == "/reporter.py":
            self._file("reporter.py", "text/plain; charset=utf-8")
        elif path == "/install.ps1":
            self._file("install-reporter.ps1", "text/plain; charset=utf-8",
                       {"__HUB__": self._hub_url(), "__TOKEN__": args.token or ""})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        path = self.path.split("?")[0]
        if path not in ("/api/report", "/api/hide", "/api/unhide", "/api/seen", "/api/rename", "/api/retitle"):
            return self._send(404, {"error": "not found"})
        if path == "/api/report" and args.token and self.headers.get("X-Token") != args.token:
            return self._send(403, {"error": "bad token"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > MAX_BODY:
                return self._send(413, {"error": "bad size"})
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            host = str(body["host"])[:80]
        except Exception as e:
            return self._send(400, {"error": str(e)})
        with lock:
            if path == "/api/report":
                record_transitions(host, (machines.get(host) or {}).get("report"), body)
                machines[host] = {"report": body, "received": time.time(), "addr": self.client_address[0]}
                save_state()
            else:
                key = session_key(host, body)
                if path == "/api/retitle":
                    titles = load_aliases(TITLES_FILE)
                    title = " ".join(str(body.get("title") or "").split())[:120]
                    if title:
                        titles[key] = title
                    else:
                        titles.pop(key, None)        # empty: back to the detected title
                    try:
                        with open(TITLES_FILE + ".tmp", "w", encoding="utf-8") as f:
                            json.dump(titles, f, ensure_ascii=False, indent=1)
                        os.replace(TITLES_FILE + ".tmp", TITLES_FILE)
                    except OSError as e:
                        return self._send(500, {"error": str(e)})
                elif path == "/api/rename":
                    if host not in machines:
                        return self._send(404, {"error": "no such machine"})
                    aliases = load_aliases()
                    name = " ".join(str(body.get("name") or "").split())[:40]
                    if name and name != host:
                        aliases[host] = name
                    else:
                        aliases.pop(host, None)      # empty name: back to the host name
                    try:
                        with open(ALIASES_FILE + ".tmp", "w", encoding="utf-8") as f:
                            json.dump(aliases, f, ensure_ascii=False, indent=1)
                        os.replace(ALIASES_FILE + ".tmp", ALIASES_FILE)
                    except OSError as e:
                        return self._send(500, {"error": str(e)})
                elif path == "/api/seen":
                    if body.get("all"):
                        unread.clear()
                    else:
                        unread.pop(key, None)
                    save_unread()
                elif path == "/api/unhide":
                    hidden.pop(key, None)
                else:
                    sessions = (machines.get(host) or {}).get("report", {}).get("sessions") or []
                    match = [x for x in sessions if session_key(host, x) == key]
                    if not match:
                        return self._send(404, {"error": "no such session"})
                    hidden[key] = match[0].get("updated") or 0
                save_hidden()
        self._send(200, {"ok": True, "reporter": reporter_sha()} if path == "/api/report" else {"ok": True})


def main():
    global args
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--bind", action="append", help="address to listen on (repeatable)")
    ap.add_argument("--token", default=os.environ.get("AGENTBOARD_TOKEN", ""),
                    help="if set, reporters must send this in X-Token")
    args = ap.parse_args()

    binds = args.bind
    if not binds:
        binds = ["127.0.0.1"]
        ts = tailscale_ip()
        if ts:
            binds.append(ts)
        else:
            print("warning: no Tailscale address found; listening on localhost only", file=sys.stderr)

    load_state()
    load_hidden()
    load_events()
    load_unread()
    servers = []
    for b in binds:
        try:
            srv = ThreadingHTTPServer((b, args.port), Handler)
        except OSError as e:
            print("cannot listen on %s:%d: %s" % (b, args.port, e), file=sys.stderr)
            continue
        srv.daemon_threads = True
        servers.append(srv)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        print("listening on http://%s:%d" % (b, args.port), flush=True)
    if not servers:
        sys.exit(1)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        with lock:
            save_state(force=True)


if __name__ == "__main__":
    main()
