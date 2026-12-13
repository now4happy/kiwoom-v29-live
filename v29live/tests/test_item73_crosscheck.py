"""Item 73 (3/3단계 교차 검증 워커가 넣은 시험): 2단계가 남긴 빈틈 세 가지를 고친 것.

(a) legacy_check copy --lock 경로가 없거나(오타)·폴더·열 수 없으면 '정지'로 보지 않고 거부한다.
(b) report 에서 cancel_pending 이 0·1 이 아니면(문자열·NULL·2·-1) 예외·종료 코드 1 이 아니라 판단 불가(3).
(c) 매매 프로세스 DbHealth 의 읽기 실패는 같은 표의 읽기 성공으로만 지운다 (orders 손상 중 kv 읽기 성공이 지우지 않음).
가짜 키움·임시 SQLite 만 쓴다. 실전 DB·설정·외부 네트워크 0건.
"""
import os
import sqlite3
import subprocess
import sys
import unittest
from datetime import timedelta
from unittest.mock import patch

from v29live.broker import DONE

from v29live import legacy_check as LC
from v29live.lock import SingleInstance
from v29live.store import DbHealth, Store

from . import helpers as H
from . import test_item73_ops as OPS
from .test_item73 import _Item73
from .test_item73_ops import REPO, POSIX_NON_ROOT, CorruptOrdersPage
from .test_round2 import CODE


class TestCopyLockPathStrict(unittest.TestCase):
    setUp = OPS.TestWalCopyGaps.setUp
    listing = OPS.TestWalCopyGaps.listing
    assert_no_output = OPS.TestWalCopyGaps.assert_no_output

    def _service_db(self):
        s = Store(self.src)
        self.addCleanup(s.close)
        s.new_order(CODE, "B", 1, 100, "ACCEPTED", "2026-12-13T09:00:00+09:00", "2026-12-13", 540, "mock")
        return s

    def test_missing_lock_file_is_refused_even_though_service_is_running(self):
        """2단계 빈틈 1: 실행 중(락 보유·연결 열림) 서비스인데 --lock 경로를 잘못 적으면 종료 코드 0 이었다."""
        self._service_db()
        lock_path = os.path.join(self.orig_dir, "v29.lock")
        typo = os.path.join(self.orig_dir, "v29.lck")
        with SingleInstance(lock_path):
            before = self.listing()
            self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", self.dst, "--lock", typo]), LC.EXIT_REFUSE)
            with self.assertRaises(LC.RefuseError) as cm:
                LC.make_copy(self.src, self.dst, lock_path=typo)
            self.assertIn("락 파일이 없음", str(cm.exception))
            self.assertEqual(self.listing(), before)
            self.assertFalse(os.path.exists(typo), "refusal must not create the lock file")
        self.assert_no_output()

    def test_directory_or_unreadable_lock_path_is_refused(self):
        self._service_db()
        with self.assertRaises(LC.RefuseError):
            LC.make_copy(self.src, self.dst, lock_path=self.orig_dir)
        if POSIX_NON_ROOT:
            lock_path = os.path.join(self.orig_dir, "v29.lock")
            with open(lock_path, "w") as f:
                f.write("1")
            os.chmod(lock_path, 0)
            self.addCleanup(os.chmod, lock_path, 0o600)
            with self.assertRaises(LC.RefuseError) as cm:
                LC.make_copy(self.src, self.dst, lock_path=lock_path)
            self.assertIn("열 수 없음", str(cm.exception))
        self.assert_no_output()

    def test_existing_released_lock_file_allows_copy(self):
        s = self._service_db()
        lock_path = os.path.join(self.orig_dir, "v29.lock")
        with SingleInstance(lock_path):
            pass                      # 정지 뒤에도 락 파일은 남는다 (lock.py)
        s.close()
        before = self.listing()
        self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", self.dst, "--lock", lock_path]), LC.EXIT_OK)
        self.assertTrue(os.path.exists(self.dst))
        self.assertEqual(self.listing(), before)


class TestReportUnknownCancelPending(unittest.TestCase):
    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def make(self, name, value, state="CANCELING"):
        p = os.path.join(self.dir, name)
        s = Store(p)
        oid = s.new_order(CODE, "B", 1, 100, state, "2026-12-13T09:00:00+09:00", "2026-12-13", 540, "mock")
        s.put("link:%s" % CODE, oid if state != "DONE" else None)
        s.con.execute("update orders set cancel_pending=%s where id=?" % value, (oid,))
        if state == "DONE":
            s.con.execute("update orders set settled_at='2026-12-13T09:01:00+09:00', applied_at='2026-12-13T09:01:00+09:00' "
                          "where id=?", (oid,))
        s.con.execute("pragma wal_checkpoint(TRUNCATE)")
        s.close()
        for suffix in ("-wal", "-shm"):
            if os.path.exists(p + suffix):
                os.remove(p + suffix)
        return p

    def cli(self, p, *extra):
        r = subprocess.run([sys.executable, "-X", "utf8", "-m", "v29live.legacy_check", "report", "--db", p] + list(extra),
                           cwd=REPO, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr

    def test_unknown_values_are_undecidable_without_traceback(self):
        for i, val in enumerate(("'abc'", "2", "-1", "null", "1.5", "x'01'")):
            p = self.make("u%d.db" % i, val)
            rep = LC.report(p)
            self.assertEqual(rep["exit_code"], LC.EXIT_UNDECIDABLE, (val, rep["unknown_cancel_pending"]))
            self.assertEqual(rep["open_orders"][0]["class"], LC.CLASS_PENDING_UNKNOWN, val)
            for extra in ((), ("--json",)):
                code, out = self.cli(p, *extra)
                self.assertEqual(code, LC.EXIT_UNDECIDABLE, (val, extra, out))
                self.assertNotIn("Traceback", out)
            self.assertIn("알 수 없는 cancel_pending", self.cli(p)[1])

    def test_unknown_value_on_closed_row_is_still_undecidable(self):
        p = self.make("done.db", "'abc'", state="DONE")
        rep = LC.report(p)
        self.assertEqual(rep["open_orders"], [])
        self.assertEqual(rep["exit_code"], LC.EXIT_UNDECIDABLE)

    def test_known_values_keep_their_meaning(self):
        for val, cls in (("0", LC.CLASS_ZERO), ("1", LC.CLASS_UNCONFIRMED), ("'1'", LC.CLASS_UNCONFIRMED)):
            rep = LC.report(self.make("k%s.db" % abs(hash(val)), val))
            self.assertEqual(rep["unknown_cancel_pending"], [], val)
            self.assertEqual(rep["open_orders"][0]["class"], cls, val)
            self.assertEqual(rep["exit_code"], LC.EXIT_RECONCILE, val)

    def test_unexpected_error_maps_to_undecidable(self):
        p = self.make("ok.db", "0")
        real = LC.report
        try:
            LC.report = lambda db: (_ for _ in ()).throw(ValueError("boom"))
            self.assertEqual(LC.main(["report", "--db", p]), LC.EXIT_UNDECIDABLE)
        finally:
            LC.report = real


class TestDbHealthReadFailurePerTable(unittest.TestCase):
    def test_other_table_success_does_not_clear(self):
        t = [100.0]
        h = DbHealth(clock=lambda: t[0])
        h.record("read", sqlite3.DatabaseError("malformed"), tables=("orders",))
        t[0] = 110.0
        h.record("read", tables=("kv",))
        s = h.snapshot()
        self.assertEqual(s["read_fail_since"], 100.0)
        self.assertEqual(s["read_fail_count"], 1)
        self.assertEqual(s["read_fail_tables"], {"orders": 100.0})
        h.record("read", tables=())                 # 표를 모르는 읽기(pragma) 성공도 지우지 않는다
        self.assertEqual(h.snapshot()["read_fail_since"], 100.0)
        t[0] = 120.0
        h.record("read", tables=("orders",))
        s = h.snapshot()
        self.assertIsNone(s["read_fail_since"])
        self.assertEqual(s["read_fail_count"], 0)
        self.assertEqual(s["read_fail_tables"], {})

    def test_unknown_table_failure_cleared_by_any_read_and_snapshot_is_a_copy(self):
        h = DbHealth(clock=lambda: 5.0)
        h.record("read", sqlite3.OperationalError("locked"))
        snap = h.snapshot()
        snap["read_fail_tables"]["x"] = 1
        self.assertEqual(h.snapshot()["read_fail_tables"], {"*": 5.0})
        h.record("read", tables=("kv",))
        self.assertIsNone(h.snapshot()["read_fail_since"])

    def test_two_tables_failing_since_is_oldest_remaining(self):
        t = [1.0]
        h = DbHealth(clock=lambda: t[0])
        h.record("read", sqlite3.DatabaseError("x"), tables=("orders",))
        t[0] = 2.0
        h.record("read", sqlite3.DatabaseError("x"), tables=("alerts",))
        h.record("read", tables=("orders",))
        self.assertEqual(h.snapshot()["read_fail_since"], 2.0)


class TestRealCorruptionHeartbeatKeepsReadFailure(_Item73):
    """2단계 빈틈 3: orders 표만 손상되면 kv 읽기 성공이 heartbeat 의 read_fail_since 를 지웠다."""
    _accepted = OPS.TestRealDbFailureTrader._accepted

    def test_orders_corruption_survives_kv_reads_until_orders_read_succeeds(self):
        runner, fake, clock, directory, oid = self._accepted()
        sink = []
        wd = self.make_watchdog(directory, clock, running=True, sink=sink)
        hb = self.hb_writer(runner, clock)
        bad = CorruptOrdersPage(runner.store, runner.cfg["db_path"])
        bad.corrupt()
        with self.assertRaises(sqlite3.DatabaseError):
            runner.store.order(oid)
        runner.store.get("halts", {})                  # kv 읽기 성공
        snap = runner.store.health.snapshot()
        self.assertIsNotNone(snap["read_fail_since"], "kv read success cleared the orders read failure")
        self.assertIn("orders", snap["read_fail_tables"])
        clock.set(clock() + timedelta(seconds=20))
        runner.watch_orders(force=True)               # 기한 전: WAIT + 차단 (orders 읽기 계속 실패)
        runner.store.get("halts", {})
        payload = hb(runner.heartbeat_payload())
        self.assertIsNotNone(payload["db"]["read_fail_since"])
        clock.set(clock() + timedelta(seconds=31))
        runner.watch_orders(force=True)
        runner.store.get("halts", {})
        hb(runner.heartbeat_payload())
        rep = wd.check_once(now=clock(), ping=False)
        msgs = " ".join(i["msg"] for i in rep["incidents"] if i["kind"] == "DB_UNAVAILABLE")
        self.assertIn("매매 프로세스 DB 읽기 실패", msgs, rep["incidents"])

        bad.restore()
        runner.watch_orders(force=True)
        self.assertIsNone(runner.store.health.snapshot()["read_fail_since"])
        self.assertEqual(runner.broker.db_unverified(), {})
        self.assertEqual(self.cancel_count(fake), 0)


class TestSettleBookkeepingFailureKeepsGate(_Item73):
    """교차 검증 결함 주입에서 기존 시험이 잡지 못한 두 곳: settle 의 부수 기록 실패가 차단을 풀면 안 되고, 깨끗한 목록 읽기는
    DB 에 행이 없는(정리 상태를 확인하지 못한) 주문의 차단을 풀면 안 된다."""
    _accepted = OPS.TestRealDbFailureTrader._accepted

    def test_settle_write_failure_marks_unverified_until_clean_settle(self):
        runner, fake, clock, directory, oid = self._accepted()
        clock.set(clock() + timedelta(seconds=20))
        cancels = self.cancel_count(fake)
        with patch.object(runner.store, "update_order", side_effect=sqlite3.OperationalError("database is locked")):
            res = runner.broker.settle(oid, 0, increment_checks=True)
        self.assertNotEqual(res[0], DONE, res)
        self.assertIn(oid, runner.broker.db_unverified(), "a settle whose DB write failed must keep the order gated")
        self.assertTrue(runner.broker.db_block_reason(CODE))
        self.assertEqual(self.cancel_count(fake), cancels, "cancel sent while the cancel intent could not be recorded")
        res = runner.broker.settle(oid, 0, increment_checks=True)
        self.assertEqual(runner.broker.db_unverified(), {}, res)
        self.assertEqual(self.cancel_count(fake), cancels + 1, "exactly one cancel once the DB works again")

    def test_mark_done_failure_keeps_gate(self):
        runner, fake, clock, directory, oid = self._accepted()
        clock.set(clock() + timedelta(seconds=3600))
        with patch.object(runner.store, "mark_done", side_effect=sqlite3.OperationalError("database is locked")):
            runner.watch_orders(force=True)
            runner.watch_orders(force=True)
        self.assertNotEqual(runner.store.order(oid)["state"], "DONE")
        self.assertIn(oid, runner.broker.db_unverified())
        cancels = self.cancel_count(fake)
        runner.watch_orders(force=True)
        self.assertEqual(runner.store.order(oid)["state"], "DONE")
        self.assertEqual(runner.broker.db_unverified(), {})
        self.assertEqual(self.cancel_count(fake), cancels, "no re-cancel after recovery")

    def test_clean_list_read_does_not_release_gate_for_missing_row(self):
        runner, fake, clock, directory, oid = self._accepted()
        runner.broker.mark_db_unverified(99999, CODE, "test: row never read")
        runner.watch_orders()
        self.assertIn(99999, runner.broker.db_unverified())
        self.assertTrue(runner.broker.db_block_reason(CODE))


if __name__ == "__main__":
    unittest.main()
