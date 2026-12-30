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
  <a href="#start">離線試用</a>　·　<a href="#connect">接上 Codex</a>　·　<a href="#broker">使用自己的帳戶</a>　·　<a href="GUIDE.md">使用手冊</a>　·　<a href="#community">社群資源</a>
</p>

> **Preview 預覽版**　預設使用離線合成資料。要查看自己的帳戶，需另備 SDK 與券商權限。啟用正式委託後，確認送出的訂單可能成交。這個專案由社群維護，與券商官方服務分開。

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

## 不用帳密，先跑一次

從[發行頁](https://github.com/pypysuper-og/superpy-mcp-lab/releases)下載名稱以 `superpy-mcp-lab-v` 開頭的 ZIP，解壓後進入含有 `run_mcp.py` 的資料夾。以下以 Windows PowerShell 和 Python 3.13 為例。離線模式只使用 Python 標準函式庫。

```powershell
python -I -B -X utf8 .\run_mcp.py call sp_session_status '{}'
```

看到 `"backend":"offline"` 和 `"logged_in":false` 就表示本機服務可以啟動。想直接看一筆台指期行情，可以把這段貼進同一個 PowerShell 視窗。

```powershell
@'
{"name":"sp_kgi_login"}
{"name":"sp_quote_watch","arguments":{"action":"start","market":"fut","symbols":["TXF"]}}
{"name":"sp_logout"}
'@ | python -I -B -X utf8 .\run_mcp.py batch
```

這個例子只在記憶體中執行。第二行回覆會顯示 `"resolved_symbols":{"TXF":"TXFA7"}`。訂閱用的是商品代碼，回報保留合約月份。`TXFA7` 是示例，不能拿來判斷現在該下哪個合約。

<a id="connect"></a>

## 接上 Codex

在 [Codex 的 MCP 設定](https://developers.openai.com/codex/mcp) 加入下列區塊。把兩個範例路徑換成你的 Python 執行檔與解壓後的 `run_mcp.py`。已經有同名區塊時，直接修改原區塊。

```toml
[mcp_servers.superpy_lab]
command = "C:/Tools/Python313/python.exe"
args = ["-I", "-B", "-X", "utf8", "C:/Tools/superpy-mcp-lab/run_mcp.py", "--backend", "offline", "--scenario", "holdings"]
startup_timeout_sec = 45
tool_timeout_sec = 360
```

重新載入設定或開新工作階段，請助手試試這句話。

> 用 SuperPy MCP Lab 確認目前是離線模式，再登入模擬帳戶，按帳戶列出台股和美股持股，最後登出。

`holdings` 提供合成庫存。若改用其他支援標準輸入輸出（stdio）的 MCP 主機，沿用相同的 `command` 與 `args`。主機會維持伺服器程序，讓後續提問沿用本次登入與訂閱。

<a id="broker"></a>

## 使用自己的帳戶

1. 準備有權使用 SuperPy 的帳戶、憑證及可正常執行 [kgisuperpy 2.1.5](https://pypi.org/project/kgisuperpy/2.1.5/) 的 Python 環境。SDK 另行安裝。正式登入與簽章由 SDK 處理。
2. 將 `command` 指向該環境的 Python。依[正式唯讀設定](GUIDE.md#windows)換掉整行 `args`，移除離線參數。
3. 請助手先看連線狀態，再要求登入。第一次在 Windows 本機視窗輸入帳密。勾選記住登入資料且驗證成功後，下次可沿用。

**請勿把帳密、憑證或完整帳號貼進聊天、設定檔或 GitHub。** 正式唯讀仍會讀取個人金融資料，請先確認目前使用的 AI 主機與服務適合處理這些資訊。

[帳戶與行情](GUIDE.md#quotes)　·　[委託預覽與確認](GUIDE.md#orders)　·　[常見問題](GUIDE.md#help)

<a id="community"></a>

## 搭配這兩個社群專案

| 專案 | 適合什麼時候用 |
| --- | --- |
| [KGI SuperPy Skill](https://github.com/pypysuper-og/kgi-superpy-tw) | 想讓 Agent 查用 SDK 文件、辨認各市場的差異或排查問題。Skill 和 MCP 可分開安裝。 |
| [SuperPy 離線測試資料庫](https://github.com/pypysuper-og/superpy-test-data) | 想自己重播台指期行情、台股或美股複委託事件。選用的資料包有獨立重播工具。 |

歡迎[分享使用情境或回報問題](CONTRIBUTING.md)。API 的申請、支援範圍及交易規則請以[凱基 SuperPy 官方說明](https://superpy.kgieworld.com.tw/kgipythonapi/)與券商回覆為準。

本專案採 [MIT License](LICENSE)。第三方 SDK、商標、行情及服務各有其使用條件。
