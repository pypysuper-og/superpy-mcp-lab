"""Windows sign-in, independent of which SDK tools the owner exposes.

Never accept a secret or a vault target from the MCP caller. No native module
or GUI is needed for discovery, offline mode or the environment-based path.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os

from .registry import Problem

# Keep the v0.3 credential keys. They identify the broker environment, not permissions.
TARGETS = {
    "sdk-live": "SuperPy-MCP/Inventory/Live",
    "sdk-test": "SuperPy-MCP/Inventory/Test",
}
ERROR_NOT_FOUND = 1168
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
MAX_BLOB = 2560


@dataclass(repr=False)
class SignIn:
    identity: str
    password: str
    remember: bool = False
    saved: bool = False

    def valid(self):
        return all(isinstance(x, str) and x.strip() and "\0" not in x
                   for x in (self.identity, self.password))

    def clear(self):
        self.identity = self.password = ""


class WindowsVault:
    """One generic Windows credential per environment, local to the signed-in user."""

    def __init__(self, backend):
        import ctypes as c
        from ctypes import wintypes as w

        class Credential(c.Structure):
            _fields_ = [
                ("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR),
                ("Comment", w.LPWSTR), ("LastWritten", w.FILETIME),
                ("CredentialBlobSize", w.DWORD), ("CredentialBlob", c.c_void_p),
                ("Persist", w.DWORD), ("AttributeCount", w.DWORD),
                ("Attributes", c.c_void_p), ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR),
            ]

        self.target = TARGETS[backend]
        self.credential = Credential
        self.c = c
        lib = c.WinDLL("advapi32.dll", use_last_error=True)
        self.read = lib.CredReadW
        self.read.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.POINTER(c.POINTER(Credential))]
        self.read.restype = w.BOOL
        self.write = lib.CredWriteW
        self.write.argtypes = [c.POINTER(Credential), w.DWORD]
        self.write.restype = w.BOOL
        self.free = lib.CredFree
        self.free.argtypes = [c.c_void_p]
        self.free.restype = None

    def load(self):
        c = self.c
        p = c.POINTER(self.credential)()
        if not self.read(self.target, CRED_TYPE_GENERIC, 0, c.byref(p)):
            err = c.get_last_error()
            if err == ERROR_NOT_FOUND:
                return None
            raise c.WinError(err)
        try:
            item = p.contents
            n = item.CredentialBlobSize
            if not item.CredentialBlob or not 0 < n <= MAX_BLOB or n % 2:
                raise ValueError("credential format")
            try:
                record = json.loads(c.string_at(item.CredentialBlob, n).decode("utf-16-le"))
            finally:
                c.memset(item.CredentialBlob, 0, n)
            if (not isinstance(record, dict) or record.get("version") != 1
                    or record.get("target") != self.target):
                raise ValueError("credential scope")
            entry = SignIn(record.get("id"), record.get("password"), saved=True)
            if not entry.valid():
                raise ValueError("credential format")
            return entry
        finally:
            self.free(p)

    def save(self, entry):
        if not entry.remember or entry.saved or not entry.valid():
            raise ValueError("not requested")
        c = self.c
        raw = bytearray(json.dumps({"version": 1, "target": self.target, "id": entry.identity,
                                    "password": entry.password}, ensure_ascii=False), "utf-16-le")
        try:
            if len(raw) > MAX_BLOB:
                raise ValueError("credential too long")
            buf = (c.c_ubyte * len(raw)).from_buffer(raw)
            item = self.credential(Type=CRED_TYPE_GENERIC, Persist=CRED_PERSIST_LOCAL_MACHINE,
                                   TargetName=self.target, UserName="SuperPy MCP",
                                   CredentialBlobSize=len(raw), CredentialBlob=c.addressof(buf))
            if not self.write(c.byref(item), 0):
                raise c.WinError(c.get_last_error())
        finally:
            raw[:] = b"\0" * len(raw)


def require_active(cancel):
    if cancel is not None and cancel.is_set():
        raise Problem("login_cancelled", "已取消本次登入，未送出登入要求。")


def ask(backend, cancel, *, can_save, replacing, retry, can_order):
    from .login_window import prompt
    return prompt(backend, cancel, can_save=can_save, replacing=replacing, retry=retry, can_order=can_order)


class WindowsLogin:
    def __init__(self, backend, *, can_order=False):
        self.can_order = can_order
        if backend not in TARGETS:
            raise ValueError("Windows sign-in requires an SDK backend")
        self.backend = backend
        self.prompt_next = False
        self.vault = None

    def acquire(self, cancel, *, force=False):
        require_active(cancel)
        if os.name != "nt":
            raise Problem("login_ui_unavailable", "本機登入視窗需要 Windows 互動桌面。")
        self.vault = None
        try:
            vault = WindowsVault(self.backend)
            saved = vault.load()
            self.vault = vault
        except Exception:
            # A locked or damaged store must not cause a login with another
            # source, or overwrite a credential we could not inspect.
            saved = None
        require_active(cancel)
        if saved is not None and not (force or self.prompt_next):
            return saved
        if saved is not None:
            saved.clear()
        try:
            entry = ask(self.backend, cancel, can_save=self.vault is not None,
                        replacing=saved is not None, retry=self.prompt_next, can_order=self.can_order)
        except Problem:
            raise
        except Exception:
            raise Problem("login_ui_unavailable",
                          "無法顯示本機登入視窗。請確認 MCP 伺服器在可操作的 Windows 桌面上執行，"
                          "且啟動伺服器的 Python 支援 Tk。") from None
        require_active(cancel)
        if entry is None:
            raise Problem("login_cancelled", "已取消本次登入，未連線券商。")
        if not entry.valid():
            entry.clear()
            raise Problem("login_input_invalid", "請在本機視窗輸入完整的帳號與密碼。")
        return entry

    def finish(self, entry, result, cancel):
        # Only a complete, confirmed session can be remembered. An SDK
        # object or quote-only session is insufficient evidence.
        value = result["value"]
        diag = result["diagnostics"]
        ready = (value["status"] == "ready" and value["trade_interface"]
                 and not diag["first_issue"] and not diag["truncated"])
        self.prompt_next = not ready
        if entry.saved:
            return "used_saved"
        if not entry.remember:
            return "session_only"
        ca = any(x["stage"] == "certificate" and x["level"] == "info" for x in diag["events"])
        if not ready or not ca or (cancel is not None and cancel.is_set()):
            return "not_saved_unconfirmed"
        try:
            self.vault.save(entry)
        except Exception:
            return "save_failed"
        return "saved"
