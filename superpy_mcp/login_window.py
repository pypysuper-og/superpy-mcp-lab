"""Local-only Tk dialog. Constructed and destroyed on the SDK owner thread."""
from __future__ import annotations

import time
import tkinter as tk
from tkinter import font

from .registry import Problem
from .windows_login import SignIn

INPUT_SECONDS = 240
INK = "#102f40"
TEAL = "#00675d"
MUTED = "#415d6a"
SURFACE = "#ffffff"
SOFT = "#edf5f4"
LINE = "#9db4bb"
WARN = "#96440d"


class LoginWindow:
    def __init__(self, root, backend, cancel, *, can_save, replacing, retry, can_order=False):
        self.root = root
        self.cancel = cancel
        self.deadline = time.monotonic() + INPUT_SECONDS
        self.entry = None
        self.failure = None
        self.timer = None
        self.can_save = can_save
        live = backend == "sdk-live"
        stage = "正式環境" if live else "測試環境"
        root.withdraw()
        root.title("SuperPy MCP  ·  本機登入")
        root.configure(bg=SURFACE)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.report_callback_exception = lambda *_: self.close("unavailable")
        root.bind("<Escape>", lambda e: self.close())
        face = "Microsoft JhengHei UI"
        body = (face, 11)
        bold = (face, 11, "bold")
        small = (face, 10)
        p = max(18, int(font.Font(root, font=body).metrics("linespace") * 1.25))
        gap = max(6, p // 3)
        width = max(370, font.Font(root, font=body).measure("身") * 24)

        def label(parent, text, style=body, color=INK, **kw):
            return tk.Label(parent, text=text, font=style, bg=parent["bg"], fg=color,
                            anchor="w", justify="left", borderwidth=0, padx=0, pady=0, **kw)

        banner = tk.Frame(root, bg=INK, padx=p, pady=p//2)
        banner.pack(fill="x")
        label(banner, "SuperPy  /  MCP", ("Segoe UI", 13, "bold"), "#aff3e1").pack(side="left")
        capability = "交易已開放" if can_order else "未開放交易"
        self.badge = label(banner, stage + "   ·   " + capability, bold, "#ffffff")
        self.badge.pack(side="right")
        panel = tk.Frame(root, bg=SURFACE, padx=p, pady=p)
        panel.pack(fill="both", expand=True)
        label(panel, "登入凱基帳戶" if live else "登入凱基測試帳戶", (face, 18, "bold")).pack(fill="x")
        intro = ("帳密只在本機輸入，由 SuperPy SDK 連線券商。" if live else
                 "請使用獨立測試帳密與測試憑證，禁止使用正式資料。")
        label(panel, intro, small, MUTED if live else WARN, wraplength=width).pack(fill="x", pady=(gap, 0))

        def field(title, masked=False):
            label(panel, title, bold).pack(fill="x", pady=(2*gap, gap))
            box = tk.Frame(panel, bg=SURFACE, highlightthickness=1, highlightbackground=LINE,
                           highlightcolor=TEAL)
            box.pack(fill="x")
            widget = tk.Entry(box, font=("Segoe UI", 13), fg=INK, bg=SURFACE, relief="flat",
                              insertbackground=INK, show="●" if masked else "", exportselection=False,
                              width=26, highlightthickness=0, borderwidth=0)
            widget.pack(fill="x", expand=True, padx=gap, pady=gap)
            if masked:
                widget.bind("<<Copy>>", lambda e: "break")
                widget.bind("<<Cut>>", lambda e: "break")
            widget.bind("<FocusIn>", lambda e: box.configure(highlightbackground=TEAL))
            widget.bind("<FocusOut>", lambda e: box.configure(highlightbackground=LINE))
            return widget

        self.identity = field("身分證字號")
        self.password = field("登入密碼", masked=True)
        self.remember = tk.BooleanVar(root, value=False)
        self.checkbox = tk.Checkbutton(panel, text="記住帳號密碼", variable=self.remember,
            font=bold, fg=INK, bg=SURFACE, activebackground=SURFACE, anchor="w", selectcolor=SURFACE,
            borderwidth=0, highlightthickness=1, highlightbackground=SURFACE, highlightcolor=TEAL,
            state="normal" if can_save else "disabled")
        self.checkbox.pack(fill="x", pady=(2*gap, gap//2))
        note = ("勾選後，驗證成功才會更新已存資料。未勾選會保留原設定。" if replacing else
                "勾選後，驗證成功才會存入這台電腦的 Windows 認證管理員。")
        if not can_save:
            note = "目前無法讀取 Windows 認證管理員。仍可登入，本次不會儲存。"
        label(panel, note, small, MUTED if can_save else WARN, wraplength=width).pack(fill="x")
        if retry:
            msg = "前次登入未完整通過，請確認帳號密碼再登入。"
        elif can_order and live:
            msg = "此連線可送出正式委託。按下「登入」只會建立連線。"
        elif can_order:
            msg = "此連線可送出測試委託。登入時不會下單。"
        else:
            msg = "此連線未啟用下單、改單和撤單工具。"
        self.status = label(panel, msg, small, WARN if retry else TEAL, wraplength=width)
        self.status.pack(fill="x", pady=(2*gap, gap))
        actions = tk.Frame(panel, bg=SURFACE)
        actions.pack(fill="x", pady=(gap, 0))
        self.countdown = label(actions, "", small, MUTED)
        self.countdown.pack(side="left")
        for text, fn, fg, bg, hover in [
            ("登入", self.submit, SURFACE, TEAL, "#005349"),
            ("取消", self.close, INK, SOFT, "#dbe9e8"),
        ]:
            button = tk.Button(actions, text=text, command=fn, width=8, font=bold,
                               bg=bg, fg=fg, activebackground=hover, activeforeground=fg,
                               relief="flat", borderwidth=0, pady=gap, cursor="hand2")
            button.pack(side="right", padx=(gap, 0))
            if text == "登入":
                self.submit_button = button
            for key in ("<Return>", "<KP_Enter>"):
                button.bind(key, lambda e, command=fn: command())
        for widget in (self.identity, self.password):
            for key in ("<Return>", "<KP_Enter>"):
                widget.bind(key, lambda e: self.submit())
        root.update_idletasks()
        x = max(0, (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2)
        y = max(0, (root.winfo_screenheight() - root.winfo_reqheight()) // 2)
        root.geometry(f"+{x}+{y}")
        root.deiconify()
        root.lift()
        root.attributes("-topmost", True)
        self.raise_timer = root.after(450, lambda: root.attributes("-topmost", False))
        self.identity.focus_force()
        self.tick()

    def tick(self):
        remaining = max(0, int(self.deadline - time.monotonic() + .99))
        if self.cancel is not None and self.cancel.is_set():
            self.close()
        elif remaining == 0:
            self.close("timeout")
        else:
            self.countdown.configure(text=f"剩餘 {remaining // 60}:{remaining % 60:02d}")
            self.timer = self.root.after(150, self.tick)

    def submit(self):
        if self.cancel is not None and self.cancel.is_set():
            return self.close()
        if time.monotonic() >= self.deadline:
            return self.close("timeout")
        if not self.identity.get().strip() or not self.password.get().strip():
            self.status.configure(text="請填寫身分證字號與登入密碼。", fg=WARN)
            (self.password if self.identity.get().strip() else self.identity).focus_set()
            return
        self.entry = SignIn(self.identity.get().strip(), self.password.get(),
                            self.can_save and self.remember.get())
        self.close()

    def close(self, failure=None):
        self.failure = failure
        self.root.quit()


def prompt(backend, cancel, *, can_save, replacing, retry, can_order=False):
    root = tk.Tk()
    form = None
    try:
        form = LoginWindow(root, backend, cancel, can_save=can_save, replacing=replacing, retry=retry,
                           can_order=can_order)
        if cancel is None or not cancel.is_set():
            root.mainloop()
        if form.failure == "timeout":
            raise Problem("login_timeout", "登入視窗已逾時，未連線。請在準備好時重新要求登入。")
        if form.failure:
            raise Problem("login_ui_unavailable", "登入視窗無法使用，未連線。")
        return form.entry
    finally:
        if form is not None:
            if form.timer:
                root.after_cancel(form.timer)
            root.after_cancel(form.raise_timer)
            form.password.delete(0, "end")
            form.identity.delete(0, "end")
            form.entry = None
        # Do not leave an exception handler cycle owning a Tcl interpreter
        # that a different MCP thread might later garbage collect.
        root.__dict__.pop("report_callback_exception", None)
        root.destroy()
