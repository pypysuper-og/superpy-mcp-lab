<p align="center">
  <img src="assets/hero.png" width="100%" alt="SuperPy MCP Lab，夜色中一座斜張橋連起台北的兩岸">
</p>

<h1 align="center">SuperPy MCP Lab｜用對話查庫存、追行情</h1>

<p align="center">
  在 Codex 查台股與美股複委託庫存、追蹤台指期行情，送單前先看委託預覽。<br>
  SuperPy MCP Lab 是台灣社群維護的非官方 MCP 伺服器，透過本機的凱基 SuperPy Python SDK 連線。
</p>

<p align="center">
  A local Model Context Protocol (MCP) server for KGI SuperPy. Query stock holdings, track futures quotes and preview orders.
</p>

<p align="center">
  <a href="https://github.com/pypysuper-og/superpy-mcp-lab/releases"><img src="https://img.shields.io/badge/Preview-下載預覽版-0e7490" alt="下載 Preview"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-0f766e" alt="MIT 授權"></a>
  <img src="https://img.shields.io/badge/社群貢獻-非官方-475569" alt="非官方社群貢獻">
  <img src="https://img.shields.io/badge/README-繁體中文-0f766e" alt="繁體中文 README">
</p>

<p align="center">
  <a href="#quick-start">安裝與設定</a>　·　<a href="#connect">接上 Codex</a>　·　<a href="#broker">首次登入</a>　·　<a href="#offline">離線模式</a>　·　<a href="#faq">常見問題</a>　·　<a href="GUIDE.md">使用手冊</a>
</p>

> **Preview 預覽版**　預設使用正式帳號登入（`sdk-live`）。啟動、列出工具或查狀態時都不會自動登入。正式下單、改單與撤單須另行啟用，送出前由本人在本機視窗確認。正式委託可能成交。只想試用可選[離線模式](#offline)。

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
2. 要查自己的帳戶，先準備有 [凱基 SuperPy API](https://superpy.kgieworld.com.tw/kgipythonapi/) 使用權限的帳號與有效憑證。若要用合成資料，可直接看[離線設定](#offline)。
3. 以下以 Windows 和 Python 3.13 為例。請使用已安裝 [kgisuperpy 2.1.5](https://pypi.org/project/kgisuperpy/2.1.5/) 的 Python 環境。還沒安裝 SDK，請依[環境準備步驟](GUIDE.md#windows)取得 Python 和伺服器的完整路徑。

在 PowerShell 用同一個 Python 環境確認啟動設定。這一步不會讀取帳密。

```powershell
python -I -B -X utf8 .\run_mcp.py call sp_session_status '{}'
```

看到 `"backend":"sdk-live"` 和 `"logged_in":false`，表示已選用正式環境，正在等待登入。這只確認啟動設定，實際登入時才會驗證帳號、憑證與 SDK。

<a id="connect"></a>

## 如何在 Codex 設定 SuperPy MCP 伺服器？

在 [Codex 的 MCP 設定](https://developers.openai.com/codex/mcp)（`config.toml`）加入下列區塊。把 `command` 改成安裝了 SDK 的 Python 執行檔，另一個路徑改成解壓後的 `run_mcp.py`。已有同名區塊時，直接修改原區塊。

```toml
[mcp_servers.superpy_lab]
command = "C:/Tools/superpy-mcp-lab/.venv/Scripts/python.exe"
args = ["-I", "-B", "-X", "utf8", "C:/Tools/superpy-mcp-lab/run_mcp.py"]
startup_timeout_sec = 45
tool_timeout_sec = 360
```

省略 `--backend` 時使用正式環境。Windows 預設使用本機登入視窗或已儲存的登入資料。若先前套用離線範例，請移除 `"--backend", "offline"` 和 `"--scenario", "holdings"`，再重新載入設定。明確指定的環境會保留。

<a id="broker"></a>

## 第一次登入並查詢台股庫存

重新連接後，可以請助手這樣做。

> 先確認 SuperPy MCP Lab 使用正式環境，再登入查我所有台股帳戶的庫存。分帳戶整理，只查詢，不送單。

1. 助手用 `sp_session_status` 確認模式。若尚未登入，依你的要求呼叫 `sp_kgi_login`。
2. Windows 第一次會開啟本機視窗。請核對環境與權限後輸入帳密。勾選記住登入資料並通過驗證後，下次登入可以沿用。
3. 取得帳戶後，助手按戶查詢並列出查不到的部分。取消或登入失敗時會停在該步驟，不會切換到模擬資料。

上面的設定未開放正式委託異動。若還需要限制結果匯出，可用[正式唯讀設定](GUIDE.md#windows)。其他支援標準輸入輸出（stdio）的 MCP 主機可沿用相同的 `command` 與 `args`。

**請勿把帳密、憑證或完整帳號貼進聊天、設定檔或 GitHub。** 正式唯讀仍會讀取個人金融資料，請先確認目前使用的 AI 主機與服務適合處理這些資訊。

[帳戶與行情](GUIDE.md#quotes)　·　[委託預覽與確認](GUIDE.md#orders)　·　[常見問題](GUIDE.md#help)

<a id="offline"></a>

## 如何離線試用，不登入券商？

不想連券商時，明確加上 `--backend offline`。離線模式使用本機合成資料，基本功能只需 Python 標準函式庫。若要在 Codex 看到模擬持股，可以把上方設定的 `args` 整行換成下方內容，修改路徑後重新連接。

```toml
args = ["-I", "-B", "-X", "utf8", "C:/Tools/superpy-mcp-lab/run_mcp.py", "--backend", "offline", "--scenario", "holdings"]
```

重新連接後，請助手確認 `sp_session_status` 顯示 `offline`，再用模擬帳戶查 0050。若要直接看台指期回報，可在 PowerShell 執行以下離線範例。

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

本版涵蓋台股、美股複委託、國內期貨與選擇權、國外期貨與選擇權。不同市場的查詢和委託功能有差異，實際可用範圍取決於帳戶權限與啟動設定。主要想查持股時，可以在 [Codex 設定](GUIDE.md#windows)的 `args` 加入 `"--profile", "inventory"`，保留登入、帳戶和庫存等相關工具。

### 用 Codex 查庫存會自動下單嗎？

不會。上面的 Codex 設定可以查詢和預覽，沒有開啟正式委託異動。需要交易時，請先閱讀[委託預覽與本人確認](GUIDE.md#orders)。正式送出的委託可能成交。

<a id="community"></a>

### 已安裝 SuperPy Skill，還需要 MCP 嗎？

Skill 提供文件和操作指引。要讓 AI 助手透過 MCP 查帳戶或訂閱行情，請[另行安裝 SuperPy MCP Lab](#quick-start)。安裝 Skill 不會自動連上券商。

| 專案 | 適合什麼時候用 |
| --- | --- |
| [KGI SuperPy Skill](https://github.com/pypysuper-og/kgi-superpy-tw) | 讓 Agent 查閱 SDK 文件、辨認各市場的差異或排查問題。 |
| [SuperPy 離線測試資料庫](https://github.com/pypysuper-og/superpy-test-data) | 想自己重播台指期行情、台股或美股複委託事件。選用的資料包有獨立重播工具。 |

其他問題請看[登入、連線及工具排查](GUIDE.md#help)。也歡迎[分享使用情境或回報問題](CONTRIBUTING.md)。

本專案採 [MIT License](LICENSE)。第三方 SDK、商標、行情及服務各有其使用條件。
