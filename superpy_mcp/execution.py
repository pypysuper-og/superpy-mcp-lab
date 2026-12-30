"""Order lifecycle shared by task and original SDK entry points."""
from __future__ import annotations

from copy import deepcopy
import re
import time

from . import approval
from .receipts import Receipts, digest
from .registry import ORDERS, Problem, validate
from .sessions import TW
from .transport import freeze, token
from .workflows import missing, need, options, price_value, stop, valid_price

BOOK = {v:k for k,v in ORDERS.items()}
ACTIONS = {"create_order":"create","update_order":"update","cancel_order":"cancel",
           "cancel_order_all":"cancel_all"}
STATES = {"Submitted":"ACCEPTED","PartFilled":"PARTIAL","Filled":"FILLED",
          "Cancelled":"CANCELLED","PartFilled_Cancelled":"PARTIAL_CANCELLED",
          "Rejected":"REJECTED","Failed":"REJECTED","Pending":"PENDING",
          "PendingSubmitted":"PENDING"}
TERMINAL = {"REJECTED","CANCELLED","FILLED","PARTIAL_CANCELLED","CHANGE_REJECTED","NOT_SENT"}
PUBLIC = {"request_id","market","action","state","order_id","original_id","related_request_id",
          "started_at","completed_at","remaining","filled","trade_date","gap","operation",
          "persistence","cancelled_quantity","replacement","parts","reason","broker_order_id",
          "order_state","events_seen","tracking","mode","unit","last_observed_at","discrepancy"}


def label(value):
    return value.get("name") if isinstance(value,dict) else getattr(value,"name",value)


def as_qty(v):
    return int(v) if type(v) in (int,str) and str(v).isdigit() and len(str(v))<=16 else None


def order_key(order,market):
    key = order.get("org_seqnum") if market=="us" else order.get("order_id")
    return str(key) if key else None


def public(record):
    return {k:deepcopy(v) for k,v in record.items() if k in PUBLIC}


def fill_item(item):
    if not isinstance(item,dict):
        return None,None
    identity=item.get("reportseq") or item.get("MarketNoN")
    size=as_qty(item.get("quantity",item.get("DealQty")))
    return (str(identity),size) if identity and size else (None,None)


def normalize(trade,market,fills_seen=None,op_index=None):
    data = trade if isinstance(trade,dict) else freeze(trade)
    if not isinstance(data,dict):
        return {}
    order=data.get("order") or {}
    status=data.get("order_status") or {}
    if not isinstance(order,dict) or not isinstance(status,dict):
        return {}
    key = order_key(order,market)
    result={"state":STATES.get(label(status.get("status")),"UNKNOWN")}
    if key:
        result["order_id"]=key
    if market=="us" and order.get("order_id"):
        result["broker_order_id"]=str(order["order_id"])
    left=as_qty(status.get("modified_quantity"))
    if left is not None:
        result["remaining"]=left
    ops = data.get("operations") or []
    index=-1 if op_index is None else op_index
    last=ops[index] if ops and index<len(ops) and isinstance(ops[index],dict) else {}
    op = label(last.get("status"))
    task=label(last.get("task"))
    if op=="Failed" and task=="NewOrder":
        result["state"]="REJECTED"
    if op=="Pending" and result["state"]=="UNKNOWN":
        result["state"]="PENDING"
    if result["state"]=="ACCEPTED" and not key:
        result["state"]="PENDING"
    if task:
        result["operation"]={"task":task,"state":op}
    fills = list(status.get("deals") or [])
    fills.extend(item.get("deal") for item in ops if isinstance(item,dict) and item.get("deal"))
    amounts={}
    for item in fills:
        identity,size=fill_item(item)
        if identity:
            if identity in amounts and amounts[identity]!=size:
                result["discrepancy"]="conflicting_fill"
                return result
            amounts[identity]=size
    if amounts:
        result["filled"]=sum(amounts.values())
        if fills_seen is not None:
            fills_seen.update(amounts)
    return result


def safe_inputs(value):
    if isinstance(value,str):
        if (len(value)>128 or not value.strip() or any(ord(c)<32 or 0x200b<=ord(c)<=0x206f for c in value)):
            raise Problem("unsafe_input","請核對標的及交易欄位，勿使用控制字元。")
    elif isinstance(value,dict):
        for x in value.values():
            safe_inputs(x)
    elif isinstance(value,list):
        for x in value:
            safe_inputs(x)


class Execution:
    def __init__(self,flow):
        self.flow,self.b=flow,flow.b
        self.log=Receipts(self.b)

    def owner(self,record,ref=None):
        if not self.flow.connected():
            return None
        accounts=self.flow.accounts(record.get("market")).get("accounts",[])
        for item in accounts:
            key=item["account_ref"]
            if ref and ref!=key:
                continue
            if self.log.scope(item["market"],key)==record["scope"]:
                return key
        return None

    def _events(self,group):
        key=(group,"set_event",0,"v1")
        existing=self.b.streams.slots.get(key)
        if existing and not existing.closed:
            return existing
        tool=self.b.tools.get("sp_"+group+"_set_event")
        if not tool:
            raise Problem("events_unavailable","此設定沒有開放交易回報。")
        self.b._call(tool,{},receipt={})
        return self.b.streams.slots[key]

    def _lookup(self,market,ref,order_id=None,full=True):
        if self.b.selected.get(market)!=ref:
            return {}
        name="sp_"+BOOK[market]+"_get_trades"
        if name not in self.b.tools or not self.flow.connected():
            return {}
        try:
            data=self.b._slot(self.b.tools[name],{})(full=full)
        except Exception:
            return {}
        values=list(data.values()) if isinstance(data,dict) else data if isinstance(data,list) else []
        result={}
        for trade in values:
            try:
                item=freeze(trade)
                key=order_key(item["order"],market)
                if key and (not order_id or key==order_id):
                    if key in result:
                        return {}
                    result[key]=item
            except (Problem,KeyError,TypeError,AttributeError):
                continue
        return result

    def _receipt(self,rid,ref=None):
        record=self.log.read(rid)
        if record and self.owner(record,ref):
            return record
        raise Problem("request_unavailable","目前帳戶範圍找不到可讀取的委託紀錄。")

    def _stream_progress(self,record,live):
        stream=live.get("stream")
        if not stream or stream.closed:
            record["tracking"]="disconnected"
            return
        batch=stream.read(after=live["cursor"],limit=1024)
        if batch["gap"]:
            record["gap"]=batch["gap"]
        live["cursor"]=batch["next_after"]
        for event in batch["events"]:
            if event.get("error"):
                record["gap"]={"from":event["seq"],"to":event["seq"]}
                continue
            packet=(event.get("args") or [{}])[0]
            if not isinstance(packet,dict):
                continue
            key=order_key(packet,record["market"])
            # A delayed callback without a stable identity cannot be guessed
            # from size, price or symbol. Offline fixtures can carry a request ID.
            known=record.get("order_id")
            if known and key and known!=key:
                continue
            match=(key and key==known) or (not known and self.b.mode=="offline"
                   and packet.get("fixture_request")==record["request_id"])
            same_operation=live.get("nid") and str(packet.get("seqno"))==live["nid"]
            if not match and same_operation:
                match=True
            if not match:
                continue
            if key:
                record["order_id"]=key
            record["events_seen"]=record.get("events_seen",0)+1
            raw_state=label(packet.get("status"))
            state=STATES.get(raw_state)
            task=label(packet.get("task"))
            if label(packet.get("odd_lot")) not in (None,record.get("session")) and record["market"]=="tw":
                record["discrepancy"]="session_mismatch"
                continue
            if task=="Deal":
                identity,size=fill_item(packet.get("deal") or packet)
                if not identity:
                    record["discrepancy"]="fill_identity_missing"
                    continue
                fills=live["fills"]
                if identity in fills:
                    if fills[identity]!=size:
                        record["discrepancy"]="conflicting_fill"
                    continue
                fills[identity]=size
                record["filled"]=sum(fills.values())
                if record["state"]=="CANCELLED":
                    record["state"]="PARTIAL_CANCELLED"
                if record["state"] not in TERMINAL and "remaining" in record:
                    if size>record["remaining"]:
                        record["discrepancy"]="conflicting_fill"
                    else:
                        record["remaining"]-=size
                        state="PARTIAL" if record["remaining"] else "FILLED"
            if state=="REJECTED" and task!="NewOrder":
                if same_operation and record["action"] in ("update","reduce","cancel"):
                    record.update(state="CHANGE_REJECTED",operation={"task":task,"state":"Failed"})
                continue
            if raw_state=="Success" and key:
                if task=="NewOrder":
                    state="ACCEPTED"
                elif task=="CancelOrder":
                    state="PARTIAL_CANCELLED" if record.get("filled") else "CANCELLED"
                elif task in ("UpdateQty","UpdatePrice") and same_operation:
                    state="PARTIAL" if record.get("filled") else "ACCEPTED"
            if state in ("CANCELLED","PARTIAL_CANCELLED","FILLED","REJECTED"):
                record["remaining"]=0
            elif state not in ("PENDING","UNKNOWN") and record["state"] not in TERMINAL:
                left=as_qty(packet.get("modified_quantity"))
                if raw_state=="Success" and task in ("NewOrder","UpdateQty") and record["market"]=="tw":
                    left=as_qty(packet.get("quantity"))
                if left is not None and left<=record.get("remaining",left):
                    record["remaining"]=left
            if state and record["state"] not in TERMINAL:
                if not (state=="PENDING" and record["state"] in ("ACCEPTED","PARTIAL") or
                        state=="ACCEPTED" and record["state"]=="PARTIAL"):
                    record["state"]=state
            if state=="REJECTED":
                record["reason"]="broker_rejected"
            record["last_observed_at"]=event.get("received_at")
        if batch["latest"]>batch["next_after"]:
            record["tracking"]="catching_up"
            return
        record["tracking"]="gap" if record.get("gap") else "active"

    def status(self,request_id=None,draft_id=None,market=None,account_ref=None,order_id=None,refresh=False):
        if not self.flow.connected():
            return missing("login_required","需要重新登入並核對原帳戶。")
        if draft_id:
            d=self.flow.find(draft_id,None)
            if request_id and request_id!=d.request:
                raise Problem("conflict","草稿與請求識別不符。")
            if not d.request or not self.log.read(d.request):
                return {"state":d.state,"trade_effect":"none","revision":d.revision}
            request_id=d.request
        if not request_id and not order_id:
            rows=[r for r in self.log.recent.values() if (not market or market==r["market"])
                  and self.owner(r,account_ref)]
            if len(rows)!=1:
                return need("request_id","要查哪一筆委託？",options((r["request_id"],
                    f'{r["market"]} · {r["action"]} · {r["started_at"]} · {r["request_id"][-6:]}')
                    for r in rows[-20:]))
            request_id=rows[0]["request_id"]
        if not request_id:
            if not market:
                return need("market","要查哪個市場的原單？")
            acc,error=self.flow._account_choice(market,{"account_ref":account_ref})
            if error:
                return error
            err=self.flow._bind_if_idle(market,acc["account_ref"])
            if err:
                return err
            trade=self._lookup(market,acc["account_ref"],order_id).get(order_id)
            return normalize(trade,market) if trade else missing("identity_unknown","仍無法確認原單狀態。")
        record=self._receipt(request_id,account_ref)
        if (market and market!=record["market"]) or (order_id and record.get("order_id")!=order_id):
            raise Problem("conflict","查詢條件與原請求不符。")
        market=record["market"]
        ref=self.owner(record,account_ref)
        live=self.log.live.get(request_id)
        data=None
        if (live and live.get("instance")==self.b.instance and self.b.selected.get(market)==ref
                and live.get("epoch")==self.flow.account_epoch.get(market,0)):
            self._stream_progress(record,live)
            data=live.get("trade")
        else:
            record["tracking"]="historical"
        key=record.get("order_id")
        if (refresh or record.get("gap") or record.get("discrepancy")) and key and (
                record.get("trade_date")==self.flow.sessions.check(market)["trade_date"]):
            if self.b.selected.get(market)==ref:
                data=self._lookup(market,ref,key).get(key,data)
            else:
                record["tracking"]="original_account_required"
        if data is not None and record["state"] not in TERMINAL:
            latest=normalize(data,market,live.get("fills") if live else None,
                             live.get("op_index") if live and data is live.get("trade") else None)
            if latest.get("order_id") and (not key or key==latest["order_id"]):
                if record["action"] in ("cancel","update","reduce"):
                    op=latest.get("operation",{})
                    if op.get("state")=="Failed":
                        latest["order_state"]=latest["state"]
                        latest["state"]="CHANGE_REJECTED"
                    elif op.get("state")=="Pending":
                        latest["state"]="PENDING"
                if latest.get("state") not in ("UNKNOWN","PENDING"):
                    if record["state"]!="PARTIAL" or latest["state"]!="ACCEPTED":
                        if latest.get("remaining",0)>record.get("remaining",float("inf")):
                            latest.pop("remaining",None)
                        if latest.get("filled",0)<record.get("filled",0):
                            latest.pop("filled",None)
                        record.update(latest)
        if record.get("state")=="UNKNOWN":
            record["reason"]="check_original_do_not_resend"
        elif record.get("reason")=="check_original_do_not_resend":
            record.pop("reason")
        # Queries never redispatch an order. Persist only improvements to known outcomes.
        if live and record!=self.log.recent.get(request_id):
            self.log.finish(record,live)
        return public(record)

    def replacement(self,d):
        if set(d.fields)-{"replacement_for","action"} or d.fields.get("action","create")!="create":
            return stop("replacement_conflict","替代單只能沿用撤單前的原始條件，其他變更請另行預覽。")
        rid=d.fields["replacement_for"]
        record=self._receipt(rid)
        old=self.log.live.get(rid,{}).get("replacement")
        if not old or not old.get("replace_after_cancel") or record.get("replaced_by"):
            return stop("replacement_unavailable","這個請求不具替代單條件，或已有替代單。")
        ref=self.owner(record)
        oid=old["order_id"]
        trade=self._lookup("tw",ref,oid).get(oid)
        if not trade:
            return missing("cancel_unconfirmed","請先核對原單撤銷與成交。")
        status=normalize(trade,"tw")
        if status.get("state") not in ("CANCELLED","PARTIAL_CANCELLED"):
            return stop("no_replacement","原單未確認撤銷或已全數成交。")
        if status["state"]=="PARTIAL_CANCELLED" and "filled" not in status:
            return missing("fills_unknown","缺少可核對的成交數量。")
        filled=status.get("filled",0)
        remaining=old["remaining"]+old["filled"]-filled
        if not 0<remaining<=old["remaining"]:
            return stop("no_replacement","沒有已核對的剩餘數量。")
        if self.b.mode!="offline":
            ops=trade.get("operations") or []
            # Only replace a confirmed cancelled quantity. 2.1.5 can leave
            # the cancel operation pending even after the local return.
            ack=next((r for r in reversed(ops) if label(r.get("task"))=="CancelOrder"
                      and label(r.get("status"))=="Success"),None)
            bound=as_qty((ack or {}).get("cancelled_quantity"))
            if not bound:
                return missing("cancel_quantity_unknown","缺少可驗證的已撤股數，不建立替代單。")
            remaining=min(remaining,bound)
        candidate=deepcopy_plan(d)
        candidate.fields={"market":"tw","symbol":old["symbol"],"side":old["side"],
                          "account_ref":ref,"price":old["price"],"quantity":{"value":remaining,"unit":"share"},
                          "condition":old["condition"],"session":old["session"]}
        response=self.flow.evaluate(candidate)
        if response["state"]=="READY_FOR_CONFIRMATION":
            if response["preview"]["trade_date"]!=old["trade_date"]:
                return stop("expired","不自動跨日重下。")
            response["preview"].update(effect="另送一筆替代單，原單已確認撤銷",replacement_for=rid,
                                       filled=filled,order_id=oid)
            d.plan=candidate.plan
        return response

    def change(self,d,market):
        f=d.fields
        action=f["action"]
        original=None
        ref=f.get("account_ref")
        oid=f.get("order_id")
        if f.get("original_request_id"):
            original=self._receipt(f["original_request_id"],ref)
            if not original.get("order_id"):
                return missing("identity_pending","尚未取得原單識別，沒有以代號猜測。")
            if market!=original["market"] or oid and oid!=original["order_id"]:
                return stop("different_original","原單與指定識別不一致。")
            ref,oid=self.owner(original),original["order_id"]
        acc,error=self.flow._account_choice(market,{"account_ref":ref})
        if error:
            return error
        ref=acc["account_ref"]
        err=self.flow._bind_if_idle(market,ref)
        if err:
            return err
        idfield="org_seq" if market=="us" else "order_id"
        permitted={"market","action","order_id","account_ref","original_request_id","symbol","side","session"}
        permitted.update({"cancel_all":("cancel_scope","order_ids"),"reduce":("quantity","quantity_mode"),
                          "update":("price","stop_price"),"cancel":()}[action])
        if f.keys()-permitted:
            return stop("incompatible_change","改量、改價與撤單請分別指定，其他條件未套用。")
        if action=="cancel_all":
            if oid or f.get("symbol") or f.get("side"):
                return stop("scope_mismatch","不能把單一標的或單筆要求擴大成整戶撤單。")
            scope=f.get("cancel_scope")
            if not scope:
                return need("cancel_scope","要撤指定清單，還是該帳戶送出時的全部有效委託？",
                            options([("listed","指定清單"),("account","整戶所有有效委託")]))
            supplied=f.get("order_ids",[])
            if scope=="account" and supplied:
                return stop("scope_mismatch","有指定清單時不能擴大為整戶撤單。")
            if scope=="listed" and not supplied:
                return need("order_ids","請選要撤的原單清單。")
            if len(set(supplied))!=len(supplied):
                return stop("duplicate_order","清單有重複原單。")
            active=self._lookup(market,ref,full=False)
            ids=sorted(supplied or active)
            if not ids or any(k not in active for k in ids):
                return missing("unverified_scope","目前無法核對清單內的有效委託，未撤單。")
            targets=[]
            checks=[]
            for key in ids:
                trade=active[key]
                order=trade["order"]
                current=normalize(trade,market)
                if current["state"] not in ("ACCEPTED","PARTIAL") or not current.get("remaining"):
                    return missing("unverified_scope","原單尚未確認或沒有可撤餘量。")
                session=label(order.get("odd_lot"))
                if market=="tw" and isinstance(session,bool):
                    session="Odd" if session else "Common"
                if session and f.get("session") and session!=f["session"]:
                    return stop("scope_mismatch","原單與指定的交易時段不符。")
                symbol=order.get("symbol",order.get("com_id"))
                status=self.flow.sessions.check(market,symbol,"cancel_all" if scope=="account" else "cancel",
                                                session or f.get("session"),order.get("exchange"))
                if status["decision"]!="allowed":
                    return self.flow._market_error(status)
                checks.append(status)
                targets.append({"order_id":key,"symbol":symbol,"session":status["session"],
                                "venue":order.get("exchange"),"remaining":current["remaining"]})
            if len({s["trade_date"] for s in checks})!=1:
                return stop("different_trade_date","清單跨交易日，請分別處理。")
            status=dict(checks[0],symbol=None)
            facts={"cancel_scope":scope,"order_ids":ids,"count":len(ids),"targets":targets,
                   "effect":"逐筆撤指定清單" if scope=="listed" else "整戶全撤，含派送時新增加的有效單"}
            name="cancel_order" if scope=="listed" else "cancel_order_all"
            return self.flow.ready(d,acc,status,name,{idfield:ids[0]} if scope=="listed" else {},facts)
        trades=self._lookup(market,ref,oid,full=True)
        if not oid:
            choices=[]
            for k,v in trades.items():
                order=v.get("order",{})
                if f.get("symbol") and order.get("symbol",order.get("com_id"))!=f["symbol"]:
                    continue
                if normalize(v,market).get("remaining",0)>0:
                    choices.append((k,str(order.get("symbol",order.get("com_id","")))+" · "+k))
            if not choices:
                return missing("identity_unknown","未取得可核對的有效原單。")
            return need("order_id","要處理哪一筆原單？",options(choices[:50]))
        if oid not in trades:
            return missing("identity_unknown","找不到可核對的原單，未進行改撤。")
        trade=trades[oid]
        order=trade["order"]
        state=normalize(trade,market)
        left=state.get("remaining")
        if state.get("discrepancy"):
            return missing("conflicting_fill","成交資料不一致，請先核對原單。")
        if state["state"] in TERMINAL or left==0:
            return stop("order_closed","原單沒有可處理的餘量。")
        if not left or state["state"] not in ("ACCEPTED","PARTIAL"):
            return missing("remaining_unknown","尚未確認原單與可處理餘量。")
        symbol=order.get("symbol",order.get("com_id"))
        side=str(label(order.get("action"))).lower()
        if not symbol or (f.get("symbol") and symbol!=f["symbol"]) or (f.get("side") and side!=f["side"]):
            return stop("different_original","指定標的或方向與原單不符。")
        session=label(order.get("odd_lot"))
        if market=="tw" and isinstance(session,bool):
            session="Odd" if session else "Common"
        if f.get("session") and session and f["session"]!=session:
            return stop("session_mismatch","指定交易方式與原單不符。")
        session=session or f.get("session")
        odd=market=="tw" and session in ("Odd","Odd_AfterMarket")
        replacement=action=="update" and odd
        status=self.flow.sessions.check(market,symbol,"cancel" if replacement else action,
                                        session,order.get("exchange"))
        if status["decision"]!="allowed":
            return self.flow._market_error(status)
        unit="share" if odd or market=="us" else "lot" if market=="tw" else "contract"
        facts={"order_id":oid,"remaining":left,"side":side,"quantity":{"value":left,"unit":unit},
               "filled":state.get("filled",0) if state["state"]!="PARTIAL" else state.get("filled")}
        args={idfield:oid}
        method="cancel_order" if action=="cancel" else "update_order"
        if action=="reduce":
            q=f.get("quantity",{})
            mode=f.get("quantity_mode")
            if not mode or q.get("unit")!=unit:
                return need("quantity_mode" if not mode else "quantity",
                            "請確認要減少多少、剩下多少，或調整總量，並沿用原單的數量單位。",
                            options([("reduce_by","減少"),("leave","剩下"),("target_total","調整總量")]))
            if mode=="target_total" and facts.get("filled") is None:
                return missing("fills_unknown","需要先核對已成交量。")
            amount=q["value"] if mode=="reduce_by" else left-q["value"]
            if mode=="target_total":
                amount+=facts["filled"]
            if not 0<amount<=left or (market=="us" and amount==left):
                return stop("invalid_reduction","請核對減量及原單剩餘量。全部取消請選撤單。")
            args["qty"]=amount
            facts.update(reduction=amount,quantity_mode=mode,remaining_after=left-amount)
        if action=="update":
            price=price_value(f.get("price"))
            if price is None and not f.get("stop_price"):
                return need("price","要改成多少？")
            if price is not None and "stop_price" in f or ("stop_price" in f and market!="ovfut"):
                return stop("invalid_change","這次只能變更一種價格。")
            if label(order.get("price_type",order.get("price")))=="MKT":
                return stop("market_order","市價委託不適用改價。")
            price=price if price is not None else f.get("stop_price")
            if type(price) not in (int,float) or not valid_price(price):
                return stop("numeric_price","改價請使用明確數值。")
            if market=="tw":
                _,error=self.flow.prices(status,symbol,price)
                if error:
                    return error
            key="stop_price" if "stop_price" in f else "price"
            facts[key]=price
            if replacement:
                if facts.get("filled") is None:
                    return missing("fills_unknown","需核對已成交量後才能準備撤後重下。")
                method="cancel_order"
                facts.update(effect="零股改價須先撤單。本次只撤，確認成交與撤單後另行預覽新單。",
                             replace_after_cancel=True,condition=label(order.get("order_cond","CASH")),
                             time_in_force="ROD")
            else:
                args[key]=price
        if market=="us" and method=="update_order":
            facts["effect"]="美股 SDK 將撤舊單後建立新單，需等待新單識別。"
        return self.flow.ready(d,acc,status,method,args,facts)

    def _policy(self, market, native, action, session=None, symbol=None):
        if not self.flow.connected():
            return missing("disconnected","交易連線已失效。")
        if market=="tw" and not session:
            mode=native.get("odd_lot","Common")
            session=("Odd" if mode else "Common") if isinstance(mode,bool) else mode
        if market=="fut" and not session:
            local=self.flow.sessions.observation(market)[0].astimezone(TW)
            session="Night" if local.hour>=15 or local.hour<5 else "Day"
        status=self.flow.sessions.check(market,symbol or native.get("symbol") or native.get("com_id"),
                                         action,session,native.get("exchange"))
        if status["decision"]!="allowed":
            return self.flow._market_error(status)
        if market=="tw" and action=="create" and session=="Common" and not status.get("continuous") and (
                native.get("time_in_force","ROD")!="ROD" or native.get("price")=="MKT"):
            return stop("continuous_only","市價、IOC、FOK 只能在適用的逐筆交易時段使用。")
        if market=="tw" and action in ("create","update") and symbol:
            price=native.get("price")
            if session=="Fixing":
                close,error=self.flow.prices(status,symbol,"closing",probe=False)
                if error:
                    return error
                if close!=price:
                    return stop("closing_price_required","盤後定價需與已核對的收盤價相同。")
            if type(price) in (float,int):
                _,error=self.flow.prices(status,symbol,price,probe=False)
                if error:
                    return error
            if action=="create" and session in ("Odd","Odd_AfterMarket"):
                size=self.flow.units.get((status["trade_date"],symbol,self.b.selected.get("tw"),status["rule_version"]))
                if self.b.mode=="offline":
                    size=self.b.module.lot_sizes.get(symbol,size)
                if size and native["qty"]>=size:
                    return stop("session_quantity_conflict","零股數量超過交易單位，請核對股數。")
        if market=="ovfut" and native.get("com_id2"):
            second=self.flow.sessions.check(market,native["com_id2"],action,session,native.get("exchange"))
            if second["decision"]!="allowed":
                return self.flow._market_error(second)
            if second["trade_date"]!=status["trade_date"]:
                return stop("different_trade_date","兩腿交易日不一致。")
        return None

    def raw(self,tool,args,cancel,receipt):
        """One caller-authorized native action. No untrusted skip/approval option."""
        market=ORDERS[tool.group]
        ref=self.b.selected.get(market)
        self.b._slot(tool,{})
        if not ref:
            raise Problem("account_required","需要明確選帳。")
        action=ACTIONS[tool.method]
        if action=="update":
            if sum(args.get(k) is not None for k in ("price","qty","stop_price"))!=1:
                raise Problem("invalid_change","一次只能指定一個變更。")
            if args.get("qty") is not None:
                if args["qty"]<=0:
                    raise Problem("invalid_quantity","請指定要減少的正數。")
                action="reduce"
        if market=="tw" and action=="create":
            if args.get("price") is None:
                raise Problem("price_required","未指定價格，請用 sp_order_prepare 補齊。")
            if isinstance(args["price"],str) and args["price"] not in ("LimitUp","LimitDown","Reference","MKT"):
                raise Problem("invalid_price","台股限價需要明確價格。")
            mode=args.get("odd_lot",False)
            if isinstance(mode,bool):
                args["odd_lot"]="Odd" if mode else "Common"
            if args["odd_lot"] in ("Odd","Odd_AfterMarket","Fixing") and (
                    args.get("time_in_force","ROD")!="ROD" or args["price"]=="MKT" or
                    args.get("order_cond","CASH")!="CASH"):
                raise Problem("unsupported_terms","這個時段不接受指定條件。")
        if type(args.get("price")) in (float,int) and args["price"]<=0 and market in ("tw","us"):
            raise Problem("invalid_price","請使用正數或明確的價格指示。")
        if market=="us" and action=="create" and not args.get("currency"):
            raise Problem("currency_required","請先指定交割幣別。")
        safe_inputs(args)
        session=args.get("odd_lot")
        symbol=args.get("symbol",args.get("com_id"))
        source=None
        left=None
        if action not in ("create","cancel_all"):
            original=args.get("org_seq",args.get("order_id"))
            # The SDK stores active trades locally. Do not infer the order by symbol.
            obj=getattr(self.b.api,tool.group)
            book=vars(obj).get("_trades",{})
            if self.b.mode=="offline":
                book=self.b.module.trades.get(ref,{})
            source=book.get(original) if isinstance(book,dict) else None
            if source:
                original_data=freeze(source)
                details=original_data.get("order") or {}
                left=normalize(original_data,market).get("remaining")
                session=label(details.get("odd_lot"))
                symbol=details.get("symbol",details.get("com_id"))
                if market=="tw" and action=="update" and session in ("Odd","Odd_AfterMarket"):
                    raise Problem("replacement_required","零股改價需先核對撤後重下，請用 sp_order_prepare。")
        decision=self._policy(market,args,action,session,symbol)
        if decision:
            raise Problem(decision["reason"],decision["message"])
        if action=="reduce" and left is not None and (args["qty"]>left or market=="us" and args["qty"]==left):
            raise Problem("invalid_reduction","減量不符合原單剩餘量。")
        version=self.flow.sessions.version
        epoch=self.flow.account_epoch.get(market,0)
        original_selection=self.b.instance
        if self.b.mode=="sdk-live":
            choices=self.flow.accounts(market).get("accounts",[])
            account=next((x["label"] for x in choices if x["account_ref"]==ref),None)
            if not account:
                raise Problem("account_unbound","無法核對帳戶。")
            preview={"market":market,"action":action,"account_label":account,
                     "native":args,"symbol":symbol,"session":session}
            if action=="create":
                unit="contract" if market in ("fut","ovfut") else (
                    "lot" if market=="tw" and session in ("Common","Fixing") else "share")
                preview.update(side=args["action"].lower(),quantity={"value":args["qty"],"unit":unit},
                               price=args.get("price"),currency=args.get("currency"),
                               condition=args.get("order_cond"),time_in_force=args.get("time_in_force"))
            if action in ("cancel","update","reduce"):
                preview.update(order_id=original,remaining=left)
                if action=="reduce":
                    preview["reduction"]=args["qty"]
            if action=="cancel_all":
                preview["effect"]="撤銷該戶派送當下全部符合條件的委託"
            if not approval.ask(preview,lambda:bool(cancel and cancel.is_set()),time.monotonic()+120):
                raise Problem("declined","未取得本機確認，沒有送出。")
        rid=token("request")
        receipt["request_id"]=rid
        record=self._record(rid,market,ref,action,digest([tool.name,args]),session,symbol)
        if action in ("cancel","update","reduce"):
            record["original_id"]=original
        def boundary():
            decision=self._policy(market,args,action,session,symbol)
            if decision:
                raise Problem(decision["reason"],decision["message"])
            self.log.begin(record)
            try:
                decision=self._policy(market,args,action,session,symbol)
                changed=(epoch!=self.flow.account_epoch.get(market,0) or self.b.instance!=original_selection
                         or version!=self.flow.sessions.version or
                         action in ("update","reduce") and left is not None and
                         normalize(source,market).get("remaining")!=left)
                if changed or decision or self.b.selected.get(market)!=ref or not self.flow.writable(market) or (
                        cancel and cancel.is_set()):
                    raise Problem(decision["reason"] if decision else "conditions_changed",
                                  decision["message"] if decision else "交易條件已變更，沒有送出。")
            except Exception:
                record["state"]="NOT_SENT"
                self.log.finish(record)
                raise
        stream=self.b.streams.slots.get((tool.group,"set_event",0,"v1"))
        cursor=stream.seq if stream else None
        try:
            value=self.b._invoke(tool,args,cancel,receipt,boundary,rid)
        except Exception:
            if "order_call" in receipt:
                self._finish(record,None,stream,cursor)
            raise
        self._finish(record,value,stream,cursor)
        return self.b.results.encode(value)

    def _record(self,rid,market,ref,action,fingerprint,session,symbol):
        status=self.flow.sessions.check(market,symbol,action,session)
        return {"request_id":rid,"scope":self.log.scope(market,ref),"mode":self.b.mode,
                "market":market,"action":action,"fingerprint":fingerprint,"session":session,
                "unit":"contract" if market in ("fut","ovfut") else "lot" if market=="tw" and
                       session in ("Common","Fixing") else "share",
                "trade_date":status["trade_date"],"state":"UNKNOWN",
                "started_at":self.b._stamp()["received_at"]}

    def _finish(self,record,value,stream,cursor):
        fills={}
        items=[]
        try:
            data=normalize(value,record["market"],fills) if value is not None else {}
            if record["action"] in ("update","reduce","cancel"):
                op=data.get("operation",{})
                if op.get("state")=="Failed":
                    data["order_state"]=data.get("state")
                    data["state"]="CHANGE_REJECTED"
                elif op.get("state")=="Pending":
                    data["state"]="PENDING"
                if record["market"]=="us" and record["action"]!="cancel":
                    data["replacement"]="await_new_identity"
            record.update(data)
            if record["state"]=="REJECTED":
                record["reason"]="broker_rejected"
            if record["action"]=="cancel_all" and value is None and not record.get("parts"):
                record["state"]="UNKNOWN"
            items=freeze(value).get("operations",[]) if value is not None and not isinstance(value,list) else []
            nid=str(items[-1].get("nid") or "") if items and isinstance(items[-1],dict) else None
        except Exception:
            record["state"]="UNKNOWN"
            nid=None
        record["completed_at"]=self.b._stamp()["received_at"]
        live={"instance":self.b.instance,"stream":stream,"cursor":cursor,"trade":value,"nid":nid,
              "epoch":self.flow.account_epoch.get(record["market"],0),"fills":fills,
              "op_index":len(items)-1 if items else None}
        self.log.finish(record,live)
        return public(record)

    def submit(self,draft_id,expected_revision,request_id=None,confirm_simulation=False,*,cancel):
        if request_id and not re.fullmatch(r"[A-Za-z0-9_-]{8,96}",request_id):
            raise Problem("invalid_request","請使用預覽提供的請求代號。")
        f=self.flow
        with f.guard:
            d=f.find(draft_id,expected_revision)
            rid=request_id or d.request
            if d.state in ("DISCARDED","EXPIRED"):
                return {"state":d.state,"trade_effect":"none"}
            if not d.plan or not d.preview or not rid:
                raise Problem("not_ready","需要可確認的預覽。")
            plan=deepcopy(d.plan)
            preview=deepcopy(d.preview)
            market,ref=plan["market"],plan["account"]
            auth=digest([d.uid,d.revision,preview,plan["args"]])
            previous=self.log.read(rid)
            if previous:
                if not self.owner(previous,ref) or previous["fingerprint"]!=auth:
                    raise Problem("request_conflict","這個請求代號已有其他內容。")
                return {**public(previous),"replayed":True}
            if rid!=d.request:
                raise Problem("request_conflict","請使用本次預覽的請求代號。")
            if d.state!="READY_FOR_CONFIRMATION" or d.halted.is_set():
                raise Problem("not_ready","這份草稿已不可送出。")
            if self.flow.now()>=d.deadline:
                d.state="EXPIRED"
                return {"state":d.state,"trade_effect":"none"}
            if plan["instance"]!=self.b.instance or plan["epoch"]!=f.account_epoch.get(market,0):
                return self._invalidate(d,"account_changed")
            if plan["name"] not in self.b.tools or not f.writable(market):
                return self._invalidate(d,"orders_disabled")
        def stopped():
            return d.halted.is_set() or bool(cancel and cancel.is_set())
        safe_inputs(preview)
        if self.b.mode=="sdk-live":
            if confirm_simulation:
                raise Problem("wrong_environment","模擬確認不可用於正式交易。")
            if not approval.ask(preview,stopped,d.deadline):
                return f.discard(draft_id,expected_revision)
        elif not confirm_simulation:
            raise Problem("confirmation_required","模擬預覽尚未確認。")
        if stopped():
            return f.discard(draft_id,expected_revision)
        err=f._bind_if_idle(market,ref)
        if err:
            return err
        tool=self.b.tools[plan["name"]]
        stream=self._events(tool.group)
        cursor=stream.seq
        # Repeat the actual eligibility calculation after any wait, not just
        # the presentation. Never silently alter the approved economic fields.
        recheck=deepcopy_plan(d)
        next_step=f.evaluate(recheck)
        if (next_step.get("preview")!=preview or not recheck.plan or recheck.plan["args"]!=plan["args"]
                or recheck.plan["name"]!=plan["name"]):
            return self._invalidate(d,next_step.get("reason","preview_changed"))
        prior_epoch=f.account_epoch.get(market,0)
        record=self._record(rid,market,ref,preview["action"],auth,preview["session"],preview["symbol"])
        if preview.get("replace_after_cancel"):
            record["action"]="cancel"
        if preview.get("order_id"):
            record["original_id"]=preview["order_id"]
        if d.fields.get("original_request_id"):
            record["related_request_id"]=d.fields["original_request_id"]
        start={}
        def still_approved():
            if stopped() or d.state!="READY_FOR_CONFIRMATION":
                raise Problem("cancelled","已取消，未送出。")
            if (f.now()>=d.deadline or prior_epoch!=f.account_epoch.get(market,0)
                    or f.b.selected.get(market)!=ref or f.b.instance!=plan["instance"]
                    or d.revision!=expected_revision or not f.writable(market)):
                raise Problem("preview_changed","預覽已變更，未送出。")

        def check_target(target):
            status=f.sessions.check(market,target["symbol"],
                                    "cancel" if preview.get("cancel_scope")=="listed" else record["action"],
                                    target["session"],target.get("venue") or plan["args"].get("exchange"))
            if (not f.connected() or status["decision"]!="allowed" or
                    status["trade_date"]!=preview["trade_date"] or
                    status["rule_version"]!=preview["rule_version"] or
                    market=="tw" and record["action"]=="create" and not status.get("continuous") and
                    (preview["price"]=="market" or preview["time_in_force"]!="ROD")):
                raise Problem("conditions_changed","時段或交易條件已變更，未送出。")

        def boundary():
            with f.guard:
                still_approved()
            # A slow disk or rule refresh must not queue discard behind dispatch.
            self.log.begin(record)
            try:
                if preview.get("replacement_for"):
                    parent=self._receipt(preview["replacement_for"])
                    if parent.get("replaced_by"):
                        raise Problem("replacement_unavailable","已處理替代單，請查原請求。")
                    parent["replaced_by"]=rid
                    self.log.finish(parent)
                if record["action"] in ("update","reduce","cancel"):
                    oid=preview["order_id"]
                    original=self._lookup(market,ref,oid).get(oid)
                    if not original or normalize(original,market).get("remaining")!=preview["remaining"]:
                        raise Problem("remaining_changed","原單餘量變更，請重新核對。")
                for target in preview.get("targets",[preview]):
                    check_target(target)
                if plan["args"].get("com_id2"):
                    check_target(dict(preview,symbol=plan["args"]["com_id2"]))
                with f.guard:
                    still_approved()
                    d.request=rid
                    d.state="DISPATCHING"
            except Exception:
                record["state"]="NOT_SENT"
                self.log.finish(record)
                raise
        try:
            if preview.get("cancel_scope")=="listed":
                parts=[]
                key="org_seq" if market=="us" else "order_id"
                for index,oid in enumerate(preview["order_ids"]):
                    if index and (stopped() or self.flow.now()>=d.deadline or not f.connected()
                            or not f.writable(market) or self.b.selected.get(market)!=ref):
                        break
                    validate_part=lambda i=index:check_target(preview["targets"][i])
                    value=self.b._invoke(tool,{key:oid},cancel,start,boundary if not index else validate_part,rid)
                    result=normalize(value,market)
                    state="CHANGE_REJECTED" if result.get("operation",{}).get("state")=="Failed" else result.get("state","UNKNOWN")
                    parts.append({"order_id":oid,"state":state})
                    record["parts"]=parts
                    if parts[-1]["state"] not in ("CANCELLED","PARTIAL_CANCELLED"):
                        break
                record.update(parts=parts,state="CANCELLED" if len(parts)==len(preview["order_ids"]) and
                              all(p["state"] in ("CANCELLED","PARTIAL_CANCELLED") for p in parts) else "UNKNOWN")
                value=None
            else:
                value=self.b._invoke(tool,plan["args"],cancel,start,boundary,rid)
        except Exception:
            if d.state=="DISCARDED":
                return {"state":"DISCARDED","trade_effect":"none"}
            if d.state!="DISPATCHING":
                raise
            d.state="UNKNOWN"
            record["reason"]="check_original_do_not_resend"
            return self._finish(record,None,stream,cursor)
        d.state="DISPATCHED"
        outcome=self._finish(record,value,stream,cursor)
        if preview.get("replace_after_cancel"):
            self.log.live[rid]["replacement"]=preview
            outcome["replacement"]="separate_preview_required"
        return outcome

    def _invalidate(self,d,reason):
        with self.flow.guard:
            if d.halted.is_set():
                return {"state":"DISCARDED","trade_effect":"none"}
            d.state="REVIEW_REQUIRED"
            d.plan=None
        return {"state":"REVIEW_REQUIRED","reason":reason,"message":"條件已改變，請重新預覽。",
                "trade_effect":"none"}


def deepcopy_plan(d):
    from .workflows import Draft
    return Draft(uid=d.uid,revision=d.revision,fields=deepcopy(d.fields),deadline=d.deadline)
