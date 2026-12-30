"""Fixed SDK surface, native argument names and the corresponding MCP schemas."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
import math
import sys

CATALOG = Path(__file__).resolve().parents[1] / "catalog" / "capabilities.json"
MARKETS = {"台股": "tw", "美股複委託": "us", "國內期選": "fut", "國外期選": "ovfut"}
ACCOUNT = {"Account": "tw", "SubAccount": "us", "FutAccount": "fut", "OvfutAccount": "ovfut"}
ORDERS = {k.replace("Account", "Order"): v for k, v in ACCOUNT.items()}
TRADING = {**ACCOUNT, **ORDERS}
QUOTES = {"Quote", "FutQuote", "USQuote", "SWQuote"}
DATA = {"Data", "USData", "MSMP", "USMSMP"}
LOGIN = {"kgi.login", "login"}
WRITE = {"create_order", "update_order", "cancel_order", "cancel_order_all"}
MODES = {"offline": "離線模擬", "sdk-test": "券商測試", "sdk-live": "券商正式"}
PROFILES = ("all", "trade", "quotes", "data", "inventory")
INVENTORY = {
    "Account.InventorySum": "台股庫存彙總。FType=B 為股數模式，A 為預設張數模式。原始欄位可能重疊或單位不同，不可把現股和零股相加。精確股數用 Inventory 明細的 RQTY。",
    "Account.Inventory": "查台股庫存股數請用 FType=D。依股票代號 STOCK 和交易類別 OTYPE 合計今日剩餘股數 RQTY。預設 SS 依帳戶及幣別彙總。",
    "SubAccount.StockPositionReport": "美股庫存部位，保留股數、幣別及交割幣別。",
    "SubAccount.PositionDetailReport": "複委託整戶部位明細，預設 US 與 USD。",
    "FutAccount.PositionSum": "國內期選未平倉部位彙總。",
    "FutAccount.PositionDetail": "國內期選未平倉部位明細。",
    "OvfutAccount.PositionSum": "國外期選未平倉部位彙總。",
    "OvfutAccount.PositionDetail": "國外期選未平倉部位明細。",
}
INVENTORY_PROFILE = set(INVENTORY) | LOGIN | {"show_account", "login_info", "logout"} | {
    "set_" + group for group in ACCOUNT}
ENUMS = {
    "Action": ("Buy", "Sell"),
    "TimeInForce": ("ROD", "IOC", "FOK"),
    "PriceType": ("LMT", "MKT", "LimitDown", "LimitUp", "Reference", "StopLossMarket",
                  "StopLossLimit", "RangeMarket"),
    "OddLot": ("Common", "Fixing", "Odd_AfterMarket", "Odd"),
    "OrderCond": ("CASH", "MARGIN", "SHORT_SELLING", "Lend_SELLING",
                  "MARGIN_DayTrade", "SHORT_DayTrade", "CASH_SELLING"),
    "PositionEffect": ("New", "Close", "DayTrade", "Auto"),
    "Currency": ("TWD", "MUT"),
    "CP": ("CallOption", "PutOption", "Futures"),
}
ENUM_FIELDS = {"action": "Action", "action2": "Action", "time_in_force": "TimeInForce",
               "position_effect": "PositionEffect", "order_cond": "OrderCond",
               "price_type": "PriceType", "currency": "Currency", "cp": "CP",
               "cp2": "CP", "odd_lot": "OddLot", "price": "PriceType"}


class Problem(Exception):
    """Caller-safe failure. Never attach unsanitized broker text here."""
    def __init__(self, code, message, **extra):
        self.code = code
        self.message = message
        self.extra = extra
        super().__init__(code)


def obj(props, required=()):
    return {"type": "object", "properties": props, "required": list(required),
            "additionalProperties": False}


def choice(*values):
    return {"type": "string", "enum": list(values)}


def array(item, minimum=0, maximum=65536):
    return {"type": "array", "items": item, "minItems": minimum, "maxItems": maximum}


def integer(low=0, high=2**53-1):
    return {"type": "integer", "minimum": low, "maximum": high}


def union(*schemas):
    return {"anyOf": list(schemas)}


def optional(t):
    return union(t, {"type": "null"})


STR = {"type": "string", "minLength": 1}
S = {"type": "string"}
BOOL = {"type": "boolean"}
NUM = {"type": "number"}
REF = obj({"ref": STR}, ["ref"])
ROW = {"type": "object"}
MATRIX = union(array(ROW, 1), REF)
COLS = {"type": "object", "additionalProperties": array(ROW, 1)}
ENUM = {f: choice(*ENUMS[e]) for f, e in ENUM_FIELDS.items()}
DATA_ARGS = array(union(S, NUM, BOOL, {"type": "null"}, array(STR)))
BRIDGE = obj({"connection_index": integer(0, 255)}, ["connection_index"])


def validate(value, schema, field="arguments"):
    """Validate exactly the small JSON Schema subset emitted below.
    A rejected parameter never reaches a broker method. No type coercion.
    """
    if "anyOf" in schema:
        for option in schema["anyOf"]:
            try:
                validate(value, option, field)
                return
            except Problem:
                pass
        raise Problem("invalid_params", f"{field} 不符合允許的型別或列舉。")
    kind = schema["type"]
    ok = False
    if kind == "object" and isinstance(value, dict):
        fixed = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in value:
                raise Problem("invalid_params", f"缺少 {field}.{k}。")
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in fixed:
                validate(item, fixed[key], field+"."+key)
            elif extra is False:
                raise Problem("invalid_params", f"{field} 含有未宣告的欄位。")
            elif isinstance(extra, dict):
                validate(item, extra, field+"[]")
        ok = True
    elif kind == "array" and isinstance(value, list):
        ok = schema["minItems"] <= len(value) <= schema["maxItems"]
        if ok:
            for item in value:
                validate(item, schema["items"], field+"[]")
    elif kind == "boolean":
        ok = type(value) is bool
    elif kind == "null":
        ok = value is None
    elif kind == "number":
        ok = (type(value) is int and abs(value) < 2**53) or (type(value) is float and math.isfinite(value))
    elif kind == "integer":
        ok = type(value) is int and schema["minimum"] <= value <= schema["maximum"]
    elif kind == "string":
        ok = isinstance(value, str) and schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 262144)
    if not ok or ("enum" in schema and value not in schema["enum"]):
        raise Problem("invalid_params", f"{field} 型別、範圍或列舉有誤。")


@dataclass(frozen=True)
class Tool:
    name: str
    sdk: str
    markets: tuple
    description: str
    schema: dict
    source: str
    callback: bool = False
    write: bool = False
    mutation: bool = False

    @property
    def group(self):
        return self.sdk.rpartition(".")[0]

    @property
    def method(self):
        return self.sdk.rpartition(".")[2]

    def describe(self, backend):
        mode = MODES[backend]
        return {"name": self.name, "description": f"[{mode}] {self.description}",
                "inputSchema": self.schema,
                "annotations": {"readOnlyHint": not self.mutation,
                                "destructiveHint": self.write,
                                "idempotentHint": False,
                                "openWorldHint": backend != "offline" and self.source != "transport"}}


def order_schema(group, fn):
    key = "org_seq" if group == "SubOrder" else "order_id"
    if fn == "cancel_order":
        return obj({key: STR}, [key])
    if fn == "update_order":
        props = {key: STR, "price": optional(NUM), "qty": optional(integer())}
        if group == "OvfutOrder":
            props["stop_price"] = optional(NUM)
        return obj(props, [key])
    if fn == "get_trades":
        return obj({"full": BOOL})
    if fn == "contract":
        return obj({"type": choice("dic", "df")})
    if fn == "TSECreditInfo":
        return obj({"symbol": STR}, ["symbol"])
    if fn in ("cancel_order_all", "get_deals", "get_position", "set_event"):
        return obj({})
    if fn != "create_order":
        raise ValueError(fn)
    base = {"action": ENUM["action"], "symbol": STR, "qty": integer(1),
            "price": NUM, "time_in_force": ENUM["time_in_force"]}
    required = ["action", "symbol", "qty"]
    if group == "Order":
        base.update(order_cond=ENUM["order_cond"], odd_lot=union(BOOL, ENUM["odd_lot"]),
                    name=S, price=optional(union(NUM, ENUM["price"])))
    elif group == "SubOrder":
        required.append("price")
        del base["time_in_force"]
        base.update(currency=ENUM["currency"], name=S)
    elif group == "FutOrder":
        required.append("price")
        base.update(position_effect=ENUM["position_effect"], price=union(NUM, ENUM["price"]))
    else:
        del base["symbol"]
        required = ["exchange", "action", "com_id", "cp", "com_ym", "qty"]
        base.update(exchange=STR, com_id=STR, cp=ENUM["cp"], com_ym=STR,
                    strike_price=optional(NUM), action2=optional(ENUM["action2"]),
                    com_id2=optional(STR), cp2=optional(ENUM["cp2"]), com_ym2=optional(STR),
                    strike_price2=optional(NUM), price_type=ENUM["price_type"],
                    stop_price=optional(NUM), daytrade=BOOL,
                    position_effect=ENUM["position_effect"])
    return obj(base, required)


def table_schema(group, fn):
    if fn == "get_table":
        return obj({})
    if group in ("MSMP", "USMSMP"):
        if fn == "msmp_to_dic":
            return obj({"names": array(STR, 1), "dataframes": array(MATRIX, 1),
                        "startday": optional(STR)}, ["names", "dataframes"])
        if fn == "get":
            return obj({"table": STR, "name": STR}, ["table", "name"])
    elif fn == "get_snapshots":
        key = "data" if group == "Data" else "args"
        return obj({key: array(STR, 1)}, [key])
    elif fn == "get":
        return obj({"table": STR, "args": DATA_ARGS}, ["table"])
    raise ValueError(fn)

def schema_for(sdk, fields, backend):
    group, _, fn = sdk.rpartition(".")
    if sdk in LOGIN:
        return obj({"credential_ref": choice({"offline":"offline", "sdk-test":"test", "sdk-live":"live"}[backend]),
                    "simulation": {"type": "boolean", "enum": [backend != "sdk-live"]}})
    if group in ORDERS:
        return order_schema(group, fn)
    if group in ACCOUNT:
        allowed = {"InventorySum", "Inventory", "SettleAmtTrial", "SettleAmt", "SettleAmtDetail",
                   "RealizePL", "BalanceStatement", "OrderReport", "ExecReport", "DeliveryReport",
                   "StockPositionReport", "PositionDetailReport", "Margin", "Margin_EX", "COVER",
                   "COVERDetail", "PositionSum", "PositionDetail"}
        if fn not in allowed:
            raise ValueError(fn)
        options = {"FType": STR, "StartDate": optional(STR), "EndDate": optional(STR),
                   "market": STR, "currency": STR}
        if sdk == "Account.InventorySum":
            options["FType"] = choice("A", "B")
        elif sdk == "Account.Inventory":
            options["FType"] = choice("S", "SS", "M", "M1", "D", "D1")
        return obj({k: options[k] for k in fields})
    if group in QUOTES:
        allowed = {"subscribe", "subscribe_tick", "subscribe_bidask", "subscribe_all", "subscribe_kbar",
                   "unsubscribe", "unsubscribe_all", "get_subscriptions", "set_cb", "set_event",
                   "set_cb_tick", "set_cb_bidask", "set_cb_all", "set_cb_kbar", "set_cb_event"}
        if fn not in allowed:
            raise ValueError(fn)
        options = {"symbol": STR, "odd_lot": BOOL, "odd": BOOL, "minute": integer(1),
                   "version": choice("v0", "v1"), "label": STR}
        props = {k: options[k] for k in fields}
        if group != "SWQuote":
            props["_bridge"] = BRIDGE
        return obj(props, (k for k in fields if k in ("label", "symbol")))
    if sdk == "Data.contract":
        return obj({"type": choice("dic", "df")})
    if group in DATA:
        return table_schema(group, fn)
    if sdk in {"set_" + g for g in ACCOUNT}:
        return obj({"account": STR}, ["account"])
    if sdk in ("logout", "show_account", "login_info", "set_disconnect_cb"):
        return obj({})
    if sdk in ("kgi.SWQuote_status_remarks", "kgi.SWQuote_raise_fall_remarks"):
        return obj({"num": integer(0, 255)})
    if sdk == "backtest":
        columns = ("date", "qty", "sig_value", "open_value", "close_value", "longsig", "longout",
                   "shortsig", "shortout", "symbol")
        props = {k: optional(STR) for k in columns}
        props.update(data=union(MATRIX, COLS), open_shift=BOOL, close_shift=BOOL,
                     tax=optional(NUM), fee=NUM, slippage=NUM, earn=optional(union(NUM, STR)),
                     loss=optional(union(NUM, STR)), moveloss=NUM, max_hold=optional(integer(1)),
                     continuous_wins=optional(integer(1)), force_exit=array(STR),
                     benchmark=optional(union(STR, MATRIX)), messages=BOOL, _maxtrades=integer(1))
        return obj(props, ["data", "date", "qty", "sig_value"])
    if group == "result" and fn in ("save", "plotly", "dashboard"):
        props = {"result_ref": STR}
        if fn == "save":
            props.update(save_path=STR, fig=BOOL)
        if fn == "dashboard":
            props.update(path=STR, view=optional(choice("notebook", "web")), page_size=integer(1, 2000))
        return obj(props, ["result_ref"])
    raise ValueError("unknown SDK member")


def connection_defaults(backend=None, login_source=None, *, live_orders=False):
    """Select the connection without accessing the SDK, network, or credentials."""
    if backend is None:
        if live_orders:
            raise ValueError("--allow-live-orders requires explicit --backend sdk-live")
        backend = "sdk-live"
    if login_source is None:
        login_source = "windows" if backend == "sdk-live" and sys.platform == "win32" else "env"
    return backend, login_source


def build(backend=None, markets=("tw", "us", "fut", "ovfut"), profile="all",
          readonly=False, analytics=False, exports=False, test_orders=False, live_orders=False,
          login_source=None):
    backend, login_source = connection_defaults(backend, login_source, live_orders=live_orders)
    enabled = set(markets)
    if login_source not in ("env", "windows") or (login_source == "windows" and (
            backend not in ("sdk-live", "sdk-test"))):
        raise ValueError("invalid login source for this backend")
    if backend not in MODES or profile not in PROFILES or not enabled or enabled - set(MARKETS.values()):
        raise ValueError("invalid configuration")
    if (test_orders and backend != "sdk-test") or (live_orders and backend != "sdk-live"):
        raise ValueError("order opt-in does not match backend")
    if (test_orders or live_orders) and (readonly or profile not in ("all", "trade")):
        raise ValueError("order opt-in conflicts with read-only mode or profile")
    if backend == "sdk-test":
        enabled.discard("us")
        if not enabled:
            raise ValueError("US has no broker simulator")
    names, by_market = {}, {}
    for row in json.loads(CATALOG.read_text(encoding="utf-8"))["rows"]:
        k = row["tool"]
        if k:
            names.setdefault(k, row)
            by_market.setdefault(k, set()).add(MARKETS[row["market"]])
    tools = {}
    for name, row in sorted(names.items()):
        sdk = row["sdk"]
        group, _, fn = sdk.rpartition(".")
        active = sorted(by_market[name] & enabled)
        if not active:
            continue
        if name != "sp_" + sdk.replace(".", "_"):
            raise ValueError(f"catalog mismatch {name}")
        category = ("trade" if group in TRADING or sdk in {"set_" + g for g in ACCOUNT}
                    else "quotes" if group in QUOTES or group == "kgi" and sdk not in LOGIN
                    else "data" if group in DATA or sdk == "backtest" or group == "result"
                    else "session")
        if profile == "inventory":
            if sdk not in INVENTORY_PROFILE:
                continue
        elif profile not in ("all", category) and category != "session":
            continue
        # The built-in offline fixture has no analytics implementation. The optional
        # adapter uses the actual SDK math routines, never fabricated performance.
        if not analytics and (sdk == "backtest" or group == "result"):
            continue
        if group == "result" and not exports:
            continue
        if group == "kgi" and sdk not in LOGIN and backend == "offline" and not analytics:
            continue
        write = fn in WRITE or group == "result"
        if write and readonly:
            continue
        if fn in WRITE and not {"offline": True, "sdk-test": test_orders,
                                "sdk-live": live_orders}[backend]:
            continue
        fields = tuple(row["arguments"].split(", ")) if row["arguments"] else ()
        schema = schema_for(sdk, fields, backend)
        cb = row["kind"] == "回呼轉接"
        source = ("callback" if cb else "order" if fn in WRITE else
                  "memory" if fn in {"get_trades", "get_deals", "get_subscriptions", "login_info"} else
                  "position" if fn == "get_position" else
                  "snapshot" if fn == "get_snapshots" else "report" if group in ACCOUNT else
                  "quote" if group in QUOTES else "analysis" if group == "result" or sdk == "backtest" else
                  "data" if group in DATA or fn == "contract" or group == "kgi" and sdk not in LOGIN else "session")
        desc = "/".join(active) + " · " + INVENTORY.get(sdk, row["title"] + "。")
        if cb:
            desc += "回傳 stream_ref，用 sp_transport_read 續讀。"
        if sdk in LOGIN:
            desc += {"offline": "僅使用離線資料。",
                     "sdk-test": "只讀取專用測試帳密。",
                     "sdk-live": "會登入券商正式環境，須經本人授權。"}[backend]
            desc += "傳回遮蔽後的登入診斷，勿傳入帳密。"
            if login_source == "windows":
                schema["properties"]["prompt"] = {
                    "type": "boolean",
                    "description": "要求改用本機視窗輸入，即使已儲存登入資料。切換身分須先登出。"}
                desc += "首次登入會開啟本機視窗。有儲存資料時直接使用。取消、逾時或失敗後請等待使用者指示。"
                if sdk == "kgi.login":
                    desc += "已登入時沿用目前工作階段。"
        if sdk == "login":
            desc += "同帳號重登後須重新選帳。原行情物件未換時保留訂閱及回呼。"
        if sdk == "show_account" and backend != "offline":
            desc += "傳回本次登入的帳戶代號、類別與末三碼。選帳時使用代號。"
        if sdk in {"set_" + g for g in ACCOUNT} and backend == "sdk-live":
            desc += "只接受本次 sp_show_account 回傳的帳戶代號。"
        if fn in WRITE:
            desc += "口語意圖或條件未齊時先用 sp_order_prepare。"
            if backend == "sdk-live":
                desc += "會異動正式委託，須通過本人本機視窗確認。"
            desc += "只派送一次。呼叫成功不代表已受理或成交。逾時結果未明，勿自動重送。"
            if fn == "create_order" and group == "Order":
                desc += "下單前核對股數單位。台股整張用張，零股用股，須明確指定交易模式。"
            if fn == "cancel_order_all":
                desc += "會撤銷該市場所選帳戶的所有可撤委託。"
        if fn in ("get_deals", "get_trades"):
            desc += "只讀 SDK 記憶體。"
        if fn in ("OrderReport", "ExecReport") and backend != "offline":
            desc += ("由 SDK 向券商查詢。" if group == "SubAccount" else
                     "讀取 SDK 已接收的回報，包含登入補檔及即時回報。")
        if fn == "get_table" and backend != "offline":
            desc += "SDK 列印的清單由 value.text 回傳，大型清單依結果分頁讀取。"
        if fn == "msmp_to_dic":
            desc += "names 與 dataframes 依序配對，表格可傳入 {ref: result_ref}。"
        if group == "result":
            desc += "result_ref 請填 sp_backtest 的 backtest_ref。僅開放授權資料夾的單層英數名稱。"
            if fn == "plotly":
                desc += "讀取 SDK 的 plotly 屬性一次，可能開啟多張圖表。"
            elif fn == "dashboard":
                desc += "預設只寫入 HTML。指定 view=web 時 SDK 會開啟瀏覽器。"
        if fn == "update_order":
            desc += "qty 表示減少的數量。"
            if group == "SubOrder":
                desc += "美股由 SDK 先撤原單，撤單回報後才送新單。新單序號初始可能為空，請用回報的新 org_seqnum。"
        if sdk == "Data.contract":
            desc += "可用 dic 或 df，無須先選擇交易帳戶。"
        if sdk == "backtest":
            desc += "_maxtrades 為回測交易次數上限，省略時沿用 SDK 預設。"
        if fn == "get_snapshots":
            desc += "商品代碼為字串，多檔一次交給 SDK。"
        mutation = write or cb or fn.startswith(("subscribe", "unsubscribe", "set_")) or sdk in LOGIN | {"logout"}
        tools[name] = Tool(name, sdk, tuple(active), desc, schema, source, cb, write, mutation)
    if not any(t.sdk == "kgi.login" for t in tools.values()):
        raise ValueError("missing login")
    if backend != "offline":
        tools["sp_market_clock"] = Tool(
            "sp_market_clock", "market.clock", (), "讀取本次連線的校時狀態、UTC 與台灣時間。"
            "空參數只讀。登入前可明確傳 start_sync=true 啟動背景校時，僅比對公開時間源，"
            "不登入券商、不修改系統時鐘。已啟動就重用，登入後自動啟用。",
            obj({"start_sync": BOOL}), "clock", mutation=True)
    transports = {
        "read": ("讀取原始回呼。after 是本機已讀序號，從 0 開始。永不補查。",
                 obj({"stream_ref": STR, "after": integer(), "limit": integer(1, 1024),
                      "wait_ms": integer(0, 30000)}, ["stream_ref"])),
        "page": ("從同一次呼叫的短期結果讀取下一頁。使用回傳的 offset，不重新要求 SDK。",
                 obj({"result_ref": STR, "offset": integer()}, ["result_ref", "offset"])),
    }
    for op, (desc, schema) in transports.items():
        if op == "read" and not any(t.callback for t in tools.values()):
            continue
        name = "sp_transport_" + op
        tools[name] = Tool(name, "transport."+op, (), desc, schema, "transport")
    from .task_tools import extend
    extend(tools, sorted(enabled), profile, backend)
    # Keep the original bindings together, after the task and entry points.
    return dict(sorted(tools.items(),key=lambda pair: discovery_key(pair[0],pair[1].source)))


def discovery_key(name,source):
    return (0 if source=="workflow" else 1 if name in ("sp_kgi_login","sp_login","sp_logout",
            "sp_market_clock","sp_transport_read","sp_transport_page") else 2,name)
