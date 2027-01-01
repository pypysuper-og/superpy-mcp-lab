# SuperPy MCP Lab 使用手冊｜登入、庫存、行情與委託

[安裝](README.md#quick-start)　·　[通用設定](README.md#connect)　·　[AI Agent 範例](README.md#clients)　·　[查庫存](#positions)　·　[台指期訂閱](#txf)　·　[委託](#orders)　·　[排查問題](#help)

## 正式帳號、離線模式與券商測試環境有什麼差別？

同一個問題，在不同的環境會得到不同來源的答案。先請助手執行 `sp_session_status`，讀取環境 `backend` 和登入狀態 `logged_in`。這項查詢本身不登入。

| 啟動模式 | 資料來自哪裡 | 開始前要準備什麼 |
| --- | --- | --- |
| `sdk-live`（預設） | 券商正式環境 | SDK、本人帳號、有效憑證和對應市場權限。 |
| `offline`（選用） | 本機合成資料 | Python。明確加上 `--backend offline`，再加 `--scenario holdings` 可看到模擬庫存。 |
| `sdk-test`（選用） | 券商測試環境 | SDK、獨立申請的測試帳密與測試憑證。美股複委託不走這個環境。 |

啟動時選定環境。省略 `--backend` 等同選用正式帳號。列工具、查狀態不會直接登入。需要更換環境時，先釋放訂閱並登出，再修改主機設定和重新啟動。登出不會撤銷送到券商的委託。

Windows 正式帳號預設使用 `--login-source windows`，會沿用同一環境已儲存的登入資料，沒有時才顯示本機視窗。其他平台的正式帳號或券商測試模式預設使用 `--login-source env`。Windows 也能明確選用 `env`。此時請由主機安全傳入正式環境的 `SUPERPY_MCP_LIVE_ID`、`SUPERPY_MCP_LIVE_PASSWORD`，或測試環境的 `SUPERPY_MCP_TEST_ID`、`SUPERPY_MCP_TEST_PASSWORD`。請勿將值寫進設定檔。登入失敗不會改讀另一組或切換為離線模式。

<a id="windows"></a>

## 在 Windows 安裝 SuperPy Python SDK 並連接 AI Agent

建議先確認你能在本機使用[凱基 SuperPy](https://superpy.kgieworld.com.tw/kgipythonapi/)。本版的券商連線使用 [kgisuperpy 2.1.5](https://pypi.org/project/kgisuperpy/2.1.5/)。請使用同一個虛擬環境的 Python。Windows 登入與委託確認視窗還需要可互動的桌面及 Tk。

需要另建環境時，可在解壓後的資料夾執行以下 PowerShell 指令。已有符合版本的環境可直接沿用。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install "kgisuperpy==2.1.5"
.\.venv\Scripts\python.exe -c "from importlib.metadata import version; print(version('kgisuperpy'))"
(Resolve-Path .\.venv\Scripts\python.exe).Path
(Resolve-Path .\run_mcp.py).Path
```

最後兩行會分別顯示 Python 執行檔和 `run_mcp.py` 的完整路徑。先用同一個 Python 確認正式唯讀模式能啟動。這一步不會登入或讀取帳密。

```powershell
.\.venv\Scripts\python.exe -I -B -X utf8 .\run_mcp.py --backend sdk-live --read-only call sp_session_status '{}'
```

看到 `"backend":"sdk-live"` 和 `"logged_in":false`，表示已選用正式環境，正在等待登入。實際登入時才會驗證帳號與憑證。

### 接上本機 MCP 伺服器

依[通用設定](README.md#connect)在 AI Agent 裡填入這兩個完整路徑，或套用[對應的主機範例](README.md#clients)。JSON 和 TOML 內的 Windows 路徑可用正斜線。若之前使用[離線模式](README.md#offline)，請換回正式唯讀參數，移除 `--scenario`、`--ticks` 等合成資料選項。

主機會以 `stdio` 啟動並維持 Python 程序。上面的 `call sp_session_status '{}'` 只用於命令列檢查，請勿加進主機的啟動參數。登入、查詢及訂閱請使用同一條連線。

1. 重新連接後先問「請查目前的 SuperPy 環境和各市場是否開放委託異動，先不要登入。」正式唯讀範例的 `backend` 應為 `sdk-live`，`markets` 內各市場的 `orders_enabled` 都應為 `false`，工具清單也不應出現 `sp_order_submit`。
2. 準備好再要求登入。本機視窗會顯示環境和交易權限。只在該視窗輸入帳密。若選擇儲存，驗證成功後才交由 Windows 認證管理員保管。測試與正式登入分開保存。
3. 已有本程式可用的 Windows 登入資料時，後續登入可以直接沿用。如要換人，先登出，再請助手以 `sp_kgi_login` 的 `prompt=true` 叫出視窗。關閉或取消後等待新的指示。
4. 使用完畢請要求停止本次行情追蹤並登出。若只想讓助手看庫存，可在 `args` 增加 `"--profile", "inventory"`。

`--read-only` 隱藏送單、改單、撤單與結果匯出。查詢時仍可能選擇帳戶、建立訂閱及讀取個人資料。工具回覆會交給 MCP 主機，可能進入對話紀錄。請先確認你願意把哪些資料交給目前的主機與模型。

<a id="quotes"></a>

## 帳戶與行情

| 需求 | 工具與用法 |
| --- | --- |
| 看帳戶 | 登入後讓 `sp_accounts` 列出可見帳戶。相同市場有多戶時，可用標籤或末幾碼辨別。 |
| 查持倉 | `sp_positions` 預設查台股。指定 `market=us` 查美股，`scope=all` 查各市場。先看涵蓋戶數，再看 `gaps`，缺資料的帳戶不能當作零庫存。 |
| 核對交割 | `sp_settlement` 按帳戶與幣別整理台股交割。交割款與可動用餘額的意義不同。 |
| 看市場時段 | `sp_market_status` 會依市場、日期、商品與交易方式提供判斷。遇到 `unknown` 時先補齊時段依據。 |
| 取快照 | `sp_quote_snapshot` 一次查多個代碼。注意資料時間與缺漏的商品。 |
| 追蹤行情 | `sp_quote_watch` 回傳本次的 `watch_id`。後續使用同一個識別碼讀取和停止。 |
| 核對歷史資料 | `sp_data_coverage` 對照日期與交易日，指出還需確認的缺口與重複項目。 |

<a id="positions"></a>

### 如何分辨沒有持股和沒有收到庫存回報？

問「幫我查所有台股帳戶的 0050」時，助手可用 `sp_positions`，指定 `market=tw` 與 `symbol=0050`。接著問「那美股有哪些持股？」時，改用 `market=us` 並移除 `symbol`，避免沿用台股代碼。

請先核對這次查到了幾戶，再讀持股合計。

| 先看什麼 | 怎麼判讀 |
| --- | --- |
| `scope.requested` 與 `scope.covered` | 前者是本次要查的戶數，後者是成功取得回報的戶數。確認兩者是否一致。 |
| `accounts` 裡某戶的 `state` 是 `empty` | 這一戶有回報，查詢範圍內沒有符合條件的持股。指定 0050 時，只能說這一戶查無 0050。 |
| `gaps` 列出缺少回報的帳戶 | `PARTIAL` 表示只取得部分結果，合計只涵蓋查詢成功的帳戶。`NEEDS_DATA` 表示這次沒有取得可用結果。缺少的數量請保留為未知。 |

以[離線庫存範例](README.md#offline)為例，查 0050 會得到兩戶回報，一戶 1,250 股，另一戶查無該股票。持有股數與可賣股數應分開看。

<a id="txf"></a>

### 為什麼訂閱台指期 TXF，收到的代碼卻是 TXFA7？

`TXF` 是訂閱用的商品代碼。逐筆行情回報可能帶有合約月份，例如 `TXFA7`。如果只保留代碼剛好等於 `TXF` 的資料，就會漏掉這些回報。

先請助手用 `sp_quote_watch` 開始追蹤。

```json
{"action":"start","market":"fut","symbols":["TXF"]}
```

當 `resolved_symbols` 顯示 `{"TXF":"TXFA7"}` 時，`symbols` 追蹤原來的 `TXF` 訂閱，`items` 保留回報的 `TXFA7`。可對照[券商的台指期逐筆行情範例](https://superpy.kgieworld.com.tw/kgipythonapi/guide/fut/quoteSubscribeTick)與[本專案可直接執行的離線範例](README.md#offline)。

用 `action=poll` 搭配 `watch_id` 讀取。`has_more` 表示還有未讀內容。`WAITING_FIRST_TICK` 表示等待首筆，`QUIET` 表示這次沒有新成交。一起看 `connection`、`gaps` 和回報時間，避免用固定秒數判定斷線。若發現另一月份，`contract_changed` 會提示核對，兩個月份不會自動合併。

結束時對自己的 `watch_id` 執行 `action=stop`。同一個程序可以讓多個讀者共用訂閱。需要重新辨識月份時，先協調共用者停止該訂閱再重開。追蹤是一個工作階段內的操作，關閉程序後不會在背景代為收訊。

### 時間和連線

券商模式會在登入後啟動校時。`sp_market_clock` 可查看狀態，主動要求校時也可能發出網路查詢。內建機制使用多個 NTP 來源估算偏差，只調整程式使用的時間，不改寫作業系統時間。休眠喚醒、網路無法存取時間伺服器，或遇到臨時休市時，請核對時間來源與市場公告。

<a id="orders"></a>

## 如何預覽委託？什麼時候才會送單？

可以先問「幫我準備買進一股 0050，只給我預覽」。`sp_order_prepare` 先使用已知資訊，回覆中缺少的部分由助手依序詢問。請核對市場、帳戶、商品、買賣別、張或股、委託條件、時段與價格。下單合約須另行確認。台股 API 不支援預約單，休市時請勿把委託保留到隔天自動重送。

- **先停**　用 `sp_order_discard` 放棄尚未送出的草稿。已送出的委託需另行查詢和處理。
- **券商測試**　使用 `sdk-test` 並另加 `--allow-test-orders`。使用專用測試帳密與憑證。離線與測試提交需要 `confirm_simulation=true`。
- **正式交易**　若確定要開放，必須明確指定 `--backend sdk-live` 與 `--allow-live-orders`，移除 `--read-only` 後重新啟動。單靠預設正式環境不會啟用交易。正式委託、改單與撤單需要本人在本機視窗核對及確認。請逐筆檢查影響範圍，特別留意整戶撤單。
- **結果未明**　預覽核對完成後，`sp_order_submit` 必須沿用該版草稿與請求識別碼。逾時或連線中斷時，保留 `request_id`，先用 `sp_order_status` 和券商委託、成交回報核對。勿重新建立同一筆委託。

正式模式可能產生真實成交、費用和損失。桌面未顯示確認視窗或回覆異常時，先查清楚狀態。請勿將無人看管的主機直接設為可送單。

<a id="help"></a>

## 常見問題

**為什麼還看到模擬帳戶？** 檢查正在使用的連線與 `sp_session_status`。明確設定的 `--backend offline` 不會被更新覆蓋。若要使用正式帳號，請移除該參數組與合成資料選項，改用含 SDK 的 Python 並重新連線。查狀態確認環境後再登入。

**主機只讓我填網址。** 本版使用本機 `stdio`，需要能執行 Python 的 MCP 主機。請找「本機程序」或「Command (stdio)」選項，依[通用設定](README.md#connect)填入執行檔與參數。若主機只支援遠端 HTTP，無法直接接入本版。

**沒有看到 Windows 登入視窗。** 已儲存的登入資料可能已經生效，請先查 `sp_session_status`。若收到 `login_ui_unavailable`，請確認啟動 Python 的程序在你能操作的 Windows 桌面上執行，且該 Python 支援 Tk。使用遠端工作區或容器時，先確認 MCP 伺服器實際在哪台電腦執行。不要把帳密貼到對話裡。

**找不到某個工具。** 先確認連到的主機和工作階段，再核對 `--markets`、`--profile`、`--read-only` 與交易開關。可選市場為 `tw,us,fut,ovfut`，設定檔可選 `all`、`inventory`、`quotes`、`data`、`trade`。選用分析工具需加 `--analytics`，允許結果匯出時還須用 `--exports` 指向既有的專用資料夾。

**同一組設定在不同 AI Agent 看到的工具數不同。** 請先重新載入工具清單，並確認主機有沒有工具數量限制。自行開發 MCP 用戶端時，若 `tools/list` 回傳 `nextCursor`，請把它當作下一次請求的 `cursor`，直到回覆不再包含 `nextCursor`。只查持股時可用 `--profile inventory --read-only` 縮小清單。

**在終端機直接啟動後沒看到畫面。** 預設是 stdio，程式正在等待 MCP 主機送來訊息。檢查單一設定可加 `list` 列工具。每次獨立執行 `call` 都是新程序。需要連續登入與查詢時，使用同一個 MCP 連線或一次 `batch`。

**資料很多，只看到一部分。** 先看查詢狀態和分頁。`sp_transport_page` 可接續讀取同一結果。原生回呼工具的 `stream_ref` 搭配 `sp_transport_read`，與任務追蹤的 `watch_id` 分開使用。

**換電腦時要複製什麼？** 在新電腦重新準備 SDK、憑證和登入。請勿把 Windows 登入資料、行情錄檔或本機請求紀錄放進公開倉庫。券商模式的請求紀錄預設位於使用者的 `SuperPyMCP/receipts` 資料夾，亦可透過 `--state-dir` 指定。未核對完成前請保留原紀錄。

**想回報問題。** 請看[回報方式](CONTRIBUTING.md)。提供版本、環境名稱和已遮蔽的錯誤碼就好。
