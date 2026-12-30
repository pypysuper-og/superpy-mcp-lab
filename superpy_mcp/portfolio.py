"""Account-scoped report collection. Keep rows, errors and currencies separate."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
import re

from .diagnostics import Report
from .registry import Problem

REPORTS = {"tw":"Account.Inventory","us":"SubAccount.StockPositionReport",
           "fut":"FutAccount.PositionSum","ovfut":"OvfutAccount.PositionSum"}


def text(value):
    s = "" if value is None else str(value).strip()
    return "" if s.lower() in ("none","nan","nat","<na>") else s


def amount(v):
    try:
        raw = text(v)
        if not re.fullmatch(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?",raw):
            return None
        d = Decimal(raw.replace(",",""))
        if abs(d) >= 2**53:
            return None
        return int(d) if d==int(d) else str(d)
    except (InvalidOperation,ValueError,OverflowError):
        return None


def records(result):
    if hasattr(result,"to_dict") and hasattr(result,"columns"):
        result = result.to_dict("records")
    if not isinstance(result,list) or any(not isinstance(r,dict) for r in result):
        raise ValueError("missing report")
    return result


def position(m, r):
    if m=="tw":
        # Explicit D rows take RQTY exclusively. The simple offline ledger
        # uses 'quantity' and never has a STOCK field.
        simple = "STOCK" not in r and "quantity" in r
        item = {"symbol":text(r.get("symbol") if simple else r.get("STOCK")),
                "category":text(r.get("OTYPE","0" if simple else "")),
                "quantity":amount(r.get("quantity") if simple else r.get("RQTY")),
                "source_field":"quantity" if simple else "RQTY",
                "previous_quantity":amount(r.get("QTY")),"unit":"share",
                "currency":text(r.get("CURRENCY")) or None,"sellable":None}
    elif m=="us":
        item = {"symbol":text(r.get("symbol")),"category":"equity",
                "quantity":amount(r.get("Qty",r.get("quantity"))),"unit":"share",
                "currency":text(r.get("currency")) or None,
                "venue":text(r.get("market")) or None,
                "settle_currency":text(r.get("settle_currency")) or None,"sellable":None}
    else:
        item = {"symbol":text(r.get("ComID",r.get("symbol"))),"category":text(r.get("ComType","future")),
                "quantity":amount(r.get("OTQty",r.get("quantity"))),"unit":"contract",
                "currency":text(r.get("Currency")) or None, "side":text(r.get("BS")),
                "contract_month":text(r.get("ComYM")), "cp":text(r.get("CP")),
                "strike":text(r.get("StrikePrice",r.get("Strike")))}
    if not item["symbol"] or item["quantity"] is None:
        raise ValueError("incomplete report")
    return item


def day(value):
    s = text(value).replace("/","-")
    try:
        return date.fromisoformat(s).isoformat()
    except ValueError:
        return None


def settlements(rows, mode, target):
    items = []
    for row in rows:
        for n in ("1","2","3"):
            stamp = day(row.get("CDate"+n))
            if not stamp and not text(row.get("CSRPAMT"+n)):
                continue
            if not stamp:
                raise ValueError("missing settlement date")
            if target and stamp!=target:
                continue
            mark = text(row.get("SettleMark"+n))
            value = amount(row.get("CSRPAMT"+n))
            pending_zero = mode.endswith("1") and n=="3" and mark!="Y" and value==0
            if value is None or not text(row.get("CURRENCY")):
                raise ValueError("incomplete settlement")
            items.append({"settlement_date":stamp,"trade_date":day(row.get("DealDate"+n)),
                          "currency":text(row.get("CURRENCY")),
                          "state":"final" if mark=="Y" else "pending" if pending_zero else
                                  "provisional" if mark=="N" else "unknown",
                          "net_receivable":None if pending_zero else value,"source_value":value,
                          "mode":mode,"marker":mark})
    return items


def collect(flow, *, market=None, account_ref=None, scope="market", symbol=None,
            settlement=False, mode="SS", settlement_date=None):
    b = flow.b
    if settlement_date and not day(settlement_date):
        raise Problem("invalid_date","交割日應為西元年月日。")
    if settlement:
        market="tw"
    if scope=="all" and (market or account_ref):
        raise Problem("conflict","指定市場或帳戶時請勿同時要求所有市場。")
    if not market and scope!="all":
        market = "tw" if "tw" in flow.markets else flow.markets[0]
    report = flow.accounts(market)
    if report["state"]!="READY":
        return report
    candidates = report["accounts"]
    if account_ref:
        candidates = [c for c in candidates if c["account_ref"]==account_ref]
    if not candidates:
        raise Problem("no_account","在目前授權範圍找不到可用帳戶。")
    if len(candidates)>64:
        raise Problem("narrow_scope","這次帳戶過多，請縮小市場或帳戶範圍。")
    original = dict(b.selected)
    candidates.sort(key=lambda c:not c["selected"])
    results,gaps = [],[]
    before = b._stamp()["received_at"]
    seen = set()
    try:
        for account in candidates:
            ref, m = account["account_ref"],account["market"]
            source = "Account.SettleAmt" if settlement else REPORTS[m]
            row = {"market":m,"account_ref":ref,"label":account["label"],"source":source}
            name = "sp_"+source.replace(".","_")
            error = None
            if name not in b.tools or not account["selectable"]:
                error="profile_disabled"
            elif m in original and original[m] is None:
                error="unverified_selection"
            elif not flow.connected():
                error="disconnected"
            else:
                failure = flow._bind_if_idle(m,ref)
                if failure:
                    error=failure["reason"]
            if not error:
                try:
                    args = {"FType":mode} if settlement else ({"FType":"D"} if m=="tw" else {})
                    method = b._slot(b.tools[name],args)
                    notice=Report([b.aliases.get(ref)])
                    with b._capture(notice):
                        raw = method(**args)
                    if notice.first_error or raw is None:
                        raise ValueError("no report")
                    data = records(raw)
                    if settlement:
                        items=settlements(data,mode,day(settlement_date))
                        if (data and not items) or (settlement_date and not items):
                            error="date_not_covered"
                    else:
                        items=[]
                        for r in data:
                            item=position(m,r)
                            if symbol and item["symbol"]!=symbol:
                                continue
                            # A broker-provided identity is needed before removing duplicates.
                            if m=="tw" and all(text(r.get(k)) for k in ("TDATE","TERMSEQNO","SEQ")):
                                key=(m,ref,item["symbol"],item["category"],item["currency"],
                                     *(text(r[k]) for k in ("TDATE","TERMSEQNO","SEQ")))
                                if key in seen:
                                    error="duplicate_identity"
                                    break
                                seen.add(key)
                            items.append(item)
                    if not error:
                        results.append(dict(row,as_of=b._stamp()["received_at"],
                                            state="rows" if items else "empty",items=items))
                except Exception:
                    error="report_unavailable"
            if error:
                gaps.append(dict(row,reason=error))
    finally:
        for m,ref in original.items():
            if ref is not None and b.selected.get(m)!=ref:
                failure=flow._bind_if_idle(m,ref)
                if failure:
                    gaps.append({"market":m,"account_ref":ref,"reason":"restore_failed"})
    totals=defaultdict(int)
    if not settlement:
        for r in results:
            for item in r["items"]:
                if r["market"]=="tw" and item["currency"] and item["category"] and type(item["quantity"]) is int:
                    totals[(item["symbol"],item["category"],item["currency"])]+=item["quantity"]
    return {"state":("PARTIAL" if results else "NEEDS_DATA") if gaps else "READY",
            "scope":{"markets":sorted({c["market"] for c in candidates}),
                     "requested":len(candidates),"covered":len(results),"symbol":symbol,
                     "settlement_date":day(settlement_date) if settlement else None},
            "started_at":before,"as_of":b._stamp()["received_at"],"accounts":results,"gaps":gaps,
            "selected_after":dict(b.selected),"complete":not gaps,
            "totals_scope":"covered_only",
            "totals":[{"market":"tw","symbol":k[0],"category":k[1],"currency":k[2],"unit":"share",
                       "quantity":v} for k,v in totals.items()],
            "funds":{"bank_balance":None,"buying_power":None,"reason":"not_in_this_report"},
            "note":("應收為正、應付為負。試算與暫列零元均非銀行餘額或購買力。"
                    if settlement else "只合計可比較的台股明細。持有量不代表可賣量。")}
