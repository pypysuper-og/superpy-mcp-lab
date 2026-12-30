"""Process-scoped console isolation for the single SDK writer.

Only a bounded list of recognized login observations crosses the wire. In
particular we do not pass raw stdout, native stderr, exception strings, local
paths, credentials or account lists through as diagnostics.
"""
from __future__ import annotations

import io
import os
import re
import secrets
import sys
import threading
import time
from contextlib import contextmanager


class TableOutput:
    """Capture only Python catalog lines issued on the SDK owner's thread."""
    limit = 1024 * 1024
    header = re.compile(r"^={3,}[^=\r\n]+={3,}$")
    entry = re.compile(r"^'[^'\r\n]+':")

    def __init__(self):
        self.original = sys.stdout
        self.writer = threading.get_ident()
        self.buf = io.StringIO()
        self.overflow = False

    def __getattr__(self, name):
        return getattr(self.original, name)

    def write(self, text):
        if threading.get_ident() != self.writer:
            return self.original.write(text)
        if self.buf.tell() + len(text) > self.limit:
            self.overflow = True
        if not self.overflow:
            self.buf.write(text)
        return len(text)

    def catalog(self):
        lines = [line.strip() for line in self.buf.getvalue().splitlines()]
        if not any(self.entry.match(line) for line in lines):
            return None
        return "\n".join(line for line in lines if self.entry.match(line) or self.header.match(line))

# The code pattern needs a label. An account or an ID on an unrelated line is
# not a diagnostic code. Keep values as strings, including leading zeroes.
_CODE = re.compile(
    r"(?:CGPureSign|Login2|(?:錯誤|回覆|回報|憑證|訊息)(?:代碼|碼)|\b(?:error\s*code|code|rc)\b)"
    r"[\s：:=\[\](),，-]{0,8}([A-Za-z]?[0-9]{1,6})(?![0-9A-Za-z])", re.I)
_REPLY = re.compile(r"IsSucceed\s*[:：=]\s*(False|0|True|1)\s*[,，;]?\s*ReplyString\s*[:：=](.*)", re.I)
_REPLY_ID = re.compile(r"^[\s\[【(<]*([A-Za-z]?\d{2,6})(?=[\s\]】)>:：,，-]|$)")
_SAFE_DETAIL = re.compile(
    r"未完成測試環境申請|尚未申請測試環境|測試環境未開通|尚未開通交易權限|"
    r"帳號或密碼錯誤|帳號已鎖定|密碼已到期|密碼已過期|憑證驗證失敗|"
    r"找不到憑證|憑證已過期|請檢查帳號密碼|簽章失敗|連線逾時|系統維護中|非交易時間")
_RULES = [
    ("report", "error", r"未收到響應|未收到回應", "SDK 未收到查詢回覆。"),
    ("report", "error", r"\[系統訊息\]\s*發生錯誤[:：]", "SDK 回報查詢錯誤。"),
    ("connection", "error", r"登入過程中連線中斷|登入時斷線|connection reset|disconnected during login", "登入期間連線中斷。"),
    ("connection", "error", r"連線超時|連線逾時|連線失敗|connect(?:ion)? (?:timed out|failed|timeout)", "連線失敗或逾時。"),
    ("credentials", "error", r"帳號或密碼欄位不可為空|帳號密碼不得為空", "登入欄位缺少帳號或密碼。"),
    ("credentials", "error", r"尚未提供子帳號", "此版本未提供子帳號登入。"),
    ("credentials", "error", r"密碼.{0,6}(?:錯誤|不符|不正確|無效)|(?:invalid|incorrect) (?:user|password)|帳密錯誤", "SDK 回報帳號或密碼錯誤。"),
    ("credentials", "error", r"密碼.{0,5}(?:過期|到期)|password expired", "SDK 回報密碼已到期。"),
    ("credentials", "error", r"帳號.{0,6}(?:鎖定|停用|未開通)|account locked", "帳號被鎖定、停用或未開通。"),
    ("credentials", "error", r"未完成測試環境申請|未申請測試", "尚未完成測試環境申請。"),
    ("tls", "error", r"CERTIFICATE_VERIFY_FAILED|SSL.*(?:failed|error)|TLS.*(?:失敗|錯誤)|憑證鏈驗證失敗", "HTTPS／TLS 憑證驗證失敗。"),
    ("certificate", "error", r"CGEnvDetectATL|KGICGCAPIATL2|access violation|存取違例", "SDK 顯示本機簽章元件提示，需保留原始異常定位。"),
    ("certificate", "error", r"憑證.{0,8}(?:過期|到期)|certificate expired", "交易憑證已到期。"),
    ("certificate", "error", r"找不到.{0,6}憑證|未安裝.{0,4}憑證|no certificate", "找不到可用的交易憑證。"),
    ("certificate", "error", r"憑證錯誤代碼|簽章失敗|憑證驗證失敗|CA.{0,5}(?:錯誤|失敗)|CGPureSign\s*[:=]\s*[1-9]", "交易憑證或簽章驗證失敗。"),
    ("trade", "error", r"等待登入回報失敗|等待登入回報逾時", "等待登入回報失敗，尚無法確認原因。"),
    ("data", "error", r"Token.{0,8}(?:無效|過期|取得失敗|失敗)|invalid token|token expired", "Token 無效或取得失敗，行情與資料可能尚未初始化。"),
    ("data", "error", r"(?:行情|資料).{0,8}初始化失敗", "資料或行情初始化失敗。"),
    ("account", "error", r"輸入帳號錯誤|尚未登入python api", "SDK 未綁定指定帳號。"),
    ("trade", "error", r"登入失敗|登錄失敗|login failed|authentication failed|login2.*(?:failed|error)", "SDK 回報登入失敗。"),
    ("certificate", "info", r"CA 驗證通過", "CA 驗證通過，交易介面已初始化。"),
    ("trade", "info", r"交易連線重新登入成功", "交易重新登入成功，需重新選帳。"),
    ("initialization", "info", r"API 加載完成", "SDK 已回報 API 加載完成。"),
    ("data", "info", r"USMSMP 物件初始化完成", "USMSMP 已初始化。"),
    ("data", "info", r"MSMP 物件初始化完成", "MSMP 已初始化。"),
]
_RULES = [(s, level, re.compile(p, re.I), msg) for s, level, p, msg in _RULES]


class Report:
    def __init__(self, hidden=()):
        self.hidden = tuple(x for x in hidden if isinstance(x, str) and x)
        self.events = []
        self.first_error = None
        self.trade_failed = False
        self.reduced = 0
        self.truncated = False

    def feed(self, raw: bytes | str, source="screen"):
        if isinstance(raw, bytes):
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError:
                raw = raw.decode("cp950", "replace")
        if not raw.strip():
            return
        for secret in self.hidden:
            raw = raw.replace(secret, "[redacted]")
        reply = _REPLY.search(raw)
        failed_reply = bool(reply and reply[1].lower() in ("false", "0"))
        code = (_REPLY_ID.match(reply[2]) if reply else None) or _CODE.search(raw)
        code = code.group(1) if code else None
        if code and any(code == secret for secret in self.hidden):
            code = None
        for stage, level, pattern, message in _RULES:
            if pattern.search(raw):
                break
        else:
            if not failed_reply and not re.search(r"錯誤|異常|拒絕|失敗|逾時|error|exception|failed|failure|[Ee]rr[Cc]ode", raw, re.I) and not (code and code.strip("0")):
                self.reduced += 1
                return
            stage, level, message = "unknown", "warning", "SDK 印出其他異常，未推斷原因。"
        if failed_reply and (stage == "unknown" or level != "error"):
            stage, level, message = "trade", "error", "登入回報 IsSucceed 為否。"
        event = {"stage": stage, "level": level, "source": source, "message": message}
        if failed_reply:
            # Copy a recognized phrase only. Unknown prose may include an
            # unlabelled account holder's name even when it is all Chinese.
            detail = _SAFE_DETAIL.search(reply[2])
            if detail:
                event["reply_detail"] = detail.group()
        if failed_reply or (level == "error" and stage in {"trade", "connection", "credentials", "certificate"}):
            self.trade_failed = True
        if code is not None:
            event["code"] = code
        if level != "info" and (self.first_error is None or
                                self.first_error["level"] == "warning" and level == "error"):
            self.first_error = event
        if len(self.events) < 32:
            self.events.append(event)
        else:
            self.truncated = True

    def public(self):
        return {"events": list(self.events), "first_issue": self.first_error,
                "filtered_lines": self.reduced, "truncated": self.truncated}


class Console:
    """Drain both file descriptors continuously, including Python and worker output.

    The protocol writer is duplicated BEFORE this object is installed. Delimit
    the capture in the pipe itself; a timestamp on the reader thread alone can
    assign lines left in the OS buffer to the next principal.
    """
    def __init__(self):
        self._r, self._w = os.pipe()
        self._tag = b"#SPMCP#" + secrets.token_hex(24).encode()
        self._done = threading.Event()
        self._next = None
        self._active = None
        for stream in (sys.stdout, sys.stderr):
            if stream is not None:
                stream.flush()
                if hasattr(stream, "reconfigure"):
                    stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        if os.name == "nt":
            import msvcrt
            # Avoid adding \r twice on Windows.
            msvcrt.setmode(self._w, os.O_BINARY)
        for fd in (1, 2):
            os.dup2(self._w, fd)
        threading.Thread(target=self._drain, name="sdk-console", daemon=True).start()

    def _drain(self):
        buf = b""
        while chunk := os.read(self._r, 8192):
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.rstrip(b"\r")
                if line == self._tag:
                    self._active = self._next
                    self._done.set()
                elif self._active is not None:
                    self._active.feed(line)
            if len(buf) > 65536:
                if self._active is not None:
                    self._active.truncated = True
                    self._active.feed(buf)
                buf = b""

    def _switch(self, report):
        for stream in (sys.stdout, sys.stderr):
            if stream is not None:
                stream.flush()
        self._next = report
        self._done.clear()
        os.write(self._w, b"\n" + self._tag + b"\n")
        if not self._done.wait(2):
            raise RuntimeError("console barrier unavailable")

    @contextmanager
    def capture(self, report, settle_ms=0):
        self._switch(report)
        try:
            yield
        finally:
            if settle_ms:
                # Only login uses this bounded tail for asynchronous diagnostics.
                time.sleep(settle_ms / 1000)
            self._switch(None)
