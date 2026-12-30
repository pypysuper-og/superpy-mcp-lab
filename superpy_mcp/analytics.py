"""Optional native SDK analytics. Never launches SDK login for offline inputs."""
from pathlib import Path
import importlib
import re

from .registry import Problem
from .transport import token


def _frame(data, date_key, pd):
    frame = data.copy() if isinstance(data, pd.DataFrame) else pd.DataFrame(data)
    if date_key not in frame:
        raise Problem("invalid_date", "輸入資料缺少指定的日期欄。")
    frame[date_key] = pd.to_datetime(frame[date_key], errors="raise")
    return frame


def _backtest(engine, args):
    from .bridge import load_kgi
    if engine.mode == "offline":
        load_kgi()
        method = importlib.import_module("kgisuperpy.backtest.BT").backtest
    else:
        if engine.api is None or not hasattr(engine.api, "backtest"):
            raise Problem("unavailable", "請先登入並確認 SDK 回測可用。")
        method = engine.api.backtest
    import pandas as pd
    raw = args.pop("data")
    if isinstance(raw, dict) and set(raw) == {"ref"}:
        raw = engine.results.get(raw["ref"], ("matrix", "frame"))
    date_key = args["date"]
    if isinstance(raw, dict):
        data = {symbol: _frame(row, date_key, pd) for symbol, row in raw.items()}
    else:
        data = _frame(raw, date_key, pd)
    if isinstance(args.get("benchmark"), (dict,list)):
        args["benchmark"] = _frame(engine._frame(args["benchmark"]), date_key, pd)
    context={"research_only":True,"assumptions":{k:v for k,v in args.items()
              if isinstance(v,(str,int,float,bool))},"data_coverage":"verify_separately"}
    context["assumptions"].setdefault("_maxtrades","sdk_default")
    result = method(data, **args)
    if result is None:
        return {"value":None,**context}
    handle = engine.results.put("backtest", result)
    # Do not invoke any result method until explicitly requested.
    tables = {k:v for k,v in vars(result).items() if k in ("daily", "report", "trade", "position")}
    return {**engine.results.encode(tables), "backtest_ref":handle,**context}


def _destination(directory, name, ext):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
        raise Problem("invalid_output", "只允許輸出目錄下的單層英數名稱。")
    if re.fullmatch(r"(?:CON|NUL|AUX|PRN|COM[1-9]|LPT[1-9])", name, re.I):
        raise Problem("invalid_output", "名稱為系統保留字。")
    root = Path(directory).resolve(strict=True)
    dest = root / (name + ext)
    if dest.is_symlink() or dest.exists() or dest.resolve().parent != root:
        raise Problem("invalid_output", "目標已存在或不在輸出資料夾。")
    return dest


def dispatch(engine, tool, args):
    if tool.sdk == "backtest":
        return _backtest(engine, args)
    if engine.config.exports is None:
        raise Problem("unavailable", "未開放 SDK 結果輸出。")
    result = engine.results.get(args.pop("result_ref"), ("backtest",))
    dest = None
    if tool.method == "save":
        dest = _destination(engine.config.exports, args.pop("save_path", token("bt")), "")
        dest.mkdir(exist_ok=False)
        args["save_path"] = str(dest)
    elif tool.method == "dashboard":
        dest = _destination(engine.config.exports, args.pop("path", token("bt")), ".html")
        args["path"] = str(dest)
        args.setdefault("view", None)
    # In 2.1.5 plotly is a property. Reading it already requests the charts.
    # Never call its None return value or repeat the property lookup.
    member = getattr(result, tool.method)
    out = engine.results.encode(member if tool.method == "plotly" else member(**args))
    if dest:
        out["output_name"] = dest.name
    return out
