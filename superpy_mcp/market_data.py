"""Shared tick observers and coverage checks. Never start an order."""
from __future__ import annotations

from datetime import date, timedelta
import re

from .portfolio import day, text
from .registry import Problem, validate
from .sessions import trading_day
from .transport import freeze, token

QUOTES={"tw":"Quote","us":"USQuote","fut":"FutQuote"}


def rows_with_dates(data, column, symbol):
    if hasattr(data,"columns") and hasattr(data,"index"):
        if symbol and symbol in data.columns:
            data=data[data[symbol].notna()]
        elif symbol and "symbol" in data.columns:
            data=data[data["symbol"]==symbol]
        elif symbol and "stock" in data.columns:
            data=data[data["stock"]==symbol]
        elif symbol:
            raise Problem("unknown_symbol","資料內找不到指定商品欄位。")
        return list(data[column]) if column in data.columns else list(data.index)
    if isinstance(data,dict) and symbol and symbol in data:
        return rows_with_dates(data[symbol],column,None)
    if isinstance(data,list):
        result=[]
        for item in data:
            if not isinstance(item,dict):
                raise Problem("no_dates","找不到可核對的日期欄。")
            if symbol and str(item.get("symbol",item.get("stock","")))!=symbol and item.get(symbol) is None:
                continue
            result.append(item.get(column,item.get("timestamp")))
        return result
    raise Problem("no_dates","請提供日期清單或本次登入的資料表代號。")


def coverage(b, *, start, end, dates=None, result_ref=None, market="tw", symbol=None,
             date_column="date",frequency="daily",adjustment="unspecified"):
    a,z=day(start),day(end)
    if not a or not z or a>z:
        raise Problem("invalid_range","請指定有效的西元起訖日期。")
    a,z=date.fromisoformat(a),date.fromisoformat(z)
    if (z-a).days>36600:
        raise Problem("invalid_range","一次檢查的區間過長。")
    if (dates is None)==(result_ref is None):
        raise Problem("source_required","請選擇資料表代號或日期清單其中一種。")
    values=dates if dates is not None else rows_with_dates(b.results.get(result_ref,("frame","matrix")),
                                                          date_column,symbol)
    seen=set()
    invalid=duplicates=0
    for x in values:
        stamp=day(text(x).split("T")[0].split(" ")[0])
        if not stamp:
            invalid+=1
            continue
        date_value=date.fromisoformat(stamp)
        if a<=date_value<=z:
            duplicates+=date_value in seen
            seen.add(date_value)
    expected,unknown=set(),0
    for i in range((z-a).days+1):
        d=a+timedelta(days=i)
        open_day=trading_day(d,market)
        if open_day is None:
            unknown+=1
        elif open_day:
            expected.add(d)
    gaps=sorted(expected-seen)
    complete=bool(expected) and not (gaps or unknown or invalid or duplicates or seen-expected) and frequency=="daily"
    return {"state":"COMPLETE" if complete else "PARTIAL" if seen else "NO_DATA",
            "scope":{"market":market,"symbol":symbol,"start":str(a),"end":str(z),
                     "frequency":frequency,"adjustment":adjustment,
                     "source":"held_frame" if result_ref else "supplied_dates"},
            "actual_start":str(min(seen)) if seen else None,"actual_end":str(max(seen)) if seen else None,
            "days":len(seen),"missing_count":len(gaps),"gaps":[str(d) for d in gaps[:50]],
            "gaps_truncated":len(gaps)>50,"unknown_calendar_days":unknown,
            "invalid_dates":invalid,"duplicate_dates":duplicates,"off_calendar":len(seen-expected) if not unknown else None,
            "daily_coverage_confirmed":complete,"research_only":True,
            "note":"只核對指定日期與交易日曆。盤中頻率、價格正確性及還原設定需另外驗證。"}


class MarketData:
    def __init__(self, flow):
        self.flow=flow
        self.b=flow.b
        self.observers={}
        self.feeds={}

    def reset(self,keep):
        # Only same-identity relogin can keep the exact same quote channel.
        self.observers={k:w for k,w in self.observers.items() if w["group"] in keep}
        self.feeds={k:v for k,v in self.feeds.items() if k[0] in keep}

    def summary(self):
        return {"watch_count":len(self.observers),"shared_feeds":len(self.feeds),
                "replaced_streams":sum(w["stream"].closed for w in self.observers.values())}

    def _register(self,group,method,params):
        key=(group,method,0,"v1")
        channel=self.b.streams.slots.get(key)
        if not channel or channel.closed:
            self.b._call(self.b.tools["sp_"+group+"_"+method],params.copy(),receipt={})
            channel=self.b.streams.slots[key]
        return channel

    @staticmethod
    def _connection(watch):
        channel=watch.get("event_stream")
        if not channel:
            return "unobserved"
        if channel.closed:
            return "event_stream_replaced"
        batch=channel.read(after=watch["event_cursor"],limit=256)
        watch["event_cursor"]=batch["next_after"]
        if batch["gap"]:
            watch["gaps"].append({"reason":"connection_event_gap",**batch["gap"]})
        for event in batch["events"]:
            packet=(event.get("args") or [{}])[0]
            code=packet.get("event_code") if isinstance(packet,dict) else None
            if isinstance(code,dict):
                code=code.get("name",code.get("value"))
            code=str(code).removeprefix("EVENT_")
            if code in ("DISCONNECTED","MANUAL_DISCONNECT","RECONNECT_FAILED","RECONNECT_MAX_REACHED"):
                watch["connection"]="disconnected"
            elif code in ("CONNECTED","RECONNECTED"):
                if code=="RECONNECTED" or watch.get("connection")=="disconnected":
                    watch["gaps"].append({"reason":"reconnected_check_continuity"})
                watch["connection"]="connected"
            elif code in ("WS_TIMEOUT","HEARTBEAT_TIMEOUT","WS_ERROR","RECONNECTING"):
                watch["connection"]="uncertain"
        return watch.get("connection","unobserved")

    def sdk(self,name,**args):
        tool=self.b.tools.get("sp_"+name)
        if not tool:
            raise Problem("profile_disabled","未啟用該市場或資料來源。")
        validate(args,tool.schema)
        return self.b._slot(tool,args)(**args)

    def snapshot(self,symbols,market="tw"):
        if market not in ("tw","us"):
            raise Problem("profile_disabled","請使用有快照方法的市場。")
        symbols=list(dict.fromkeys(symbols))
        group="Data" if market=="tw" else "USData"
        tool=self.b.tools.get("sp_"+group+"_get_snapshots")
        if not tool:
            raise Problem("profile_disabled","此設定未啟用該快照來源。")
        method=self.b._slot(tool,{})
        before=self.flow.sessions.observation("tw") if market=="tw" and self.b.mode!="offline" else None
        result=method(symbols) if market=="tw" else method(*symbols)
        if before and isinstance(result,dict):
            self.flow.remember_bounds(before,{s:result[s] for s in symbols if s in result})
        stamp=self.b._stamp()["received_at"]
        data=freeze(result) if result is not None else {}
        if not isinstance(data,dict):
            data={}
        missing=[s for s in symbols if data.get(s) is None]
        return {"state":"READY" if not missing else "PARTIAL" if len(missing)<len(symbols) else "NEEDS_DATA",
                "as_of":stamp,"scope":{"market":market,"symbols":symbols},"gaps":missing,
                "items":{s:data[s] for s in symbols if data.get(s) is not None},
                "time_note":"as_of 為接收時間，各商品的來源時間以原欄位為準。"}

    def _labels(self,group):
        value=self.sdk(group+"_get_subscriptions")
        if not isinstance(value,(list,tuple,set,dict)) or not all(isinstance(k,str) for k in value):
            raise Problem("subscriptions_unavailable","無法查明原生訂閱清單。")
        return set(value)

    @staticmethod
    def _matching(labels,symbol,group):
        if group=="FutQuote" and "qtTickv0.TWFuture."+symbol in labels:
            return ["qtTickv0.TWFuture."+symbol]
        return [k for k in labels if (symbol in re.split(r"[./:|,_\s-]+",k) and "tick" in k.lower()
                and "odd" not in k.lower() and "v0" not in k.lower()
                and not (k.startswith("subscribe_tick.") and k.endswith(".1")))]

    def raw_change(self,group,method,args):
        # A native consumer subscribing afterwards now also owns the label.
        for key,feed in self.feeds.items():
            if key[0]!=group:
                continue
            if (method=="subscribe_tick" and args.get("symbol")==key[1] and
                    args.get("version","v1")=="v1" and not (args.get("odd_lot") or args.get("odd"))):
                feed["owned"]=False
            if method=="unsubscribe_all" or (method=="unsubscribe" and args.get("label")==feed["label"]):
                feed["detached"]=True

    def watch(self,action,market=None,symbols=None,watch_id=None,limit=100):
        if not self.b.instance:
            raise Problem("not_logged_in","請先登入行情服務。")
        if action=="start":
            market=market or "tw"
            if not symbols or watch_id or market not in QUOTES:
                raise Problem("invalid_params","建立追蹤需要支援的市場與商品代號。")
            group=QUOTES[market]
            if "sp_"+group+"_set_cb_tick" not in self.b.tools:
                raise Problem("profile_disabled","該市場沒有可用的逐筆行情來源。")
            if len(self.observers)>=64:
                raise Problem("watch_limit","追蹤數已到上限，請先結束未使用的追蹤。")
            version={} if market=="fut" else {"version":"v1"}
            stream=self._register(group,"set_cb_tick",version)
            events=self._register(group,"set_cb_event",{}) if "sp_"+group+"_set_cb_event" in self.b.tools else None
            watch_id=token("watch")
            watch={"group":group,"symbols":list(dict.fromkeys(symbols)),"stream":stream,
                   "event_stream":events,"event_cursor":events.seq if events else 0,
                   "keys":[],"cursor":stream.seq,"last":{},"gaps":[]}
            self.observers[watch_id]=watch
            for s in watch["symbols"]:
                key=(group,s)
                feed=self.feeds.get(key)
                try:
                    if not feed or feed["detached"]:
                        before=self._labels(group)
                        if len(self._matching(before,s,group))==1:
                            after=before
                        else:
                            self.sdk(group+"_subscribe_tick",symbol=s,**version)
                            after=self._labels(group)
                        added=after-before
                        if len(added)==1:
                            label=next(iter(added))
                        else:
                            labels=self._matching(after,s,group)
                            if len(labels)!=1:
                                watch["gaps"].append({"symbol":s,"reason":"subscription_unverified"})
                                continue
                            label=labels[0]
                        feed={"label":label,"owned":label in added,
                              "users":feed["users"] if feed else set(),"detached":False}
                        self.feeds[key]=feed
                    feed["users"].add(watch_id)
                    watch["keys"].append(key)
                except Exception:
                    watch["gaps"].append({"symbol":s,"reason":"subscription_unavailable"})
        elif market or symbols:
            raise Problem("invalid_params","停止或讀取時只需指定原追蹤代號。")
        watch=self.observers.get(watch_id)
        if not watch:
            raise Problem("watch_unavailable","追蹤代號不在目前連線。")
        if action=="stop":
            gaps=[]
            for key in list(watch["keys"]):
                feed=self.feeds[key]
                if feed["users"]=={watch_id} and feed["owned"] and not feed["detached"]:
                    try:
                        if feed["label"] in self._labels(key[0]):
                            self.sdk(key[0]+"_unsubscribe",label=feed["label"])
                        if feed["label"] in self._labels(key[0]):
                            raise ValueError()
                    except Exception:
                        gaps.append({"symbol":key[1],"reason":"unsubscribe_unconfirmed"})
                        continue
                feed["users"].discard(watch_id)
                watch["keys"].remove(key)
                if not feed["users"]:
                    self.feeds.pop(key,None)
            if not gaps:
                self.observers.pop(watch_id,None)
            return {"state":"PARTIAL" if gaps else "STOPPED","watch_id":watch_id,"gaps":gaps}
        stream=watch["stream"]
        if stream.closed:
            return {"state":"DISCONNECTED","watch_id":watch_id,"gaps":[{"reason":"stream_replaced"}]}
        result=stream.read(after=watch["cursor"],limit=limit)
        watch["cursor"]=result["next_after"]
        if result["gap"]:
            watch["gaps"].append(result["gap"])
        active={key[1] for key in watch["keys"] if not self.feeds[key]["detached"]}
        # The processed futures channel subscribes by product, yet returns a
        # dated symbol. Only TXF has this SDK contract. Never rewrite the tick
        # or use a quote-derived symbol to choose a contract for trading.
        txf=self.feeds.get(("FutQuote","TXF")) if watch["group"]=="FutQuote" and "TXF" in active else None
        updates=[]
        for event in result["events"]:
            data=(event.get("args") or [{}])[0]
            if event.get("error"):
                watch["gaps"].append({"reason":"encoding_error","seq":event["seq"]})
                continue
            symbol=data.get("symbol") if isinstance(data,dict) else None
            requested=symbol
            if txf and isinstance(symbol,str) and re.fullmatch(r"TXF[A-L][0-9]",symbol) and symbol not in active:
                # Share the binding for the lifetime of this subscription.
                # A month change must be visible instead of blending two series.
                resolved=txf.setdefault("contract",symbol)
                if resolved!=symbol:
                    change={"reason":"contract_changed","symbol":"TXF","previous":resolved,"observed":symbol}
                    if change not in watch["gaps"]:
                        watch["gaps"].append(change)
                    continue
                requested="TXF"
            if isinstance(requested,str) and requested in active:
                watch["last"][requested]=event["seq"]
                updates.append(event)
        connection=self._connection(watch)
        gaps=watch["gaps"][-32:]
        watch["gaps"]=gaps
        removed=[s for s in watch["symbols"] if s not in active]
        unavailable=not active
        state=("DISCONNECTED" if connection=="disconnected" or (unavailable and watch["keys"]) else
               "PARTIAL" if removed or gaps or connection in ("uncertain","event_stream_replaced") else
               "UPDATES" if updates else "QUIET" if watch["last"] else "WAITING_FIRST_TICK")
        changed={event["seq"] for event in updates}
        by_symbol={s:("INACTIVE" if s not in active else "DISCONNECTED" if connection=="disconnected"
                      else "UPDATES" if watch["last"].get(s) in changed else
                      "QUIET" if s in watch["last"] else "WAITING_FIRST_TICK") for s in watch["symbols"]}
        return {"watch_id":watch_id,"state":state,"items":updates,"gaps":gaps,
                "connection":connection,"symbols":by_symbol,
                "resolved_symbols":{"TXF":txf["contract"]} if txf and txf.get("contract") else {},
                "scope":watch["symbols"],"inactive":removed,"last_sequences":dict(watch["last"]),
                "as_of":self.b._stamp()["received_at"],"has_more":result["latest"]>result["next_after"],
                "note":"未收到新成交無法單獨證明斷線。"}
