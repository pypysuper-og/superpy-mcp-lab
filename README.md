<p align="center">
  <img src="assets/hero.png" width="100%" alt="SuperPy MCP Lab，夜色中一座斜張橋連起台北的兩岸">
</p>

<h1 align="center">SuperPy MCP Lab｜讓你的 AI Agent 連上 SuperPy</h1>

<p align="center">
  用你熟悉的 AI Agent 查台股與美股複委託庫存、追蹤台指期行情，送單前先核對委託預覽。<br>
  SuperPy MCP Lab 是台灣社群維護的非官方 MCP 伺服器，透過本機的凱基 SuperPy Python SDK 連線。
</p>

<p align="center">
  An open-source Model Context Protocol (MCP) server for AI agents that support local stdio.<br>
  Use KGI SuperPy to check holdings, track futures quotes and preview orders.
</p>

<p align="center">
  <a href="https://github.com/pypysuper-og/superpy-mcp-lab/releases"><img src="https://img.shields.io/badge/Preview-下載預覽版-0e7490" alt="下載 Preview"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-0f766e" alt="MIT 授權"></a>
  <img src="https://img.shields.io/badge/社群貢獻-非官方-475569" alt="非官方社群貢獻">
  <img src="https://img.shields.io/badge/README-繁體中文-0f766e" alt="繁體中文 README">
</p>

<p align="center">
  <a href="#quick-start">安裝</a>　·　<a href="#connect">通用設定</a>　·　<a href="#clients">AI Agent 範例</a>　·　<a href="#broker">首次登入</a>　·　<a href="#offline">離線試用</a>　·　<a href="#faq">常見問題</a>　·　<a href="GUIDE.md">使用手冊</a>
</p>

**我的 AI Agent 能用嗎？** 請在 MCP 設定裡找「本機程序」或「Command (stdio)」。如果你的 AI Agent 能啟動本機 Python 程序，透過標準輸入輸出呼叫 MCP 工具，就可以依[通用設定](#connect)連接。只接受遠端伺服器網址的服務無法直接連接本版。

> **Preview 預覽版**　預設使用正式環境（`sdk-live`）。啟動、列出工具或查狀態都不會自動登入。正式下單、改單與撤單須另行啟用，送出前由本人在本機視窗確認。正式委託可能成交。只想試用可選[離線模式](#offline)。

## 如何一次查多個台股帳戶的庫存？

> 幫我查每個帳戶的 0050 各有幾股。哪一戶沒查到，也請列出來。

用[離線模式](#offline)的 `holdings` 範例試試，助手可以這樣回答。

> 已查到 2 戶，共持有 1,250 股。模擬證券戶 01 持有 1,250 股，模擬證券戶 02 沒有 0050。

「這一戶沒有 0050」和「這一戶沒回報」有差別。如果只查到第 1 戶，助手應列出這一戶的股數，將第 2 戶標成「未取得資料」。你也可以[核對成功查詢的戶數](GUIDE.md#positions)，確認合計涵蓋哪些帳戶。

| 接著可以問 | 助手可以怎麼做 |
| --- | --- |
| 那美股呢？把每個複委託帳戶分開列。 | 查美股持倉，按帳戶列出股票代碼、股數和幣別。 |
| 我各戶的台股交割款是多少？ | 按帳戶、日期和幣別整理交割資料。 |
| 幫我追蹤台指期五分鐘，結束後取消訂閱。 | 用 `TXF` 訂閱，保留回報的[實際合約月份](GUIDE.md#txf)，並區分尚未收到首筆和暫無新成交。 |
| 這批日線足夠拿來回測嗎？ | 按日期找出缺漏與重複，列出還要核對的交易日。 |
| 幫我準備買 0050 一股，先看預覽。 | 核對股數和交易時段，缺帳戶或價格時再問。產生[委託預覽](GUIDE.md#orders)時不送單。 |

<a id="quick-start"></a>
<a id="start"></a>

## 如何安裝 SuperPy MCP Lab？

1. 到 [GitHub Releases 下載預覽版](https://github.com/pypysuper-og/superpy-mcp-lab/releases)，選擇檔名以 `superpy-mcp-lab-v` 開頭的 ZIP。解壓後進入含有 `run_mcp.py` 的資料夾。
2. 選擇資料來源。想先看範例，準備 Python 即可，請用[離線模式](#offline)。要查自己的帳戶，需先取得[凱基 SuperPy API](https://superpy.kgieworld.com.tw/kgipythonapi/) 使用權限與有效憑證，並依[環境準備步驟](GUIDE.md#windows)安裝 [kgisuperpy 2.1.5](https://pypi.org/project/kgisuperpy/2.1.5/)。
3. 記下 Python 執行檔與 `run_mcp.py` 的完整路徑。以下以 Windows 和 Python 3.13 為例。在解壓後的資料夾開啟 PowerShell，用準備給 AI Agent 的 Python 執行以下指令。

```powershell
python -c "import sys; print(sys.executable)"
(Resolve-Path .\run_mcp.py).Path
```

若使用手冊中的虛擬環境，請把第一行的 `python` 換成 `.\.venv\Scripts\python.exe`，確保 AI Agent 用到已安裝 SDK 的那個 Python。

<a id="connect"></a>

## 如何讓 AI Agent 啟動 SuperPy MCP Lab？

在 AI Agent 的設定中新增本機 MCP 伺服器。下表是**正式唯讀**設定，可查詢庫存、追蹤行情及預覽委託。請把兩個範例路徑換成上一步取得的完整路徑。

| 欄位 | 填入內容 |
| --- | --- |
| 名稱 | `superpy_lab` |
| 連線方式 | `stdio`（本機程序） |
| 執行檔 `command` | `C:/Tools/superpy-mcp-lab/.venv/Scripts/python.exe` |
| 參數 `args` | `["-I", "-B", "-X", "utf8", "C:/Tools/superpy-mcp-lab/run_mcp.py", "--backend", "sdk-live", "--read-only"]` |

若畫面要求逐項新增參數，請按順序一項填一格，略去方括號、逗號和引號。只想試用時，請在啟動前把 `--backend sdk-live` 換成 `--backend offline --scenario holdings`，保留 `--read-only`。可對照[完整離線參數](#offline)。

<a id="clients"></a>

## 各 AI Agent 設定範例

展開你使用的 AI Agent，選一種方式即可。以下都沿用上表的正式唯讀設定。已有同名伺服器時，請修改原有項目，保留其他伺服器設定。

<details>
<summary><strong>Claude Code</strong>　使用專案的 <code>.mcp.json</code></summary>

在專案根目錄的 [`.mcp.json`](https://code.claude.com/docs/en/mcp) 加入 `superpy_lab`。載入專案時先核對啟動指令，再允許使用。個人電腦的路徑請留在本機。

```json
{
  "mcpServers": {
    "superpy_lab": {
      "type": "stdio",
      "command": "C:/Tools/superpy-mcp-lab/.venv/Scripts/python.exe",
      "args": ["-I", "-B", "-X", "utf8", "C:/Tools/superpy-mcp-lab/run_mcp.py", "--backend", "sdk-live", "--read-only"]
    }
  }
}
```

</details>

<details>
<summary><strong>Codex</strong>　使用 <code>config.toml</code></summary>

在個人 [MCP 設定檔 `config.toml`](https://developers.openai.com/codex/mcp) 加入以下區塊。最後兩行分別設定啟動和工具呼叫的逾時秒數，預留時間讓你操作登入視窗。

```toml
[mcp_servers.superpy_lab]
command = "C:/Tools/superpy-mcp-lab/.venv/Scripts/python.exe"
args = ["-I", "-B", "-X", "utf8", "C:/Tools/superpy-mcp-lab/run_mcp.py", "--backend", "sdk-live", "--read-only"]
startup_timeout_sec = 45
tool_timeout_sec = 360
```

</details>

<details>
<summary><strong>VS Code／GitHub Copilot</strong>　使用「MCP: Add Server」</summary>

在 VS Code 的命令選擇區執行 [`MCP: Add Server`](https://code.visualstudio.com/docs/agent-customization/mcp-servers)，選擇 `Command (stdio)`，輸入下方整行指令。伺服器名稱填 `superpy_lab`，選擇儲存位置並核對啟動指令。路徑有空格時，請用雙引號包住完整路徑。

```text
C:/Tools/superpy-mcp-lab/.venv/Scripts/python.exe -I -B -X utf8 C:/Tools/superpy-mcp-lab/run_mcp.py --backend sdk-live --read-only
```

</details>

儲存後，請在主機重新連接 `superpy_lab`，再問「請用 `sp_session_status` 確認目前的環境和登入狀態，先不要登入。」新啟動的正式唯讀範例應顯示 `sdk-live`、尚未登入。離線範例應顯示 `offline`。若與預期不同，請先[檢查啟動設定](GUIDE.md#help)。

<a id="broker"></a>

## 第一次登入並查詢台股庫存

重新連接後，可以請助手這樣做。

> 先確認 SuperPy MCP Lab 使用正式環境，再登入查我所有台股帳戶的庫存。分帳戶整理，只查詢，不送單。

1. 助手用 `sp_session_status` 確認模式。若尚未登入，依你的要求呼叫 `sp_kgi_login`。
2. Windows 第一次會開啟本機視窗。請核對環境與權限後輸入帳密。勾選記住登入資料並通過驗證後，下次登入可以沿用。
3. 取得帳戶後，助手按戶查詢並列出查不到的部分。取消或登入失敗時會停在該步驟，不會切換到模擬資料。

**請勿把帳密、憑證或完整帳號貼進聊天、設定檔或 GitHub。** 正式唯讀仍會讀取個人金融資料。MCP 伺服器在本機執行，查詢結果會交給 AI Agent，可能進入模型服務或對話紀錄。請先確認你願意分享哪些資料。

[帳戶與行情](GUIDE.md#quotes)　·　[委託預覽與確認](GUIDE.md#orders)　·　[常見問題](GUIDE.md#help)

<a id="offline"></a>

## 如何離線試用，不登入券商？

離線模式使用本機合成資料，只需 Python 標準函式庫。依[通用設定](#connect)將 `command` 指向本機 Python，將 `args` 的值換成以下清單。請改用你自己的 `run_mcp.py` 路徑。

```json
["-I", "-B", "-X", "utf8", "C:/Tools/superpy-mcp-lab/run_mcp.py", "--backend", "offline", "--scenario", "holdings", "--read-only"]
```

重新連接後，可以直接問「先確認 `sp_session_status` 是 `offline`，再用模擬帳戶查各戶的 0050 股數。若不是離線模式就停止。」預期查到兩戶，合計 1,250 股。要改查自己的帳戶，請先登出，換回[正式唯讀設定](#connect)，移除合成資料參數後重新連接。

若想直接看台指期回報，可在 PowerShell 執行以下離線範例。

```powershell
@'
{"name":"sp_kgi_login","arguments":{"credential_ref":"offline","simulation":true}}
{"name":"sp_quote_watch","arguments":{"action":"start","market":"fut","symbols":["TXF"]}}
{"name":"sp_logout"}
'@ | python -I -B -X utf8 .\run_mcp.py --backend offline batch
```

第二行回覆會顯示 `"resolved_symbols":{"TXF":"TXFA7"}`。訂閱使用商品代碼，回報保留合約月份。`TXFA7` 只用來示範，不代表目前的交易合約。

<a id="faq"></a>

## 常見問題

### SuperPy MCP Lab 是凱基官方服務嗎？

SuperPy MCP Lab 是台灣社群維護的開源專案，採 MIT 授權。它透過凱基提供的 Python SDK（`kgisuperpy`）連線。帳號申請、憑證、市場權限及交易規則請查閱[凱基 SuperPy 官方說明](https://superpy.kgieworld.com.tw/kgipythonapi/)。

### 支援哪些市場？如何只使用庫存相關工具？

本版涵蓋台股、美股複委託、國內期貨與選擇權、國外期貨與選擇權。不同市場的查詢和委託功能有差異，實際可用範圍取決於帳戶權限與啟動設定。主要想查持股時，可以在[通用設定](#connect)的 `args` 末尾加入 `"--profile", "inventory"`，保留登入、帳戶和庫存等相關工具。

### 請 AI Agent 查庫存會自動下單嗎？

不會。上面的正式唯讀範例可以查詢和預覽，沒有開啟正式委託異動。需要交易時，請先閱讀[委託預覽與本人確認](GUIDE.md#orders)。正式送出的委託可能成交。

<a id="community"></a>

### 已安裝 SuperPy Skill，還需要 MCP 嗎？

Skill 提供文件和操作指引。要讓 AI 助手透過 MCP 查帳戶或訂閱行情，請[另行安裝 SuperPy MCP Lab](#quick-start)。安裝 Skill 不會自動連上券商。

| 專案 | 適合什麼時候用 |
| --- | --- |
| [KGI SuperPy Skill](https://github.com/pypysuper-og/kgi-superpy-tw) | 讓 Agent 查閱 SDK 文件、辨認各市場的差異或排查問題。 |
| [SuperPy 離線測試資料庫](https://github.com/pypysuper-og/superpy-test-data) | 想自己重播台指期行情、台股或美股複委託事件。選用的資料包有獨立重播工具。 |

其他問題請看[登入、連線及工具排查](GUIDE.md#help)。也歡迎[分享使用情境或回報問題](CONTRIBUTING.md)。

本專案採 [MIT License](LICENSE)。第三方 SDK、商標、行情及服務各有其使用條件。
