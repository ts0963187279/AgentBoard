# AgentBoard

多台電腦上 Claude／GPT (Codex)／Gemini 工作階段的中控儀表板。只看狀態，不下指令。純 Python 標準函式庫。

## 架構

- `hub.py`：中控服務。收各機器的回報，提供儀表板 `http://<中控 Tailscale IP>:8787/`。預設只聽 Tailscale 位址與 127.0.0.1。
- `reporter.py`：每台機器跑一份。每 15 秒讀本機的工作階段紀錄並回報給中控：
  - Claude：`~/.claude/projects/*/*.jsonl`
  - GPT：`~/.codex/sessions/**/rollout-*.jsonl`（含帳號額度用量）
  - Gemini：`~/.gemini/antigravity*/brain/*/.system_generated/logs/transcript.jsonl`，以及 Gemini CLI 的 `~/.gemini/tmp/*/chats/`
- `dashboard.html`：儀表板頁面，每 5 秒更新。

## 安裝

中控主機（一次，系統管理員 PowerShell；會加一條只允許 Tailscale 位址連 8787 的防火牆規則）：

```powershell
.\install-hub.ps1
```

其餘每台機器（一般 PowerShell；沒有 Python 會用 winget 裝）：

```powershell
irm http://<中控 Tailscale IP>:8787/install.ps1 | iex
```

回報端裝在 `%LOCALAPPDATA%\AgentBoard`，以排程工作 `AgentBoardReporter` 在登入時啟動。更新回報端：在該機器重跑同一行。

## 狀態怎麼判斷

| 狀態 | 依據 |
|------|------|
| 執行中 | 紀錄最後一筆是使用者輸入、工具呼叫或工具結果 |
| 等你回覆 | Claude 在問問題或等核准計畫；Codex 的核准請求 |
| 已完成 | 這一輪已結束（Claude `end_turn`、Codex `task_complete`），點開可看最後回覆 |
| 久無動靜 | 判定為執行中，但紀錄 20 分鐘沒寫入：長時間命令、等權限視窗，或程式已關 |
| 空閒（機器） | 沒有執行中或等你回覆的工作階段 |
| 離線（機器） | 60 秒沒收到回報 |

## 儀表板功能

- **完成提示**：工作階段從執行中變成已完成／等你回覆／出錯／被中斷時，跳提示卡、發提示音、分頁標題顯示未讀數；🔔 可看最近 30 筆。桌面通知只在 https 或 localhost 的頁面可用。
- **完成未確認**：完成後還沒點開的工作階段會高亮，點開即確認；它再次開始執行時自動清除。
- **隱藏**：暫時隱藏某個工作階段，直到它有新的輸入或輸出。
- **改名**：機器名稱旁的 ✎ 改機器顯示名稱；每列的「改名」改任務名稱。清空即恢復。
- **剩餘量**：GPT 顯示帳號額度（剩餘百分比、重置時間、點數）與 context 剩餘；Claude 只有 context 已用量；Gemini 沒有。
- **不列出的東西**：子代理（Codex 的 subagent／guardian review、Antigravity 中沒有使用者輸入的對話、Claude 的 sidechain）。
- **Codex 雲端代理**：只顯示桌面版快取的狀態與上次簽到時間，沒有對話內容。

以上狀態都存在中控（`hidden.json`、`unread.json`、`events.json`、`titles.json`、`aliases.json`），所有裝置看到的一致。這些檔案與 `state.json`、`reporter.json` 含帳號與對話內容，不進版控。

已知限制：Claude 的訂閱額度（5 小時／每週）本機讀不到；Claude 桌面版不會觸發 `statusLine`。從 Claude／Codex 桌面版裡執行安裝會被導到 App 私有資料夾而失敗，要用一般的 PowerShell 視窗。

## 設定

`reporter.json`：`hub`、`token`、`interval`（秒）、`hours`（列出多久內的工作階段）、`name`（顯示名稱，預設主機名）。

`hub.py --token <字串>` 可要求回報端帶同一組字串；安裝腳本會自動帶入。

除錯：`python reporter.py --once` 印出本機回報內容，不送出。
