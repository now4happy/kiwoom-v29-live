"""Item 72 (2/3단계 시험 보강 워커): DB 장애 대조의 빈틈 시험.

1단계 시험(test_item72_db_outage) 위에 다음을 더 본다.
- 재시작이 DB 쓰기 잠금으로 실패하면(Runner.start 의 OperationalError) 감시견이 그 원인을 DB_UNAVAILABLE 로 바로 알린다.
  (1단계 한계: 시작 실패는 PROCESS_DOWN 으로만 보였고, 프로세스가 죽어 heartbeat 의 DB 상태는 쓰이지 않았다.)
- 쓰기를 시도하지 않는 동안(미정리 주문 없음)에도 긴 쓰기 잠금이 heartbeat 의 쓰기 잠금 확인(probe)으로 드러난다.
  (1단계 한계: 매매 프로세스 쪽 DB_UNAVAILABLE 은 실제 쓰기가 실패해야만 생겼다.)
- 잠금 확인 성공이 실제 쓰기 실패(디스크·I/O 등)를 지우지 않는다. 확인이 heartbeat 를 붙잡지 않고 busy timeout 을 되돌린다.
- 일시 잠금(기준 30초 미만)·한 번의 쓰기 실패 뒤 성공은 경보·복구 알림을 내지 않는다(오탐 없음).
- 잘못된 RECOVERED 없음: DB 손상·권한 오류가 풀려도 CANCEL_UNCONFIRMED 는 '복구'로 알리지 않는다. 매매 프로세스가
  보고하던 DB 장애는 프로세스가 죽거나 멈춰 보고가 끊긴 것만으로 RECOVERED:DB_UNAVAILABLE 을 내지 않는다.
  재시작 중 DB 를 못 읽으면 재가동 알림에 '이전 실행의 경보 해제'가 붙지 않는다.
- 중복·늦은 주문 없음: 신규 주문 기록·전송 기록이 긴 잠금으로 실패하면 주문 0건, HALT, 잠금이 풀린 뒤에도 그 주문을 보내지 않는다.

가짜 키움·임시 SQLite·메모리 전송만 쓴다. 실제/모의 키움·텔레그램·외부 네트워크 호출 0건.
운영 busy timeout(10초)을 그대로 쓰는 시험은 이름에 `_prod_timeout` 을 붙였다. 잠금은 시험이 풀 때까지 유지한다
(HeldDbLocker: 고정 시간 잠금은 부하로 busy 대기가 늘면 먼저 풀려 '기록 실패' 시나리오가 '늦은 성공'으로 바뀐다).
"""
import json
import os
import shutil
import sqlite3
import threading
import time
import unittest
from datetime import timedelta
from unittest.mock import patch

from v29live import config as C
from v29live.store import DbHealth, Store
from v29live.watchdog import Watchdog

from . import helpers as H
from .test_cancel_watcher import _TGStub, no_fill
from .test_item71_cancel_record import RISK, HeldDbLocker
from .test_item72_db_outage import WEBHOOK, _Item72
from .test_round2 import CODE


class _Hardening(_Item72):
    def watchdog(self, directory, clock, proc, sink, notes=None):
        """proc: {'running': bool} — 시험 중 프로세스 생존을 바꿀 수 있다."""
        cfg = C.load(os.path.join(directory, "config.json"))
        cfg["risk"]["alert_fallback_webhook"] = WEBHOOK
        return Watchdog(cfg, now=clock, tg_transport=_TGStub("exception"),
                        fallback_transport=lambda url, payload: sink.append(payload),
                        pid_alive_fn=lambda p: proc["running"], lock_held_fn=lambda: proc["running"],
                        state_path=os.path.join(directory, "wd-state.json"))

    def read_hb(self, runner_or_cfg):
        cfg = getattr(runner_or_cfg, "cfg", runner_or_cfg)
        with open(C.resolve_heartbeat_path(cfg), encoding="utf-8") as f:
            return json.load(f)

    @staticmethod
    def db_msgs(sink):
        return [p["msg"] for p in sink if p.get("kind") == "DB_UNAVAILABLE"]

    @staticmethod
    def recovered_or_cleared(sink, key):
        return [p.get("kind") for p in sink if p.get("kind") in ("RECOVERED:" + key, "CLEARED:" + key)]


class TestStartFailureReachesWatchdog(_Hardening):
    def test_restart_failing_on_write_lock_alerts_db_unavailable_prod_timeout(self):
        recovered, fake, clock, directory, oid = self.kill_after_cancel_response("unknown_open")
        recovered.store.close()       # 재시작한 프로세스도 다시 죽음
        sent = len(fake.sent_orders())
        proc = {"running": False}
        sink = []
        wd = self.watchdog(directory, clock, proc, sink)
        clock.set(clock() + timedelta(seconds=40))
        wd.check_once(now=clock(), ping=False)          # 잠금 전: 프로세스 중단·취소 미확정만
        self.assertFalse(self.db_msgs(sink))

        locker = HeldDbLocker(os.path.join(directory, "v29.db"))
        self.addCleanup(locker.release)
        locker.acquire()
        try:
            with self.assertRaises(sqlite3.OperationalError):
                self.open_runner(directory, fake=fake, at=clock(), risk=RISK)
            hb = self.read_hb(recovered)
            self.assertEqual(hb["phase"], "start_failed")
            self.assertIn("locked", hb["start_error"])
            self.assertIsNotNone(hb["db"]["write_fail_since"])
            rep = wd.check_once(now=clock(), ping=False)        # 잠금 유지 중, 감시견 읽기는 된다 (WAL)
        finally:
            locker.release()
        self.assertTrue(rep["db"]["readable"])
        self.assertIn("DB_UNAVAILABLE", self.kinds(rep))
        self.assertIn("PROCESS_DOWN", self.kinds(rep))
        self.assertIn("CANCEL_UNCONFIRMED", self.kinds(rep))
        msgs = self.db_msgs(sink)
        self.assertTrue(msgs, "start failure on DB lock not reported as DB_UNAVAILABLE")
        self.assertIn("시작 중 DB 오류", msgs[0])
        self.assertEqual(len(fake.sent_orders()), sent, "new order during failed restart")
        self.assertEqual(self.cancel_count(fake), 1, "re-cancel during failed restart")

        # 잠금 해제 뒤 재시작 성공: 첫 감시에서 HALT, 신규 주문 0, 취소 1회 유지. 시작 실패 경보는 현재 사건에서 빠지고
        # 취소 미확정 경보는 유지된다(잘못된 RECOVERED 없음).
        r2, fake, clock, _, _ = self.open_runner(directory, fake=fake, at=clock() + timedelta(seconds=5), risk=RISK)
        r2.watch_orders()
        self.assertIn(CODE, r2.halts())
        proc["running"] = True
        r2.write_heartbeat()
        rep = wd.check_once(now=clock(), ping=False)
        self.assertNotIn("DB_UNAVAILABLE", self.kinds(rep))
        self.assertIn("CANCEL_UNCONFIRMED", self.kinds(rep))
        self.assertFalse(self.recovered_or_cleared(sink, "CANCEL_UNCONFIRMED"), [p.get("kind") for p in sink])
        self.assertEqual(self.cancel_count(fake), 1)
        self.assert_blocked_no_new_orders(r2, fake, clock)

    def test_start_failed_heartbeat_ignored_once_a_new_process_holds_the_lock(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        hb_path = C.resolve_heartbeat_path(runner.cfg)
        hb = runner.heartbeat_payload()
        hb.update(phase="start_failed", start_error="OperationalError: database is locked", pid=999999)
        hb["db"]["write_fail_since"] = clock().timestamp() - 100
        with open(hb_path, "w", encoding="utf-8") as f:
            json.dump(hb, f)
        sink = []
        down = self.watchdog(directory, clock, {"running": False}, sink)
        self.assertIn("DB_UNAVAILABLE", self.kinds(down.check_once(now=clock(), ping=False)))
        # 새 프로세스가 락을 잡고 시작 중이면(락 파일 pid 가 새 것, heartbeat 는 이전 pid 것) 이전 시작 실패 기록으로
        # 경보하지 않는다.
        os.remove(os.path.join(directory, "wd-state.json"))
        with open(runner.cfg["lock_path"], "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        up = self.watchdog(directory, clock, {"running": True}, [])
        self.assertNotIn("DB_UNAVAILABLE", self.kinds(up.check_once(now=clock(), ping=False)))


class TestIdleWriteLockProbe(_Hardening):
    def _idle_runner(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        self.assertFalse(runner.store.open_orders(), "test needs no open orders (no trader writes)")
        return runner, fake, clock, directory

    def test_idle_long_write_lock_alerts_via_probe_then_recovers(self):
        runner, fake, clock, directory = self._idle_runner()
        proc = {"running": True}
        sink = []
        wd = self.watchdog(directory, clock, proc, sink)
        runner.heartbeat_once()
        self.assertNotIn("DB_UNAVAILABLE", self.kinds(wd.check_once(now=clock(), ping=False)))

        locker = HeldDbLocker(os.path.join(directory, "v29.db"))
        self.addCleanup(locker.release)
        locker.acquire()
        try:
            t0 = time.monotonic()
            for _ in range(4):       # 첫 실패 관측 뒤 33초 > db_unavailable_alert_s(30)
                runner.heartbeat_once()
                rep = wd.check_once(now=clock(), ping=False)
                clock.set(clock() + timedelta(seconds=11))
            runner.heartbeat_once()
            rep = wd.check_once(now=clock(), ping=False)
            took = time.monotonic() - t0
        finally:
            locker.release()
        self.assertLess(took, 8.0, "heartbeat cycle held by the probe (busy timeout not shortened)")
        health = runner.store.health.snapshot()
        self.assertEqual(health["write_fail_count"], 0, "a real write happened; this test is about idle periods")
        self.assertIn("DB_UNAVAILABLE", self.kinds(rep))
        msgs = self.db_msgs(sink)
        self.assertTrue(msgs, "idle long write lock not alerted")
        self.assertIn("쓰기 잠금 확인", msgs[0])
        self.assertEqual(len(fake.sent_orders()), 0)

        for _ in range(2):
            clock.set(clock() + timedelta(seconds=10))
            runner.heartbeat_once()
            rep = wd.check_once(now=clock(), ping=False)
        self.assertNotIn("DB_UNAVAILABLE", self.kinds(rep))
        self.assertIn("RECOVERED:DB_UNAVAILABLE", self.sent_kinds(sink))

    def test_short_idle_write_lock_no_false_alarm(self):
        runner, fake, clock, directory = self._idle_runner()
        sink = []
        wd = self.watchdog(directory, clock, {"running": True}, sink)
        locker = HeldDbLocker(os.path.join(directory, "v29.db"))
        self.addCleanup(locker.release)
        locker.acquire()
        try:
            for _ in range(3):     # 0, 11, 22초: 기준 30초 미만
                runner.heartbeat_once()
                rep = wd.check_once(now=clock(), ping=False)
                self.assertNotIn("DB_UNAVAILABLE", self.kinds(rep))
                clock.set(clock() + timedelta(seconds=11))
        finally:
            locker.release()
        self.assertIsNotNone(self.read_hb(runner)["db"]["probe_fail_since"], "probe did not see the lock")
        for _ in range(3):
            runner.heartbeat_once()
            rep = wd.check_once(now=clock(), ping=False)
            clock.set(clock() + timedelta(seconds=11))
        self.assertNotIn("DB_UNAVAILABLE", self.kinds(rep))
        self.assertFalse([k for k in self.sent_kinds(sink) if "DB_UNAVAILABLE" in str(k)], self.sent_kinds(sink))

    def test_probe_success_does_not_clear_real_write_failure(self):
        h = DbHealth(clock=lambda: 1000.0)
        h.record("write", sqlite3.OperationalError("disk I/O error"))
        h.record("probe")
        s = h.snapshot()
        self.assertEqual((s["write_fail_since"], s["write_fail_count"]), (1000.0, 1))
        h.record("probe", sqlite3.OperationalError("database is locked"))
        h.record("write")                    # 실제 쓰기 성공은 둘 다 지운다
        s = h.snapshot()
        self.assertEqual((s["write_fail_since"], s["probe_fail_since"]), (None, None))

        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        st = Store(os.path.join(tmp.name, "t.db"))
        self.addCleanup(st.close)
        st.health.record("write", sqlite3.OperationalError("disk I/O error"))
        self.assertTrue(st.probe_write())
        self.assertIsNotNone(st.health.snapshot()["write_fail_since"], "probe success hid a real write failure")
        st.put("k", 1)
        self.assertIsNone(st.health.snapshot()["write_fail_since"])

    def test_probe_restores_busy_timeout_and_leaves_no_transaction(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "t.db")
        st = Store(path)
        self.addCleanup(st.close)
        self.assertTrue(st.probe_write())
        self.assertEqual(st.con.execute("pragma busy_timeout").fetchone()[0], Store.BUSY_TIMEOUT_MS)
        self.assertFalse(st.con.in_transaction)
        locker = HeldDbLocker(path)
        self.addCleanup(locker.release)
        locker.acquire()
        try:
            t0 = time.monotonic()
            self.assertFalse(st.probe_write())
            self.assertLess(time.monotonic() - t0, 2.0)
            self.assertEqual(st.con.execute("pragma busy_timeout").fetchone()[0], Store.BUSY_TIMEOUT_MS)
            self.assertFalse(st.con.in_transaction)
        finally:
            locker.release()
        snap = st.health.snapshot()
        self.assertEqual(snap["probe_fail_count"], 1)
        self.assertEqual(snap["write_fail_count"], 0, "probe failure counted as a real write failure")
        st.put("k", 1)                           # 확인 뒤 일반 쓰기는 그대로 된다
        self.assertEqual(st.get("k"), 1)

    def test_probe_skips_when_store_lock_is_held(self):
        runner, fake, clock, directory = self._idle_runner()
        held = threading.Event()
        done = threading.Event()

        def hold():
            with runner.store._lock:
                held.set()
                done.wait(10)

        t = threading.Thread(target=hold)
        t.start()
        try:
            held.wait(5)
            t0 = time.monotonic()
            self.assertIsNone(runner.store.probe_write())
            runner.heartbeat_once()
            self.assertLess(time.monotonic() - t0, 3.0)
        finally:
            done.set()
            t.join()
        self.assertTrue(self.read_hb(runner)["db"]["store_busy"])


class TestTransientFailureNoFalseAlarm(_Hardening):
    def test_single_write_failure_then_success_within_threshold_no_alert(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        sink = []
        wd = self.watchdog(directory, clock, {"running": True}, sink)
        runner.store.health.record("write", sqlite3.OperationalError("database is locked"))
        for step in (10, 10, 9):            # 실패 뒤 29초까지 보고
            clock.set(clock() + timedelta(seconds=step))
            runner.write_heartbeat()
            self.assertNotIn("DB_UNAVAILABLE", self.kinds(wd.check_once(now=clock(), ping=False)))
        runner.store.put("item72_probe", 1)           # 기준 전에 쓰기 성공
        for _ in range(3):
            clock.set(clock() + timedelta(seconds=10))
            runner.write_heartbeat()
            self.assertNotIn("DB_UNAVAILABLE", self.kinds(wd.check_once(now=clock(), ping=False)))
        self.assertFalse([k for k in self.sent_kinds(sink) if "DB_UNAVAILABLE" in str(k)], self.sent_kinds(sink))


class TestNoFalseRecovered(_Hardening):
    def _unconfirmed_with_fresh_hb(self):
        recovered, fake, clock, directory, oid = self.kill_after_cancel_response("unknown_open")
        hb_path = C.resolve_heartbeat_path(recovered.cfg)
        payload = recovered.heartbeat_payload()
        recovered.store.close()

        def fresh_hb(pid=None, started_at=None):
            payload["epoch"] = clock().timestamp()
            payload["at"] = clock().isoformat(timespec="seconds")
            payload["watcher"]["epoch"] = payload["epoch"]
            if pid is not None:
                payload["pid"] = pid
            if started_at is not None:
                payload["started_at"] = started_at
            with open(hb_path, "w", encoding="utf-8") as f:
                json.dump(payload, f)

        return fake, clock, directory, fresh_hb

    def test_corrupt_then_restored_db_does_not_recover_cancel_unconfirmed(self):
        fake, clock, directory, fresh_hb = self._unconfirmed_with_fresh_hb()
        db_path = os.path.join(directory, "v29.db")
        for ext in ("-wal", "-shm"):
            self.assertFalse(os.path.exists(db_path + ext), "store not checkpointed on close")
        good = db_path + ".good"
        shutil.copyfile(db_path, good)
        sink = []
        wd = self.watchdog(directory, clock, {"running": True}, sink)
        clock.set(clock() + timedelta(seconds=60))
        fresh_hb()
        self.assertIn("CANCEL_UNCONFIRMED", self.kinds(wd.check_once(now=clock(), ping=False)))

        with open(db_path, "wb") as f:
            f.write(b"\0garbage, not a database" * 300)
        for _ in range(3):
            clock.set(clock() + timedelta(seconds=11))
            fresh_hb()
            rep = wd.check_once(now=clock(), ping=False)
            self.assertIn("DB_UNAVAILABLE", self.kinds(rep))
            self.assertIn("CANCEL_UNCONFIRMED", wd._state["active"])
        msg = self.db_msgs(sink)[0]
        self.assertIn("취소 결과 미확정 1건", msg)

        shutil.copyfile(good, db_path)            # 복구: 같은 미확정 주문이 다시 보인다
        for _ in range(3):
            clock.set(clock() + timedelta(seconds=11))
            fresh_hb()
            rep = wd.check_once(now=clock(), ping=False)
        self.assertTrue(rep["db"]["readable"])
        self.assertIn("CANCEL_UNCONFIRMED", self.kinds(rep))
        self.assertFalse(self.recovered_or_cleared(sink, "CANCEL_UNCONFIRMED"), self.sent_kinds(sink))
        self.assertIn("RECOVERED:DB_UNAVAILABLE", self.sent_kinds(sink))   # DB 자체는 실제로 복구됨

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "POSIX non-root only")
    def test_restart_while_db_unreadable_does_not_clear_previous_alerts(self):
        fake, clock, directory, fresh_hb = self._unconfirmed_with_fresh_hb()
        db_path = os.path.join(directory, "v29.db")
        sink = []
        wd = self.watchdog(directory, clock, {"running": True}, sink)
        clock.set(clock() + timedelta(seconds=60))
        fresh_hb()
        self.assertIn("CANCEL_UNCONFIRMED", self.kinds(wd.check_once(now=clock(), ping=False)))

        os.chmod(db_path, 0)
        self.addCleanup(os.chmod, db_path, 0o600)
        clock.set(clock() + timedelta(seconds=11))
        fresh_hb(pid=4242424, started_at=clock().isoformat(timespec="seconds"))   # 새 실행
        payload_phase = self.read_hb(C.load(os.path.join(directory, "config.json")))
        self.assertEqual(payload_phase["pid"], 4242424)
        rep = wd.check_once(now=clock(), ping=False)
        self.assertIn("DB_UNAVAILABLE", self.kinds(rep))
        self.assertIn("CANCEL_UNCONFIRMED", wd._state["active"], "alert dropped on restart while DB unreadable")
        restarted = [p["msg"] for p in sink if p.get("kind") == "PROCESS_RESTARTED"]
        self.assertTrue(restarted, self.sent_kinds(sink))
        self.assertNotIn("경보 해제", restarted[0])
        self.assertFalse(self.recovered_or_cleared(sink, "CANCEL_UNCONFIRMED"))

    def test_trader_reported_outage_not_recovered_when_reports_stop(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        proc = {"running": True}
        sink = []
        wd = self.watchdog(directory, clock, proc, sink)
        runner.store.health.record("write", sqlite3.OperationalError("database is locked"))
        clock.set(clock() + timedelta(seconds=31))
        runner.write_heartbeat()
        self.assertIn("DB_UNAVAILABLE", self.kinds(wd.check_once(now=clock(), ping=False)))
        self.assertTrue(self.db_msgs(sink))

        # 1) heartbeat 정지(멈춤): 보고가 끊긴 것은 DB 복구가 아니다.
        for _ in range(4):
            clock.set(clock() + timedelta(seconds=30))
            wd.check_once(now=clock(), ping=False)
        self.assertIn("PROCESS_HANG", wd._state["active"])
        self.assertIn("DB_UNAVAILABLE", wd._state["active"], "DB outage dropped when heartbeat stopped")
        # 2) 프로세스 중단(재시작 없음)
        proc["running"] = False
        for _ in range(2):
            clock.set(clock() + timedelta(seconds=30))
            wd.check_once(now=clock(), ping=False)
        self.assertIn("DB_UNAVAILABLE", wd._state["active"], "DB outage dropped when process went down")
        self.assertFalse(self.recovered_or_cleared(sink, "DB_UNAVAILABLE"), self.sent_kinds(sink))


class TestNoOrderWhileOrderRecordFails(_Hardening):
    def _halt_releases(self, runner, locker, seen):
        orig = runner.halt

        def halt(code, reason, *a, **kw):
            seen.append((locker.held, reason))
            locker.release()          # HALT 를 본 뒤 잠금 해제 (나머지 기록이 busy timeout 을 거듭 기다리지 않게)
            return orig(code, reason, *a, **kw)

        return patch.object(runner, "halt", side_effect=halt)

    def test_new_order_record_fails_under_lock_no_order_then_none_later_prod_timeout(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        fake.fill_policy = no_fill
        locker = HeldDbLocker(os.path.join(directory, "v29.db"))
        self.addCleanup(locker.release)
        seen = []
        locker.acquire()
        with self._halt_releases(runner, locker, seen):
            runner.tick()             # 첫 봉: 엔진이 주문을 내려 하지만 기록이 잠금으로 실패
        locker.release()
        self.assertTrue(seen and seen[0][0], "HALT not raised while the order record was locked")
        self.assertEqual(len(fake.sent_orders()), 0, "order sent without a DB record")
        self.assertIn(CODE, runner.halts())
        self.assert_blocked_no_new_orders(runner, fake, clock)
        self.assertIn(CODE, runner.store.get("halts", {}))
        self.assertFalse(runner.store.open_orders())

    def test_lock_between_record_and_send_never_sends_later_prod_timeout(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        fake.fill_policy = no_fill
        locker = HeldDbLocker(os.path.join(directory, "v29.db"))
        self.addCleanup(locker.release)
        orig_ms = runner.store.mark_submitting

        def lock_then_mark(oid, at):
            locker.acquire()          # SENDING 기록 직후, 전송 기록(submitted_at) 전에 다른 프로세스가 잠금
            return orig_ms(oid, at)

        seen = []
        with patch.object(runner.store, "mark_submitting", side_effect=lock_then_mark), \
                self._halt_releases(runner, locker, seen):
            runner.tick()
        locker.release()
        self.assertTrue(seen and seen[0][0], "HALT not raised while the send record was locked")
        self.assertEqual(len(fake.sent_orders()), 0, "order sent although submitted_at was not recorded")
        rows = runner.store.con.execute("select state, submitted_at from orders").fetchall()
        self.assertTrue(rows)
        self.assertTrue(all(r[1] is None for r in rows), rows)
        # 잠금이 풀린 뒤 여러 감시·봉이 지나도 기록만 있고 보내지 않은 주문을 늦게 보내지 않는다.
        self.assert_blocked_no_new_orders(runner, fake, clock, ticks=4)
        self.assertEqual(len(fake.sent_orders()), 0, "stale order sent late after the lock")


if __name__ == "__main__":
    unittest.main()
