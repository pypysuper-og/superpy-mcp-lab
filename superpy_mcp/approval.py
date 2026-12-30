"""Local user decision, deliberately outside tool-call arguments."""
from __future__ import annotations

import json
import time

from .registry import Problem

LABELS = {
    "account_label":"帳戶","market":"市場","symbol":"標的","session":"時段",
    "action":"動作","side":"買賣","quantity":"數量","quantity_shares":"股數","price":"價格",
    "time_in_force":"效期","condition":"交易別","currency":"交割幣別","position_effect":"倉別",
    "trade_date":"交易日","closing_price":"收盤價","contract":"合約","second_leg":"第二腿",
    "order_id":"原單識別","order_ids":"指定委託","remaining":"未成交量","price_type":"價格種類",
    "stop_price":"觸發價","daytrade":"當沖","native":"SDK 參數","effect":"影響範圍",
    "reduction":"減少數量","remaining_after":"變更後剩餘","filled":"已成交數量",
    "lot_size":"每張股數","quantity_mode":"數量意義","cancel_scope":"撤單範圍",
    "targets":"範圍明細","price_checks":"價格核對",
}
TERMS = {"buy":"買進","sell":"賣出","limit_down":"跌停價","limit_up":"漲停價",
         "reference":"參考價","market":"市價","closing":"依收盤價","CASH":"現股",
         "Common":"普通整股","Odd":"盤中零股","Odd_AfterMarket":"盤後零股","Fixing":"盤後定價",
         "ROD":"當日有效","create":"新單","cancel":"撤單","cancel_all":"全部撤單","update":"改單",
         "reduce":"減量","tw":"台股","us":"美股複委託","fut":"國內期選","ovfut":"海外期貨",
         "leave":"留下指定數量","reduce_by":"減少指定數量","target_total":"改為指定總量",
         "Day":"日盤","Night":"夜盤","Regular":"一般交易","listed":"只撤所列原單","account":"全戶"}


def summary(preview):
    def show(key,value):
        if key=="price_checks":
            lo,hi,tick=value["limit_down"],value["limit_up"],value["tick"]
            bounds=f"當日範圍 {lo} 至 {hi}" if lo and hi else "當日上下限未完整核對"
            return bounds+"，"+(f"升降單位 {tick}" if tick else "升降單位未核對")
        if key=="targets":
            return "\n".join(f'{r["order_id"]}　{r["symbol"]}　{TERMS.get(r["session"],r["session"])}　剩 {r["remaining"]}'
                             for r in value)
        if key not in ("symbol","account_label","order_id","trade_date","effect") and isinstance(value,str) and value in TERMS:
            return TERMS[value]
        if isinstance(value,str):
            return value
        if isinstance(value,dict) and set(value)=={"unit","value"}:
            return str(value["value"])+" "+{"share":"股","lot":"張","contract":"口"}[value["unit"]]
        return json.dumps(value,ensure_ascii=False,sort_keys=True)
    return "\n".join(f"{v}　{show(k,preview[k])}" for k,v in LABELS.items() if preview.get(k) is not None)


def ask(preview, stop, deadline):
    """Recheck cancellation both while the dialog is open and at dispatch."""
    root=None
    try:
        import tkinter as tk
        from tkinter import ttk
        root=tk.Tk()
        root.title("SuperPy · 正式委託確認")
        root.geometry("620x650")
        frame=ttk.Frame(root,padding=16)
        frame.pack(expand=True,fill="both")
        ttk.Label(frame,text="正式交易可能成交，請核對本次委託。",font=("Microsoft JhengHei",15,"bold")).pack(anchor="w")
        text=tk.Text(frame,wrap="char",width=54,height=20,padx=10,pady=10,font=("Microsoft JhengHei",12))
        bar=ttk.Scrollbar(frame,command=text.yview)
        text.configure(yscrollcommand=bar.set)
        controls=ttk.Frame(frame)
        controls.pack(side="bottom",fill="x",pady=12)
        bar.pack(side="right",fill="y")
        text.pack(expand=True,fill="both",pady=10)
        text.insert("1.0",summary(preview))
        text.config(state="disabled")
        approved=False
        def finish(yes=False):
            nonlocal approved
            approved = yes and not stop() and time.monotonic()<deadline
            root.quit()
        def tick():
            if stop() or time.monotonic()>=deadline:
                finish()
            else:
                root.after(120,tick)
        root.protocol("WM_DELETE_WINDOW",finish)
        root.bind("<Escape>",lambda e:finish())
        ttk.Button(controls,text="確認送出正式委託",command=lambda:finish(True)).pack(side="right")
        cancel=ttk.Button(controls,text="先停",command=finish)
        cancel.pack(side="left")
        cancel.focus_set()
        root.after(0,tick)
        root.mainloop()
        return approved
    except Exception as exc:
        raise Problem("approval_unavailable","本機確認視窗無法使用，未送單。") from exc
    finally:
        if root is not None:
            root.destroy()
