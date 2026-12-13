"""Item 72 (1/3단계 구현 워커가 넣은 시험): DB 장애 외부 경보·재시작 뒤 차단·감시 시작 때 DB 잠금·이전 버전 CANCELING 행.

확인하는 것:
- 감시 시작 때(last_watch_at 기록) DB 가 잠겨 있어도 감시 주기가 예외로 끝나지 않고 HALT/WAIT 를 판정한다.
  (3096dc7 에서는 OperationalError 가 감시 주기 밖으로 나가 HALT·알림 없이 끝났다.)
- 매매 프로세스의 DB 쓰기 실패 지속을 heartbeat(파일)로 내보내고, 감시견이 DB_UNAVAILABLE 을 대체 웹훅으로 보낸다.
  WAL 에서는 다른 프로세스의 쓰기 잠금이 감시견의 읽기를 막지 않으므로 감시견 읽기만으로는 보이지 않는다.
- 감시견이 DB 를 읽을 수 없으면(배타 잠금·손상·권한·파일 없음) DB_UNAVAILABLE 을 보내고, DB 에서 오던 경보를
  '해소'로 오판해 RECOVERED/CLEARED 를 보내지 않는다. 손상 DB 에서도 감시 주기가 예외로 끝나지 않는다(WATCHDOG=1 유지).
- DB 쓰기 잠금이 이어지는 동안 재시작하면 시작이 실패해 신규 주문·취소 0건, 잠금이 풀린 뒤 재시작하면 첫 감시에서 HALT.
- heartbeat 는 다른 스레드가 Store 잠금을 쥐고 busy timeout 을 기다려도 멈추지 않는다.
- legacy_check: 원본을 바꾸지 않고 작업 사본에서 이전 버전 CANCELING 행을 보여 준다.

가짜 키움·임시 SQLite·메모리 전송만 쓴다. 실제/모의 키움·텔레그램·외부 네트워크 호출 0건.
운영 busy timeout(10초)을 그대로 쓰는 시험은 이름에 `_prod_timeout` 을 붙였다(각 10~15초).
"""
import hashlib
import json
import os
import sqlite3
import threading
import time
import unittest
from datetime import timedelta
from unittest.mock import Mock, patch

from v29live import config as C
from v29live import legacy_check as LC
from v29live.broker import HALT, WAIT
from v29live.store import DbHealth, Store, _TrackedConnection
from v29live.watchdog import Watchdog

from . import helpers as H
from .test_cancel_watcher import _TGStub, no_fill
from .test_item71_cancel_record import RISK, HeldDbLocker, TestCancelRecordLostByProcessExit, _Item71
from .test_round2 import CODE

WEBHOOK = "http://127.0.0.1:9/unused"


def _sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class _Item72(_Item71):
    kill_after_cancel_response = TestCancelRecordLostByProcessExit.kill_after_cancel_response

    def make_watchdog(self, directory, clock, running, sink):
        cfg = C.load(os.path.join(directory, "config.json"))
        cfg["risk"]["alert_fallback_webhook"] = WEBHOOK
        return Watchdog(cfg, now=clock, tg_transport=_TGStub("exception"),
                        fallback_transport=lambda url, payload: sink.append(payload),
                        pid_alive_fn=lambda p: running, lock_held_fn=lambda: running,
                        state_path=os.path.join(directory, "wd-state.json"))

    @staticmethod
    def kinds(rep):
        return [i["kind"] for i in rep["incidents"]]

    @staticmethod
    def sent_kinds(sink):
        return [p.get("kind") for p in sink]


class ExclusiveReadLock:
    """같은 파일에 locking_mode=EXCLUSIVE 쓰기 트랜잭션을 잡아 다른 연결의 읽기까지 막는다 (WAL 에서도)."""

    def __init__(self, db_path):
        self.con = sqlite3.connect(db_path, isolation_level=None, timeout=1)

    def __enter__(self):
        self.con.execute("pragma locking_mode=EXCLUSIVE")
        self.con.execute("begin exclusive")
        self.con.execute("insert or replace into kv(key,value) values('item72_lock_probe','1')")
        return self

    def __exit__(self, *exc):
        self.con.execute("rollback")
        self.con.execute("pragma locking_mode=NORMAL")
        self.con.execute("select count(*) from kv").fetchone()   # 배타 잠금은 다음 읽기에서 풀린다
        self.con.close()
        return False


class TestWatchStartWriteFailure(_Item72):
    """감시 시작 기록(last_watch_at) 실패가 감시 주기를 예외로 끝내지 않는다."""

    def test_cancel_unconfirmed_halts_when_watch_start_write_fails(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        fake.fill_policy = no_fill
        runner.tick()
        oid = runner.link(CODE)
        clock.set(clock() + timedelta(seconds=60))
        # 취소 의도만 기록되고(전송 전 종료와 같은 디스크 상태) 결과는 없음. 주문은 키움에 미체결로 남아 있다.
        self.assertTrue(runner.store.claim_cancel(oid, clock().isoformat(timespec="seconds")))
        with patch.object(runner.store, "update_order",
                          side_effect=sqlite3.OperationalError("database is locked")):
            res = runner.broker.settle(oid, 0, increment_checks=False)
        self.assertEqual(res[0], HALT, res)
        self.assertEqual(self.cancel_count(fake), 0, "re-cancel while cancel state unknown")

    def test_settle_db_error_uses_in_memory_cancel_response(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        fake.fill_policy = no_fill
        runner.tick()
        oid = runner.link(CODE)
        locked = sqlite3.OperationalError("database is locked")
        with patch.object(runner.store, "order", side_effect=locked):
            self.assertEqual(runner.broker.settle(oid, 0)[0], WAIT)      # 아는 것 없음 -> 다음 감시에서 다시
            runner.broker._cancel_resp[oid] = ("UNKNOWN", "test")
            res = runner.broker.settle(oid, 0)
        self.assertEqual(res[0], HALT, res)
        self.assertIn("취소 상태 불명", res[1])
        runner.broker._cancel_resp.pop(oid, None)
        # DB 를 읽을 수는 있고 다른 기록이 실패 + 기한 초과 -> HALT
        clock.set(clock() + timedelta(seconds=3600))
        with patch.object(runner.store, "known_ord_nos", side_effect=locked), \
                patch.object(runner.store, "claim_cancel", side_effect=locked):
            res = runner.broker.settle(oid, 0)
        self.assertEqual(res[0], HALT, res)
        self.assertEqual(self.cancel_count(fake), 0)

    def test_cancel_unknown_after_restart_halts_with_db_locked_at_watch_start_prod_timeout(self):
        recovered, fake, clock, directory, oid = self.kill_after_cancel_response("unknown_open")
        locker = HeldDbLocker(os.path.join(directory, "v29.db"))
        self.addCleanup(locker.release)
        seen = []
        orig_halt = recovered.watcher._on_halt

        def halt_then_release(code, reason):
            # HALT 판정이 잠금 유지 중에 났는지, 감시 시작 기록이 실제로 실패했는지 남기고 잠금을 푼다.
            seen.append((locker.held, recovered.store.health.snapshot()["write_fail_count"]))
            locker.release()
            return orig_halt(code, reason)

        locker.acquire()
        t0 = time.monotonic()
        try:
            with patch.object(recovered.watcher, "_on_halt", side_effect=halt_then_release):
                recovered.watch_orders()        # 3096dc7: sqlite3.OperationalError 가 여기서 나왔다
        finally:
            elapsed = time.monotonic() - t0
            locker.release()
        self.assertTrue(seen, "no HALT in the watch cycle")
        self.assertEqual(seen[0][0], True, "HALT only after lock release")
        self.assertGreaterEqual(seen[0][1], 1, "watch-start write did not fail")
        self.assertIn(CODE, recovered.halts(), "HALT lost when DB locked at watch start")
        self.assertEqual(self.cancel_count(fake), 1)
        print("\n[item72] lock at watch start (held until HALT, busy 10s): watch cycle %.1fs, HALT in memory" % elapsed)
        recovered.watch_orders(force=True)
        self.assertIn(CODE, recovered.store.get("halts", {}))
        self.assert_blocked_no_new_orders(recovered, fake, clock)

    def test_accepted_past_cancel_time_defers_cancel_under_lock_then_cancels_once_prod_timeout(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        fake.fill_policy = no_fill
        runner.tick()
        oid = runner.link(CODE)
        clock.set(clock() + timedelta(seconds=60))
        locker = HeldDbLocker(os.path.join(directory, "v29.db"))
        locker.acquire()
        try:
            runner.watch_orders()
        finally:
            locker.wait()
        self.assertEqual(self.cancel_count(fake), 0, "cancel sent without a recorded cancel intent")
        self.assertEqual(runner.store.order(oid)["state"], "ACCEPTED")
        self.assertNotIn(CODE, runner.halts())
        runner.watch_orders(force=True)
        self.assertEqual(self.cancel_count(fake), 1)
        row = runner.store.order(oid)
        self.assertEqual((row["state"], row["filled_qty"]), ("DONE", 0))   # 가짜 키움: 취소 즉시 확인
        self.assertNotIn(CODE, runner.halts())


class TestWatchdogDbOutage(_Item72):
    def test_trader_write_failure_reaches_fallback_webhook_prod_timeout(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        fake.fill_policy = no_fill
        runner.tick()
        sink = []
        wd = self.make_watchdog(directory, clock, running=True, sink=sink)
        runner.write_heartbeat()
        self.assertNotIn("DB_UNAVAILABLE", self.kinds(wd.check_once(now=clock(), ping=False)))

        locker = HeldDbLocker(os.path.join(directory, "v29.db"))
        locker.acquire()
        try:
            with self.assertRaises(sqlite3.OperationalError):
                runner.store.put("item72_probe", 1)
            clock.set(clock() + timedelta(seconds=31))
            runner.write_heartbeat()
            with open(C.resolve_heartbeat_path(runner.cfg), encoding="utf-8") as f:
                hb = json.load(f)
            self.assertIsNotNone(hb["db"]["write_fail_since"])
            rep = wd.check_once(now=clock(), ping=False)
        finally:
            locker.wait()
        self.assertTrue(rep["db"]["readable"], "WAL write lock should not block the watchdog read")
        self.assertIn("DB_UNAVAILABLE", self.kinds(rep))
        sent = [p for p in sink if p.get("kind") == "DB_UNAVAILABLE"]
        self.assertTrue(sent, sink)
        self.assertIn("쓰기 실패", sent[0]["msg"])

        runner.store.put("item72_probe", 2)     # 잠금 해제 뒤 쓰기 성공 -> 실패 기록 해제
        for _ in range(2):
            clock.set(clock() + timedelta(seconds=10))
            runner.write_heartbeat()
            wd.check_once(now=clock(), ping=False)
        self.assertIn("RECOVERED:DB_UNAVAILABLE", self.sent_kinds(sink))

    def test_read_blocked_db_keeps_cancel_unconfirmed_and_alerts_after_threshold(self):
        recovered, fake, clock, directory, oid = self.kill_after_cancel_response("unknown_open")
        hb_path = C.resolve_heartbeat_path(recovered.cfg)
        payload = recovered.heartbeat_payload()
        # WAL 에서 locking_mode=EXCLUSIVE 는 다른 연결이 열려 있으면 잡히지 않는다. 매매 프로세스는 살아 있다고 보고
        # (락 보유·신선한 heartbeat 파일을 손으로 씀) 그 DB 연결만 닫는다.
        recovered.store.close()

        def fresh_hb():
            payload["epoch"] = clock().timestamp()
            payload["at"] = clock().isoformat(timespec="seconds")
            payload["watcher"]["epoch"] = payload["epoch"]
            with open(hb_path, "w", encoding="utf-8") as f:
                json.dump(payload, f)

        sink = []
        wd = self.make_watchdog(directory, clock, running=True, sink=sink)
        clock.set(clock() + timedelta(seconds=60))
        fresh_hb()
        rep = wd.check_once(now=clock(), ping=False)
        self.assertIn("CANCEL_UNCONFIRMED", self.kinds(rep))

        with ExclusiveReadLock(os.path.join(directory, "v29.db")):
            for _ in range(4):          # 처음 잠김 관측 뒤 33초 > db_unavailable_alert_s(30)
                clock.set(clock() + timedelta(seconds=11))
                fresh_hb()
                rep = wd.check_once(now=clock(), ping=False)
                self.assertFalse(rep["db"]["readable"])
            self.assertIn("DB_UNAVAILABLE", self.kinds(rep))
            self.assertIn("CANCEL_UNCONFIRMED", wd._state["active"], "alert dropped while DB unreadable")
        kinds = self.sent_kinds(sink)
        self.assertFalse([k for k in kinds if str(k).startswith(("RECOVERED:CANCEL", "CLEARED:"))], kinds)
        msg = [p["msg"] for p in sink if p.get("kind") == "DB_UNAVAILABLE"][0]
        self.assertIn("취소 결과 미확정 1건", msg)

        clock.set(clock() + timedelta(seconds=11))
        fresh_hb()
        rep = wd.check_once(now=clock(), ping=False)
        self.assertTrue(rep["db"]["readable"])
        self.assertIn("CANCEL_UNCONFIRMED", self.kinds(rep))

    def test_short_read_lock_below_threshold_does_not_alert(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        runner.store.close()
        sink = []
        wd = self.make_watchdog(directory, clock, running=False, sink=sink)
        with ExclusiveReadLock(os.path.join(directory, "v29.db")):
            rep = wd.check_once(now=clock(), ping=False)
        self.assertTrue(rep["db"]["db_locked"])
        self.assertNotIn("DB_UNAVAILABLE", self.kinds(rep))

    def _corrupt_cfg(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        cfg = C.load(H.write_cfg(tmp.name, mode="mock"))
        cfg["risk"]["alert_fallback_webhook"] = WEBHOOK
        return tmp.name, cfg

    def test_corrupt_db_alerts_immediately_and_watchdog_cycle_survives(self):
        directory, cfg = self._corrupt_cfg()
        with open(cfg["db_path"], "wb") as f:
            f.write(b"this is not a sqlite database" * 200)
        sink, notes = [], []
        wd = Watchdog(cfg, tg_transport=_TGStub("exception"),
                      fallback_transport=lambda url, payload: sink.append(payload),
                      pid_alive_fn=lambda p: False, lock_held_fn=lambda: False,
                      state_path=os.path.join(directory, "wd.json"), notify_fn=notes.append, sleep=lambda s: None)
        rep = wd.check_once(ping=False)     # 3096dc7: sqlite3.DatabaseError 가 점검 밖으로 나왔다
        self.assertIn("DB_UNAVAILABLE", self.kinds(rep))
        self.assertIn("DatabaseError", rep["db"]["db_error"])
        self.assertIn("DB_UNAVAILABLE", self.sent_kinds(sink))
        wd.run_forever(max_cycles=2)
        self.assertEqual(notes.count("WATCHDOG=1"), 2, notes)

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "POSIX non-root only")
    def test_permission_denied_db_alerts_immediately(self):
        directory, cfg = self._corrupt_cfg()
        s = Store(cfg["db_path"])
        s.close()
        os.chmod(cfg["db_path"], 0)
        self.addCleanup(os.chmod, cfg["db_path"], 0o600)
        sink = []
        wd = Watchdog(cfg, tg_transport=_TGStub("exception"),
                      fallback_transport=lambda url, payload: sink.append(payload),
                      pid_alive_fn=lambda p: False, lock_held_fn=lambda: False,
                      state_path=os.path.join(directory, "wd.json"))
        rep = wd.check_once(ping=False)
        self.assertIn("DB_UNAVAILABLE", self.kinds(rep))
        self.assertIn("DB_UNAVAILABLE", self.sent_kinds(sink))

    def test_never_seen_missing_db_is_not_an_outage(self):
        directory, cfg = self._corrupt_cfg()
        wd = Watchdog(cfg, tg_transport=_TGStub("exception"), fallback_transport=lambda u, p: None,
                      pid_alive_fn=lambda p: False, lock_held_fn=lambda: False,
                      state_path=os.path.join(directory, "wd.json"))
        rep = wd.check_once(ping=False)
        self.assertNotIn("DB_UNAVAILABLE", self.kinds(rep))
        self.assertTrue(rep["db"]["readable"])

    def test_missing_db_after_trader_ran_alerts(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        runner.write_heartbeat()
        runner.store.close()
        sink = []
        wd = self.make_watchdog(directory, clock, running=False, sink=sink)
        self.assertNotIn("DB_UNAVAILABLE", self.kinds(wd.check_once(now=clock(), ping=False)))
        os.rename(os.path.join(directory, "v29.db"), os.path.join(directory, "moved.db"))
        rep = wd.check_once(now=clock(), ping=False)
        self.assertIn("DB_UNAVAILABLE", self.kinds(rep))
        self.assertIn("DB 파일", [p["msg"] for p in sink if p.get("kind") == "DB_UNAVAILABLE"][0])


class TestRestartDuringLongDbLock(_Item72):
    def test_restart_under_write_lock_fails_safe_then_halts_after_release_prod_timeout(self):
        recovered, fake, clock, directory, oid = self.kill_after_cancel_response("unknown_open")
        recovered.store.close()       # 재시작한 프로세스도 다시 죽음
        sent = len(fake.sent_orders())
        sink = []
        wd = self.make_watchdog(directory, clock, running=False, sink=sink)

        locker = HeldDbLocker(os.path.join(directory, "v29.db"))
        locker.acquire()
        try:
            clock.set(clock() + timedelta(seconds=40))
            with self.assertRaises(sqlite3.OperationalError):
                self.open_runner(directory, fake=fake, at=clock(), risk=RISK)
            rep = wd.check_once(now=clock(), ping=False)     # 잠금은 아직 유지 중
        finally:
            locker.wait()
        self.assertEqual(len(fake.sent_orders()), sent, "new order while DB locked across restart")
        self.assertEqual(self.cancel_count(fake), 1, "re-cancel while DB locked across restart")
        self.assertTrue(rep["db"]["readable"])
        self.assertIn("CANCEL_UNCONFIRMED", self.kinds(rep))
        self.assertIn("PROCESS_DOWN", self.kinds(rep))
        self.assertIn("CANCEL_UNCONFIRMED", self.sent_kinds(sink))

        r2, fake, clock, _, _ = self.open_runner(directory, fake=fake, at=clock() + timedelta(seconds=5), risk=RISK)
        r2.watch_orders()
        self.assertIn(CODE, r2.halts())
        self.assertEqual(self.cancel_count(fake), 1)
        self.assert_blocked_no_new_orders(r2, fake, clock)


class TestHeartbeatAndDbHealth(_Item72):
    def test_heartbeat_not_blocked_by_store_lock(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        runner.write_heartbeat()
        held, release = threading.Event(), threading.Event()

        def hold():
            with runner.store._lock:
                held.set()
                release.wait(10)

        th = threading.Thread(target=hold, daemon=True)
        th.start()
        held.wait(5)
        runner._unpersisted_halts["999999"] = "memory only"
        try:
            t0 = time.monotonic()
            p = runner.heartbeat_payload()
            elapsed = time.monotonic() - t0
        finally:
            release.set()
            th.join(5)
            runner._unpersisted_halts.pop("999999", None)
        self.assertLess(elapsed, 3.0)
        self.assertTrue(p["db"]["store_busy"])
        self.assertIsNone(p["open_orders"])
        self.assertIn("999999", p["halts"])

    def test_db_health_classification(self):
        t = [1000.0]
        h = DbHealth(clock=lambda: t[0])
        err = sqlite3.OperationalError("database is locked")
        h.record("write", err)
        t[0] = 1010.0
        h.record("write", err)
        h.record("read")             # 읽기 성공은 쓰기 실패를 지우지 않는다
        s = h.snapshot()
        self.assertEqual((s["write_fail_since"], s["write_fail_count"]), (1000.0, 2))
        h.record("write")
        self.assertIsNone(h.snapshot()["write_fail_since"])

    def test_tracked_connection_classifies_statements(self):
        h = DbHealth(clock=lambda: 1000.0)
        raw = Mock()
        tc = _TrackedConnection(raw, h)
        raw.execute.side_effect = sqlite3.OperationalError("database is locked")
        with self.assertRaises(sqlite3.OperationalError):
            tc.execute("insert or replace into kv(key,value) values(?,?)", ("k", "1"))
        self.assertEqual(h.snapshot()["write_fail_count"], 1)
        raw.execute.side_effect = None
        tc.execute("rollback")                       # 성공해도 회복 아님
        tc.execute("select value from kv where key=?", ("k",))   # 읽기 성공도 회복 아님
        self.assertEqual(h.snapshot()["write_fail_since"], 1000.0)
        tc.execute("begin immediate")                # 쓰기 잠금 획득 = 회복
        self.assertIsNone(h.snapshot()["write_fail_since"])
        tc.row_factory = sqlite3.Row                 # 속성은 실제 연결로 넘어간다
        self.assertIs(raw.row_factory, sqlite3.Row)

    def test_real_store_records_write_success(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        s = Store(os.path.join(tmp.name, "h.db"))
        self.addCleanup(s.close)
        s.health.record("write", sqlite3.OperationalError("database is locked"))
        s.get("k")
        self.assertIsNotNone(s.health.snapshot()["write_fail_since"])
        s.put("k", 2)
        self.assertIsNone(s.health.snapshot()["write_fail_since"])

    def test_config_default(self):
        self.assertEqual(C.DEFAULTS["risk"]["db_unavailable_alert_s"], 30)
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "config.example.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["risk"]["db_unavailable_alert_s"], 30)


class TestLegacyCheck(unittest.TestCase):
    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def legacy_db(self):
        p = os.path.join(self.dir, "legacy.db")
        con = sqlite3.connect(p)
        con.execute("create table orders (id integer primary key, code text, side text, qty integer, price real,"
                    " state text, ord_no text, created_at text, bar_day text, bar_m integer,"
                    " filled_qty integer default 0, avg_px real, note text, checks integer default 0, mode text,"
                    " cancel_at text, submitted_at text)")
        con.execute("create table kv (key text primary key, value text)")
        con.execute("insert into orders(code,side,qty,price,state,ord_no,cancel_at) "
                    "values('475050','B',3,100,'CANCELING','0000001','2026-12-10T10:00:00+09:00')")
        con.execute("insert into orders(code,side,qty,price,state) values('475050','B',3,100,'DONE')")
        con.execute("insert into kv values('link:475050','1')")
        con.commit()
        con.close()
        return p

    def test_copy_and_report_legacy_canceling_without_touching_original(self):
        src = self.legacy_db()
        before = _sha(src)
        dst = os.path.join(self.dir, "work.db")
        LC.make_copy(src, dst)
        self.assertEqual(_sha(src), before)
        for suffix in ("-wal", "-shm", "-journal"):
            self.assertFalse(os.path.exists(src + suffix))
        copy_before = _sha(dst)
        rep = LC.report(dst)
        self.assertEqual(_sha(dst), copy_before, "report modified the working copy")
        self.assertFalse(rep["has_cancel_pending_column"])
        self.assertEqual([r["class"] for r in rep["open_orders"]], [LC.CLASS_LEGACY])
        self.assertTrue(rep["needs_reconcile"])
        self.assertEqual(rep["engine_links"], {"475050": 1})
        # item 73: 이 이전 버전 DB 에는 settled_at·applied_at 열이 없어 미반영 체결을 판정할 수 없다 -> 1 이 아니라 3(판단 불가).
        self.assertEqual(rep["schema_missing"], ["orders.settled_at", "orders.applied_at"])
        self.assertEqual(LC.main(["report", "--db", dst]), LC.EXIT_UNDECIDABLE)

    def test_migrated_db_rows_are_flagged_by_pending_value(self):
        src = self.legacy_db()
        s = Store(src)                 # 새 코드가 처음 연 뒤: 열 추가, 이전 행은 0
        oid = s.new_order("475050", "S", 1, 100, "ACCEPTED", "2026-12-13T09:00:00", "2026-12-13", 540, "mock")
        s.claim_cancel(oid, "2026-12-13T09:01:00")
        s.close()
        dst = os.path.join(self.dir, "work.db")
        LC.make_copy(src, dst)
        classes = {r["id"]: r["class"] for r in LC.report(dst)["open_orders"]}
        self.assertEqual(classes, {1: LC.CLASS_ZERO, oid: LC.CLASS_UNCONFIRMED})

    def test_refuses_live_looking_db_and_existing_destination(self):
        src = self.legacy_db()
        dst = os.path.join(self.dir, "work.db")
        LC.make_copy(src, dst)
        with self.assertRaises(LC.RefuseError):
            LC.make_copy(src, dst)                 # 덮어쓰지 않음
        open(src + "-wal", "wb").close()
        # item 73: 원본 옆 -wal 은 거부하지 않고 원본을 열지 않은 채 함께 복사해 반영한다 (원본·-wal 그대로).
        wal_before = _sha(src + "-wal")
        LC.make_copy(src, os.path.join(self.dir, "other.db"))
        self.assertEqual(_sha(src + "-wal"), wal_before)
        self.assertFalse(os.path.exists(src + "-shm"))
        with self.assertRaises(LC.RefuseError):
            LC.report(src)
        self.assertEqual(LC.main(["report", "--db", src]), 2)

    def test_no_open_orders_exit_zero(self):
        p = os.path.join(self.dir, "clean.db")
        s = Store(p)
        s.close()
        self.assertEqual(LC.main(["report", "--db", p]), 0)


if __name__ == "__main__":
    unittest.main()
