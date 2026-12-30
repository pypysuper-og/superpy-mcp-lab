"""One owner and one SDK call lane. Callback readers run independently."""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import datetime, timezone
import importlib
import importlib.metadata
import os
from pathlib import Path
import threading
import time

from .diagnostics import Report, TableOutput
from .offline import Offline
from .registry import ACCOUNT, TRADING, ENUM_FIELDS, INVENTORY, LOGIN, QUOTES, Problem, build, connection_defaults, validate
from .transport import Results, Streams, token, freeze


# Overseas futures can use a futures account. These are labels from 2.1.5
# show_account, not an alternative broker entitlement system.
ACCOUNT_MARKETS = {"證券": {"tw"}, "期貨": {"fut", "ovfut"}, "外期": {"ovfut"},
                   "複委託": {"us"}}


@dataclass(frozen=True)
class Settings:
    backend: str | None = None
    markets: tuple = ("tw", "us", "fut", "ovfut")
    profile: str = "all"
    readonly: bool = False
    scenario: str = "normal"
    ticks: int = 1
    buffer: int = 2048
    inline: int = 32000
    analytics: bool = False
    exports: Path | None = None
    test_orders: bool = False
    trace: bool = False
    login_tail_ms: int = 80
    live_orders: bool = False
    login_source: str | None = None
    offline_at: str | None = None
    market_rules: Path | None = None
    state_dir: Path | None = None

    def __post_init__(self):
        backend, source = connection_defaults(self.backend, self.login_source, live_orders=self.live_orders)
        if backend != "offline" and (self.scenario != "normal" or self.ticks != 1 or self.offline_at is not None):
            raise ValueError("synthetic data options require the offline backend")
        object.__setattr__(self, "backend", backend)
        object.__setattr__(self, "login_source", source)


def load_kgi():
    try:
        if importlib.metadata.version("kgisuperpy") != "2.1.5":
            raise Problem("sdk_version", "此版只綁定 kgisuperpy 2.1.5。")
        return importlib.import_module("kgisuperpy")
    except ImportError as exc:
        raise Problem("sdk_missing", "請使用已備妥 kgisuperpy 2.1.5 的 Python 環境。") from exc


class Bridge:
    def __init__(self, settings: Settings, console=None):
        self.config = settings
        self.mode = settings.backend
        self.console = console
        self.tools = build(settings.backend, settings.markets, settings.profile,
                           settings.readonly, settings.analytics, bool(settings.exports),
                           settings.test_orders, settings.live_orders, settings.login_source)
        self.windows_login = None
        self._active_identity = self._active_value = None
        if settings.login_source == "windows":
            from .windows_login import WindowsLogin
            self.windows_login = WindowsLogin(
                self.mode, can_order=any(t.source == "order" for t in self.tools.values()))
        self.descriptions = [t.describe(self.mode) for t in self.tools.values()]
        self.lock = threading.Lock()
        self.clock = None
        if self.mode != "offline":
            from .market_clock import MarketClock
            self.clock = MarketClock()
        self.streams = Streams(settings.buffer, stamp=self._stamp if self.clock else None)
        self.results = Results(settings.inline)
        self.module = Offline(settings.scenario, settings.ticks) if self.mode == "offline" else None
        self.api = None
        self.instance = None
        self.trade_ready = False
        self.selected = {}
        self.aliases = {}
        self.closed = False
        from .workflows import Workflows
        self.flow = Workflows(self)

    def _stamp(self):
        if self.clock is not None:
            return self.clock.stamp()
        return {"received_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "time_basis": "computer"}

    def _stop_clock(self):
        if self.clock is not None:
            from .market_clock import MarketClock
            self.clock.close()
            self.clock = MarketClock()

    def _reset(self, *, keep=()):
        self.flow.reset(keep=keep)
        self._active_identity = self._active_value = None
        self.instance = None
        self.trade_ready = False
        self.selected.clear()
        self.aliases.clear()
        self.streams.close(keep=keep)
        self.results.clear()

    def close(self):
        # EOF is not a request to place, cancel, reconcile or retry anything.
        with self.lock:
            self.closed = True
            self._stop_clock()
            self._reset()
            self.api = None

    def _capture(self, report, tail=0):
        if self.console is None:
            return contextlib.nullcontext()
        return self.console.capture(report, tail)

    def _login(self, tool, parameters, cancel):
        relogin = tool.sdk == "login"
        if relogin and self.api is None:
            raise Problem("no_instance", "請先使用 sp_kgi_login 建立實例。")
        if not relogin and self.api is not None:
            if self.windows_login and self.trade_ready and self._active_value is not None and not parameters.get("prompt"):
                return {"value": dict(self._active_value), "reused": True}
            if self.windows_login and not self.trade_ready:
                raise Problem("trade_unavailable", "交易介面未就緒。請核對診斷，使用者要求重試時用 sp_login 重新登入。")
            raise Problem("instance_exists", "目前已有實例，請用 sp_login 重新登入或先登出。")
        # Only the local launcher selects a backend. Tools cannot change it
        # or supply a username/password. Never fall back to a different store.
        args = {"simulation": self.mode != "sdk-live"}
        if self.windows_login:
            return self._windows_sign_in(relogin, parameters.get("prompt", False), args, cancel)
        if self.mode != "offline":
            live = self.mode == "sdk-live"
            prefix = "SUPERPY_MCP_LIVE_" if live else "SUPERPY_MCP_TEST_"
            user = os.environ.get(prefix + "ID", "")
            password = os.environ.get(prefix + "PASSWORD", "")
            if not (user.strip() and password.strip()):
                if live:
                    raise Problem("live_credentials_missing", "本機未提供正式登入資料，未連線。請勿將帳密貼在對話中。")
                raise Problem("test_credentials_missing", "未設定獨立的券商測試帳密。禁止使用正式帳密。")
            args.update(person_id=user, person_pwd=password)
        return self._authenticate(relogin, args)

    def _windows_sign_in(self, relogin, force, args, cancel):
        from .windows_login import require_active
        source = self.windows_login
        entry = source.acquire(cancel, force=force)
        try:
            if relogin and self._active_identity != entry.identity:
                raise Problem("identity_mismatch", "要更換登入身分，請先登出，再要求重新輸入。未送出登入要求。")
            require_active(cancel)
            args.update(person_id=entry.identity, person_pwd=entry.password)
            source.prompt_next = True
            try:
                result = self._authenticate(relogin, args, cancel)
            except Problem as exc:
                exc.extra["next_step"] = "未儲存新資料。請使用者確認原因，待本人要求後才重新開啟登入視窗。"
                raise
            self._active_identity = entry.identity
            self._active_value = dict(result["value"])
            result["reused"] = False
            result["credential_status"] = state = source.finish(entry, result, cancel)
            if state == "save_failed":
                result["notice"] = "登入成功，但 Windows 未能儲存本次登入資料。下次可重新輸入。"
            elif state == "not_saved_unconfirmed":
                result["notice"] = "登入或憑證驗證未完整確認，未儲存本次登入資料。"
            if not result["value"]["trade_interface"]:
                result["notice"] = "交易介面未就緒，帳務與委託功能暫時無法使用。請核對診斷，使用者要求重試時用 sp_login 重新登入。"
            return result
        finally:
            args.clear()
            entry.clear()

    def _authenticate(self, relogin, args, cancel=None):
        report = Report(args.values())
        previous = self.api
        # SuperPy 2.1.5 preserves the quote objects on same-identity relogin.
        # Retain only slots still owned by the exact same native objects.
        old_slots = {}
        if relogin:
            old_slots = {g: vars(previous)[g] for g in QUOTES if g in vars(previous)}
            old_slots[""] = vars(previous).get("_saved_callback", vars(previous).get("disconnect"))
        self.api = None
        self._reset(keep=old_slots)
        try:
            with self._capture(report, self.config.login_tail_ms):
                if self.module is None:
                    self.module = load_kgi()
                if cancel is not None and cancel.is_set():
                    raise Problem("login_cancelled", "已取消登入要求，未連線券商。")
                if relogin:
                    previous.login(**args)
                    current = previous
                else:
                    current = self.module.login(**args)
        except Problem as exc:
            self.streams.close()
            raise Problem(exc.code, exc.message, diagnostics=report.public()) from exc
        except Exception as exc:
            self.streams.close()
            report.feed(str(exc), "exception")
            raise Problem("login_exception", "登入未完成。", exception=type(exc).__name__,
                          diagnostics=report.public()) from exc
        # 2.1.5 prints several failure paths and returns a partially populated
        # Python object. Inspect only existing local attributes. Never invoke
        # show_account(), login_info() or a broker query to decide this.
        local = vars(current) if hasattr(current, "__dict__") else {}
        for key, old in old_slots.items():
            now = local.get(key) if key else local.get("_saved_callback", local.get("disconnect"))
            if old is None or old is not now:
                self.streams.close(key)
        self.flow.data.reset({key for key,old in old_slots.items() if old is not None and local.get(key) is old})
        capabilities = sorted(k for k in ("show_account", "login_info", "set_disconnect_cb",
            "set_Account", "set_FutAccount", "set_OvfutAccount", "set_SubAccount", "Data",
            "USData", "MSMP", "USMSMP", "Quote", "SWQuote", "USQuote", "FutQuote", "backtest")
            if local.get(k) is not None)
        has_trade = callable(local.get("show_account")) and callable(local.get("login_info"))
        has_data = bool(set(capabilities) & {"Data", "USData", "Quote", "FutQuote", "MSMP", "USMSMP"})
        problem = report.first_error
        # _relogin_trade leaves the old method attributes in place even on
        # failure. Observe its existing flag without invoking any SDK operation.
        native = local.get("_ObjOrder")
        flags = vars(native) if hasattr(native, "__dict__") else {}
        has_trade = has_trade and not report.trade_failed and flags.get("FIsLogon", True) in (True, 1)
        if not has_trade:
            capabilities = [k for k in capabilities if k not in
                            {"show_account", "login_info", "set_disconnect_cb"} and not k.startswith("set_")]
        if not has_trade and not has_data:
            self.streams.close()
            raise Problem("login_failed", (problem or {}).get("message", "未看到可用的登入介面，原因未明。"),
                          diagnostics=report.public(), available=capabilities)
        self.api = current
        self.trade_ready = has_trade
        self.instance = token("session")
        partial = bool(problem) or not has_trade or not has_data
        return {"value": {"status": "partial" if partial else "ready", "simulation": args["simulation"],
                          "available": capabilities, "trade_interface": has_trade,
                          "data_interface": has_data},
                "diagnostics": report.public()}

    def _slot(self, tool, a):
        group, fn = tool.group, tool.method
        if group == "kgi":
            return getattr(load_kgi(), fn)
        if self.api is None:
            raise Problem("not_logged_in", "請先使用 sp_kgi_login。")
        if not self.trade_ready and (group in TRADING or
                (not group and (fn.startswith("set_") or fn in ("show_account", "login_info")))):
            raise Problem("trade_unavailable", "本次登入沒有可用的交易介面，請查看登入診斷。")
        if group in TRADING and TRADING[group] not in self.selected:
            raise Problem("account_required", "請先明確選定該市場的帳戶。")
        try:
            target = getattr(self.api, group) if group else self.api
            index = a.pop("_bridge", {}).get("connection_index")
            if index is not None:
                target = target[index]
            return getattr(target, fn)
        except (AttributeError, IndexError) as exc:
            raise Problem("unavailable", "實際 SDK 未初始化這個方法或連線。") from exc

    def _account(self, tool, a, *, preserve_pages=False):
        method = self._slot(tool, a)
        group = tool.sdk[4:]
        market = ACCOUNT[group]
        book = group.replace("Account", "Order")
        old = getattr(self.api, book, None)
        self.selected.pop(market, None)
        self.flow.account_epoch[market] = self.flow.account_epoch.get(market,0)+1
        ref = a["account"]
        if self.mode == "sdk-live" and ref not in self.aliases:
            raise Problem("account_unbound", "請用本次 sp_show_account 回傳的帳戶代號選帳。")
        actual = self.aliases.get(ref, ref)
        if self.mode != "offline":
            # Only consult the local table already created by the SDK.
            native = vars(self.api).get("_ObjOrder")
            table = vars(native).get("_acc", {}) if hasattr(native, "__dict__") else {}
            known = table.get(actual) if isinstance(table, dict) else None
            if isinstance(known, dict):
                allowed = ACCOUNT_MARKETS.get(known.get("account_flag"))
                if allowed is not None and market not in allowed:
                    raise Problem("account_unbound", "帳戶類別與指定市場不符。")
        self.streams.close(book)
        if not preserve_pages:
            self.results.clear()
        # Avoid a stale group if a failed setter merely prints a message.
        report = Report([actual])
        try:
            with self._capture(report):
                result = method(account=actual)
        except Exception as exc:
            raise Problem("account_unbound", "設定帳戶未完成。", exception=type(exc).__name__,
                          diagnostics=report.public()) from exc
        new = getattr(self.api, book, None)
        if new is None or new is old or not getattr(self.api, group, None) or report.first_error:
            raise Problem("account_unbound", "沒有建立新的帳戶綁定，已停用該市場舊綁定。",
                          diagnostics=report.public())
        self.selected[market] = ref if self.mode == "offline" or ref in self.aliases else None
        return {"value": freeze(result), "bound": True, "market": market,
                "account_ref": self.selected[market]}

    def _accounts(self, value, markets):
        def visible(row, label=None):
            if not isinstance(row, dict):
                return False
            flag = label or row.get("account_flag")
            return bool(ACCOUNT_MARKETS.get(flag, set()) & set(markets))

        def alias(row):
            if self.mode == "offline":
                return row
            if not isinstance(row, dict) or not row.get("account"):
                return {}
            actual = row["account"]
            key = next((k for k,v in self.aliases.items() if v == actual), None)
            if not key:
                key = token("account")
                self.aliases[key] = actual
            return {"account": key, "account_flag": row.get("account_flag"),
                    "suffix": str(actual)[-3:] if len(str(actual)) > 3 else "***"}
        if isinstance(value, list):
            return [alias(row) for row in value if visible(row)]
        return {key: alias(row) for key,row in value.items() if visible(row, key)} if isinstance(value, dict) else None

    def _frame(self, data, index=False):
        if isinstance(data, dict) and set(data) == {"ref"}:
            return self.results.get(data["ref"], ("frame", "matrix"))
        if self.mode == "offline":
            return data
        import pandas as pd
        frame = pd.DataFrame(data)
        if index and "date" in frame.columns:
            frame = frame.set_index("date")
        return frame

    def _inventory(self, tool, method, arguments):
        # Preserve the SDK table and its units. A missing reply is not an empty
        # portfolio. A transport page must never trigger another broker call.
        market = ACCOUNT[tool.group]
        ref = self.selected[market]
        report = Report([self.aliases.get(ref)])
        with self._capture(report):
            data = method(**arguments)
        received = self._stamp()
        if data is None:
            raise Problem("report_unavailable", "SDK 未回傳庫存報表，無法確認持倉。未自動重查。",
                          market=market, account_ref=ref, diagnostics=report.public())
        if self.mode != "offline" and not (hasattr(data, "columns") and hasattr(data, "itertuples")):
            raise Problem("invalid_report", "SDK 未回傳預期的庫存表格，無法確認持倉。")
        rows = len(data)
        info = {"market": market, "account_ref": ref, **received,
                "rows": rows, "state": "rows" if rows else "empty"}
        if tool.sdk == "Account.InventorySum":
            info["FType"] = arguments.get("FType", "A")
            info["unit"] = "shares" if info["FType"] == "B" else "lots"
            info["unit_note"] = "unit 表示要求的顯示模式。現股與零股可能重疊，精確股數以 Inventory 的 D 明細 RQTY 為準。"
        elif tool.sdk == "Account.Inventory":
            info["FType"] = arguments.get("FType", "SS")
            if info["FType"] in ("D", "D1"):
                info["quantity_field"] = "RQTY"
                info["unit"] = "shares"
        if report.first_error:
            info["diagnostics"] = report.public()
        return {**self.results.encode(data), "report": info}

    def _call(self, tool, a, cancel=None, *, receipt):
        if tool.source == "workflow":
            result = self.flow.dispatch(tool.method,a,cancel)
            if tool.method in ("positions","settlement","quote_snapshot","quote_watch"):
                out=self.results.encode(result)
                if "page" in out:
                    out.update({k:result[k] for k in ("state","watch_id","has_more") if k in result})
                return out
            return {"value":result}
        if tool.sdk == "market.clock":
            if a.get("start_sync"):
                # Only an explicit cold probe before login may wait for the first
                # vote. A live session, order or status read never waits on NTP.
                cold = self.api is None and self.clock.status()["state"] == "idle"
                self.clock.start()
                if cold:
                    self.clock.first_check.wait(2.2)
            return {"value": self.clock.status()}
        if tool.sdk in LOGIN:
            try:
                login = self._login(tool, a, cancel)
            except Exception:
                if self.api is None:
                    self._stop_clock()
                raise
            if self.clock is not None:
                if not login.get("reused") and tool.sdk == "login":
                    self._stop_clock()
                self.clock.start()
                login["clock"] = self.clock.status()
            login["session"] = self.flow.session()
            return login
        if tool.sdk in {"set_" + k for k in ACCOUNT}:
            return self._account(tool, a)
        if tool.source == "transport":
            return {"value": self.results.page(**a)}
        if tool.sdk == "backtest" or tool.group == "result":
            from .analytics import dispatch
            return dispatch(self, tool, a)
        group, fn = tool.group, tool.method
        index = a.get("_bridge", {}).get("connection_index", 0)
        method = self._slot(tool, a)
        if tool.sdk in INVENTORY:
            return self._inventory(tool, method, a)
        if tool.sdk == "logout":
            self._stop_clock()
            self._reset()
            self.api = None
            return {"value": freeze(method())}
        if tool.callback:
            # SDK channels without a version parameter share a single slot.
            key = (group, fn, index, a.get("version", "v1"))
            stream = self.streams.reserve(key)
            try:
                result = method(stream.push, **a)
            except Exception:
                stream.close()
                raise
            return {"value": freeze(result), "stream_ref": stream.ref}
        if tool.source == "order":
            return self.flow.orders.raw(tool,a,cancel,receipt)
        # Preserve native positional/vararg boundaries. No retry with a different
        # signature even on TypeError: the SDK may already have sent the request.
        retain = None
        if tool.sdk == "Data.get_snapshots":
            result = method(a["data"])
        elif tool.sdk == "USData.get_snapshots":
            result = method(*a["args"])
        elif fn == "get_table" and self.mode != "offline":
            # The four 2.1.5 catalog methods print on the SDK calling thread
            # and return None. Never expose the combined native log stream.
            output = TableOutput()
            with contextlib.redirect_stdout(output):
                result = method()
            if result is None:
                if output.overflow:
                    raise Problem("result_too_large", "資料表清單超過擷取上限，未裁切或重查。")
                text = output.catalog()
                if not text:
                    raise Problem("catalog_unavailable", "SDK 沒有列出可辨識的資料表清單。")
                result = {"format": "sdk_table_list", "text": text}
        elif group in ("Data", "USData") and fn == "get":
            result = method(a["table"], *a.get("args", []))
            retain = "frame"
        elif group in ("MSMP", "USMSMP") and fn == "get":
            result = method(a["table"], a["name"])
            retain = "frame"
        elif fn == "msmp_to_dic":
            frames = [self._frame(frame, index=True) for frame in a.pop("dataframes")]
            result = method(a.pop("names"), *frames, **a)
            retain = "matrix"
        elif fn == "contract":
            result = method(a["type"]) if "type" in a else method()
        else:
            result = method(**a)
        if index==0 and fn in ("subscribe_tick","unsubscribe","unsubscribe_all"):
            self.flow.data.raw_change(group,fn,a)
        if tool.sdk in ("show_account", "login_info"):
            result = self._accounts(result, tool.markets)
            if result is None:
                raise Problem("accounts_unavailable", "未取得有效的帳戶清單。")
            if tool.sdk == "show_account":
                self.flow.cache_accounts(result)
        return self.results.encode(result, retain)

    def _invoke(self,tool,params,cancel,receipt,boundary,rid):
        if tool.source!="order":
            raise Problem("invalid_order","不是交易方法。")
        a=dict(params)
        validate(a,tool.schema)
        method=self._slot(tool,a)
        market=TRADING[tool.group]
        if self.mode!="offline" and tool.method=="create_order":
            for field, enum_name in ENUM_FIELDS.items():
                if isinstance(a.get(field),str):
                    a[field]=getattr(getattr(self.module,enum_name),a[field])
        if cancel is not None and cancel.is_set():
            raise Problem("cancelled","已停止，未呼叫委託方法。")
        boundary()
        start=self._stamp()
        receipt["order_call"]={"market":market,"account_ref":self.selected[market],
                               "started_at":start["received_at"],"start_basis":start["time_basis"]}
        try:
            if self.mode=="offline":
                getattr(self.api,tool.group).dispatch_ref=rid
            return method(**a)
        finally:
            receipt["order_call"].update(self._stamp())

    def execute(self, name, arguments, cancel=None):
        tool = self.tools.get(name) if isinstance(name, str) else None
        base = {"ok": False, "backend": self.mode, "tool": name if tool else None}
        if tool is None:
            return {**base, "error": {"code": "unknown_tool", "message": "此工具未啟用。"}}
        base.update(source=tool.source, sdk=tool.sdk)
        reading = tool.sdk == "transport.read"
        measure=self.config.trace and self.mode=="offline" and not reading and name!="sp_order_discard"
        lane = contextlib.nullcontext() if reading or name=="sp_order_discard" else self.lock
        with lane:
            if measure:
                self.module.last_entry_ns = None
                self.module.fixture_ns=self.module.rules_ns=0
            try:
                if self.closed or (cancel and cancel.is_set()):
                    raise Problem("cancelled", "已取消等待。")
                validate(arguments, tool.schema)
                if reading:
                    out = {"value": self.streams.read(**arguments, cancel=cancel)}
                else:
                    out = self._call(tool, arguments.copy(), cancel, receipt=base)
                base.update(ok=True, **out)
                if tool.method in ("create_order", "update_order", "cancel_order") and "value" in out and out["value"] is None:
                    base["outcome"] = "unknown"
            except Problem as exc:
                base["error"] = {"code": exc.code, "message": exc.message, **exc.extra}
                if tool.write and exc.code in {"unsupported_result", "result_too_large"}:
                    base["outcome"] = "unknown"
            except Exception as exc:
                code = ("sdk_timeout" if isinstance(exc, TimeoutError)
                        else "sdk_disconnected" if isinstance(exc, ConnectionError)
                        else "sdk_exception")
                base["error"] = {"code": code, "exception": type(exc).__name__,
                                 "message": "SDK 呼叫未正常回覆，未補查或重送。"}
                if tool.write:
                    base["outcome"] = "unknown"
            if self.instance and not reading:
                base["instance_ref"] = self.instance
            if measure:
                base["trace"] = {"calls": dict(self.module.calls),
                                 "fixture_ns":self.module.fixture_ns,"rules_ns":self.module.rules_ns,
                                 "entered_ns": str(self.module.last_entry_ns) if self.module.last_entry_ns else None}
            return base
