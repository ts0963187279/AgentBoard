# AgentBoard

多台電腦同時跑 Claude、GPT（Codex）、Gemini 的工作階段時，用一個網頁看全部：誰在執行、執行到哪、誰做完了、結果是什麼、誰在等你回覆、哪台是空閒的。

- 只看狀態，不對各機器下指令。
- 不需要改 Claude／Codex／Gemini 的任何設定，回報端只是讀它們寫在本機的工作階段紀錄。
- 純 Python 標準函式庫，沒有第三方套件，沒有資料庫。
- 為 Windows 加 Tailscale 的環境寫的（安裝腳本是 PowerShell，機器狀態用 Win32 API）。

![儀表板畫面](docs/dashboard.png)

*示意畫面，機器、帳號與任務內容都是虛構的假資料。*

圖中四台機器各是一種狀態：`Studio-Main` 有任務在等你回覆，另有兩個剛完成還沒點開（綠底），以及一個執行中的子代理；`Build-Server` 正在執行，其中一個任務久無動靜，GPT 額度偏低所以變色；`Laptop` 空閒；`Render-Box` 離線。

## 目錄

- [運作方式](#運作方式)
- [需求](#需求)
- [安裝](#安裝)
- [儀表板怎麼看](#儀表板怎麼看)
- [功能](#功能)
- [各工具抓得到什麼](#各工具抓得到什麼)
- [狀態怎麼判斷](#狀態怎麼判斷)
- [設定](#設定)
- [檔案說明](#檔案說明)
- [HTTP API](#http-api)
- [安全與隱私](#安全與隱私)
- [疑難排解](#疑難排解)
- [已知限制](#已知限制)
- [更新與移除](#更新與移除)

## 運作方式

```mermaid
flowchart LR
    subgraph A[機器 A]
        LA[Claude / Codex / Gemini<br>的本機紀錄檔] --> RA[reporter.py]
    end
    subgraph B[機器 B]
        LB[本機紀錄檔] --> RB[reporter.py]
    end
    subgraph H[中控主機]
        HUB[hub.py<br>:8787]
        LH[本機紀錄檔] --> RH[reporter.py]
    end
    RA -- 每 15 秒 POST --> HUB
    RB -- 每 15 秒 POST --> HUB
    RH --> HUB
    HUB --> WEB[瀏覽器<br>dashboard.html]
```

- **回報端 `reporter.py`**：每台機器跑一份。每 15 秒掃描本機的工作階段紀錄，整理成一份摘要，經 Tailscale 送給中控。只往外送，不開任何連接埠。
- **中控 `hub.py`**：只在一台機器上跑。收各機器的摘要、偵測狀態轉變、提供網頁與 API。預設只監聽這台的 Tailscale 位址和 `127.0.0.1`，不會暴露在一般區網上。
- **儀表板 `dashboard.html`**：每 5 秒向中控要一次最新狀態。任何連得到中控的裝置（含手機）都能開。

## 需求

| 項目 | 說明 |
|------|------|
| 作業系統 | Windows 10／11 |
| 網路 | 所有機器在同一個 Tailscale tailnet，且都連得到中控主機的 TCP 8787 |
| Python | 3.8 以上。中控主機要先裝好；其他機器沒有的話，安裝腳本會用 winget 裝 |
| 權限 | 中控主機安裝時需要系統管理員（加防火牆規則）；其他機器一般權限即可 |

## 安裝

### 1. 中控主機（只做一次）

選一台會一直開著的電腦，把這個 repo 放到固定位置，然後用**系統管理員** PowerShell 執行：

```powershell
.\install-hub.ps1
```

它會做兩件事：

- 註冊排程工作 `AgentBoardHub`，登入時自動啟動 `hub.py`，並立刻啟動。
- 加一條防火牆規則 `AgentBoard hub`，只允許 Tailscale 位址範圍（`100.64.0.0/10`）連進 TCP 8787。

參數：`-Port 8787` 換連接埠；`-NoFirewall` 不動防火牆。

查這台的 Tailscale 位址：

```powershell
tailscale ip -4
```

之後儀表板就在 `http://<中控的 Tailscale IP>:8787/`。

### 2. 每一台要監看的機器（包含中控主機自己）

開一個**一般的 PowerShell 視窗**，執行：

```powershell
irm http://<中控的 Tailscale IP>:8787/install.ps1 | iex
```

它會：

1. 從中控下載 `reporter.py` 到 `%LOCALAPPDATA%\AgentBoard`，並寫好 `reporter.json`（中控位址已填好）。
2. 找 Python；找不到就用 winget 安裝 Python 3.13（使用者範圍，不需要系統管理員）。
3. 註冊排程工作 `AgentBoardReporter`，登入時自動啟動，並立刻啟動。

約 15 秒內這台就會出現在儀表板上。第一次開儀表板、還沒有任何機器時，頁面上也會直接顯示這行指令。

> **不要從 Claude 或 Codex 桌面版裡面執行這行指令。** 這類封裝過的 App 寫到 `%LOCALAPPDATA%` 的檔案會被導向 App 的私有資料夾，排程工作會因為找不到目錄而啟動失敗（錯誤碼 `0x8007010B`）。

如果中控主機想直接從 repo 資料夾跑回報端，不裝到 `%LOCALAPPDATA%`：在 repo 資料夾放一份 `reporter.json`（格式見[設定](#設定)），再把排程工作 `AgentBoardReporter` 的動作指到這裡的 `reporter.py`。

## 儀表板怎麼看

頁首是四個計數，點一下可以只看那一類的機器：

| 計數 | 意思 |
|------|------|
| 等你回覆 | 這台有工作階段在問你問題或等你核准 |
| 執行中 | 這台有工作階段正在跑 |
| 空閒 | 這台在線上，但沒有任何執行中或等你回覆的工作階段 |
| 離線 | 超過 60 秒沒收到這台的回報 |

另外兩個只在有東西時才出現：「完成未確認」和「已隱藏」。

每台機器一張卡片，由上到下：

- **名稱與狀態**，以及「N 個完成未確認」。
- **機器資訊**：Tailscale IP、CPU、記憶體、正在跑的重量級程式（例如 UnrealEditor、UnrealBuildTool、ShaderCompileWorker）、各工具登入的帳號。
- **GPT 帳號額度**（有資料時）。
- **工作階段清單**：每列顯示工具、標題、多久前更新、狀態、正在跑哪個工具或命令、context 用量、資料夾與分支、模型。點一下展開看最後一則回覆。

預設只列最重要的幾個：未確認的、執行中的、等你回覆的一定顯示；每個工具最新的一個一定顯示；其餘收在「顯示其餘 N 個較早的工作階段」。

## 功能

### 任務完成提示

工作階段從「執行中」變成「已完成」「等你回覆」「出錯」「被中斷」時，各提示一次：

- 右下角跳出提示卡，點一下關掉，60 秒後自動消失。
- 兩聲短提示音（可關）。瀏覽器規定要先在頁面上點過一次才能發聲。
- 分頁標題前面顯示未讀數，例如 `(2) AgentBoard 中控`。
- 🔔 按鈕打開最近 30 筆紀錄，提示音和桌面通知的開關也在這裡。

轉變是由中控偵測並記錄的，所以頁面當時沒開也不會漏，下次打開會補跳。

桌面通知（系統通知）只有在 https 或 `localhost` 的頁面才能用，這是瀏覽器的限制。也就是只有在中控主機上用 `http://127.0.0.1:8787/` 開才有；其他裝置上那個選項會是灰的，提示卡、提示音、未讀數不受影響。

### 完成未確認高亮

完成後你還沒點開的工作階段，整列會變成綠色底、粗體，位置不變。點開那一列就算確認。一次只會展開一個任務，展開另一個時原本那個會收合。它之後又開始執行時，舊的高亮會自動清掉。

所有機器的「完成未確認」任務也會集中列在頁面最上方的釘選區，跟著頁首固定不捲走，清單再長也看得到。點其中一列會跳到那台機器卡片上的該任務、展開它並標為已確認；「全部標為已確認」一次清空。沒有未確認的任務時釘選區不顯示。

### 暫時隱藏

每列的「隱藏」按鈕可以把一個工作階段藏起來，直到它有新的輸入或輸出為止。頁首的「已隱藏 N」可以把它們叫出來並取消隱藏。被隱藏的工作階段不影響機器的狀態判定。

### 改名

- **機器**：卡片上名稱旁的 ✎。機器本身不用動，名稱存在中控。
- **任務**：每列的「改名」。完成提示和紀錄清單也會用你取的名字。

兩者清空送出都會恢復原本的名稱。

### 剩餘量

- **GPT**：機器卡片顯示帳號額度剩餘百分比、週期、重置時間、點數餘額；剩 30% 以下變橘色，10% 以下變紅色。每個工作階段顯示 context 剩餘百分比。
- **Claude**：每個工作階段顯示 context 已用量。
- **Gemini（Antigravity）**：每個工作階段顯示 context 剩餘百分比；沒有帳號額度。Gemini CLI 都沒有。

GPT 的額度數字是該機器最後一次 Codex 活動時記下的，不是即時查詢；超過一小時會標出是多久前的數字。

以上的隱藏、確認、改名、事件紀錄都存在中控，所以每台裝置看到的都一樣。

## 各工具抓得到什麼

| | Claude Code | Codex（GPT） | Antigravity（Gemini） | Gemini CLI |
|---|---|---|---|---|
| 紀錄位置 | `~/.claude/projects/*/*.jsonl` | `~/.codex/sessions/**/rollout-*.jsonl` | `~/.gemini/antigravity*/brain/*/.system_generated/logs/transcript.jsonl` | `~/.gemini/tmp/*/chats/` |
| 狀態 | 有 | 有 | 有 | 有（未實測） |
| 標題 | 自訂或自動標題，否則第一則提問 | Codex 介面上的對話名稱，否則第一則提問 | Antigravity 介面上的對話名稱，否則第一則提問 | 第一則提問 |
| 正在跑的工具／命令 | 有 | 有 | 有 | 無 |
| 最後回覆 | 有 | 有 | 有 | 有 |
| 資料夾與分支 | 有 | 只有資料夾 | 無 | 無 |
| context 用量 | 已用量 | 已用與上限 | 已用與上限 | 無 |
| 帳號額度 | 無 | 有 | 無 | 無 |
| 登入帳號 | `~/.claude.json` | `~/.codex/auth.json` | `~/.gemini/google_accounts.json` | 同左 |

桌面版和命令列版寫的是同一批紀錄，所以兩種都抓得到。

**子代理（SubAgent）**只在執行期間列出，列上會有「子代理」標記；它一結束就自動從清單消失，不會跳完成提示，也不會留下「完成未確認」。

- Claude：`<專案>/<工作階段>/subagents/agent-*.jsonl`，名稱取自旁邊 `.meta.json` 的代理類型與說明，以其中的 `finished` 判斷是否結束。
- Codex：紀錄開頭標明由另一個工作階段產生的對話（subagent、guardian review）。
- Antigravity：`conversation_summaries.db` 裡有上層對話（`parent_conversation_id`）的對話。查不到這筆紀錄時，才退回用「沒有任何使用者輸入」推定。

**不會列出的東西**：

- 已結束的子代理。
- 超過 `hours`（預設 24 小時）沒有動靜的工作階段。
- ChatGPT 桌面版裡的一般對話，它們不寫本機紀錄。

**Codex 雲端代理**（例如 Dot）在 OpenAI 的伺服器上執行，本機沒有對話紀錄。只能從 Codex 桌面版的快取讀到它的狀態和上次簽到時間，所以它那一列標成「雲端代理」，看不到進度和結果。

## 狀態怎麼判斷

| 狀態 | 依據 |
|------|------|
| 執行中 | 紀錄最後一筆是使用者輸入、工具呼叫或工具結果 |
| 等你回覆 | Claude 在問問題或等你核准計畫；Codex 發出核准請求 |
| 已完成 | 這一輪已結束（Claude 的 `end_turn`、Codex 的 `task_complete`、Antigravity 最後一步是模型回覆且已靜止 45 秒） |
| 已中斷 | 你中途停掉了這一輪 |
| 久無動靜 | 判定為執行中，但紀錄 20 分鐘沒有寫入 |
| 雲端代理 | Codex 雲端代理，只有快取的狀態 |

「久無動靜」可能是三種情況：命令本身就要跑很久（例如打包）、卡在權限視窗、或程式被關掉了。這三者從紀錄分不出來。

## 設定

### 回報端：`reporter.json`

放在 `reporter.py` 旁邊。

| 欄位 | 預設 | 說明 |
|------|------|------|
| `hub` | 必填 | 中控網址，例如 `http://100.x.y.z:8787` |
| `token` | 空 | 中控有設 `--token` 時要帶同一組字串 |
| `interval` | 15 | 幾秒回報一次，最小 5 |
| `hours` | 24 | 列出多久內有動靜的工作階段 |
| `name` | 主機名 | 回報時使用的機器名稱。一般不用設，在網頁上改名即可 |
| `auto_update` | `true` | 中控上的 `reporter.py` 換新時自動下載並換上。設 `false` 就只能手動重跑安裝指令 |

改完要重啟排程工作：

```powershell
Stop-ScheduledTask AgentBoardReporter; Start-ScheduledTask AgentBoardReporter
```

`reporter.py` 開頭還有幾個常數可以調：`STALE_SEC`（多久沒寫入算久無動靜）、`MAX_SESSIONS`（每台最多回報幾個）、`WATCH_PROCS`（卡片上要顯示哪些程式）。

### 中控：命令列參數

| 參數 | 預設 | 說明 |
|------|------|------|
| `--port` | 8787 | 連接埠 |
| `--bind` | Tailscale IP 與 `127.0.0.1` | 監聽位址，可重複指定 |
| `--token` | 空 | 設了之後，回報端要帶同一組字串才收。也可用環境變數 `AGENTBOARD_TOKEN` |

`hub.py` 開頭的常數：`OFFLINE_AFTER`（幾秒沒回報算離線，預設 60）、`FORGET_AFTER`（離線多久後從畫面移除，預設 14 天）。

### 除錯

印出這台會回報的內容，不送出：

```powershell
python reporter.py --once
```

## 檔案說明

| 檔案 | 用途 |
|------|------|
| `hub.py` | 中控服務 |
| `reporter.py` | 回報端 |
| `dashboard.html` | 儀表板頁面，中控每次請求時讀取，改完重新整理即可 |
| `install-hub.ps1` | 在中控主機註冊自動啟動與防火牆規則 |
| `install-reporter.ps1` | 回報端安裝腳本，由中控以 `/install.ps1` 提供並自動填入中控位址 |

中控執行時會在同一個資料夾產生這些檔案，都已列在 `.gitignore`：

| 檔案 | 內容 |
|------|------|
| `state.json` | 各機器最後一次的回報 |
| `events.json` | 最近 100 筆完成事件 |
| `unread.json` | 完成但還沒確認的工作階段 |
| `hidden.json` | 被隱藏的工作階段 |
| `titles.json` | 自訂的任務名稱 |
| `aliases.json` | 自訂的機器名稱，可以直接手動編輯，存檔即生效 |

要整個重來，停掉中控後刪掉這些檔案即可。

## HTTP API

| 方法與路徑 | 內容 | 用途 |
|------|------|------|
| `GET /` | | 儀表板 |
| `GET /api/state` | | 全部機器、工作階段與最近 30 筆事件 |
| `GET /install.ps1` | | 回報端安裝腳本 |
| `GET /reporter.py` | | 回報端程式 |
| `POST /api/report` | 回報端的摘要 | 回報端專用，有設 token 時要帶 `X-Token` |
| `POST /api/hide`、`/api/unhide` | `{host, tool, id}` | 隱藏、取消隱藏 |
| `POST /api/seen` | `{host, tool, id}` | 標成已確認 |
| `POST /api/retitle` | `{host, tool, id, title}` | 任務改名，`title` 空字串為恢復 |
| `POST /api/rename` | `{host, name}` | 機器改名，`name` 空字串為恢復 |

`GET /api/state` 回傳 JSON，可以拿來接自己的通知或腳本。

## 安全與隱私

這個工具假設 tailnet 上的裝置都是可信任的。

- **回報內容**包含：各工具登入的帳號 email、工作階段標題、資料夾路徑與分支、正在執行的命令摘要、最後一則回覆的前 1500 字。它們會經 Tailscale 送到中控，並存在中控的 `state.json`。
- **誰看得到**：任何連得到中控 8787 的裝置都能開儀表板、讀 `/api/state`，也能隱藏和改名。如果 tailnet 上有別人的裝置，請用 Tailscale 的存取規則限制誰能連這個連接埠。
- **`--token` 只擋寫入**：它防止別人冒充機器送假回報，不擋讀取。
- **中控不對外**：預設只監聽 Tailscale 位址與本機，防火牆規則也只放行 Tailscale 位址範圍。
- **回報端會執行中控給的程式**：自動更新會把中控上的 `reporter.py` 下載回來執行，所以能改中控那個檔案的人，就能在每一台回報端上以登入者的身分執行程式。安裝指令本來就是這層信任；不想要的話在 `reporter.json` 設 `"auto_update": false`。
- **回報端唯讀**：只讀紀錄檔和設定檔，不會修改任何工具的設定，也不會用任何登入憑證去呼叫服務商的 API。帳號 email 是從設定檔讀出來顯示用的。

## 疑難排解

**安裝指令連不上（`irm` 報錯）**
那台連不到中控。確認 Tailscale 已連線，再試 `ping <中控 IP>`。ping 得到但 8787 連不上，檢查中控主機的防火牆規則 `AgentBoard hub` 是否存在；兩台屬於不同 Tailscale 帳號時，檢查分享與存取規則。

**指令成功但儀表板上沒出現**
看那台的 `%LOCALAPPDATA%\AgentBoard\reporter.log`，再看排程工作的狀態與上次結果：

```powershell
Get-ScheduledTask AgentBoardReporter | Get-ScheduledTaskInfo
```

上次結果是 `2147942667`（`0x8007010B`）表示工作目錄不存在，通常是從 Claude／Codex 桌面版裡執行了安裝。改用一般的 PowerShell 視窗重跑。

**中文變成亂碼**
回報端一律以 UTF-8 送出。出現亂碼表示那台跑的不是原版回報端，或檔案被另存成別的編碼。用一般的 PowerShell 視窗重跑安裝指令覆蓋。

**明明在跑卻顯示「久無動靜」**
那個工作階段超過 20 分鐘沒寫紀錄。長時間命令執行期間本來就不會寫紀錄，命令結束後就會恢復。

**顯示「執行中」但其實已經關掉了**
程式被關掉時不會在紀錄裡留下結束記號，要等 20 分鐘後才會轉成「久無動靜」。不想看到就把它隱藏。

**機器一直顯示離線但其實開著**
排程工作只在登入時啟動。確認那台已登入，或手動 `Start-ScheduledTask AgentBoardReporter`。

**沒有提示音**
先在頁面上點一下任何地方，並確認 🔔 裡的「提示音」有勾。

## 已知限制

- Claude 的訂閱額度（5 小時／每週用量）本機讀不到。Claude Code 的 `statusLine` 會提供這些數字，但實測 Claude 桌面版的工作階段不會觸發它，只有終端機版會。
- Antigravity 的 context 用量存在 `conversations/<id>.db` 的 `gen_metadata` 裡，是沒有欄位名稱的 protobuf；欄位位置（`1.9.10.1` 已用、`1.9.10.4` 上限、`1.19` 模型）是對照實際資料推出來的，Antigravity 改版後可能失效。帳號額度本機沒有。
- Antigravity 的執行狀態以 App 自己記在 `conversation_summaries.db` 的 `status`（`CASCADE_RUN_STATUS_IDLE` 以外視為執行中）與 `killed` 為準，和 App 清單上的 running 分類同一個來源；查不到這筆紀錄時才退回看對話紀錄最後一行。
- Gemini CLI 的解析沒有用實際資料驗證過。
- Codex 雲端代理只有快取的狀態。
- 只支援 Windows。`reporter.py` 的紀錄解析本身不依賴平台，但 CPU／記憶體、程式清單和安裝腳本是 Windows 專用。
- 各工具的紀錄格式都不是公開規格，改版後可能要跟著調整解析。

## 更新與移除

**更新回報端**：不用動手。回報端每次回報時，中控會回覆它目前提供的 `reporter.py` 的雜湊；不一樣時回報端會下載新版、核對雜湊、確認能編譯，再換上並在同一個程序裡改跑新版（舊檔留成 `reporter.py.old`）。中控上的檔案編不過時不會發出去。更新紀錄寫在 `reporter.log`；還沒跟上的機器，卡片上會顯示「回報端更新中」。

自動更新是後來才加的：更早安裝的回報端不會自己更新（卡片上顯示「回報端是舊版」），要在那台重跑一次安裝指令，之後就會自動跟上。

**更新中控**：更新 repo 後重啟排程工作。只改 `dashboard.html` 的話不用重啟。

```powershell
Stop-ScheduledTask AgentBoardHub; Start-ScheduledTask AgentBoardHub
```

**移除回報端**：

```powershell
Unregister-ScheduledTask -TaskName AgentBoardReporter -Confirm:$false
Remove-Item -Recurse "$env:LOCALAPPDATA\AgentBoard"
```

**移除中控**（系統管理員）：

```powershell
Unregister-ScheduledTask -TaskName AgentBoardHub -Confirm:$false
Remove-NetFirewallRule -DisplayName 'AgentBoard hub'
```
