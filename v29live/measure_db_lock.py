"""item 73 측정 준비: 운영 크기의 '합성' DB 와 실제 다른 프로세스의 SQLite 쓰기 잠금에서 지연을 잰다 (주문 없음).

이 도구는 **실전 DB 를 열지 않는다.** `synth` 가 새로 만든 DB(옆에 `<db>.synthetic` 표시 파일)만 `measure`·`copy-time`
대상이 된다. 표시 파일은 DB 를 열지 않고 확인한다 (실전 DB 는 크기를 보려고도 열지 않는다는 규칙).

    # 1) 합성 DB (행 수는 운영 DB 크기를 추정해 사람이 정한다. 기본: 주문 50,000, 이벤트 200,000, 알림 20,000)
    python3 -X utf8 -m v29live.measure_db_lock synth --db /tmp/v29-measure/synth.db [--orders N --events N --alerts N]
    # 2) 다른 프로세스가 BEGIN IMMEDIATE 를 hold 초 동안 잡은 상태에서 매매 프로세스 연산의 지연·결과
    python3 -X utf8 -m v29live.measure_db_lock measure --db /tmp/v29-measure/synth.db --hold-s 15 [--json]
    # 3) WAL 작업 사본(legacy_check copy) 시간
    python3 -X utf8 -m v29live.measure_db_lock copy-time --db /tmp/v29-measure/synth.db

measure 가 재는 것 (각 연산을 잠금 중에 한 번씩, 벽시계 초):
- probe_write (heartbeat 의 쓰기 잠금 확인, busy 0.2초)      -> 결과·지연
- write_check (heartbeat 의 실제 쓰기 확인, busy 0.2초)      -> 결과·지연
- Store.put (운영 busy timeout 10초의 실제 쓰기)              -> 결과·지연 (잠금이 10초보다 길면 실패해야 함)
- 감시견식 읽기 (mode=ro, timeout 0.5초, 미정리 주문 조회)    -> 지연 (WAL 에서는 쓰기 잠금이 읽기를 막지 않음)
- Store 열기 (재시작의 첫 단계: 스키마 확인·열 추가)          -> 결과·지연
- 잠금 해제 뒤 첫 put 지연

systemd 실측 (item 73 2단계): `systemd` 하위 명령은 잠금 프로세스를 시험 전용 **임시(transient) 사용자 유닛**
(`systemd-run --user`, 이름은 systemd_lab 접두사 `v29-item71-test-dblock-...`, 디스크에 유닛 파일 없음)으로 띄운다.
    python3 -X utf8 -m v29live.measure_db_lock systemd --db /tmp/v29-measure/synth.db [--hold-s 60]
재는 것: 유닛 시작 -> 잠금 획득 시간, 잠금 중 위 연산들(measure 와 같음), 그리고 운영자가 잠금을 잡은 유닛을
`systemctl --user stop`(SIGTERM) / `systemctl --user kill --signal=SIGKILL` 했을 때 그 사이 busy timeout(10초) 안에서
기다리던 매매 프로세스 쓰기(Store.put)가 성공하기까지의 시간(잠금 해제 지연). 끝나면 성공·실패와 무관하게
그 유닛들을 멈추고(reset-failed 포함) 남은 유닛이 없는지 확인해 결과에 적는다. 실전 유닛·서비스는 쓰지 않는다.
"""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

from .store import Store

MARK_SUFFIX = ".synthetic"
LOCKER = r"""
import os, sqlite3, sys, time
con = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=1)
con.execute('begin immediate')
open(sys.argv[2], 'w').write('locked')
time.sleep(float(sys.argv[3]))
con.execute('rollback')
con.close()
"""


class Refuse(Exception):
    pass


def _require_synthetic(db):
    if not os.path.isfile(db + MARK_SUFFIX):
        raise Refuse("합성 DB 표시 파일(%s)이 없음: synth 로 만든 DB 에만 쓴다 (실전 DB 금지)" % (db + MARK_SUFFIX))


def synth(db, orders=50000, events=200000, alerts=20000):
    if os.path.exists(db) or os.path.exists(db + MARK_SUFFIX):
        raise Refuse("이미 있음 (덮어쓰지 않음): %s" % db)
    with open(db + MARK_SUFFIX, "w", encoding="utf-8") as f:
        f.write("item73 synthetic measurement db\n")
    s = Store(db, synchronous="NORMAL")
    try:
        t0 = time.monotonic()
        with s.tx():
            s.con.executemany(
                "insert into orders(code,side,qty,price,state,ord_no,created_at,submitted_at,bar_day,bar_m,"
                "filled_qty,avg_px,mode,settled_at,applied_at) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (("%06d" % (i % 40), "B" if i % 2 else "S", 1 + i % 50, 10000 + i % 300, "DONE", "%07d" % i,
                  "2026-01-01T09:00:00+09:00", "2026-01-01T09:00:01+09:00", "2026-01-01", 540 + i % 380,
                  1 + i % 50, 10000.0, "mock", "2026-01-01T09:01:00+09:00", "2026-01-01T09:01:01+09:00")
                 for i in range(orders)))
            s.con.executemany("insert into events(at,code,kind,msg) values(?,?,?,?)",
                              (("2026-01-01T09:00:00+09:00", "%06d" % (i % 40), "info", "synthetic event %d" % i)
                               for i in range(events)))
            s.con.executemany("insert into alerts(created_at,code,level,msg,status) values(?,?,?,?,'SENT')",
                              (("2026-01-01T09:00:00+09:00", None, "info", "synthetic alert %d" % i)
                               for i in range(alerts)))
            s.put("measure_synthetic", "item73")
        s.con.execute("pragma wal_checkpoint(TRUNCATE)")
        took = time.monotonic() - t0
    finally:
        s.close()
    return {"db": db, "bytes": os.path.getsize(db), "orders": orders, "events": events, "alerts": alerts,
            "build_s": round(took, 3)}


def _timed(fn):
    t0 = time.monotonic()
    try:
        out = fn()
        err = None
    except Exception as e:     # 결과로 기록한다
        out, err = None, "%s: %s" % (type(e).__name__, e)
    return {"s": round(time.monotonic() - t0, 3), "result": out, "error": err}


def measure(db, hold_s=15.0, external_lock=False):
    _require_synthetic(db)
    flag = db + ".locked-flag"
    proc = None
    if not external_lock:
        if os.path.exists(flag):
            os.remove(flag)
        proc = subprocess.Popen([sys.executable, "-c", LOCKER, db, flag, str(hold_s)])
        t0 = time.monotonic()
        while not os.path.exists(flag):
            if time.monotonic() - t0 > 10:
                proc.kill()
                raise Refuse("잠금 프로세스가 잠금을 잡지 못함")
            time.sleep(0.01)
    lock_t0 = time.monotonic()
    s = Store(db, synchronous="NORMAL") if external_lock else None
    out = {"hold_s": hold_s, "bytes": os.path.getsize(db)}
    try:
        if s is None:
            out["store_open_under_lock"] = _timed(lambda: Store(db, synchronous="NORMAL").close() or "ok")
            s = Store(db, synchronous="NORMAL") if out["store_open_under_lock"]["error"] is None else None
        if s is not None:
            out["probe_write"] = _timed(s.probe_write)
            out["write_check"] = _timed(lambda: s.write_check("measure"))
            out["put_prod_busy_timeout"] = _timed(lambda: s.put("measure_put", time.time()) or "ok")

        def wd_read():
            con = sqlite3.connect("file:%s?mode=ro" % os.path.abspath(db), uri=True, timeout=0.5)
            try:
                return con.execute("select count(*) from orders where state in "
                                   "('SENDING','ACCEPTED','UNKNOWN','CANCELING','HALT')").fetchone()[0]
            finally:
                con.close()
        out["watchdog_read"] = _timed(wd_read)
        out["elapsed_under_lock_s"] = round(time.monotonic() - lock_t0, 3)
        if proc is not None:
            proc.wait(timeout=hold_s + 60)
            out["lock_released_after_s"] = round(time.monotonic() - lock_t0, 3)
        if s is None:
            s = Store(db, synchronous="NORMAL")
        out["put_after_release"] = _timed(lambda: s.put("measure_put", time.time()) or "ok")
        out["db_health"] = s.health.snapshot()
    finally:
        if s is not None:
            s.close()
        if proc is not None and proc.poll() is None:
            proc.kill()
        if os.path.exists(flag):
            os.remove(flag)
    return out


SYSTEMD_PREFIX = "v29-item71-test-dblock-"     # systemd_lab 의 시험 전용 접두사 (v29-item71-test-) 아래


def _sd_env():
    from .systemd_lab.lab import user_env
    return user_env()


def _sctl(*args, timeout=30):
    for a in args:
        if a.endswith(".service") and not a.startswith(SYSTEMD_PREFIX):
            raise Refuse("시험 전용 접두사가 아닌 유닛: %s" % a)
    return subprocess.run(["systemctl", "--user"] + list(args), env=_sd_env(), capture_output=True, text=True,
                          timeout=timeout)


def _sd_start_locker(unit, db, flag, hold_s):
    if not unit.startswith(SYSTEMD_PREFIX):
        raise Refuse("시험 전용 접두사가 아닌 유닛: %s" % unit)
    if os.path.exists(flag):
        os.remove(flag)
    t0 = time.monotonic()
    r = subprocess.run(["systemd-run", "--user", "--unit=" + unit, "--collect", "--quiet",
                        "--property=RuntimeMaxSec=%d" % int(hold_s + 120),
                        sys.executable, "-c", LOCKER, os.path.abspath(db), os.path.abspath(flag), str(hold_s)],
                       env=_sd_env(), capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise Refuse("systemd-run 실패: %s" % (r.stderr or r.stdout).strip())
    while not os.path.exists(flag):
        if time.monotonic() - t0 > 20:
            raise Refuse("유닛이 잠금을 잡지 못함: %s" % unit)
        time.sleep(0.005)
    return round(time.monotonic() - t0, 3)


def _sd_main_pid(unit):
    r = _sctl("show", unit, "-p", "MainPID", "--value")
    try:
        return int((r.stdout or "0").strip() or 0)
    except ValueError:
        return 0


def _sd_release(unit, how, s):
    """유닛이 잠금을 잡은 채로 매매 프로세스 쓰기(busy 10초)를 시작하고 1초 뒤 유닛을 멈춘다 -> 쓰기 성공까지의 지연."""
    box = {}

    def writer():
        box.update(_timed(lambda: s.put("measure_put", time.time()) or "ok"))
        box["done_at"] = time.monotonic()

    th = threading.Thread(target=writer, daemon=True)
    t_start = time.monotonic()
    th.start()
    time.sleep(1.0)
    pid = _sd_main_pid(unit)
    t_stop = time.monotonic()
    if how == "stop":
        r = _sctl("stop", unit)
    else:
        r = _sctl("kill", "--signal=SIGKILL", unit)
    t_cmd = time.monotonic()
    th.join(timeout=15)
    out = {"how": how, "locker_pid_seen": pid > 0, "systemctl_rc": r.returncode,
           "systemctl_cmd_s": round(t_cmd - t_stop, 3), "put": {k: box.get(k) for k in ("s", "result", "error")}}
    if "done_at" in box:
        out["put_done_after_stop_cmd_s"] = round(box["done_at"] - t_stop, 3)
        out["put_waited_total_s"] = round(box["done_at"] - t_start, 3)
    return out


def measure_systemd(db, hold_s=60.0):
    """systemd 사용자 매니저 아래 격리 유닛이 잡은 쓰기 잠금에서 같은 연산을 잰다. 유닛은 반드시 정리한다."""
    _require_synthetic(db)
    tag = "%d-%d" % (os.getpid(), int(time.time()))
    units = [SYSTEMD_PREFIX + tag + "-a.service", SYSTEMD_PREFIX + tag + "-b.service"]
    flag = db + ".locked-flag"
    out = {"hold_s": hold_s, "bytes": os.path.getsize(db), "units": [u[len(SYSTEMD_PREFIX):] for u in units]}
    s = None
    try:
        out["unit_start_to_lock_s"] = _sd_start_locker(units[0], db, flag, hold_s)
        lock_t0 = time.monotonic()
        out["store_open_under_lock"] = _timed(lambda: Store(db, synchronous="NORMAL").close() or "ok")
        s = Store(db, synchronous="NORMAL")
        out["probe_write"] = _timed(s.probe_write)
        out["write_check"] = _timed(lambda: s.write_check("measure"))
        out["put_prod_busy_timeout"] = _timed(lambda: s.put("measure_put", time.time()) or "ok")

        def wd_read():
            con = sqlite3.connect("file:%s?mode=ro" % os.path.abspath(db), uri=True, timeout=0.5)
            try:
                return con.execute("select count(*) from orders where state in "
                                   "('SENDING','ACCEPTED','UNKNOWN','CANCELING','HALT')").fetchone()[0]
            finally:
                con.close()
        out["watchdog_read"] = _timed(wd_read)
        out["elapsed_under_lock_s"] = round(time.monotonic() - lock_t0, 3)
        out["release_by_stop"] = _sd_release(units[0], "stop", s)
        out["unit_b_start_to_lock_s"] = _sd_start_locker(units[1], db, flag, hold_s)
        out["release_by_sigkill"] = _sd_release(units[1], "sigkill", s)
        out["put_after_release"] = _timed(lambda: s.put("measure_put", time.time()) or "ok")
        out["db_health"] = s.health.snapshot()
    finally:
        if s is not None:
            s.close()
        for u in units:
            _sctl("stop", u)
            _sctl("reset-failed", u)
        if os.path.exists(flag):
            os.remove(flag)
        r = _sctl("list-units", "--all", "--plain", "--no-legend", SYSTEMD_PREFIX + "*")
        out["leftover_units"] = [ln.split()[0] for ln in (r.stdout or "").splitlines() if ln.strip()]
    return out


def copy_time(db):
    _require_synthetic(db)
    from . import legacy_check as LC
    d = tempfile.mkdtemp(prefix="v29-measure-copy-", dir=os.path.dirname(os.path.abspath(db)))
    dst = os.path.join(d, "copy.db")
    t0 = time.monotonic()
    info = LC.make_copy(db, dst)
    took = time.monotonic() - t0
    t1 = time.monotonic()
    rep = LC.report(dst)
    took_r = time.monotonic() - t1
    os.remove(dst)
    os.rmdir(d)
    return {"copy_s": round(took, 3), "report_s": round(took_r, 3), "wal_present": info["wal_present"],
            "bytes": os.path.getsize(db), "report_exit_code": rep["exit_code"]}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="v29live.measure_db_lock")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("synth")
    a.add_argument("--db", required=True)
    a.add_argument("--orders", type=int, default=50000)
    a.add_argument("--events", type=int, default=200000)
    a.add_argument("--alerts", type=int, default=20000)
    m = sub.add_parser("measure")
    m.add_argument("--db", required=True)
    m.add_argument("--hold-s", type=float, default=15.0)
    m.add_argument("--external-lock", action="store_true", help="잠금은 다른 곳(systemd 격리 유닛)이 잡는다")
    c = sub.add_parser("copy-time")
    c.add_argument("--db", required=True)
    y = sub.add_parser("systemd")
    y.add_argument("--db", required=True)
    y.add_argument("--hold-s", type=float, default=60.0)
    ns = ap.parse_args(argv)
    try:
        if ns.cmd == "synth":
            out = synth(ns.db, ns.orders, ns.events, ns.alerts)
        elif ns.cmd == "measure":
            out = measure(ns.db, ns.hold_s, ns.external_lock)
        elif ns.cmd == "systemd":
            out = measure_systemd(ns.db, ns.hold_s)
        else:
            out = copy_time(ns.db)
    except Refuse as e:
        print("거부: %s" % e, file=sys.stderr)
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
