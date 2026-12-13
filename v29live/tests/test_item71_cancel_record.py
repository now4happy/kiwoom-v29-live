"""Item 71 할 일 2: 취소 기록 실패 주입 시험.

상황: 취소(kt10003)를 보낸 직후, 그 결과(응답 불명·거부·정상)를 DB 에 기록하는 쓰기가
실패(다른 프로세스의 SQLite 쓰기 잠금이 busy timeout 10초보다 길게 유지)하거나, 기록 전에 프로세스가 죽는다.

알려진 문제(bd78b60): 취소 응답 불명 뒤 note 쓰기가 sqlite3.OperationalError 로 실패하면 '취소 응답 불명' 사실이
메모리에서도 DB 에서도 사라진다. 다음 대조부터는 보통의 '취소 확인 대기'로 보여 즉시 HALT 대신
기한(cancel_wait_timeout_s) 만료 HALT 로 늦어진다. 프로세스가 죽은 뒤 재시작해도 같다.

확인하는 것:
- 즉시 HALT·신규 주문 차단 (기한까지 시계를 옮기지 않아도)
- 중복 취소 0건 (kt10003 1건), 중복·신규 주문 0건
- 취소 접수·체결 상태가 불명인 동안 차단 유지, 감시견(외부 프로세스)이 CANCEL_UNCONFIRMED 경보를 대체 웹훅으로 보냄
- 실제로 취소·체결이 확인되면 HALT 없이 정리(오탐 방지), 체결 반영 1회

가짜 키움·임시 SQLite·메모리 전송만 쓴다. 실제/모의 키움·텔레그램·외부 네트워크 호출 0건.
"""
import os
import sqlite3
import subprocess
import sys
import time
import unittest
from datetime import timedelta
from unittest.mock import patch

from v29live import config as C
from v29live.store import Store
from v29live.watchdog import Watchdog

from . import helpers as H
from .test_cancel_watcher import HardStop, _Base, _TGStub, no_fill
from .test_round2 import CODE

RISK = {"order_cancel_after_s": 60, "cancel_wait_timeout_s": 120, "watch_interval_s": 15}

LOCKER = r"""
import sqlite3, sys, time
con = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=1)
con.execute('begin immediate')
open(sys.argv[2], 'w').write('locked')
time.sleep(float(sys.argv[3]))
con.execute('rollback')
con.close()
"""


class DbLocker:
    """다른 프로세스가 같은 SQLite 파일에 BEGIN IMMEDIATE 를 잡고 hold_s 초 동안 놓지 않는다."""

    def __init__(self, db_path, hold_s):
        self.db_path = db_path
        self.hold_s = hold_s
        self.proc = None
        self.flag = db_path + ".locked-flag"

    def acquire(self):
        if os.path.exists(self.flag):
            os.remove(self.flag)
        self.proc = subprocess.Popen([sys.executable, "-c", LOCKER, self.db_path, self.flag, str(self.hold_s)])
        t0 = time.monotonic()
        while not os.path.exists(self.flag):
            if time.monotonic() - t0 > 10:
                raise RuntimeError("locker did not acquire")
            time.sleep(0.01)

    def wait(self):
        if self.proc is not None:
            self.proc.wait(timeout=self.hold_s + 30)


HELD_LOCKER = r"""
import os, sqlite3, sys, time
con = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=1)
con.execute('begin immediate')
open(sys.argv[2], 'w').write('locked')
t0 = time.monotonic()
while not os.path.exists(sys.argv[3]) and time.monotonic() - t0 < float(sys.argv[4]):
    time.sleep(0.02)
con.execute('rollback')
con.close()
"""


class HeldDbLocker:
    """DbLocker 와 같지만 release() 를 부를 때까지 잠금을 놓지 않는다 (안전 상한 max_s).

    item 72 (2단계)에서 확인한 것: SQLite 기본 busy 처리기는 실제 경과 시간이 아니라 자기가 요청한 sleep 합계로
    busy timeout(10초)을 센다. CPU 부하로 sleep 이 늦게 깨면 실제 대기는 10초를 넘고, 고정 시간(13초 등) 잠금이
    먼저 풀려 '기록 실패' 대신 '늦은 기록 성공'이 된다 (item 71 의 t_halt 13.07초 실패). 잠금을 시험이 직접 풀면
    부하와 상관없이 기록이 실패한다.
    """

    def __init__(self, db_path, max_s=60.0):
        self.db_path = db_path
        self.max_s = max_s
        self.proc = None
        self.flag = db_path + ".locked-flag"
        self.release_flag = db_path + ".release-flag"
        self.released_at = None

    def acquire(self):
        for f in (self.flag, self.release_flag):
            if os.path.exists(f):
                os.remove(f)
        self.released_at = None
        self.proc = subprocess.Popen([sys.executable, "-c", HELD_LOCKER, self.db_path, self.flag,
                                      self.release_flag, str(self.max_s)])
        t0 = time.monotonic()
        while not os.path.exists(self.flag):
            if time.monotonic() - t0 > 10:
                raise RuntimeError("locker did not acquire")
            time.sleep(0.01)

    @property
    def held(self):
        return self.proc is not None and self.released_at is None and self.proc.poll() is None

    def release(self):
        if self.proc is None:
            return
        with open(self.release_flag, "w") as f:
            f.write("release")
        self.proc.wait(timeout=self.max_s + 30)
        if self.released_at is None:
            self.released_at = time.monotonic()

    wait = release


class _Item71(_Base):
    def cancel_count(self, fake):
        return self.api_count(fake, "kt10003")

    def outbox(self, runner, needle):
        return [r for r in runner.store.recent_alerts(200) if needle in (r.get("msg") or "")]

    def assert_blocked_no_new_orders(self, runner, fake, clock, ticks=3):
        sent = len(fake.sent_orders())
        cancels = self.cancel_count(fake)
        for _ in range(ticks):
            self.advance_tick(runner, clock, seconds=60)
            runner.watch_orders(force=True)
        self.assertEqual(len(fake.sent_orders()), sent, "new order sent while cancel state unknown")
        self.assertEqual(self.cancel_count(fake), cancels, "duplicate cancel (kt10003)")
        self.assertIn(CODE, runner.halts())


class TestCancelRecordFailureUnderDbLock(_Item71):
    """실제 다른 프로세스의 SQLite 잠금(운영 busy timeout 10초보다 길게)으로 취소 결과 기록을 실패시킨다."""

    def test_cancel_unknown_then_record_fails_under_lock_halts_immediately(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        fake.fill_policy = no_fill
        runner.tick()
        oid = runner.link(CODE)
        self.assertEqual(runner.store.order(oid)["state"], "ACCEPTED")

        # 잠금은 시험이 풀 때까지 유지한다 (고정 13초 잠금은 부하로 busy 대기가 늘면 먼저 풀려 기록이 늦게 성공했다).
        locker = HeldDbLocker(os.path.join(directory, "v29.db"))
        self.addCleanup(locker.release)
        orig_cancel = runner.client.cancel

        def cancel_then_lock(code, ord_no):
            # 취소 전송 시점에 다른 프로세스가 DB 쓰기 잠금을 잡는다. 취소 응답은 불명(연결 끊김), 주문은 미체결 잔존.
            locker.acquire()
            fake.timeout_before_cancel = True
            try:
                return orig_cancel(code, ord_no)
            finally:
                fake.timeout_before_cancel = False

        halt_called = []
        orig_halt = runner.watcher._on_halt

        def timed_halt(code, reason):
            halt_called.append((time.monotonic(), locker.held, runner.store.health.snapshot()))
            # HALT 판정을 본 뒤 잠금 해제: 이전 13초 잠금과 같이 HALT 기록 자체는 잠금이 풀린 뒤 이뤄진다
            # (나머지 기록이 busy timeout 을 거듭 기다리지 않게).
            locker.release()
            return orig_halt(code, reason)

        clock.set(clock() + timedelta(seconds=60))   # 취소 시각 도달 (기한 = +120초 뒤)
        t0 = time.monotonic()
        with patch.object(runner.client, "cancel", side_effect=cancel_then_lock), \
                patch.object(runner.watcher, "_on_halt", side_effect=timed_halt):
            runner.watch_orders()
        t_done = time.monotonic() - t0
        self.assertTrue(halt_called, "HALT not raised in the same watch cycle")
        t_mono, held_at_halt, health_at_halt = halt_called[0]
        t_halt = t_mono - t0
        # 기한 만료까지 시계를 옮기지 않았는데도 같은 감시 주기 안에서 HALT·신규 주문 차단.
        self.assertIn(CODE, runner.halts(), "HALT delayed (cancel-unknown fact lost on record failure)")
        self.assertEqual(self.cancel_count(fake), 1)
        # 기한 HALT 였다면 시계로 120초 뒤. 여기서는 취소 결과 기록이 (busy timeout 뒤) 실패한 그 자리에서 HALT 한다:
        # 잠금이 아직 유지되는 동안, 취소 결과 기록 실패가 DbHealth 에 남은 상태로. (이전 단정 t_halt < 12.0 은 벽시계
        # 기준이라 부하로 busy 대기가 늘면 13초 고정 잠금이 먼저 풀려 '늦은 기록 성공' 경로로 바뀌었다 — HeldDbLocker 참고.)
        self.assertTrue(held_at_halt, "HALT only after the lock was released (waited for the DB)")
        self.assertGreaterEqual(health_at_halt["write_fail_count"], 1, "cancel-result record did not fail")
        self.assertEqual(self.cancel_count(fake), 1)
        print("\n[item71] lock held until released, busy timeout 10s: cancel->HALT(memory block) %.1fs, "
              "watch cycle %.1fs" % (t_halt, t_done))
        locker.release()

        # 잠금이 풀린 뒤: HALT 가 DB 에도 남고, 알림이 아웃박스에 들어간다. 취소 결과 미확인 표시는 유지.
        runner.watch_orders(force=True)
        self.assertIn(CODE, runner.store.get("halts", {}))
        row = runner.store.order(oid)
        self.assertEqual(row["state"], "CANCELING")
        self.assertEqual(row["cancel_pending"], 1)
        runner.alerts.flush()
        self.assertTrue(self.outbox(runner, "주문 중지"), "HALT alert lost")
        self.assert_blocked_no_new_orders(runner, fake, clock)

    def test_cancel_ok_then_record_fails_under_lock_no_false_halt_no_recancel(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        fake.partial = 2
        runner.tick()
        oid = runner.link(CODE)
        locker = DbLocker(os.path.join(directory, "v29.db"), hold_s=12.0)
        orig_cancel = runner.client.cancel

        def cancel_then_lock(code, ord_no):
            r = orig_cancel(code, ord_no)    # 취소 정상 접수
            locker.acquire()
            return r

        clock.set(clock() + timedelta(seconds=60))
        with patch.object(runner.client, "cancel", side_effect=cancel_then_lock):
            runner.watch_orders()
        locker.wait()
        # 같은 프로세스는 응답이 정상이었음을 알고 있으므로 HALT 하지 않는다. 잠금이 풀리면 정리·반영 1회.
        runner.watch_orders(force=True)
        runner.watch_orders(force=True)
        row = runner.store.order(oid)
        self.assertEqual(row["state"], "DONE")
        self.assertEqual(row["filled_qty"], 2)
        self.assertEqual(row["cancel_pending"], 0)
        self.assertNotIn(CODE, runner.halts())
        self.assertEqual(runner.traders[CODE].e.shares, 2)
        self.assertEqual(self.cancel_count(fake), 1)
        self.assert_clean_invariants(runner, fake)


class TestInMemoryStateWhileDbWritesFail(_Item71):
    """교차 검증 보강: DB 쓰기가 계속 실패하는 동안(잠금이 busy timeout 여러 번보다 길게) 메모리 상태만으로
    HALT·신규 주문 차단과 '취소 응답 불명'이 유지되는지. 잠금 대신 해당 쓰기만 sqlite3.OperationalError 로 실패시킨다."""

    def test_halt_blocks_new_orders_when_halt_db_write_fails(self):
        # 대조: HALT 가 없으면 첫 tick 에서 주문이 나간다.
        control, cfake, _, _, _ = self.open_runner(risk=RISK)
        control.tick()
        self.assertEqual(len(cfake.sent_orders()), 1)

        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        orig_put = runner.store.put

        def put_fails_for_halts(key, value):
            if key == "halts":
                raise sqlite3.OperationalError("database is locked")
            return orig_put(key, value)

        with patch.object(runner.store, "put", side_effect=put_fails_for_halts):
            runner.halt(CODE, "lab: halt write fails")          # 예외 없이 메모리 차단
            self.assertIn(CODE, runner.halts())
            self.assertNotIn(CODE, runner.store.get("halts", {}))
            runner.tick()
            self.advance_tick(runner, clock, seconds=60)
            self.assertEqual(len(fake.sent_orders()), 0, "new order sent while HALT only in memory")
        runner.watch_orders(force=True)                          # 쓰기가 다시 되면 DB 에 기록
        self.assertIn(CODE, runner.store.get("halts", {}))
        self.assertEqual(runner._unpersisted_halts, {})

    def test_cancel_unknown_kept_in_memory_while_record_keeps_failing(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        fake.fill_policy = no_fill
        runner.tick()
        oid = runner.link(CODE)
        orig_cancel = runner.client.cancel

        def cancel_unknown(code, ord_no):
            fake.timeout_before_cancel = True
            try:
                return orig_cancel(code, ord_no)
            finally:
                fake.timeout_before_cancel = False

        clock.set(clock() + timedelta(seconds=60))
        fail = sqlite3.OperationalError("database is locked")
        with patch.object(runner.client, "cancel", side_effect=cancel_unknown), \
                patch.object(runner.store, "record_cancel_response", side_effect=fail):
            runner.watch_orders()
            self.assertIn(CODE, runner.halts())
            self.assertEqual(runner.broker._cancel_resp[oid][0], "UNKNOWN")
            # 다음 대조에서도 기록은 계속 실패한다: 메모리의 '응답 불명'으로 즉시 HALT 판정을 유지해야 한다.
            res = runner.broker.settle(oid, runner.watcher._own_qty_fn(CODE), increment_checks=False)
            self.assertEqual(res[0], "halt", res)
            self.assertIn("취소 응답 불명", res[1])
        self.assertEqual(self.cancel_count(fake), 1)
        self.assertEqual(len(fake.sent_orders()), 1)


class TestCancelRecordLostByProcessExit(_Item71):
    """취소 응답을 받은 직후, 결과를 기록하기 전에 프로세스가 죽는다 (= 기록 실패 뒤 종료와 같은 디스크 상태)."""

    def kill_after_cancel_response(self, outcome):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        fake.fill_policy = no_fill
        if outcome == "partial_then_canceled":
            fake.fill_policy = lambda o: (o["qty"], o["price"])
            fake.partial = 2
        runner.tick()
        oid = runner.link(CODE)
        orig_cancel = runner.client.cancel

        def cancel_then_die(code, ord_no):
            if outcome == "unknown_open":
                fake.timeout_before_cancel = True
            elif outcome == "unknown_canceled":
                fake.timeout_after_cancel = True
            try:
                orig_cancel(code, ord_no)
            except Exception:
                pass
            finally:
                fake.timeout_before_cancel = False
                fake.timeout_after_cancel = False
            raise HardStop()

        clock.set(clock() + timedelta(seconds=60))
        with patch.object(runner.client, "cancel", side_effect=cancel_then_die), self.assertRaises(HardStop):
            runner.watch_orders()
        self.assertEqual(self.cancel_count(fake), 1)
        mid = runner.store.order(oid)
        self.assertEqual(mid["state"], "CANCELING")
        self.assertEqual(mid["cancel_pending"], 1)
        recovered, clock, _ = self.restart(runner, fake, clock, directory, seconds=20, risk=RISK)
        return recovered, fake, clock, directory, oid

    def test_unknown_cancel_order_still_open_halts_on_first_watch_after_restart(self):
        recovered, fake, clock, directory, oid = self.kill_after_cancel_response("unknown_open")
        recovered.watch_orders()   # 기한(+120초)까지 20초 지났을 뿐
        self.assertIn(CODE, recovered.halts(), "HALT delayed to deadline after restart")
        self.assertIn(CODE, recovered.store.get("halts", {}))
        self.assertEqual(self.cancel_count(fake), 1)
        recovered.alerts.flush()
        self.assertTrue(self.outbox(recovered, "주문 중지"))
        self.assert_blocked_no_new_orders(recovered, fake, clock)
        self.assertEqual(recovered.store.order(oid)["state"], "CANCELING")

    def test_unknown_cancel_actually_canceled_reconciles_without_halt(self):
        recovered, fake, clock, directory, oid = self.kill_after_cancel_response("unknown_canceled")
        recovered.watch_orders()
        row = recovered.store.order(oid)
        self.assertEqual(row["state"], "DONE")
        self.assertEqual(row["filled_qty"], 0)
        self.assertNotIn(CODE, recovered.halts())
        self.assertEqual(self.cancel_count(fake), 1)
        self.assert_clean_invariants(recovered, fake)

    def test_partial_fill_then_canceled_applies_once_without_recancel(self):
        recovered, fake, clock, directory, oid = self.kill_after_cancel_response("partial_then_canceled")
        recovered.watch_orders()
        recovered.watch_orders(force=True)
        row = recovered.store.order(oid)
        self.assertEqual(row["state"], "DONE")
        self.assertEqual(row["filled_qty"], 2)
        self.assertEqual(recovered.traders[CODE].e.shares, 2)
        self.assertEqual(self.cancel_count(fake), 1)
        self.assert_clean_invariants(recovered, fake)

    def test_watchdog_raises_cancel_unconfirmed_while_process_down(self):
        recovered, fake, clock, directory, oid = self.kill_after_cancel_response("unknown_open")
        recovered.store.close()   # 재시작한 프로세스도 다시 죽었다고 본다 (감시견만 살아 있음)
        sink = []
        cfg = C.load(os.path.join(directory, "config.json"))
        cfg["risk"]["alert_fallback_webhook"] = "http://127.0.0.1:9/unused"
        wd = Watchdog(cfg, now=clock, tg_transport=_TGStub("exception"),
                      fallback_transport=lambda url, payload: sink.append(payload),
                      pid_alive_fn=lambda p: False, lock_held_fn=lambda: False)
        clock.set(clock() + timedelta(seconds=60))
        rep = wd.check_once(now=clock(), ping=False)
        kinds = [i["kind"] for i in rep["incidents"]]
        self.assertIn("CANCEL_UNCONFIRMED", kinds)
        self.assertTrue(any("CANCEL_UNCONFIRMED" in str(p) for p in sink), sink)


class TestWatchdogCancelUnconfirmedCompat(unittest.TestCase):
    def test_legacy_db_without_column_does_not_break_watchdog(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        path = H.write_cfg(tmp.name, mode="mock")
        cfg = C.load(path)
        con = sqlite3.connect(cfg["db_path"])
        con.execute("create table orders (id integer primary key, code text, state text, ord_no text,"
                    " watch_deadline_at text, query_fail_since text, query_fail_count integer)")
        con.execute("insert into orders(code,state,ord_no) values('475050','CANCELING','0000001')")
        con.commit()
        con.close()
        wd = Watchdog(cfg, pid_alive_fn=lambda p: False, lock_held_fn=lambda: False)
        rep = wd.detect()
        self.assertNotIn("CANCEL_UNCONFIRMED", [i["kind"] for i in rep["incidents"]])
        self.assertIsNone(rep["db"].get("db_error"))

    def test_store_migration_adds_cancel_pending_default_zero(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        p = os.path.join(tmp.name, "legacy.db")
        con = sqlite3.connect(p)
        con.execute("create table orders (id integer primary key, code text, side text, qty integer, price real,"
                    " state text, ord_no text, created_at text, bar_day text, bar_m integer,"
                    " filled_qty integer default 0, avg_px real, note text, checks integer default 0, mode text)")
        con.execute("insert into orders(code,state,ord_no) values('475050','CANCELING','0000001')")
        con.commit()
        con.close()
        s = Store(p)
        self.addCleanup(s.close)
        self.assertEqual(s.order(1)["cancel_pending"], 0)


class TestFallbackOverrideTemplateDefault(unittest.TestCase):
    """빈 대체 웹훅 우회 설정(allow_real_without_fallback_webhook)의 기본값이 꺼져 있는지 템플릿·기본값에서 확인."""

    def test_example_and_defaults_are_off(self):
        import json
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "config.example.json"), encoding="utf-8") as f:
            ex = json.load(f)
        self.assertIs(ex["risk"]["allow_real_without_fallback_webhook"], False)
        self.assertEqual(ex["risk"]["alert_fallback_webhook"], "")
        self.assertIs(C.DEFAULTS["risk"]["allow_real_without_fallback_webhook"], False)


if __name__ == "__main__":
    unittest.main()
