<p align="center">
  <img src="assets/hero.png" width="100%" alt="SuperPy MCP Lab，夜色中一座斜張橋連起台北的兩岸">
</p>

<h1 align="center">一句話查庫存，接著追蹤你關心的行情。</h1>

<p align="center">
  <strong>SuperPy MCP Lab</strong> 是台灣開發者維護的社群專案。<br>
  讓支援 MCP 的 AI 助手透過本機的凱基 SuperPy Python SDK，查帳戶、收行情、準備委託。
</p>

<p align="center">
  <a href="https://github.com/pypysuper-og/superpy-mcp-lab/releases"><img src="https://img.shields.io/badge/Preview-下載預覽版-0e7490" alt="下載 Preview"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-0f766e" alt="MIT 授權"></a>
  <img src="https://img.shields.io/badge/社群貢獻-非官方-475569" alt="非官方社群貢獻">
  <img src="https://img.shields.io/badge/README-繁體中文-0f766e" alt="繁體中文 README">
</p>

<p align="center">
  <a href="#start">準備正式帳號</a>　·　<a href="#connect">接上 Codex</a>　·　<a href="#broker">首次登入</a>　·　<a href="#offline">離線模式</a>　·　<a href="GUIDE.md">使用手冊</a>　·　<a href="#community">社群資源</a>
</p>

> **Preview 預覽版**　預設使用正式帳號登入（`sdk-live`）。啟動和列出工具時不會登入。需要模擬資料時可選用[離線模式](#offline)。正式委託須另行啟用，本人確認送出後可能成交。

## 先說你想做什麼

> 幫我看所有台股帳戶的庫存，同一檔分開列，哪一戶查不到也告訴我。

助手先查這次登入能用的帳戶，再逐戶整理持股。如果某一戶無法查詢，結果會列出缺口。你可以接著問「那美股呢？」或「明天有多少交割款？」

| 你可以這樣問 | 助手可以怎麼做 |
| --- | --- |
| 我有幾個帳戶可以用？ | 列出可見帳戶與市場。需要選擇時再問你。 |
| 追蹤台指期五分鐘，結束後取消訂閱。 | 保留實際回報的合約月份，區分等待首筆、暫無更新與連線缺口。 |
| 這批日線足夠拿來回測嗎？ | 依日期找出缺漏與重複，指出還沒確認的範圍。 |
| 現在還能送盤中單嗎？ | 核對市場、交易時段和目前通路可用的委託方式。 |
| 幫我準備買 0050 一股，先看預覽。 | 分辨股與張。缺帳戶或價格時只追問需要的決定，預覽階段不送單。 |

<a id="start"></a>

## 準備正式帳號

從[發行頁](https://github.com/pypysuper-og/superpy-mcp-lab/releases)下載名稱以 `superpy-mcp-lab-v` 開頭的 ZIP，解壓後進入含有 `run_mcp.py` 的資料夾。請準備有 SuperPy 權限的帳號、有效憑證及安裝了 [kgisuperpy 2.1.5](https://pypi.org/project/kgisuperpy/2.1.5/) 的 Python 環境。還沒安裝 SDK，可先看[環境準備](GUIDE.md#windows)。

先用該 Python 在 PowerShell 確認啟動設定。這一步不會讀取帳密。

```powershell
python -I -B -X utf8 .\run_mcp.py call sp_session_status '{}'
```

看到 `"backend":"sdk-live"` 和 `"logged_in":false`，表示已選用正式環境，正在等待登入。這只確認啟動設定，實際登入時才會驗證帳號、憑證與 SDK。

<a id="connect"></a>

## 接上 Codex

在 [Codex 的 MCP 設定](https://developers.openai.com/codex/mcp) 加入下列區塊。把 `command` 改成安裝了 SDK 的 Python 執行檔，另一個路徑改成解壓後的 `run_mcp.py`。已有同名區塊時，直接修改原區塊。

```toml
[mcp_servers.superpy_lab]
command = "C:/Tools/superpy-mcp-lab/.venv/Scripts/python.exe"
args = ["-I", "-B", "-X", "utf8", "C:/Tools/superpy-mcp-lab/run_mcp.py"]
startup_timeout_sec = 45
tool_timeout_sec = 360
```

省略 `--backend` 時使用正式環境。Windows 預設使用本機登入視窗或已儲存的登入資料。若先前套用離線範例，請移除 `"--backend", "offline"` 和 `"--scenario", "holdings"`，再重新載入設定。明確指定的環境會保留。

<a id="broker"></a>

## 第一次查自己的庫存

重新連接後，可以請助手這樣做。

> 先確認 SuperPy MCP Lab 使用正式環境，再登入查我所有台股帳戶的庫存。分帳戶整理，只查詢，不送單。

1. 助手用 `sp_session_status` 確認模式。若尚未登入，依你的要求呼叫 `sp_kgi_login`。
2. Windows 第一次會開啟本機視窗。請核對環境與權限後輸入帳密。勾選記住登入資料並通過驗證後，下次登入可以沿用。
3. 取得帳戶後，助手按戶查詢並列出查不到的部分。取消或登入失敗時會停在該步驟，不會切換到模擬資料。

上面的設定未開放正式委託異動。若還需要限制結果匯出，可用[正式唯讀設定](GUIDE.md#windows)。其他支援標準輸入輸出（stdio）的 MCP 主機可沿用相同的 `command` 與 `args`。

**請勿把帳密、憑證或完整帳號貼進聊天、設定檔或 GitHub。** 正式唯讀仍會讀取個人金融資料，請先確認目前使用的 AI 主機與服務適合處理這些資訊。

[帳戶與行情](GUIDE.md#quotes)　·　[委託預覽與確認](GUIDE.md#orders)　·　[常見問題](GUIDE.md#help)

<a id="offline"></a>

## 選用離線模式

不想連券商時，明確加上 `--backend offline`。離線模式使用本機合成資料，基本功能只需 Python 標準函式庫。若要在 Codex 看到模擬持股，可以把上方設定的 `args` 整行換成下方內容，修改路徑後重新連接。

```toml
args = ["-I", "-B", "-X", "utf8", "C:/Tools/superpy-mcp-lab/run_mcp.py", "--backend", "offline", "--scenario", "holdings"]
```

也可在 PowerShell 直接試一筆合成的台指期行情。

```powershell
@'
{"name":"sp_kgi_login","arguments":{"credential_ref":"offline","simulation":true}}
{"name":"sp_quote_watch","arguments":{"action":"start","market":"fut","symbols":["TXF"]}}
{"name":"sp_logout"}
'@ | python -I -B -X utf8 .\run_mcp.py --backend offline batch
```

第二行回覆會顯示 `"resolved_symbols":{"TXF":"TXFA7"}`。訂閱使用商品代碼，回報保留合約月份。`TXFA7` 只用來示範，不代表目前的交易合約。

<a id="community"></a>

## 搭配這兩個社群專案

| 專案 | 適合什麼時候用 |
| --- | --- |
| [KGI SuperPy Skill](https://github.com/pypysuper-og/kgi-superpy-tw) | 想讓 Agent 查用 SDK 文件、辨認各市場的差異或排查問題。Skill 和 MCP 可分開安裝。 |
| [SuperPy 離線測試資料庫](https://github.com/pypysuper-og/superpy-test-data) | 想自己重播台指期行情、台股或美股複委託事件。選用的資料包有獨立重播工具。 |

歡迎[分享使用情境或回報問題](CONTRIBUTING.md)。API 的申請、支援範圍及交易規則請以[凱基 SuperPy 官方說明](https://superpy.kgieworld.com.tw/kgipythonapi/)與券商回覆為準。

本專案採 [MIT License](LICENSE)。第三方 SDK、商標、行情及服務各有其使用條件。
