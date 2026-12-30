"""A deterministic in-memory stand-in, below the same adapter as kgisuperpy.

All prices, account labels, events and reports are fabricated. It is a lifecycle
fixture, not an exchange matcher, cash ledger, valuation or historical database.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
import threading
import time

from .registry import ACCOUNT, ORDERS, QUOTES
from .transport import token

TICKERS = {"tw": "2330", "us": "AAPL", "fut": "TXF202701", "ovfut": "ES"}
ACCOUNTS = {m: "SIM-" + m.upper() + "-01" for m in TICKERS}
ACCOUNT_FLAGS = {"tw": "證券", "us": "複委託", "fut": "期貨", "ovfut": "外期"}
SCENARIOS = ("normal", "holdings", "reject", "none", "timeout", "disconnect",
             "filled", "partial", "late", "us-no-cancel-ack", "inventory-no-reply")


def sample(symbol):
    minor = sum((i+1)*ord(c) for i,c in enumerate(symbol)) % 50000
    return {"symbol": symbol, "close": round(10 + minor/100, 2), "volume": 100 + minor % 100,
            "timestamp": "2026-01-02T09:00:00.000+08:00"}


class Offline:
    def __init__(self, scenario="normal", ticks=1):
        self.scenario = scenario
        self.ticks = ticks
        self.calls = Counter()
        self.last_entry_ns = None
        self.fixture_ns=0
        self.rules_ns=0
        self.ledger = defaultdict(dict)
        self.trades = defaultdict(dict)
        self.deals = defaultdict(list)
        self.positions = defaultdict(Counter)
        self.lot_sizes = {"0050":1000,"0051":1000,"2330":1000,"2317":1000,
                          "006208":1000}
        self.daily = {"0050":{"closing_price":60.5}}
        if scenario == "holdings":
            # Synthetic balances are independent of stored orders and fills.
            self.positions[ACCOUNTS["tw"]].update({"0050": 1250, "2330": 37})
            self.positions[ACCOUNTS["us"]].update({"TSM": 12})
            self.positions[ACCOUNTS["fut"]].update({"TXF202701": 2})
            self.positions[ACCOUNTS["ovfut"]].update({"ES": -1})
        self.serial = 0
        self.session = None

    def login(self, *, simulation):
        assert simulation is True
        self.calls["kgi.login"] += 1
        self.session = Session(self)
        self.session.start()
        return self.session


class Session:
    def __init__(self, backend):
        self.backend = backend
        self.simulation = True
        self.identity = token("offline")
        self.disconnect = None
        self.selected = {}
        self.rows = [{"account": a, "account_flag": ACCOUNT_FLAGS[m]} for m, a in ACCOUNTS.items()]
        self.rows.append({"account": "SIM-TW-02", "account_flag": "證券"})

    def start(self):
        for group in ("Data", "USData", "MSMP", "USMSMP", *QUOTES):
            setattr(self, group, Endpoint(self, group))
        self.show_account = self._show
        self.login_info = self._info
        self.logout = self._logout
        self.set_disconnect_cb = self._disconnect
        for g in ACCOUNT:
            setattr(self, "set_"+g, self._setter(g))

    def login(self, *, simulation):
        assert simulation is True
        self.backend.calls["login"] += 1
        if not hasattr(self, "show_account"):
            return self.start()
        self.selected.clear()

    def _show(self):
        self.backend.calls["show_account"] += 1
        return deepcopy(self.rows)

    def _info(self):
        self.backend.calls["login_info"] += 1
        return {ACCOUNT_FLAGS[m]: {"account": a} for m,a in self.selected.items()}

    def _logout(self):
        self.backend.calls["logout"] += 1
        self.selected.clear()
        self.disconnect = None

    def _disconnect(self, func):
        self.backend.calls["set_disconnect_cb"] += 1
        self.disconnect = func

    def _setter(self, group):
        def select(account):
            self.backend.calls["set_"+group] += 1
            market = ACCOUNT[group]
            if not any(r["account"] == account and r["account_flag"] == ACCOUNT_FLAGS[market] for r in self.rows):
                print("[系統訊息] 輸入帳號錯誤", flush=True)
                return
            self.selected[market] = account
            for g in (group, group.replace("Account", "Order")):
                setattr(self, g, Endpoint(self, g, account=account))
        return select


class Endpoint:
    def __init__(self, session, group, account=None, index=0):
        self.s = session
        self.b = session.backend
        self.group = group
        self.account = account
        self.index = index
        self.routes = {}
        self.cb = {}
        self.subscriptions = {}

    def __getitem__(self, n):
        if n == 0:
            return self
        if n not in (1, 2):
            raise IndexError(n)
        if n not in self.routes:
            self.routes[n] = Endpoint(self.s, self.group, index=n)
        return self.routes[n]

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        def call(*args, **kw):
            start=self.b.last_entry_ns=time.perf_counter_ns()
            try:
                return perform(*args,**kw)
            finally:
                self.b.fixture_ns+=time.perf_counter_ns()-start

        def perform(*args, **kw):
            self.b.calls[self.group+"."+name] += 1
            if name.startswith("set_"):
                self.cb[(name, kw.get("version", "v1"))] = args[0]
                return None
            if self.group in QUOTES:
                return self._quote(name, kw)
            if self.group in ORDERS:
                return self._order(name, kw)
            if self.group in ACCOUNT:
                return self._account(name, kw)
            return self._data(name, args, kw)
        return call

    def _quote(self, name, a):
        if name == "get_subscriptions":
            return list(self.subscriptions)
        if name == "unsubscribe_all":
            self.subscriptions.clear()
            return None
        if name == "unsubscribe":
            self.subscriptions.pop(a["label"], None)
            return None
        if not name.startswith("subscribe"):
            raise AttributeError(name)
        symbol = a["symbol"]
        version = a.get("version", "v1")
        attr = "set_cb" + name[len("subscribe"):]
        label = f"{name}.{symbol}.{version}.{self.index}." + str(int(a.get("odd_lot", a.get("odd", False))))
        txf = self.group == "FutQuote" and name == "subscribe_tick" and symbol == "TXF"
        if txf:
            label = "qtTickv0.TWFuture.TXF"
        self.subscriptions[label] = dict(a)
        cb = self.cb.get((attr, version))
        if cb:
            for i in range(self.b.ticks):
                row = sample(symbol)
                if txf:
                    row.update(symbol="TXFA7", close=21000 + i, volume=1, total_volume=101 + i)
                row.update(sequence=i+1, label=label)
                if name in ("subscribe_bidask", "subscribe_all"):
                    row.update(bid=[row["close"]-.1], ask=[row["close"]+.1])
                if name == "subscribe_kbar":
                    row.update(minute=a.get("minute", 1), open=row["close"], low=row["close"], high=row["close"])
                cb(row)
        return None

    def _data(self, name, args, kw):
        if self.group == "Data" and name == "contract":
            symbol = TICKERS["tw"]
            row = {"symbol": symbol, "market": "tw"}
            return [row] if args and args[0] == "df" else {symbol: row}
        if name == "get_snapshots":
            if self.group == "Data":
                assert len(args) == 1 and type(args[0]) is list
                symbols = args[0]
            else:
                assert args and all(type(x) is str for x in args)
                symbols = args
            return {s: sample(s) for s in symbols}
        if name == "get_table":
            return [{"table": "日_K", "name": "Close"}]
        if name == "get":
            table = args[0] if args else kw["table"]
            us = self.group.startswith("US")
            symbol = "AAPL" if us else "2330"
            if "MSMP" in self.group:
                return [{"date": "20260102", symbol: sample(symbol)["close"]}]
            return [dict(sample(symbol), table=table, args=list(args[1:]))]
        if name == "msmp_to_dic":
            names, *frames = args
            if len(names) != len(frames):
                raise ValueError("unequal input")
            out = defaultdict(list)
            for i, row in enumerate(frames[0]):
                if kw.get("startday") and str(row.get("date", "")) < kw["startday"]:
                    continue
                for symbol in row.keys() - {"date"}:
                    out[symbol].append({"id": symbol, "date": row.get("date"),
                                        **{n: f[i][symbol] for n,f in zip(names,frames)}})
            return dict(out)
        raise AttributeError(name)

    def _event(self, trade, task, status=None, **extras):
        order = trade["order"]
        state = trade["order_status"]
        event = {"task": task, "status": status or state["status"],
                 "order_id": order["order_id"], "account": self.account,
                 "modified_quantity": state["modified_quantity"], **extras}
        if "org_seqnum" in order:
            event["org_seqnum"] = order["org_seqnum"]
        if trade.get("fixture_request"):
            event["fixture_request"]=trade["fixture_request"]
        trade["operations"].append(deepcopy(event))
        cb = self.cb.get(("set_event", "v1"))
        if cb:
            cb(deepcopy(event))

    def _fill(self, trade, amount):
        order, state = trade["order"], trade["order_status"]
        state["modified_quantity"] -= amount
        state["status"] = "Filled" if not state["modified_quantity"] else "PartFilled"
        symbol = order.get("symbol", order.get("com_id"))
        deal = {"order_id": order["order_id"], "symbol": symbol, "quantity": amount,
                "reportseq": f"{len(self.b.deals[self.account])+1:08d}", "price": order.get("price")}
        self.b.deals[self.account].append(deal)
        scale=1
        if ORDERS[self.group]=="tw" and order.get("odd_lot","Common") in ("Common","Fixing",False):
            scale=self.b.lot_sizes.get(symbol)
        if scale:
            self.b.positions[self.account][symbol] += amount * scale * (1 if order["action"] == "Buy" else -1)
        self._event(trade, "Deal", deal=deal)

    def _order(self, name, a):
        market = ORDERS[self.group]
        ledger, memory = self.b.ledger[self.account], self.b.trades[self.account]
        if name == "contract":
            s = TICKERS[market]
            row = {"symbol": s, "market": market}
            return [row] if a.get("type") == "df" else {s: row}
        if name == "get_trades":
            if a.get("full"):
                return deepcopy(memory)
            return {k: deepcopy(t) for k,t in memory.items() if t["order_status"]["modified_quantity"]}
        if name == "get_deals":
            return deepcopy(self.b.deals[self.account])
        if name == "get_position":
            return self._positions()
        if name == "TSECreditInfo":
            return {"symbol": a["symbol"], "fixture": True}
        if name == "create_order":
            self.b.serial += 1
            oid = f"{self.b.serial:05d}"
            key = ("0"+oid+"1") if market == "us" else oid
            status = {"status": "Submitted", "modified_quantity": a["qty"]}
            order = {k:v for k,v in a.items() if k != "qty"}
            order.update(order_id=oid, quantity=a["qty"])
            if market == "us":
                order["org_seqnum"] = key
            trade = {"order": order, "order_status": status, "operations": [],
                     "fixture_request":vars(self).get("dispatch_ref")}
            s = self.b.scenario
            if s == "reject":
                status.update(status="Failed", modified_quantity=0)
                self._event(trade, "NewOrder", msg="SIM_REJECTED")
                memory[key] = trade
                return deepcopy(trade)
            # These two stores deliberately diverge for lost acknowledgements.
            # Only an explicit account report observes an accepted but unseen order.
            ledger[key] = trade
            if s == "none":
                return None
            if s == "disconnect":
                if self.s.disconnect:
                    self.s.disconnect({"reason": "SIM_DISCONNECT"})
                raise ConnectionError("simulated")
            if s == "timeout":
                raise TimeoutError("no reply")
            if s == "late":
                def deliver():
                    time.sleep(.08)
                    memory[key] = trade
                    self._event(trade, "NewOrder")
                threading.Thread(target=deliver, daemon=True).start()
                raise TimeoutError("delayed callback")
            memory[key] = trade
            self._event(trade, "NewOrder")
            if s in ("filled", "partial"):
                self._fill(trade, a["qty"] if s == "filled" else max(1, a["qty"]//2))
            return deepcopy(trade)
        if name == "cancel_order_all":
            for t in list(memory.values()):
                if t["order_status"]["modified_quantity"] > 0:
                    self._cancel(t)
            return None
        key = a["org_seq" if market == "us" else "order_id"]
        if key not in memory:
            raise KeyError("unknown original identifier")
        trade = memory[key]
        status = trade["order_status"]
        if not status["modified_quantity"]:
            self._event(trade, "CancelOrder" if name == "cancel_order" else "UpdateOrder",
                        status="Failed", msg="SIM_NOT_OPEN")
        elif name == "cancel_order":
            self._cancel(trade)
        elif name == "update_order":
            qty = a.get("qty")
            price = a.get("price")
            if market == "us":
                return self._replace_us(trade, qty, price)
            if qty is not None:
                if qty <= 0 or qty > status["modified_quantity"] or price is not None:
                    raise ValueError("invalid reduction")
                status["modified_quantity"] -= qty
                if not status["modified_quantity"]:
                    status["status"] = "Cancelled"
            elif price is None and a.get("stop_price") is None:
                raise ValueError("no update")
            for k in ("price", "stop_price"):
                if a.get(k) is not None:
                    trade["order"][k] = a[k]
            self._event(trade, "UpdateQty" if qty is not None else "UpdatePrice")
        else:
            raise AttributeError(name)
        return deepcopy(trade)

    def _replace_us(self, original, qty, price):
        # Only the synthetic SDK models this. The real bridge calls update_order
        # once. The SDK owns both the cancellation and its deferred replacement.
        if (qty is None) == (price is None) or (qty is not None and qty <= 0):
            raise ValueError("one valid change required")
        amount = original["order_status"]["modified_quantity"] - (qty or 0)
        acknowledged = self.b.scenario != "us-no-cancel-ack"
        if acknowledged:
            self._cancel(original)
        if amount <= 0:
            raise ValueError("invalid replacement size after cancel request")
        order = deepcopy(original["order"])
        order.update(quantity=amount, order_id=None, org_seqnum=None)
        if price is not None:
            order["price"] = price
        pending = {"order":order, "order_status":{"status":"Pending","modified_quantity":None},
                   "operations":[]}
        if acknowledged:
            self.b.serial += 1
            oid = f"{self.b.serial:05d}"
            key = "0"+oid+"1"
            live = deepcopy(pending)
            live["order"].update(order_id=oid, org_seqnum=key)
            live["order_status"].update(status="Submitted", modified_quantity=amount)
            self.b.ledger[self.account][key] = self.b.trades[self.account][key] = live
            self._event(live, "NewOrder")
        return pending

    def _cancel(self, trade):
        st = trade["order_status"]
        st["status"] = "PartFilled_Cancelled" if st["status"] == "PartFilled" else "Cancelled"
        st["modified_quantity"] = 0
        self._event(trade, "CancelOrder")

    def _positions(self):
        return [{"symbol": k, "quantity": v} for k,v in self.b.positions[self.account].items() if v]

    def _account(self, name, a):
        if name == "OrderReport":
            return deepcopy(list(self.b.ledger[self.account].values()))
        if name == "ExecReport":
            return deepcopy(self.b.deals[self.account])
        if name in ("Inventory", "InventorySum", "PositionSum", "PositionDetail",
                    "StockPositionReport", "PositionDetailReport"):
            if self.b.scenario == "inventory-no-reply":
                print("[系統訊息] 未收到響應", flush=True)
                return None
            if self.b.scenario == "holdings":
                return self._holdings(name, a)
            return self._positions()
        if name in ("COVER", "COVERDetail", "RealizePL", "BalanceStatement", "SettleAmtDetail",
                    "DeliveryReport"):
            return []
        if name=="SettleAmt":
            if self.account!=ACCOUNTS["tw"]:
                return []
            return [{"DealDate3":"20260102","CDate3":"20260106","SettleMark3":"N",
                     "CSRPAMT3":0 if a.get("FType","SS").endswith("1") else -1234,
                     "CURRENCY":"TWD"},
                    {"DealDate1":"20251230","CDate1":"20260102","SettleMark1":"Y",
                     "CSRPAMT1":12,"CURRENCY":"USD"}]
        if name in ("SettleAmtTrial", "Margin", "Margin_EX"):
            return {"fixture": True, "report": name, "account": self.account, "amount": 0, "inputs": a}
        raise AttributeError(name)

    def _holdings(self, name, args):
        rows = self._positions()
        if name == "InventorySum":
            multiplier = 1000 if args.get("FType", "A") == "B" else 1
            return [{"Symbol": r["symbol"], "CURRENCY": "TWD", "QUNIT": 1000,
                     "NETQTY0": (r["quantity"] // 1000) * multiplier, "NETQTY9": r["quantity"] % 1000,
                     "NETQTY3": 0, "NETQTY4": 0, "NETQTY5": 0} for r in rows]
        if name == "Inventory":
            if args.get("FType", "SS") in ("S", "SS"):
                return [{"CURRENCY": "TWD", "QTY": sum(r["quantity"] for r in rows)}] if rows else []
            if args["FType"] in ("M1", "D1"):
                return []
            return [{"STOCK": r["symbol"], "OTYPE": "0", "QTY": r["quantity"], "RQTY": r["quantity"],
                     "CURRENCY": "TWD"} for r in rows]
        if name == "StockPositionReport":
            return [{"symbol": r["symbol"], "Qty": r["quantity"], "market": "US",
                     "currency": "USD", "settle_currency": "USD"} for r in rows]
        if name == "PositionDetailReport":
            return [{"currency": args.get("currency", "USD"), "buying_power": 750}] if rows else []
        local = self.group == "FutAccount"
        qty = "OTQty" if name == "PositionSum" else "Qty"
        return [{"ComID": r["symbol"], "BS": "B" if r["quantity"] > 0 else "S",
                 qty: abs(r["quantity"]), "Currency": "TWD" if local else "USD"} for r in rows]
