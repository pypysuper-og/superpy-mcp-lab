"""Per-venue order contracts. No parameter inheritance across unrelated markets."""
from __future__ import annotations

import re

from .sessions import TW
from .workflows import need, options, price_value, stop, missing

COMMON={"market","action","side","quantity","price","symbol","account_ref","session","reservation"}
EXTRA={"us":{"currency"},
       "fut":{"time_in_force","position_effect","price_type"},
       "ovfut":{"time_in_force","position_effect","daytrade","price_type","stop_price","contract","second_leg"}}


def _leg(value, field, second=False):
    if not value:
        return need(field,"請指定交易所、商品、合約年月及期貨或選擇權類型。")
    required=("com_id","com_ym","cp","side") if second else ("exchange","com_id","com_ym","cp")
    if any(not value.get(k) for k in required):
        return need(field,"請補齊第二腿的合約、月份、方向及類型。" if second else
                    "這份合約還缺交易所、商品、月份或類型。")
    if not re.fullmatch(r"\d{4}(?:0[1-9]|1[0-2])",value["com_ym"]):
        return need(field,"請確認合約年月，例如 202703。")
    if value["cp"]!="Futures" and value.get("strike_price",0)<=0:
        return need(field,"請指定這一腿的選擇權履約價。")
    if value["cp"]=="Futures" and "strike_price" in value:
        return stop("strike_not_applicable","期貨腿不能有履約價。")
    return None


def prepare(flow,d,m):
    f=d.fields
    if f.keys() - COMMON - EXTRA[m]:
        return stop("incompatible_fields","這個市場不支援其中一項欄位，沒有自動忽略。")
    symbol,session=f.get("symbol"),f.get("session")
    now=flow.sessions.observation(m)[0].astimezone(TW)
    if m=="fut":
        if not symbol or re.search(r"(?:R[12]|近月|連續|主連)$",symbol,re.I):
            return need("symbol","請確認可交易的到期合約，不能直接用連續行情代碼。")
        if not re.search(r"20\d{2}(?:0[1-9]|1[0-2])",symbol) and not any(
                r.get("symbol")==symbol and r["market"]==m for r in flow.sessions.rules):
            return need("symbol","請指定能核對到期月份的完整合約代號。")
        ym=re.search(r"20\d{2}(?:0[1-9]|1[0-2])",symbol)
        if ym and ym.group()<now.strftime("%Y%m"):
            return stop("expired_contract","這個合約月份已過。")
        session=session or ("Night" if now.hour>=15 or now.hour<5 else "Day")
    if m=="ovfut":
        leg=f.get("contract") or {}
        error=_leg(leg,"contract")
        if error:
            return error
        if symbol and symbol!=leg["com_id"]:
            return stop("symbol_mismatch","商品代號和第一腿不一致。")
        if leg.get("side") and f.get("side") and leg["side"]!=f["side"]:
            return stop("side_mismatch","第一腿與指定方向不一致。")
        other=f.get("second_leg")
        if "second_leg" in f:
            error=_leg(other,"second_leg",True)
            if error:
                return error
            if (other.get("exchange",leg["exchange"])!=leg["exchange"] or
                    (leg["cp"]=="Futures")!=(other["cp"]=="Futures")):
                return stop("incompatible_legs","兩腿必須同交易所，且不得混用期貨與選擇權。")
        if any(t and t["com_ym"]<now.strftime("%Y%m") for t in (leg,other)):
            return stop("expired_contract","合約月份已過。")
        symbol=leg["com_id"]
    status=flow.sessions.check(m,symbol,session=session,venue=f.get("contract",{}).get("exchange"),
                               reservation=f.get("reservation",False))
    if status["decision"]!="allowed":
        return flow._market_error(status)
    if m=="ovfut" and other:
        second=flow.sessions.check(m,other["com_id"],session=session,venue=leg["exchange"])
        if second["decision"]!="allowed":
            return flow._market_error(second)
        if second["trade_date"]!=status["trade_date"]:
            return missing("trade_date_conflict","兩腿交易日不一致。")
    if not symbol:
        return need("symbol","要交易哪一個代號？")
    if m=="us" and not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,23}",symbol):
        return need("symbol","請確認美股代號。")
    side=f.get("side") or f.get("contract",{}).get("side")
    if not side:
        return need("side","要買進還是賣出？",options([("buy","買進"),("sell","賣出")]))
    qty=f.get("quantity",{})
    if qty.get("unit")!=("share" if m=="us" else "contract"):
        return need("quantity","要交易幾股？" if m=="us" else "要交易幾口？")
    acc,error=flow._account_choice(m,f)
    if error:
        return error
    price=price_value(f.get("price"))
    kind=f.get("price_type")
    native={"action":side.title(),"qty":qty["value"]}
    facts={"side":side,"quantity":qty,"price":price}
    if m=="us":
        if not f.get("currency"):
            return need("currency","想用台幣還是外幣交割？",options([("TWD","台幣"),("MUT","外幣")]))
        if type(price) not in (float,int) or price<=0:
            return need("price","美股請指定美元數值限價。")
        native.update(symbol=symbol,price=price,currency=f["currency"])
        facts.update(currency=f["currency"],price_currency="USD")
    else:
        effect=f.get("position_effect")
        if not effect:
            return need("position_effect","這筆要新倉、平倉，或由券商自動判別？",
                        options([("New","新倉"),("Close","平倉"),("Auto","自動")]))
        if effect=="DayTrade" and (m=="ovfut" or status["session"]!="Day"):
            return stop("daytrade_invalid","此市場或時段不能使用該當沖倉別。")
        tif=f.get("time_in_force","ROD")
        native.update(time_in_force=tif,position_effect=effect)
        facts.update(time_in_force=tif,position_effect=effect,
                     defaults=[] if "time_in_force" in f else ["time_in_force"])
        if m=="fut":
            if kind not in (None,"LMT","MKT","RangeMarket"):
                return stop("unsupported_price","目前 SDK 國內期選不支援此價格種類。")
            if price=="market" and kind not in (None,"MKT"):
                return stop("price_conflict","指定的價格與種類衝突。")
            mode=kind or ("MKT" if price=="market" else "LMT")
            if mode!="LMT":
                if price not in (None,"market"):
                    return stop("price_conflict","市價類型不能同時指定數值限價。")
                if tif=="ROD":
                    return need("time_in_force","市價類型請選 IOC 或 FOK。",options([("IOC","IOC"),("FOK","FOK")]))
                price=mode
            elif type(price) not in (float,int):
                return need("price","請指定期選限價。")
            native.update(price=price,symbol=symbol)
            facts.update(price=price,price_type=mode)
        else:
            if price=="market" and kind not in (None,"MKT"):
                return stop("price_conflict","指定的價格與種類衝突。")
            mode=kind or ("MKT" if price=="market" else "LMT")
            if mode not in ("MKT","LMT","StopLossMarket","StopLossLimit"):
                return stop("unsupported_price","此種價格類型不適用海外期貨。")
            if mode in ("MKT","StopLossMarket"):
                if price not in (None,"market"):
                    return stop("price_conflict","請勿同時指定市價與限價。")
                native["price"]=0
                facts["price"]="market"
            elif type(price) not in (float,int):
                return need("price","請指定合約限價。")
            else:
                native["price"]=price
            if mode.startswith("StopLoss"):
                if f.get("stop_price",0)<=0:
                    return need("stop_price","請指定觸發價。")
                native["stop_price"]=facts["stop_price"]=f["stop_price"]
            elif "stop_price" in f:
                return stop("stop_not_applicable","一般委託不接受觸發價。")
            native.update(exchange=leg["exchange"],price_type=mode,daytrade=f.get("daytrade",False))
            facts.update(contract=leg,price_type=mode,daytrade=native["daytrade"])
            if "daytrade" not in f:
                facts["defaults"].append("daytrade")
            for suffix,item in (("",leg),("2",other)):
                if item:
                    for k in ("com_id","cp","com_ym","strike_price"):
                        if k in item:
                            native[k+suffix]=item[k]
            if other:
                native["action2"]=other["side"].title()
                facts["second_leg"]=other
    return flow.ready(d,acc,status,"create_order",native,facts)
