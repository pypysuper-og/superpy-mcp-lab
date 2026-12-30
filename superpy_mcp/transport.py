"""JSON-safe values, scoped temporary results and loss-aware callback transport."""
from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from datetime import date, time as datetime_time, timedelta
from decimal import Decimal
from enum import Enum
import base64
import json
import math
import re
import secrets
import threading
import time

from .registry import Problem

SECRET = re.compile(r"password|person_pwd|passwd|person_id|token|api_key|secret|^pwd$|^cert|^idno$|^id_no$|identity|private_key", re.I)
IDENTITY_COLUMN = re.compile(
    r"account(?:_?(?:id|no|name))?|acct(?:_?no)?|broker_?id|customer_?(?:name|id)|"
    r"trader|group|fcmactno|sub_?account|omni_?account|ffut_?account|actno|agent_?id|ip|"
    r"帳號|客戶姓名|身分證字號", re.I)


def token(prefix):
    return prefix + "_" + secrets.token_urlsafe(18)


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def freeze(x, depth=0):
    """Snapshot mutable SDK objects at callback time without invoking arbitrary methods."""
    if depth > 24:
        raise Problem("unsupported_result", "SDK 結果過深。")
    def child(v):
        return freeze(v, depth+1)
    if isinstance(x, Enum):
        return {"enum": x.__class__.__name__, "name": x.name, "value": child(x.value)}
    if x is None or type(x) in (str, bool):
        return x
    if type(x) is int:
        return x if abs(x) < 2**53 else {"integer": str(x)}
    if type(x) is float:
        return x if math.isfinite(x) else {"float": str(x)}
    if isinstance(x, Decimal):
        return {"decimal": str(x)}
    if isinstance(x, (date, datetime_time)):
        return {"iso": x.isoformat(), "type": type(x).__name__}
    if isinstance(x, timedelta):
        return {"days": x.days, "seconds": x.seconds, "microseconds": x.microseconds}
    if isinstance(x, (bytes, bytearray, memoryview)):
        return {"base64": base64.b64encode(x).decode("ascii")}
    if isinstance(x, Mapping):
        if not all(isinstance(k, str) for k in x):
            return {"entries": [[child(k), child(v)] for k,v in x.items()
                                if not (isinstance(k, str) and SECRET.search(k))]}
        return {k: child(v) for k,v in x.items() if not SECRET.search(k)}
    if isinstance(x, (tuple, list, set, frozenset, deque)):
        if isinstance(x, tuple) and hasattr(x, "_asdict"):
            return child(x._asdict())
        return [child(v) for v in x]
    if is_dataclass(x):
        return child({f.name: getattr(x, f.name) for f in fields(x) if not f.name.startswith("_")})
    if hasattr(x, "columns") and hasattr(x, "itertuples"):
        # DataFrame cells bypass Mapping's key filter. Mask before pagination,
        # keeping column order, dtypes and the SDK-owned frame intact.
        def private(label):
            return isinstance(label, str) and (SECRET.search(label) or IDENTITY_COLUMN.fullmatch(label))
        hidden = {i for i, label in enumerate(x.columns) if private(label)}
        indices = ["[redacted]"] * len(x) if any(map(private, x.index.names)) else list(x.index)
        rows = x.itertuples(index=False, name=None)
        if hidden:
            rows = (["[redacted]" if i in hidden else v for i, v in enumerate(row)] for row in rows)
        return {"format": "table", "columns": child(list(x.columns)), "index": child(indices),
                "index_names": child(list(x.index.names)), "dtypes": [str(t) for t in x.dtypes],
                "rows": [child(row) for row in rows]}
    if type(x).__module__.startswith(("pandas", "numpy")):
        if type(x).__name__ in ("NAType", "NaTType"):
            return {"missing": type(x).__name__}
        if hasattr(x, "tolist"):
            return child(x.tolist())
        if hasattr(x, "item"):
            return child(x.item())
    if type(x).__module__.startswith("kgisuperpy"):
        public = {k:v for k,v in getattr(x, "__dict__", {}).items()
                  if not k.startswith("_") and not callable(v)}
        # Compiled quote/snapshot records can expose only read-only properties.
        if not public:
            for k in dir(type(x)):
                if k.startswith("_") or SECRET.search(k):
                    continue
                member = getattr(type(x), k, None)
                if type(member).__name__ in ("member_descriptor", "getset_descriptor", "property"):
                    public[k] = getattr(x, k, None)
        if public:
            return child(public)
    raise Problem("unsupported_result", "SDK 回覆含無法轉譯的型別，未重新呼叫。")


class Stream:
    def __init__(self, capacity, stamp=None):
        self.stamp = stamp
        self.ref = token("stream")
        self.events = deque(maxlen=capacity)
        self.changed = threading.Condition()
        self.seq = 0
        self.closed = False

    def push(self, *args, **kwargs):
        received = time.perf_counter_ns()
        stamp = self.stamp() if self.stamp else {}
        with self.changed:
            if self.closed:
                return
            self.seq += 1
            data = {"seq": self.seq, "received_ns": str(received), **stamp}
            try:
                data.update(args=freeze(args), kwargs=freeze(kwargs))
            except Exception:
                data["error"] = "callback_encoding_error"
            self.events.append(data)
            self.changed.notify_all()

    def close(self):
        with self.changed:
            self.closed = True
            self.events.clear()
            self.changed.notify_all()

    def read(self, after=0, limit=64, wait_ms=0, cancel=None):
        deadline = time.monotonic() + wait_ms / 1000
        with self.changed:
            if after > self.seq:
                raise Problem("bad_cursor", "after 超過此通道最新序號。")
            while not self.closed and after == self.seq:
                if cancel and cancel.is_set():
                    raise Problem("cancelled", "讀取已取消，未取消委託。")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.changed.wait(min(remaining, .1) if cancel else remaining)
            if self.closed:
                raise Problem("stale_stream", "通道已關閉。")
            first = self.events[0]["seq"] if self.events else self.seq + 1
            gap = {"from": after+1, "to": first-1} if after+1 < first else None
            batch = []
            for item in self.events:
                if item["seq"] > after:
                    batch.append(item)
                    if len(batch) == limit:
                        break
            return {"stream_ref": self.ref, "events": batch, "gap": gap,
                    "next_after": batch[-1]["seq"] if batch else after, "latest": self.seq}


class Streams:
    def __init__(self, capacity, stamp=None):
        self.stamp = stamp
        self.capacity = capacity
        self.lock = threading.Lock()
        self.slots = {}

    def reserve(self, key):
        with self.lock:
            old = self.slots.pop(key, None)
            if old:
                old.close()
            if len(self.slots) >= 128:
                raise Problem("stream_limit", "已達本機通道容量。")
            stream = Stream(self.capacity, self.stamp)
            self.slots[key] = stream
            return stream

    def read(self, stream_ref, **params):
        with self.lock:
            stream = next((s for s in self.slots.values() if s.ref == stream_ref), None)
        if not stream:
            raise Problem("stale_stream", "找不到這個事件通道，或通道已失效。")
        return stream.read(**params)

    def close(self, group=None, *, keep=()):
        with self.lock:
            for key in list(self.slots):
                if (group is None or key[0] == group) and key[0] not in keep:
                    self.slots.pop(key).close()


class Results:
    """Bounded per-session handles. A page never invokes the SDK again."""
    def __init__(self, inline=32000, ttl=300):
        self.inline = inline
        self.ttl = ttl
        self.items = OrderedDict()
        self.budget = 32 * 1024 * 1024

    def clear(self):
        self.items.clear()

    def _expire(self):
        now = time.monotonic()
        while self.items and next(iter(self.items.values()))[0] <= now:
            self.items.popitem(last=False)

    def put(self, kind, value, encoded=None):
        self._expire()
        size = len(encoded.encode("utf-8")) if encoded else 0
        if size > self.budget:
            raise Problem("result_too_large", "結果超過本機傳輸容量，未裁切或重查。")
        while len(self.items) >= 16 or sum(v[-1] for v in self.items.values()) + size > self.budget:
            self.items.popitem(last=False)
        ref = token("result")
        self.items[ref] = (time.monotonic()+self.ttl, kind, value, encoded, size)
        return ref

    def get(self, ref, kinds=None):
        self._expire()
        hit = self.items.get(ref)
        if not hit or (kinds and hit[1] not in kinds):
            raise Problem("stale_result", "本次登入找不到該結果或型別不符。")
        return hit[2]

    def page(self, result_ref, offset):
        self.get(result_ref)
        data = self.items[result_ref][3]
        if data is None or offset >= len(data):
            raise Problem("bad_cursor", "結果沒有這個頁面。")
        chunk = data[offset:offset+self.inline]
        end = offset + len(chunk)
        return {"result_ref": result_ref, "format": "json-text", "offset": offset,
                "chunk": chunk, "total_chars": len(data), "next_offset": end if end < len(data) else None}

    def encode(self, value, retain=None):
        frozen = freeze(value)
        encoded = dump(frozen)
        if len(encoded) <= self.inline and not retain:
            return {"value": frozen}
        ref = self.put(retain or "page", value if retain else None, encoded)
        out = {"result_ref": ref, "ttl_seconds": self.ttl}
        if len(encoded) <= self.inline:
            out["value"] = frozen
        else:
            out["page"] = self.page(ref, 0)
        return out
