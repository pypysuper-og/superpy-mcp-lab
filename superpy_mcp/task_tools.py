"""Task schemas stay separate from the generated SDK bindings."""
from .registry import (BOOL, ENUM, NUM, Tool, array, choice,
                       integer, obj, union)
from .sessions import ACTIONS

ID = {"type":"string","minLength":1,"maxLength":128}
SYMBOL = {"type":"string","minLength":1,"maxLength":48}
MARKET = choice("tw","us","fut","ovfut")
SESSION = choice("Common","Odd","Odd_AfterMarket","Fixing","Regular","Day","Night")
PRICE = union(NUM, choice("limit_down","limit_up","market","reference","closing"),
              obj({"kind":choice("limit","limit_down","limit_up","market","reference","closing"),
                   "value":NUM}, ["kind"]))
QTY = obj({"value":integer(1),"unit":choice("share","lot","contract")}, ["value"])
LEG = obj({"exchange":SYMBOL,"com_id":SYMBOL,"com_ym":SYMBOL,
           "cp":ENUM["cp"],"strike_price":NUM,"side":choice("buy","sell")})
FIELDS = {
    "market":MARKET, "symbol":SYMBOL, "side":choice("buy","sell"),
    "action":choice(*ACTIONS), "session":SESSION, "account_ref":ID,
    "quantity":QTY, "price":PRICE, "condition":ENUM["order_cond"],
    "time_in_force":ENUM["time_in_force"], "currency":ENUM["currency"],
    "position_effect":ENUM["position_effect"], "daytrade":BOOL,
    "reservation":BOOL, "contract":LEG, "second_leg":LEG, "price_type":ENUM["price_type"],
    "stop_price":NUM, "order_id":ID, "original_request_id":ID,
    "replacement_for":ID,
    "quantity_mode":choice("reduce_by","leave","target_total"),
    "cancel_scope":choice("account","listed"), "order_ids":array(ID,1,100),
}
DRAFT = {"draft_id":ID, "expected_revision":integer(1)}


def extend(tools, enabled, profile, backend):
    def add(name, description, schema, *, mutate=False, write=False):
        full = "sp_"+name
        if full in tools:
            raise ValueError("workflow collides with SDK")
        tools[full] = Tool(full, "workflow."+name, tuple(enabled), description, schema,
                           "workflow", write=write, mutation=mutate or write)

    add("session_status","查目前登入、權限、選帳、市場、校時與缺項。不會啟動登入。",obj({}))
    add("market_status","現在能下單嗎？查交易日、收單與撮合、盤中或盤後及通路限制。免登入。",
        obj({"market":MARKET,"symbol":SYMBOL,"session":SESSION,"action":choice(*ACTIONS),
             "venue":SYMBOL,"reservation":BOOL}))
    snapshots=[m for m,g in (("tw","Data"),("us","USData")) if f"sp_{g}_get_snapshots" in tools]
    if snapshots:
        add("quote_snapshot","查一批即時行情快照，列出漏回的商品。接收時間與來源時間分開。",
            obj({"market":choice(*snapshots),"symbols":array(SYMBOL,1,100)},["symbols"]))
        add("data_coverage","核對資料表或日期清單與交易日的涵蓋範圍、缺日和重複，回測前先用。",
            obj({"market":choice(*snapshots),"symbol":SYMBOL,"start":ID,"end":ID,
                 "date_column":ID,"frequency":choice("daily","intraday"),"adjustment":ID,
                 "dates":array(ID,0,50000),"result_ref":ID},["start","end"]))
    watches=[m for m,g in (("tw","Quote"),("us","USQuote"),("fut","FutQuote"))
             if f"sp_{g}_set_cb_tick" in tools and f"sp_{g}_subscribe_tick" in tools]
    if watches:
        add("quote_watch","追蹤逐筆成交。start 指定市場與商品，poll 或 stop 使用自己的 watch_id。"
            "讀者共用訂閱，等待首筆與無新成交都不表示斷線。"
            "台指期使用 TXF，resolved_symbols 顯示回報合約。contract_changed 時先核對月份再重訂。",
            obj({"action":choice("start","poll","stop"),"market":choice(*watches),
                 "symbols":array(SYMBOL,1,100),"watch_id":ID,"limit":integer(1,256)},["action"]),mutate=True)
    if profile in ("all","trade","inventory") and "sp_show_account" in tools:
        add("accounts","登入後列出可見帳戶與短代號、已選與適用市場，供使用者選擇。不切帳。",
            obj({"market":MARKET,"action":choice(*ACTIONS),"symbol":SYMBOL,"refresh":BOOL}))
        add("positions","查我的庫存、持倉與未平倉。預設台股所有可見帳戶，scope=all 查各市場。"
            "會在安全時選帳，無法安全切換就回部分結果。請揭露 gaps。",obj({
                "market":MARKET,"account_ref":ID,"scope":choice("market","all"),"symbol":SYMBOL}),mutate=True)
    if "sp_Account_SettleAmt" in tools:
        add("settlement","查台股三日交割。交割日可傳今天、明天或西元日期。依幣別區分試算與結算，"
            "不代表銀行存款或購買力。",
            obj({"account_ref":ID,"mode":choice("SS","SS1"),"settlement_date":ID}),mutate=True)
    if profile in ("all","trade"):
        add("order_prepare","下單、改量、改價、撤單先用此工具。只傳已知欄位，"
            "如 symbol='0050'、side=buy、quantity={value:1,unit:share}、price=limit_down。"
            "亦可傳簡短台股口語 text。只問 next 指定的一題。續答用 draft_id、expected_revision、changes。"
            "預覽不會送單。",obj({**FIELDS,**DRAFT,"changes":obj(FIELDS),
                                "clear":array(choice(*FIELDS),1,len(FIELDS)),
                                "text":{"type":"string","minLength":1,"maxLength":400}}),mutate=True)
        add("order_discard","先停或放棄尚未送出的委託草稿。已送出的交易不會被撤單。",
            obj(DRAFT,["draft_id"]),mutate=True)
        add("order_status","查原請求、草稿或指定原單的進度，不送單。結果未明時保留原識別，勿重送。",
            obj({"request_id":ID,"draft_id":ID,"market":MARKET,"account_ref":ID,"order_id":ID,"refresh":BOOL}),mutate=True)
        if any(t.source=="order" for t in tools.values()):
            submit={**DRAFT,"request_id":ID}
            if backend!="sdk-live":
                submit["confirm_simulation"]=BOOL
            add("order_submit","只用於本人要送出的已核對版本，保留預覽的 request_id。正式交易會開本機確認視窗。"
                "模擬必須指定 confirm_simulation=true。逾時後查 sp_order_status，不另送。",
                obj(submit,DRAFT),write=True)
