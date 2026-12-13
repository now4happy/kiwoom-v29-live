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

systemd 실측(다음 워커): 잠금 프로세스를 `systemd-run --user --unit=v29-item73-locker python3 -c ...` 처럼 격리 유닛으로
띄우고 `measure --external-lock` 으로 같은 연산을 잰다 (잠금 시작·해제는 그 유닛이 한다). 실전 유닛·서비스는 쓰지 않는다.
"""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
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
    ns = ap.parse_args(argv)
    try:
        if ns.cmd == "synth":
            out = synth(ns.db, ns.orders, ns.events, ns.alerts)
        elif ns.cmd == "measure":
            out = measure(ns.db, ns.hold_s, ns.external_lock)
        else:
            out = copy_time(ns.db)
    except Refuse as e:
        print("거부: %s" % e, file=sys.stderr)
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
