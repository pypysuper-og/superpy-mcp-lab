"""python -I -B run_mcp.py [options] [stdio|list|call NAME JSON|batch]."""
from pathlib import Path
import argparse
import os
import sys

# -I deliberately ignores PYTHONPATH and the current working directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from superpy_mcp.protocol import MAX_LINE, Server, emit, strict_loads
from superpy_mcp.registry import MODES, PROFILES, connection_defaults


def parse():
    p = argparse.ArgumentParser(description="SuperPy MCP · live account by default · sign in on request",
                                allow_abbrev=False)
    p.add_argument("--backend", choices=tuple(MODES),
                   help="sdk-live (default), sdk-test for the broker sandbox, or offline for synthetic data")
    p.add_argument("--login-source", choices=("env", "windows"),
                   help="default: Windows saved login or prompt for live accounts on Windows, env otherwise")
    p.add_argument("--markets", default="tw,us,fut,ovfut", help="comma-separated subset of tw,us,fut,ovfut")
    p.add_argument("--profile", choices=PROFILES, default="all")
    p.add_argument("--read-only", action="store_true", help="hide trading mutations and result exports")
    p.add_argument("--scenario", help="offline scenario, e.g. holdings (requires --backend offline)")
    p.add_argument("--offline-at", help="offline only, fixed ISO timestamp with UTC offset")
    p.add_argument("--market-rules", type=Path, help="operator-supplied dated market exceptions")
    p.add_argument("--state-dir", type=Path, help="local order receipt folder (offline defaults to memory)")
    p.add_argument("--ticks", type=int, help="number of synthetic ticks (requires --backend offline)")
    p.add_argument("--buffer", type=int, default=2048)
    p.add_argument("--inline", type=int, default=32000, help="inline result limit in Unicode characters")
    p.add_argument("--trace", action="store_true", help="offline only: method counts, entry timestamps")
    p.add_argument("--analytics", action="store_true", help="enable local SDK 2.1.5 backtest and decoders")
    p.add_argument("--exports", type=Path, help="opt in to SDK result operations under an existing directory")
    p.add_argument("--allow-test-orders", action="store_true", help="enable broker sandbox order tools")
    p.add_argument("--allow-live-orders", action="store_true",
                   help="sdk-live only: explicitly expose REAL order entry, changes and cancellation")
    p.add_argument("--login-tail-ms", type=int, default=80)
    share = p.add_mutually_exclusive_group()
    share.add_argument("--share", type=Path, help="offline owner: create a private CLI connection descriptor")
    share.add_argument("--connect", type=Path, help="attach a CLI command to a running offline owner")
    p.add_argument("command", nargs="?", default="stdio", choices=("stdio", "list", "call", "batch"))
    p.add_argument("tool", nargs="?")
    p.add_argument("payload", nargs="?", default="{}", help="JSON object or '-' for stdin")
    a = p.parse_args()
    try:
        a.backend, a.login_source = connection_defaults(a.backend, a.login_source, live_orders=a.allow_live_orders)
    except ValueError as exc:
        p.error(str(exc))
    if a.backend != "offline" and (a.scenario is not None or a.ticks is not None or a.trace):
        p.error("synthetic data options require --backend offline")
    if a.scenario is None:
        a.scenario = "normal"
    if a.ticks is None:
        a.ticks = 1
    if a.offline_at is not None:
        from superpy_mcp.sessions import instant
        if a.backend != "offline" or a.connect:
            p.error("--offline-at requires the offline owner")
        try:
            instant(a.offline_at)
        except ValueError:
            p.error("--offline-at needs an ISO date/time with offset")
    if a.market_rules and (a.connect or not a.market_rules.is_file()):
        p.error("market rules require an existing owner-side file")
    if a.login_source == "windows" and a.backend not in ("sdk-live", "sdk-test"):
        p.error("Windows sign-in requires --backend sdk-live or sdk-test")
    if (a.command == "call") != bool(a.tool):
        p.error("call requires a tool name")
    if a.connect and a.command not in ("call", "list"):
        p.error("--connect supports call/list")
    if a.share and a.command not in ("stdio", "batch"):
        p.error("--share requires a resident process")
    if (a.share or a.connect) and (a.backend != "offline" or a.analytics):
        p.error("shared mode is restricted to the offline fixture")
    if a.connect and (a.read_only or a.markets != "tw,us,fut,ovfut" or a.profile != "all"
                      or a.scenario != "normal" or a.trace or a.allow_test_orders or a.login_source != "env"
                      or a.state_dir is not None):
        p.error("configure broker and permissions only on the owner")
    if a.exports and (not a.analytics or not a.exports.is_dir() or a.read_only):
        p.error("--exports requires --analytics and an existing output folder")
    if a.allow_live_orders and (a.backend != "sdk-live" or a.read_only):
        p.error("--allow-live-orders requires --backend sdk-live without --read-only")
    if (a.allow_live_orders or a.allow_test_orders) and a.profile not in ("all", "trade"):
        p.error("order options require --profile all or trade")
    if a.allow_test_orders and (a.backend != "sdk-test" or a.read_only):
        p.error("--allow-test-orders requires --backend sdk-test without --read-only")
    if not (1 <= a.buffer <= 65536 and 0 <= a.ticks <= 10000 and
            256 <= a.inline <= 1000000 and 0 <= a.login_tail_ms <= 2000):
        p.error("out of bounds: buffer, ticks, inline, or login-tail-ms")
    if set(a.markets.split(",")) - {"tw", "us", "fut", "ovfut"}:
        p.error("invalid market")
    if a.backend == "sdk-test" and set(a.markets.split(",")) == {"us"}:
        p.error("US broker simulation is unavailable")
    return a


def write_error(wire, code):
    emit(wire, {"ok":False, "error":{"code":code, "message":"未取得有效結果，勿自動重送。"}})
    return 1


def main():
    a = parse()
    if os.name == "nt":
        import msvcrt
        msvcrt.setmode(1, os.O_BINARY)
        msvcrt.setmode(0, os.O_BINARY)
    wire = os.fdopen(os.dup(1), "wb")
    if a.command == "call":
        try:
            raw = sys.stdin.buffer.read(MAX_LINE+1) if a.payload == "-" else a.payload
            if len(raw) > MAX_LINE:
                raise ValueError()
            arguments = strict_loads(raw)
        except (ValueError, RecursionError):
            return write_error(wire, "invalid_json")
        req = {"op":"call", "name":a.tool, "arguments":arguments}
    else:
        req = {"op":"list"}
    if a.connect:
        from superpy_mcp.local import send
        try:
            out = send(a.connect, req)
        except Exception:
            return write_error(wire, "local_session_unavailable")
        emit(wire, out)
        return 0 if out["ok"] else 1
    from superpy_mcp.bridge import Bridge, Settings
    from superpy_mcp.diagnostics import Console
    from superpy_mcp.offline import SCENARIOS
    if a.scenario not in SCENARIOS:
        return write_error(wire, "invalid_scenario")
    config = Settings(a.backend, tuple(a.markets.split(",")), a.profile, a.read_only,
                      a.scenario, a.ticks, a.buffer, a.inline, a.analytics, a.exports,
                      a.allow_test_orders, a.trace, a.login_tail_ms, live_orders=a.allow_live_orders,
                      login_source=a.login_source, offline_at=a.offline_at, market_rules=a.market_rules,
                      state_dir=a.state_dir)
    errors = os.dup(2)
    console = Console()
    bridge = Bridge(config, console)
    shared = None
    try:
        if a.share:
            from superpy_mcp.local import Shared
            shared = Shared(a.share, bridge)
        if a.command == "stdio":
            # On Windows a first NumPy import in the SDK worker can wait for
            # the blocking stdio reader to exit. Initialize pandas/NumPy before
            # that read. No SDK, login or credentials are touched by this step.
            if os.name == "nt" and (a.analytics or a.backend != "offline"):
                from importlib.util import find_spec
                if find_spec("kgisuperpy") is not None and find_spec("pandas") is not None:
                    import pandas  # noqa: F401
            Server(bridge, wire).serve(sys.stdin.buffer)
            return 0
        if a.command == "list":
            emit(wire, {"ok":True, "backend":bridge.mode, "tools":bridge.descriptions})
            return 0
        if a.command == "call":
            value = bridge.execute(req["name"], req["arguments"])
            emit(wire, value)
            return 0 if value["ok"] else 1
        failures = 0
        while line := sys.stdin.buffer.readline(MAX_LINE+1):
            if len(line) > MAX_LINE:
                return write_error(wire, "too_large")
            try:
                item = strict_loads(line)
                if not isinstance(item, dict):
                    raise ValueError()
            except (ValueError, RecursionError):
                return write_error(wire, "invalid_json")
            val = bridge.execute(item.get("name"), item.get("arguments", {}))
            emit(wire, val)
            if not val["ok"] or val.get("outcome") == "unknown":
                failures += 1
                if bridge.mode != "offline":
                    break
        return int(failures != 0)
    except (BrokenPipeError, KeyboardInterrupt):
        return 1
    except Exception:
        if a.command != "stdio":
            return write_error(wire, "startup_or_transport_error")
        os.write(errors, b"SuperPy MCP transport unavailable\n")
        return 1
    finally:
        if shared:
            shared.close()
        bridge.close()
        wire.close()
        os.close(errors)


if __name__ == "__main__":
    raise SystemExit(main())
