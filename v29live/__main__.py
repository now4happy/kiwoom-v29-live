"""실행:  python3 -X utf8 -m v29live --config /path/config.json
점검:  python3 -X utf8 -m v29live --config config.json --check      (네트워크·키 파일 사용 안 함)
해제:  python3 -X utf8 -m v29live --config config.json --clear-halt 475050
"""
import argparse
import logging
import signal
import sys
import threading

from . import config as C
from .lock import AlreadyRunning, SingleInstance


def check(cfg):
    from .trader import Trader, make_cfg
    print("mode=%s quote_env=%s db=%s heartbeat=%s" % (
        cfg["mode"], cfg["quote_env"], cfg["db_path"], C.resolve_heartbeat_path(cfg)))
    for s in cfg["symbols"]:
        t = Trader(make_cfg(s))
        e = t.e
        print("%s seed=%s core_ratio=%.2f%% 코어=%s 현금=%s 1층=%s f_lock=%s" % (
            s["code"], format(int(e.c.seed), ","), e.c.ratio * 100, format(int(e.core), ","),
            format(int(e.reserve), ","), format(int(e.budget), ","), e.c.f_lock))
    for w in C.alert_warnings(cfg) + C.watchdog_warnings(cfg):
        print("WARNING: %s" % w)
    blockers = C.real_start_blockers(cfg)
    for b in blockers:
        print("BLOCKED: %s" % b)
    return 1 if blockers else 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="v29live")
    ap.add_argument("--config", required=True)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--clear-halt", metavar="CODE")
    ap.add_argument("--watchdog", action="store_true")
    ap.add_argument("--watchdog-once", action="store_true")
    ap.add_argument("--watchdog-status", action="store_true")
    ap.add_argument("--fallback-test", action="store_true")
    ap.add_argument("--fallback-confirm", metavar="CODE")
    a = ap.parse_args(argv)
    try:
        cfg = C.load(a.config)
    except (C.ConfigError, OSError, ValueError) as e:
        print("설정 오류: %s" % e, file=sys.stderr)
        return 2
    if a.check:
        return check(cfg)
    if a.watchdog or a.watchdog_once or a.watchdog_status or a.fallback_test or a.fallback_confirm:
        from .watchdog import main as watchdog_main
        wd_args = ["--config", a.config] + (["--once"] if a.watchdog_once else [])
        if a.watchdog_status:
            wd_args.append("--status")
        if a.fallback_test:
            wd_args.append("--fallback-test")
        if a.fallback_confirm:
            wd_args += ["--fallback-confirm", a.fallback_confirm]
        return watchdog_main(wd_args)
    if not a.clear_halt:
        blockers = C.real_start_blockers(cfg)
        if blockers:
            for b in blockers:
                print("시작 거부: %s" % b, file=sys.stderr)
            return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(cfg["log_path"], encoding="utf-8")])
    try:
        lock = SingleInstance(cfg["lock_path"]).acquire()
    except AlreadyRunning as e:
        print(str(e), file=sys.stderr)
        return 3
    try:
        from .store import Store
        if a.clear_halt:
            s = Store(cfg["db_path"])
            h = s.get("halts", {})
            print("해제: %s %s" % (a.clear_halt, h.pop(a.clear_halt, "(중지 아님)")))
            s.put("halts", h)
            return 0
        from .runner import Runner, build_client
        log = logging.getLogger("v29live")
        client = build_client(cfg, lambda lv, m: getattr(log, lv)(m))
        runner = Runner(cfg, client=client)
        prev_term = None
        can_sig = hasattr(signal, "SIGTERM") and threading.current_thread() is threading.main_thread()
        if can_sig:
            prev_term = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGTERM, lambda _s, _f: runner.request_stop())
        try:
            runner.run_forever()
        finally:
            if can_sig:
                signal.signal(signal.SIGTERM, prev_term)
    except KeyboardInterrupt:
        return 0
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
