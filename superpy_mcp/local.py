"""Optional CLI access to the same *offline* MCP instance for local comparison.

A random Windows pipe / private Unix socket. Authenticated bytes-only messaging.
No HTTP listener, pickle, broker credentials, or remote management commands.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from multiprocessing.connection import Client, Listener
import os
from pathlib import Path
import secrets
import threading

from .protocol import MAX_LINE, strict_loads
from .transport import dump


class Shared:
    def __init__(self, path, bridge):
        if bridge.mode != "offline" or bridge.config.analytics:
            raise ValueError("Only the plain offline fixture may be shared")
        self.bridge = bridge
        self.path = Path(path).resolve()
        self.socket = None
        self.key = secrets.token_bytes(32)
        if os.name == "nt":
            address = "\\\\.\\pipe\\spmcp-" + secrets.token_hex(16)
            family = "AF_PIPE"
        else:
            self.socket = self.path.with_name("sp-"+secrets.token_hex(6)+".sock")
            address = str(self.socket)
            family = "AF_UNIX"
        self.listener = Listener(address, family=family, backlog=8, authkey=self.key)
        self.description = dump({"kind":"superpy-offline-1", "address":address, "key":self.key.hex()})
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as target:
                target.write(self.description)
        except Exception:
            self.listener.close()
            raise
        self.done = threading.Event()
        self.pool = ThreadPoolExecutor(8, thread_name_prefix="offline-cli")
        self.thread = threading.Thread(target=self.serve, daemon=True, name="offline-listener")
        self.thread.start()

    def serve(self):
        while not self.done.is_set():
            try:
                conn = self.listener.accept()
            except (OSError, EOFError, PermissionError):
                if self.done.is_set():
                    return
                continue
            except Exception:
                # An unauthenticated client never reaches the SDK lane.
                continue
            if self.done.is_set():
                conn.close()
                return
            self.pool.submit(self._one, conn)

    def _one(self, conn):
        with conn:
            try:
                if not conn.poll(3):
                    return
                req = strict_loads(conn.recv_bytes(MAX_LINE))
                if not isinstance(req, dict):
                    return
                if req.get("op") == "list":
                    out = {"ok":True, "backend":"offline", "tools":self.bridge.descriptions}
                elif req.get("op") == "call":
                    out = self.bridge.execute(req.get("name"), req.get("arguments", {}), self.done)
                else:
                    return
                conn.send_bytes(dump(out).encode("utf-8"))
            except (OSError, EOFError, ValueError, RecursionError):
                # No automatic replay of a request whose outcome is unknown.
                return

    def close(self):
        self.done.set()
        self.listener.close()
        self.pool.shutdown(wait=True, cancel_futures=True)
        try:
            if self.path.read_text(encoding="utf-8") == self.description:
                self.path.unlink()
        except OSError:
            pass


def send(path, request):
    info = json.loads(Path(path).read_text(encoding="utf-8"))
    if info.get("kind") != "superpy-offline-1":
        raise ValueError("wrong descriptor")
    address = info["address"]
    if os.name == "nt":
        if not address.startswith("\\\\.\\pipe\\spmcp-"):
            raise ValueError("invalid local pipe")
        family = "AF_PIPE"
    else:
        if not address.startswith("/") or not address.endswith(".sock"):
            raise ValueError("invalid Unix socket")
        family = "AF_UNIX"
    with Client(address, family=family, authkey=bytes.fromhex(info["key"])) as conn:
        conn.send_bytes(dump(request).encode("utf-8"))
        return strict_loads(conn.recv_bytes(64 * 1024 * 1024))
