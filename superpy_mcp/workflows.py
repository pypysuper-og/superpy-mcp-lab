"""Per-connection state for conversational tools. No credentials in drafts."""
from __future__ import annotations

import copy
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from .registry import ACCOUNT, ORDERS, Problem, validate
from .sessions import Sessions, TW, instant
from .transport import token


def problem(code, text):
    raise Problem(code, text)


def need(field, text, choices=()):
    return {"state":"NEEDS_INPUT","next":{"field":field,"question":text,"choices":list(choices)}}


def stop(code, text, state="BLOCKED", **details):
    return {"state":state,"reason":code,"message":text,**details}


def missing(code, text, **details):
    return stop(code,text,"NEEDS_DATA",**details)


def options(pairs):
    return [{"id":k,"label":v} for k,v in pairs]


ORDINALS="甲乙丙丁戊己庚辛壬癸"


def input_text(text):
    """Small, conservative Taiwan shorthand. Ambiguities never become orders."""
    s = text.strip().translate(str.maketrans("买卖张涨帮预约","買賣張漲幫預約"))
    if re.search(r"先停|算了|不要下|放棄|取消草稿|停止",s):
        return {}, "discard"
    if re.search(r"假設|假如|如果|譬如|例如|舉例|怎麼|如何|教學|流程|演示|[?？]",s):
        return {}, "example"
    if re.search(r"不|別|撤|刪|取消|再買|改價|融資|融券|當沖|做空|信用|盤後|盤前|盤中|市價|或|等到|之後|明天|明日|明早|條件單",s):
        return {}, "clarify"
    if re.search(r"(?<!\d)\d{4,}\s*[股張]",s) and not re.search(r"\d{4,6}\s+\d+\s*[股張]",s):
        preserved = {}
        if ("買" in s) != ("賣" in s):
            preserved["side"] = "buy" if "買" in s else "sell"
        if ("跌停" in s) != ("漲停" in s):
            preserved["price"] = "limit_down" if "跌停" in s else "limit_up"
        return preserved, "ambiguous"
    patch = {}
    account=re.search(r"(?:尾碼|末三碼|末碼|尾号|尾号为|尾號)\s*([0-9]{3})(?!\d)",s)
    if account:
        patch["account_ref"]=account[1]
        s=s.replace(account[0]," ")
    answer=re.fullmatch(r"\s*(?:用|選)?([甲乙丙丁戊己庚辛壬癸])戶?\s*[，, ]*\s*(跌停價?|漲停價?)?\s*[。!]?",s)
    if answer:
        patch["_ordinal"]=answer[1]
        s=answer[2] or ""
    amount=re.search(r"(?:限價|掛)\s*(\d{1,8}(?:\.\d{1,4})?)\s*元?(?![.\d股張])",s)
    if amount:
        if "跌停" in s or "漲停" in s:
            return {}, "clarify"
        patch["price"]=float(amount[1])
        s=s.replace(amount[0]," ")
    match = re.search(r"([0-9]+|[一二兩三四五六七八九十])\s*(股|張)",s)
    if match:
        raw, unit = match.groups()
        value = int(raw) if raw.isdecimal() else "零一二三四五六七八九十".index(raw.replace("兩","二"))
        if not value or len(re.findall(r"[股張]",s)) != 1 or (match.start() and s[match.start()-1] in ".十百千萬,"):
            return {}, "clarify"
        patch["quantity"] = {"value":value, "unit":"lot" if unit=="張" else "share"}
        s = s[:match.start()]+" "+s[match.end():]
    codes = re.findall(r"(?<![.\d])\d{4,6}[A-Z]?(?![.\d])",s)
    if len(codes)>1 or ("買" in s and "賣" in s) or ("跌停" in s and "漲停" in s):
        return {}, "clarify"
    if codes:
        patch["symbol"] = codes[0]
        s = s.replace(codes[0]," ")
    if "買" in s or "賣" in s:
        patch["side"] = "buy" if "買" in s else "sell"
    if "跌停" in s or "漲停" in s:
        patch["price"] = "limit_down" if "跌停" in s else "limit_up"
    if "預約" in s:
        patch["reservation"] = True
    if re.search(r"[0-9]|[A-Za-z]",s) or re.sub(
            r"(?:幫我|請|我要|我想|買進|賣出|下單|台股|現股|跌停價?|漲停價?|預約|[買賣下掛用以，,。！\s])","",s):
        return {}, "clarify"
    return patch, None if patch else "clarify"


@dataclass
class Draft:
    uid: str = field(default_factory=lambda:token("draft"))
    revision: int = 0
    fields: dict = field(default_factory=dict)
    state: str = "NEW"
    deadline: float = 0.
    preview: dict | None = None
    plan: dict | None = None
    request: str | None = None
    unresolved: str | None = None
    conflicts: set = field(default_factory=set)
    offered: dict = field(default_factory=dict)
    halted: threading.Event = field(default_factory=threading.Event)


class Workflows:
    ttl = 300
    def __init__(self, bridge):
        self.b = bridge
        self.sessions = Sessions(bridge)
        self.markets = tuple(bridge.tools["sp_market_status"].markets)
        self.guard = threading.RLock()
        self.drafts = {}
        self.rows = None
        self.account_epoch = {}
        self.units = {}
        self.daily = {}
        self.now = time.monotonic
        from .execution import Execution
        from .market_data import MarketData
        self.orders=Execution(self)
        self.data=MarketData(self)

    def reset(self, *, keep=()):
        with self.guard:
            self.rows = None
            self.account_epoch.clear()
            self.units.clear()
            self.daily.clear()
            self.data.reset(keep)
            self.orders.log.live.clear()
            for draft in self.drafts.values():
                if draft.state != "NEEDS_LOGIN":
                    draft.halted.set()
            self.drafts = {k:v for k,v in self.drafts.items()
                           if v.state=="NEEDS_LOGIN" and not v.halted.is_set() and self.now()<v.deadline}

    def cache_accounts(self, value):
        if isinstance(value,list):
            self.rows = copy.deepcopy(value)

    def _load_rows(self, refresh=False):
        if self.rows is not None and not refresh:
            return
        if not self.b.trade_ready or "sp_show_account" not in self.b.tools:
            return
        try:
            if refresh:
                self.rows = None
            api = self.b.api
            native = vars(api).get("_ObjOrder")
            data = vars(native).get("_acc") if hasattr(native,"__dict__") else None
            if not refresh and isinstance(data, dict) and data:
                rows = list(data.values())
            elif not refresh and self.b.mode=="offline":
                rows = api.rows
            else:
                rows = api.show_account()
            self.cache_accounts(self.b._accounts(rows,self.markets))
        except Exception:
            self.rows = None

    def connected(self):
        native = getattr(self.b.api,"_ObjOrder",None)
        return self.b.trade_ready and all(getattr(native, key, True) in (True,1)
                                          for key in ("FIsLogon","FIsConnected"))

    def accounts(self, market=None, action=None, symbol=None, refresh=False):
        from .bridge import ACCOUNT_MARKETS
        if self.b.api is None:
            return stop("login_required","需要登入，請使用本機登入流程。","NEEDS_LOGIN")
        if not self.connected():
            return missing("trade_unavailable","目前交易介面未就緒，請核對登入狀態。")
        self._load_rows(refresh)
        if self.rows is None:
            return missing("accounts_unavailable","未取得有效的帳戶清單。")
        entries = []
        seen = set()
        for row in self.rows:
            if not isinstance(row,dict) or not row.get("account"):
                continue
            tag, ref = row.get("account_flag"), row["account"]
            allowed = ACCOUNT_MARKETS.get(tag,set())
            for m in self.markets:
                if m not in allowed or (market and m!=market) or (m,ref) in seen:
                    continue
                if self.b.mode=="offline" and not ref.startswith("SIM-"+m.upper()+"-"):
                    continue
                seen.add((m,ref))
                group = next(g for g in ACCOUNT if ACCOUNT[g]==m)
                selectable = ("sp_set_"+group in self.b.tools and callable(getattr(self.b.api,"set_"+group,None)))
                suffix = row.get("suffix") or ref[-3:]
                label=f"模擬{tag}戶 {suffix[1:]}" if self.b.mode=="offline" and suffix.startswith("-") else f"{tag}戶 · {suffix}"
                entry = {"account_ref":ref,"market":m,"type":tag,"suffix":suffix,
                         "label":label,"selected":self.b.selected.get(m)==ref,
                         "selectable":selectable,"orders_enabled":self.writable(m),
                         "can_submit":None if self.writable(m) and selectable else False,
                         "eligibility":"market_only" if selectable else "not_enabled"}
                if symbol or action:
                    status=self.sessions.status(market=m,symbol=symbol,action=action or "create")
                    entry["market_decision"]=status["decision"]
                    entry["market_reason"]=status["reason"]
                    if status["decision"]!="allowed":
                        entry["can_submit"]=False
                entries.append(entry)
        counts = {}
        for e in entries:
            counts[e["label"]] = counts.get(e["label"],0)+1
        for i,e in enumerate(entries,1):
            if counts[e["label"]]>1:
                e.update(label=f'{e["label"]} · {e["market"]} #{i}',same_suffix=True)
        return {"state":"READY","accounts":entries,"market":market,"action":action,"symbol":symbol,
                "scope":"market_and_session","product_entitlement":"unverified"}

    def writable(self, market):
        return any(t.source=="order" and market in t.markets for t in self.b.tools.values())

    def session(self):
        summary = {"logged_in":self.b.api is not None,"trade_ready":self.connected(),
                   "backend":self.b.mode,"markets":{m:{"orders_enabled":self.writable(m),
                   "selected":self.b.selected.get(m)} for m in self.markets},
                   "quotes":self.data.summary(),
                   "orders":{"tracked_in_session":len(self.orders.log.live),
                             "unresolved":sum(r["state"] in ("UNKNOWN","PENDING")
                                              for r in self.orders.log.recent.values() if
                                              r["request_id"] in self.orders.log.live)},
                   "clock":self.b.clock.status() if self.b.clock else {"state":"fixture"}}
        if "sp_accounts" in self.b.tools:
            view = self.accounts()
            summary.update(accounts=view.get("accounts",[]),account_state=view["state"])
        return summary

    def dispatch(self, method, args, cancel):
        if args.get("market") and args["market"] not in self.markets:
            problem("market_disabled","這個市場未啟用。")
        if method=="session_status":
            return self.session()
        if method=="accounts":
            return self.accounts(**args)
        if method in ("quote_snapshot","data_coverage","quote_watch"):
            if method!="quote_watch" or args["action"]=="start":
                supported=self.b.tools["sp_"+method].schema["properties"]["market"]["enum"]
                args.setdefault("market",supported[0])
            if method=="quote_snapshot":
                return self.data.snapshot(**args)
            if method=="quote_watch":
                return self.data.watch(**args)
            from .market_data import coverage
            return coverage(self.b,**args)
        if method in ("positions","settlement"):
            from .portfolio import collect
            if method=="settlement" and args.get("settlement_date") in ("今天","明天","today","tomorrow"):
                when,_,error=self.sessions.observation("tw")
                if error is None or (when-timedelta(seconds=error)).astimezone(TW).date()!=(
                        when+timedelta(seconds=error)).astimezone(TW).date():
                    return missing("clock_uncertain","無法確認今天的日期，請指定交割日。")
                delta=int(args["settlement_date"] in ("明天","tomorrow"))
                args["settlement_date"]=str(when.astimezone(TW).date()+timedelta(days=delta))
            return collect(self,settlement=method=="settlement",**args)
        if method=="market_status":
            args.setdefault("market","tw" if "tw" in self.markets else self.markets[0])
            return self.sessions.status(**args)
        if method=="order_prepare":
            return self.prepare(args)
        if method=="order_discard":
            return self.discard(**args)
        if method=="order_submit":
            return self.orders.submit(cancel=cancel,**args)
        if method=="order_status":
            return self.orders.status(**args)
        problem("unknown_tool","未啟用這個任務。")

    def find(self, uid, rev):
        d = self.drafts.get(uid)
        if not d:
            problem("draft_unavailable","這個草稿不存在或已失效。")
        if rev is not None and rev != d.revision:
            raise Problem("stale_revision","草稿已更新，請核對最新內容。",revision=d.revision,
                          current=d.preview or d.fields)
        return d

    def discard(self, draft_id, expected_revision=None):
        with self.guard:
            d = self.find(draft_id,expected_revision)
            if d.state in ("DISPATCHING","DISPATCHED","UNKNOWN"):
                return {"state":d.state,"request_id":d.request,"trade_effect":"check_status",
                        "message":"已進入送出流程，請查原請求。這個動作不會撤單。"}
            d.halted.set()
            d.state, d.plan = "DISCARDED", None
            return {"state":d.state,"trade_effect":"none","message":"已停止這份草稿，沒有送單。"}

    def prepare(self, args):
        from .task_tools import FIELDS
        uid, rev = args.get("draft_id"), args.get("expected_revision")
        if bool(uid) != bool(rev):
            problem("invalid_params","續答需要目前草稿與版本。")
        patch = {k:v for k,v in args.items() if k in FIELDS}
        if patch.keys() & args.get("changes",{}).keys():
            problem("conflict","同一欄位不能同時指定兩次。")
        patch.update(args.get("changes",{}))
        hint = None
        conflicts=set()
        if args.get("text"):
            words,hint = input_text(args["text"])
            if hint=="discard":
                return self.discard(uid,rev) if uid else stop("no_draft","請指定要停止的草稿。")
            if hint=="example":
                return {"state":"EXAMPLE","trade_effect":"none","message":"僅說明流程，不建立委託。"}
            conflicts={k for k,v in words.items() if k in patch and v!=patch[k]}
            if conflicts:
                hint = "clarify"
            patch.update(words)
            for k in conflicts:
                patch.pop(k)
        if patch.keys() & set(args.get("clear",())):
            problem("conflict","同一欄位不能同時清除與指定。")
        with self.guard:
            if uid:
                d = self.find(uid,rev)
                if d.halted.is_set() or d.state in ("DISPATCHING","DISPATCHED","UNKNOWN"):
                    return {"state":d.state,"draft_id":uid,"request_id":d.request}
                if self.now() >= d.deadline:
                    d.state, d.plan = "EXPIRED",None
                    return {"state":"EXPIRED","trade_effect":"none"}
            else:
                if len(self.drafts)>=256:
                    self.drafts = {k:v for k,v in self.drafts.items() if v.deadline>self.now()
                                   and not v.halted.is_set()}
                    if len(self.drafts)>=256:
                        problem("draft_capacity","未完成草稿過多，請先結束不需要的草稿。")
                d = Draft()
                self.drafts[d.uid] = d
            previous=d.preview
            ordinal=patch.pop("_ordinal",None)
            if ordinal:
                ref=d.offered.get(ordinal)
                if not ref or ("account_ref" in patch and patch["account_ref"]!=ref):
                    conflicts.add("account_ref")
                    patch.pop("account_ref",None)
                else:
                    patch["account_ref"]=ref
            fields = copy.deepcopy(d.fields)
            for k in args.get("clear",()):
                fields.pop(k,None)
            if ("market" in patch and self._market(fields) not in (None,patch["market"]) or
                    "action" in patch and fields.get("action","create")!=patch["action"]):
                fields.clear()
                d.conflicts.clear()
                d.unresolved=None
            for name in conflicts:
                fields.pop(name,None)
            d.conflicts.difference_update(patch)
            d.conflicts.update(conflicts)
            if d.conflicts:
                hint="clarify"
            fields.update(copy.deepcopy(patch))
            if hint:
                d.unresolved = hint
            elif d.unresolved=="ambiguous" and not ("symbol" in patch and "quantity" in patch):
                hint = "ambiguous"
            elif d.unresolved=="clarify" and not patch:
                hint = "clarify"
            else:
                d.unresolved = None
            if fields.get("market") and fields["market"] not in self.markets:
                problem("market_disabled","這個市場未啟用。")
            d.revision += 1
            d.fields, d.deadline = fields, self.now()+self.ttl
            d.preview, d.plan, d.state = None,None,"EDITING"
        if hint:
            reply = need("symbol_and_quantity","你是說 0050 一張，還是代號 0051？"
                         if "0051" in args.get("text","") else "請確認標的、數量與單位。") if hint=="ambiguous" else need(
                         "intent","請確認這筆委託的原意，保留交易方式與價格條件。")
        else:
            reply = self.evaluate(d)
        with self.guard:
            if d.halted.is_set():
                return {"state":"DISCARDED","trade_effect":"none"}
            d.state = reply["state"]
            d.offered={}
            if reply.get("next",{}).get("field")=="account_ref":
                for letter,choice in zip(ORDINALS,reply["next"]["choices"]):
                    d.offered[letter]=choice["id"]
                    choice["label"]=letter+" · "+choice["label"]
            d.preview = reply.get("preview")
            if d.state=="READY_FOR_CONFIRMATION":
                if previous:
                    reply["changed"]={k:{"before":previous.get(k),"after":d.preview.get(k)}
                                      for k in previous.keys()|d.preview.keys()
                                      if previous.get(k)!=d.preview.get(k) and k not in ("account_ref","defaults")}
                d.request=token("request")
                reply["request_id"]=d.request
            else:
                d.request=None
            return copy.deepcopy({**reply,"draft_id":d.uid,"revision":d.revision,
                                  "expires_in_seconds":max(0,int(d.deadline-self.now())),
                                  "known":fields,"trade_effect":"none"})

    def _market(self, fields):
        if fields.get("market"):
            return fields["market"]
        if len(self.markets)==1:
            return self.markets[0]
        if re.fullmatch(r"\d{4,6}[A-Z]?",fields.get("symbol","")) and "tw" in self.markets:
            return "tw"
        return None

    def _account_choice(self, market, fields):
        report = self.accounts(market)
        if report["state"]!="READY":
            return None,report
        items = [r for r in report["accounts"] if r["selectable"]]
        requested = fields.get("account_ref")
        if requested:
            matches = [r for r in items if r["account_ref"]==requested]
            if not matches and requested.isdigit() and len(requested)==3:
                matches = [r for r in items if r["suffix"]==requested]
            if len(matches)==1:
                return matches[0],None
            if not matches:
                return None,stop("account_unbound","這個帳戶不在目前可選範圍，請重新選帳。")
            items = matches
        if len(items)==1:
            return items[0],None
        if not items:
            return None,stop("no_eligible_account","目前沒有符合市場的可選帳戶。")
        return None,need("account_ref","這筆要使用哪個帳戶？",
                         options((r["account_ref"],r["label"]) for r in items))

    def _bind_if_idle(self, market, ref):
        if self.b.selected.get(market)==ref:
            return None
        book = next(g for g,v in ORDERS.items() if v==market)
        if market in self.b.selected and any(k[0]==book for k in self.b.streams.slots):
            return stop("account_in_use","原戶仍在追蹤委託，沒有自動切換。請先核對既有追蹤。")
        key = "sp_set_"+next(g for g,v in ACCOUNT.items() if v==market)
        if key not in self.b.tools:
            return stop("profile_disabled","此設定未開放選帳。")
        try:
            self.b._account(self.b.tools[key],{"account":ref}, preserve_pages=True)
        except Problem:
            return missing("account_unbound","選帳失敗，未沿用原帳戶。")
        if self.b.selected.get(market)!=ref:
            return missing("account_unbound","無法確認目標帳戶。")
        return None

    def _unit(self, symbol, account, status):
        now = instant(status["as_of"])
        if now.hour<8:
            return None,missing("daily_file","需要核對當日商品資料。")
        key = (status["trade_date"],symbol,account["account_ref"],status["rule_version"])
        cached = self.units.get(key)
        if cached:
            return cached,None
        rows = self.sessions.matching("tw",symbol,"create",status["session"],now)
        units = {r["lot_size"] for r in rows if r.get("lot_size") and r.get("symbol")==symbol
                 and r.get("observed_at") and now.replace(hour=8,minute=0,second=0,microsecond=0)
                 <= instant(r["observed_at"]) <= now}
        if len(units)>1:
            return None,missing("unit_conflict","交易單位不一致。")
        if units:
            return units.pop(),None
        if self.b.mode=="offline":
            unit = self.b.module.lot_sizes.get(symbol)
        else:
            if "sp_Order_TSECreditInfo" not in self.b.tools:
                return None,missing("unit_unavailable","此設定無法核對交易單位。")
            failure = self._bind_if_idle("tw",account["account_ref"])
            if failure:
                return None,failure
            try:
                table = self.b.api.Order.TSECreditInfo(symbol=symbol)
                values = table.to_dict("records")
                units = {int(r["TradeUnit"]) for r in values
                         if str(r.get("StockNo",""))==symbol and str(r.get("ErrCode","")) in ("0","0000")
                         and re.fullmatch(r"[1-9]\d*",str(r.get("TradeUnit","")))}
                unit = units.pop() if len(units)==1 else None
            except Exception:
                unit = None
        if not unit:
            return None,missing("unit_unavailable","沒有可核對的交易單位，保留原數量。")
        if len(self.units)>=512:
            self.units.clear()
        self.units[key] = unit
        return unit,None

    def remember_bounds(self, before, values):
        """Share current TW daily limits, independently of the most recent match time."""
        if self.b.mode=="offline" or not isinstance(values,dict):
            return
        start,basis,early = before
        end,after,late = self.sessions.observation("tw")
        if early is None or late is None or basis!=after or end<start:
            return
        day = end.astimezone(TW).date()
        floor = end.astimezone(TW).replace(hour=8,minute=0,second=0,microsecond=0)
        if start-timedelta(seconds=early)<floor or (end+timedelta(seconds=late)).astimezone(TW).date()!=day:
            return
        for symbol,row in values.items():
            try:
                item = row if isinstance(row,dict) else vars(row)
                low,ref,high = (float(item[k]) for k in ("limit_down","reference_price","limit_up"))
                if not 0<low<ref<high<1e15:
                    continue
            except (KeyError,TypeError,ValueError,OverflowError):
                continue
            key=(symbol,str(day))
            if key not in self.daily and len(self.daily)>=512:
                self.daily.pop(next(iter(self.daily)))
            self.daily[key]={"limit_down":low,"limit_up":high,"fetched_at":end.isoformat(timespec="milliseconds")}

    def prices(self, status, symbol, price, *, probe=True):
        """Numeric facts are optional for native flags. No use of yesterday's cached price."""
        if type(price) not in (int,float) and price!="closing":
            return price,None
        now = instant(status["as_of"])
        floor = now.replace(hour=8,minute=0,second=0,microsecond=0)
        rows = self.sessions.matching("tw",symbol,status["action"],status["session"],now)
        info = {}
        for row in rows:
            if row.get("symbol")!=symbol or not row.get("observed_at"):
                continue
            observed = instant(row["observed_at"])
            if floor<=observed<=now:
                for k in ("tick","limit_down","limit_up","closing_price"):
                    if k in row and (k!="closing_price" or observed>=floor+timedelta(hours=5,minutes=33)):
                        if k in info and info[k]!=row[k]:
                            return None,missing("price_conflict","當日價格資料不一致。")
                        info[k]=row[k]
        if self.b.mode=="offline":
            for k,v in self.b.module.daily.get(symbol,{}).items():
                info.setdefault(k,v)
        key = (symbol,status["trade_date"])
        if price=="closing":
            if not info.get("closing_price"):
                return None,missing("closing_price_unverified","缺少已確認的當日收盤價。")
            price = info["closing_price"]
        acquired=None
        if self.b.mode!="offline" and not {"limit_up","limit_down"} <= info.keys():
            if probe and key not in self.daily and "sp_Data_get_snapshots" in self.b.tools:
                try:
                    before=self.sessions.observation("tw")
                    data=self.b.api.Data.get_snapshots([symbol])
                    self.remember_bounds(before,{symbol:data[symbol]})
                except Exception:
                    pass
            cached=self.daily.get(key)
            if cached:
                acquired=cached["fetched_at"]
                for k in ("limit_up","limit_down"):
                    if k in info and info[k]!=cached[k]:
                        return None,missing("price_conflict","當日快照與規則檔價格不一致。")
                    info[k]=cached[k]
        if info.get("limit_down",0)>info.get("limit_up",float("inf")):
            return None,missing("price_conflict","當日上下限互相矛盾。")
        if not info.get("limit_down",0)<=price<=info.get("limit_up",float("inf")):
            return None,stop("daily_limit","價格超出本次已核對的當日範圍。")
        tick = info.get("tick")
        if not tick and self.b.mode=="offline" and symbol in ("0050","0051","006208"):
            tick = .01 if price<50 else .05
        if not tick and self.b.mode=="offline" and symbol in ("2330","2317"):
            tick = next(t for cap,t in [(10,.01),(50,.05),(100,.1),(500,.5),(1000,1),(float("inf"),5)] if price<cap)
        if tick and Decimal(str(price)) % Decimal(str(tick)):
            return None,stop("invalid_tick","價格不符合商品升降單位。")
        status["price_checks"]={"limit_down":info.get("limit_down"),"limit_up":info.get("limit_up"),
                                "tick":tick,"snapshot_fetched_at":acquired}
        return price,None

    @staticmethod
    def _market_error(status):
        if status["decision"]!="allowed":
            state = "BLOCKED" if status["decision"]=="blocked" else "NEEDS_DATA"
            return stop(status["reason"],status["message"],state,market_status=status)
        return None

    def evaluate(self, d):
        f = d.fields
        market, action, symbol = self._market(f), f.get("action","create"), f.get("symbol")
        if f.get("replacement_for"):
            return self.orders.replacement(d)
        if f.get("original_request_id") and not f.get("market"):
            market=self.orders._receipt(f["original_request_id"])["market"]
        if not market:
            return need("market","這筆是哪個市場？",options((m,m) for m in self.markets))
        if action!="create":
            return self.orders.change(d,market)
        qty = f.get("quantity",{})
        unit, count = qty.get("unit"),qty.get("value")
        if market!="tw":
            from .products import prepare
            return prepare(self,d,market)
        if fields_not_allowed(f,{"contract","second_leg","position_effect","currency","daytrade",
                "stop_price","price_type","order_id","order_ids","cancel_scope","original_request_id","quantity_mode"}):
            return stop("incompatible_fields","台股新單含有不適用的交易條件。")
        session = f.get("session")
        if not session and unit=="lot":
            session = "Common"
        if not session and unit=="share" and count==1:
            session = "Odd"
        args = dict(market=market,symbol=symbol,action=action,reservation=f.get("reservation",False))
        if not session:
            check = self.sessions.status(**args)
            if check["decision"]!="allowed":
                return self._market_error(check)
        else:
            check = self.sessions.check(**args,session=session)
            if check["decision"]!="allowed":
                if (session=="Odd" and "session" not in f and not args["reservation"]
                        and self.sessions.check(**args,session="Odd_AfterMarket")["decision"]=="allowed"):
                    return need("session","盤中零股已截止，要改成盤後零股嗎？",
                                options([("Odd_AfterMarket","盤後零股")]))
                return self._market_error(check)
        if not symbol:
            return need("symbol","要交易哪一檔？")
        if not re.fullmatch(r"[0-9A-Z]{4,12}",symbol):
            return need("symbol","請確認完整的商品代號，保留前導零。")
        if not f.get("side"):
            return need("side","要買進還是賣出？",options([("buy","買進"),("sell","賣出")]))
        if count is None or not unit or unit=="contract":
            return need("quantity","要幾股或幾張？",options([("share","股"),("lot","張")]))
        if f.get("condition")=="CASH_SELLING" and f["side"]=="buy":
            return stop("invalid_condition","先賣後買的賣出條件不能用於買進。")
        acc, error = self._account_choice(market,f)
        if error:
            if error["state"]=="NEEDS_INPUT":
                error["missing"] = ["account_ref"]+([] if "price" in f else ["price"])
            return error
        size, error = self._unit(symbol,acc,check)
        if error:
            return error
        shares = count*size if unit=="lot" else count
        if shares > 2**53-1:
            return stop("quantity_out_of_range","數量超出可表示範圍。")
        odd = shares<size
        if not odd and shares%size:
            return stop("split_required","同時含整股與零股，需分開預覽，沒有自動拆單。")
        session = f.get("session") or ("Odd" if odd else "Common")
        if odd != (session in ("Odd","Odd_AfterMarket")):
            return stop("session_quantity_conflict","交易方式與股數不符。")
        status = self.sessions.check(**args, session=session)
        if status["decision"]!="allowed":
            if odd and not f.get("session") and self.sessions.check(**args,session="Odd_AfterMarket")["decision"]=="allowed":
                return need("session","要改成盤後零股嗎？",options([("Odd_AfterMarket","盤後零股")]))
            return self._market_error(status)
        qty_native = shares if odd else shares//size
        price = price_value(f.get("price"))
        if price is None:
            return need("price","這筆想掛多少？請指定價格或價格條件。")
        if session=="Fixing" or price=="closing":
            if session!="Fixing" or price!="closing":
                return stop("closing_price_required","盤後定價只能依當日收盤價，未改動原價格。")
        tif,condition = f.get("time_in_force","ROD"),f.get("condition","CASH")
        if session=="Common" and (price=="market" or tif!="ROD") and not status.get("continuous"):
            return stop("continuous_only","市價、IOC、FOK 只能在適用的逐筆交易時段使用。")
        if (odd or session=="Fixing") and (tif!="ROD" or price=="market" or condition!="CASH"):
            return stop("unsupported_terms","這種交易方式不適用指定的價格、效期或交易別。")
        if price!="closing" and not valid_price(price):
            return stop("invalid_price","價格必須是正數，或使用受支援的價格指示。")
        actual,error = self.prices(status,symbol,price)
        if error:
            return error
        native = {"symbol":symbol,"action":f["side"].title(),"qty":qty_native,"odd_lot":session,
                  "price":native_price(actual),"order_cond":condition,"time_in_force":tif}
        facts = {"quantity_shares":shares,"lot_size":size,"quantity":qty,"price":price,
                 "condition":condition,"time_in_force":tif,
                 "defaults":[x for x in ("time_in_force","condition","session") if x not in f]}
        facts["price_basis"]=("closing_price" if price=="closing" else
                              "user_limit" if type(price) in (int,float) else "sdk_price_type")
        if price=="closing":
            facts["closing_price"]=actual
        return self.ready(d,acc,status,"create_order",native,facts)

    def ready(self,d,acc,status,method,native,facts):
        f,market = d.fields,status["market"]
        group = next(k for k,v in ORDERS.items() if market==v)
        name = "sp_"+group+"_"+method
        tool = self.b.tools.get(name)
        if tool:
            validate(native,tool.schema)
        preview = {"backend":self.b.mode,"market":market,"account_ref":acc["account_ref"],
                   "account_label":acc["label"],"symbol":status["symbol"],"action":f.get("action","create"),
                   "side":f.get("side"),"session":status["session"],"trade_date":status["trade_date"],
                   "can_submit":bool(tool),"rule_version":status["rule_version"],**facts}
        if "price_checks" in status:
            # Keep acquisition time in the market evidence. A newer snapshot
            # with identical limits does not change the approved order.
            preview["price_checks"]={k:v for k,v in status["price_checks"].items() if k!="snapshot_fetched_at"}
        d.plan = {"name":name,"args":native,"account":acc["account_ref"],
                  "market":market,"instance":self.b.instance,"epoch":self.account_epoch.get(market,0)}
        if not tool:
            d.plan = None
            return stop("orders_disabled","目前僅供預覽，沒有開放委託異動。",preview=preview)
        return {"state":"READY_FOR_CONFIRMATION","preview":preview,"market_status":status,
                "next":{"field":"confirmation","question":"請核對這份委託內容，是否確定送出？"}}


def fields_not_allowed(fields, keys):
    return bool(fields.keys() & keys)


def price_value(p):
    if not isinstance(p,dict):
        return p
    if p["kind"]=="limit":
        return p.get("value")
    if "value" in p:
        problem("invalid_price","數值限價不能與符號價格混用。")
    return p["kind"]


def valid_price(price):
    return (type(price) in (float,int) and price>0) or price in ("limit_up","limit_down","reference","market")


def native_price(price):
    return {"limit_down":"LimitDown","limit_up":"LimitUp","market":"MKT","reference":"Reference"}.get(price,price)
