"""Shared preflight, isolated clock fixtures and dated trading windows.

Static schedules describe ordinary days, not an ACK. Overrides are supplied by
the local operator, never by a tool argument. All windows are half open.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re
import time
from pathlib import Path


TW = timezone(timedelta(hours=8))
UTC = timezone.utc
RULE_VERSION = "2026-12-30"
# TWSE exchange calendar, including settlement-only days. No extrapolation.
# https://www.twse.com.tw/zh/trading/holiday.html
# https://www.nyse.com/markets/hours-calendars
CLOSED = {
    "tw": {
        2026: "0101 0212 0213 0216 0217 0218 0219 0220 0227 0403 0406 0501 0619 0925 0928 1009 1026 1225",
        2027: "0101 0202 0203 0204 0205 0208 0209 0210 0301 0405 0406 0430 0609 0915 0928 1011 1025 1224 1231",
    },
    "us": {
        2026: "0101 0119 0216 0403 0525 0619 0703 0907 1126 1225",
        2027: "0101 0118 0215 0326 0531 0618 0705 0906 1125 1224",
    },
}
SHORT_US = {"2026-11-27", "2026-12-24", "2027-11-26"}
WINDOWS = {"Common": (510, 810), "Odd": (510, 810),
           "Odd_AfterMarket": (820, 870), "Fixing": (840, 870)}
ACTIONS = ("create", "update", "reduce", "cancel", "cancel_all")
REASONS = {
    "outside_session": "這種委託目前不在收單時段。",
    "holiday": "當地交易日曆顯示休市。",
    "calendar_unavailable": "缺少這個交易日的有效行事曆。",
    "clock_uncertain": "校時未就緒或誤差跨過截止，暫時無法判定。",
    "suspended": "此商品或市場已暫停這個動作。",
    "rules_expired": "這項動作的例外資料已過期，需重新核對。",
    "rules_conflict": "適用的交易規則不一致，請核對本機規則來源。",
    "missing_window": "缺少這個市場或商品的有效時段資料。",
    "unsupported_session": "交易方式與市場不符。",
    "reservation_unsupported": "SuperPy 台股 API 不提供預約委託。",
    "available": "依目前資料，可受理這種委託。仍需核對帳戶及券商回報。",
}


def instant(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("time needs an explicit UTC offset")
    return dt


def trading_day(day, market="tw"):
    holidays = CLOSED.get(market, {}).get(day.year)
    if holidays is None:
        return None
    return day.weekday() < 5 and day.strftime("%m%d") not in holidays.split()


def new_york(when):
    # US rules applicable to the bounded calendar above, including Windows
    # systems without an installed IANA database. Compare the transitions in UTC.
    utc = when.astimezone(UTC)
    march = datetime(utc.year, 3, 8, 7, tzinfo=UTC)
    nov = datetime(utc.year, 11, 1, 6, tzinfo=UTC)
    start = march + timedelta(days=(6 - march.weekday()) % 7)
    end = nov + timedelta(days=(6 - nov.weekday()) % 7)
    return utc.astimezone(timezone(timedelta(hours=-4 if start <= utc < end else -5)))


class Sessions:
    def __init__(self, bridge):
        self.bridge = bridge
        self.offline = bridge.mode == "offline"
        self.fixed = instant(bridge.config.offline_at) if bridge.config.offline_at else None
        if self.fixed and not self.offline:
            raise ValueError("only offline simulations can set the clock")
        self.path = Path(bridge.config.market_rules) if bridge.config.market_rules else None
        self.signature = None
        self.rules = []
        self.version = RULE_VERSION
        self.invalid = False
        self._reload()

    def _reload(self):
        if not self.path:
            return
        try:
            stat = self.path.stat()
            key = (stat.st_mtime_ns, stat.st_size)
            if key == self.signature:
                return
            if stat.st_size > 2_000_000:
                raise ValueError()
            payload=self.path.read_bytes()
            bundle = json.loads(payload.decode("utf-8-sig"))
            version = bundle["version"]
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,48}", version):
                raise ValueError()
            rules = bundle["rules"]
            if not isinstance(rules, list):
                raise ValueError()
            for row in rules:
                if not isinstance(row, dict) or row["market"] not in ("tw","us","fut","ovfut"):
                    raise ValueError()
                if set(row) - {"market","symbol","session","actions","trade_date","start","end",
                               "expires","suspended","lot_size","source","tick","limit_down","limit_up",
                               "observed_at","venue","closing_price"}:
                    raise ValueError()
                if date.fromisoformat(row["trade_date"]).isoformat()!=row["trade_date"]:
                    raise ValueError()
                if not isinstance(row["source"], str) or not row["source"].strip():
                    raise ValueError()
                if not isinstance(row.get("actions", []), list) or set(row.get("actions", []))-set(ACTIONS):
                    raise ValueError()
                if "actions" in row and not row["actions"]:
                    raise ValueError()
                if type(row.get("suspended",False)) is not bool:
                    raise ValueError()
                for k in ("session","symbol","venue"):
                    if k in row and (not isinstance(row[k],str) or not row[k]):
                        raise ValueError()
                if "lot_size" in row and (type(row["lot_size"]) is not int or row["lot_size"] < 1):
                    raise ValueError()
                for k in ("tick","limit_down","limit_up","closing_price"):
                    if k in row and not (type(row[k]) in (float,int) and 0 < row[k] < 1e15):
                        raise ValueError()
                if "observed_at" in row:
                    instant(row["observed_at"])
                start,end=instant(row["start"]),instant(row["end"])
                if start >= end or instant(row["expires"])<=start:
                    raise ValueError()
                if row["market"] in ("tw","us"):
                    local=start.astimezone(TW) if row["market"]=="tw" else new_york(start)
                    if local.date().isoformat()!=row["trade_date"]:
                        raise ValueError()
            self.rules, self.version, self.signature = rules, version+"-"+hashlib.sha256(payload).hexdigest()[:12], key
            self.invalid = False
        except (OSError,ValueError,TypeError,KeyError,OverflowError,RecursionError):
            # A broken replacement cannot silently restore the ordinary schedule.
            self.invalid, self.signature = True, None

    def observation(self, market):
        if self.offline:
            # Each market has its own open-session fixture until --offline-at
            # supplies one absolute instant for the whole scenario.
            default = "2026-01-02T10:00:00" + ("-05:00" if market == "us" else "+08:00")
            return self.fixed or instant(default), "fixture", 0.
        status = self.bridge.clock.status()
        now = instant(status["utc"])
        state = status["state"]
        if state in ("synced","holdover"):
            return now, state, float(status.get("uncertainty_seconds", 1))
        return now, state, None

    def matching(self, market, symbol, action, session, now, venue=None, tolerance=timedelta()):
        self._reload()
        rows = [r for r in self.rules if r["market"] == market and
                r.get("symbol",symbol) == symbol and r.get("session",session) == session and
                r.get("venue",venue) == venue and action in r.get("actions", ACTIONS) and
                (r["trade_date"] == now.date().isoformat() or
                 instant(r["start"]) <= now+tolerance and now-tolerance < instant(r["end"]))]
        return rows

    def check(self, market="tw", symbol=None, action="create", session=None, venue=None, reservation=False):
        if self.bridge.config.trace and self.bridge.mode=="offline":
            start=time.perf_counter_ns()
            try:
                return self._check(market,symbol,action,session,venue,reservation)
            finally:
                self.bridge.module.rules_ns+=time.perf_counter_ns()-start
        return self._check(market,symbol,action,session,venue,reservation)

    def _check(self,market,symbol,action,session,venue,reservation):
        now, basis, uncertainty = self.observation(market)
        local = new_york(now) if market=="us" else now.astimezone(TW)
        day = local.date()
        session = session or {"tw":"Common","us":"Regular","fut":"Night" if local.hour>=15 or local.hour<5 else "Day",
                              "ovfut":"Regular"}[market]
        tolerance = timedelta(seconds=uncertainty or 0)
        rows = self.matching(market, symbol, action, session, local, venue, tolerance)
        info = {"market":market, "session":session, "action":action, "symbol":symbol,
                "as_of":local.isoformat(timespec="milliseconds"), "trade_date":str(day),
                "time_basis":basis, "uncertainty_seconds":uncertainty,
                "rule_version":self.version, "reservation_supported":False if market=="tw" else None,
                "source":"fixture" if self.offline else "calendar", "matching":None,
                "account_checked":False}
        def result(reason):
            state = ("allowed" if reason=="available" else "unknown" if reason in
                     ("calendar_unavailable","missing_window","clock_uncertain","rules_conflict","rules_expired")
                     else "blocked")
            text = REASONS[reason]
            if reason=="clock_uncertain" and basis=="idle" and not self.offline:
                info["next_tool"]={"name":"sp_market_clock","arguments":{"start_sync":True}}
                text = "尚未校時。可先啟動公開時間源校時，完成後重查原時段或草稿，無須登入券商。"
            if market=="tw" and action=="create" and reason in ("outside_session","holiday"):
                text += REASONS["reservation_unsupported"]
            return dict(info, decision=state, reason=reason, message=text)
        if market=="tw" and reservation:
            return result("reservation_unsupported")
        if reservation:
            return result("missing_window")
        if self.invalid:
            return result("rules_conflict")
        if rows:
            info["valid_until"]=min(instant(r["expires"]) for r in rows).isoformat()
        if any(instant(r["expires"]) <= now+tolerance for r in rows):
            return result("rules_expired")
        for row in rows:
            if row.get("suspended"):
                lo,hi=instant(row["start"]),instant(row["end"])
                if lo<=now+tolerance and now-tolerance<hi:
                    info["source"]="local_rules"
                    if uncertainty is None or now-tolerance<lo or now+tolerance>=hi:
                        return result("clock_uncertain")
                    return result("suspended")
        midnight = local.replace(hour=0,minute=0,second=0,microsecond=0)
        windows = []
        if market == "tw":
            if session not in WINDOWS:
                return result("unsupported_session")
            if trading_day(day) is None:
                return result("calendar_unavailable")
            if not trading_day(day):
                return result("holiday" if uncertainty is not None else "clock_uncertain")
            a,b = WINDOWS[session]
            # The TWSE moved the odd-lot opening on 2026-12-07.
            old_odd=session=="Odd" and day<date(2026,12,7)
            if old_odd:
                a=540
            windows = [(midnight + timedelta(minutes=a), midnight + timedelta(minutes=b))]
            # Explicit exchange exceptions may extend only a named security.
            for row in rows:
                if (session=="Common" and row.get("symbol") and row.get("session")==session
                        and not row.get("suspended") and a==510
                        and midnight+timedelta(minutes=811)<instant(row["end"])<=midnight+timedelta(minutes=813)):
                    windows.append((midnight+timedelta(minutes=811),instant(row["end"])))
            info["matching"] = (session in ("Common","Odd") and
                                midnight+timedelta(minutes=550 if old_odd else 540) <= local < windows[0][1])
            info["continuous"]=bool(session=="Common" and uncertainty is not None and
                midnight+timedelta(minutes=540)<=local-timedelta(seconds=uncertainty) and
                local+timedelta(seconds=uncertainty)<midnight+timedelta(minutes=805))
        elif market == "us":
            if trading_day(day,"us") is None:
                return result("calendar_unavailable")
            if not trading_day(day,"us"):
                return result("holiday" if uncertainty is not None else "clock_uncertain")
            if session != "Regular" and not rows:
                return result("missing_window")
            if session=="Regular":
                close = 13 if str(day) in SHORT_US else 16
                windows = [(midnight+timedelta(minutes=570), midnight+timedelta(hours=close))]
                info["matching"] = windows[0][0] <= local < windows[0][1]
        elif self.offline and not rows:
            if market=="fut":
                if session not in ("Day","Night"):
                    return result("unsupported_session")
                night = session=="Night"
                start = midnight - timedelta(days=int(night and local.hour<5))
                if not trading_day(start.date()):
                    return result("holiday" if trading_day(start.date()) is False else "calendar_unavailable")
                if night:
                    windows = [(start+timedelta(hours=15), start+timedelta(days=1,hours=5))]
                    next_day = next((start.date()+timedelta(days=i) for i in range(1,17)
                                     if trading_day(start.date()+timedelta(days=i))), None)
                    if next_day is None:
                        return result("calendar_unavailable")
                    info["trade_date"] = str(next_day)
                else:
                    windows = [(start+timedelta(minutes=525), start+timedelta(minutes=825))]
            else:
                # A fabricated 24-hour opening, not a venue's trading calendar.
                windows = [(midnight,midnight+timedelta(days=1))]
        active = [r for r in rows if not r.get("suspended")]
        if active:
            if len({r["trade_date"] for r in active}) != 1:
                return result("rules_conflict")
            info["trade_date"] = active[0]["trade_date"]
            info["source"] = "local_rules"
            spans = [(instant(r["start"]),instant(r["end"])) for r in active]
            for (a,b),(c,d) in zip(sorted(set(spans)),sorted(set(spans))[1:]):
                if c<b:
                    return result("rules_conflict")
            if windows:
                spans = [(max(a,c),min(b,d)) for a,b in windows for c,d in spans if max(a,c)<min(b,d)]
                if not spans:
                    return result("rules_conflict")
            windows = spans
        if not windows:
            return result("missing_window")
        info["windows"] = [{"start":a.isoformat(),"end":b.isoformat()} for a,b in windows]
        if uncertainty is None:
            info.update(provisional=True,indicative_window=any(a<=now<b for a,b in windows))
            return result("clock_uncertain")
        if not any(a <= now+tolerance and now-tolerance < b for a,b in windows):
            return result("outside_session")
        if not any(a <= now-tolerance and now+tolerance < b for a,b in windows):
            return result("clock_uncertain")
        info["valid_until"]=min([b for a,b in windows if a<=now<b]+[instant(r["expires"]) for r in rows]).isoformat()
        return result("available")

    def status(self, **args):
        market = args.get("market","tw")
        if market == "tw" and not args.get("session"):
            options = [self.check(**{**args,"session":s}) for s in WINDOWS]
            choice = next((v for v in options if v["decision"]=="allowed"),
                          next((v for v in options if v["decision"]=="unknown"),options[0]))
            return dict(choice, sessions={v["session"]:{k:v.get(k) for k in
                        ("decision","reason","matching","windows")} for v in options})
        return self.check(**args)
