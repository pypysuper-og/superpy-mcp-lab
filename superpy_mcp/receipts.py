"""Small local, account-scoped dispatch receipts. No credentials or raw reports."""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets

from .registry import Problem


def digest(value):
    encoded = json.dumps(value,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(",",":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _write(path, content):
    with path.open("xb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


class Receipts:
    """An exclusive create fences retries even if the worker dies inside the SDK.

    Only a finalized result can replace the initial UNKNOWN receipt. An unreadable
    record must never be treated as a free request ID. No automatic send/retry.
    """
    def __init__(self, bridge):
        self.b=bridge
        self.recent=OrderedDict()
        self.live={}
        self._key=None
        self.base=bridge.config.state_dir
        if not self.base and bridge.mode!="offline":
            root=Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else Path.home()/".local"/"state"
            self.base=root/"SuperPyMCP"/"receipts"
        self.base=Path(self.base)/bridge.mode if self.base else None

    def _secret(self):
        if self._key is None:
            if self.base is None:
                self._key=secrets.token_bytes(32)
            else:
                self.base.mkdir(mode=0o700,parents=True,exist_ok=True)
                path=self.base/"scope.key"
                try:
                    _write(path,secrets.token_bytes(32))
                except FileExistsError:
                    pass
                key=path.read_bytes()
                if len(key)!=32:
                    raise OSError("invalid local scope")
                self._key=key
        return self._key

    def scope(self,market,ref):
        if not ref or not self.b.trade_ready or (self.b.mode!="offline" and ref not in self.b.aliases):
            raise Problem("account_unbound","請先核對目前登入的帳戶。")
        identity=self.b.aliases.get(ref,ref)
        try:
            val=digest([self.b.mode,market,identity])
            return hmac.digest(self._secret(),val.encode(),"sha256").hex()
        except OSError as exc:
            raise Problem("journal_unavailable","無法開啟本機委託紀錄。") from exc

    def path(self,rid):
        return self.base/(digest(rid)+".json")

    def read(self,rid):
        if not self.base:
            item=self.recent.get(rid)
            return dict(item) if item else None
        try:
            record=json.loads(self.path(rid).read_bytes())
            if not isinstance(record,dict) or record.get("request_id")!=rid or not record.get("scope"):
                raise ValueError()
            return record
        except FileNotFoundError:
            return None
        except (ValueError, OSError, RecursionError) as exc:
            raise Problem("receipt_unreadable","原請求的紀錄無法核對，勿重送。") from exc

    def keep(self,record,live=None):
        rid=record["request_id"]
        if not self.base and len(self.recent)>=4096 and rid not in self.recent:
            raise Problem("simulation_capacity","模擬紀錄已滿，請開啟新的隔離模擬。")
        self.recent[rid]=dict(record)
        if live is not None:
            self.live[rid]=live
        if self.base:
            while len(self.recent)>512:
                key,_=self.recent.popitem(last=False)
                self.live.pop(key,None)

    def begin(self,record):
        rid=record["request_id"]
        if self.base:
            try:
                _write(self.path(rid),json.dumps(record,allow_nan=False).encode())
            except FileExistsError as exc:
                raise Problem("request_in_use","同一請求已有紀錄，請查回，不重送。") from exc
            except OSError as exc:
                raise Problem("journal_unavailable","無法保留委託識別，未呼叫 SDK。") from exc
        elif rid in self.recent:
            raise Problem("request_in_use","識別已使用，請查回原請求。")
        self.keep(record)

    def finish(self,record,live=None):
        rid=record["request_id"]
        self.keep(record,live)
        if not self.base:
            return
        path=self.path(rid)
        tmp=path.with_suffix("."+secrets.token_hex(6)+".tmp")
        try:
            _write(tmp,json.dumps(record,allow_nan=False).encode())
            os.replace(tmp,path)
        except (OSError,ValueError,TypeError):
            # Original exclusive receipt remains UNKNOWN and continues fencing
            # this request. Never retry the financial effect on a disk error.
            record["persistence"]="unknown_on_restart"
            self.keep(record,live)
