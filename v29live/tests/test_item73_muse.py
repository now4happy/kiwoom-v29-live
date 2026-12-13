"""Item 73 Muse 조건 확인 (2026-12-13): 현재 안전 동작 유지 + 조건.

2) heartbeat 의 db_write_check: kv 같은 키 upsert 한 줄만 바꾼다 / 실패·예외에도 heartbeat 가 죽지 않고 원래 쓰기 실패 기록·HALT 를
   가리지 않는다 / 성공해도 HALT 를 풀지 않는다 / 로그는 상태가 바뀔 때만.
3) 어느 종목 주문인지 모르는 미확인 주문은 전 종목 신규 주문 차단. DB 장애 중 기한 HALT 는 DB 복구·대조·쓰기 확인·재시작으로
   풀리지 않고 수동 --clear-halt 로만 풀린다.
가짜 키움·임시 SQLite 만 쓴다. 실전 DB·설정·외부 네트워크 0건.
"""
import json
import logging
import os
import sqlite3
import subprocess
import sys
import unittest
from datetime import timedelta
from unittest.mock import patch

from v29live import config as C
from v29live.store import Store

from . import test_item73_ops as OPS
from .test_item71_cancel_record import RISK, HeldDbLocker
from .test_item73 import _Item73, db_read_outage
from .test_item73_ops import REPO
from .test_round2 import CODE

OTHER = "005930"


def _dump_without(db_path, key):
    con = sqlite3.connect(db_path)
    try:
        return [line for line in con.iterdump() if key not in line]
    finally:
        con.close()


class TestWriteCheckConditions(_Item73):
    _accepted = OPS.TestRealDbFailureTrader._accepted

    def _fail_one_write(self, runner, directory):
        locker = HeldDbLocker(os.path.join(directory, "v29.db"))
        self.addCleanup(locker.release)
        locker.acquire()
        raw = runner.store.con._con
        raw.execute("pragma busy_timeout=100")
        try:
            with self.assertRaises(sqlite3.OperationalError):
                runner.store.put("item73_muse_probe", 1)
        finally:
            raw.execute("pragma busy_timeout=%d" % Store.BUSY_TIMEOUT_MS)
        return locker

    def test_write_check_upserts_one_kv_row_and_nothing_else(self):
        runner, fake, clock, directory, oid = self._accepted()
        db = runner.cfg["db_path"]
        runner.store.con.execute("pragma wal_checkpoint(TRUNCATE)")
        before = _dump_without(db, Store.WRITE_CHECK_KEY)
        for i in range(3):
            self.assertTrue(runner.store.write_check("2026-12-13T09:00:0%d+09:00" % i))
        rows = runner.store.con.execute("select key, value from kv where key=?", (Store.WRITE_CHECK_KEY,)).fetchall()
        self.assertEqual(rows, [(Store.WRITE_CHECK_KEY, json.dumps("2026-12-13T09:00:02+09:00"))])
        self.assertEqual(_dump_without(db, Store.WRITE_CHECK_KEY), before, "write_check touched other rows/tables")

    def test_write_check_failure_keeps_original_failure_and_halt_and_heartbeat_survives(self):
        runner, fake, clock, directory, oid = self._accepted()
        runner.halt(CODE, "시험 HALT")
        locker = self._fail_one_write(runner, directory)
        since = runner.store.health.snapshot()["write_fail_since"]
        self.assertIsNotNone(since)
        raw = runner.store.con._con
        raw.execute("pragma busy_timeout=100")
        with patch.object(Store, "PROBE_TIMEOUT_MS", 100):
            self.assertFalse(runner.store.write_check("x"))         # 실제 잠금 중 실패
        raw.execute("pragma busy_timeout=%d" % Store.BUSY_TIMEOUT_MS)
        snap = runner.store.health.snapshot()
        self.assertEqual(snap["write_fail_since"], since, "write_check failure reset the original failure time")
        self.assertGreaterEqual(snap["write_fail_count"], 2)
        locker.release()
        hb_path = C.resolve_heartbeat_path(runner.cfg)
        for side in (lambda *a, **k: False, RuntimeError("boom"), sqlite3.OperationalError("disk I/O error")):
            if os.path.exists(hb_path):
                os.remove(hb_path)
            with patch.object(runner.store, "write_check", side_effect=side if isinstance(side, Exception) else None,
                              return_value=False):
                runner.heartbeat_once()                                     # 예외를 내지 않는다
            self.assertTrue(os.path.exists(hb_path), side)
            with open(hb_path, encoding="utf-8") as f:
                hb = json.load(f)
            self.assertEqual(hb["db"]["write_fail_since"], since, side)
            self.assertIn(CODE, hb["halts"], side)
        self.assertIn(CODE, runner.halts())

    def test_write_check_success_does_not_release_halt(self):
        runner, fake, clock, directory, oid = self._accepted()
        runner.halt(CODE, "DB 장애 시험 HALT")
        locker = self._fail_one_write(runner, directory)
        locker.release()
        runner.heartbeat_once()
        snap = runner.store.health.snapshot()
        self.assertIsNone(snap["write_fail_since"], "write_check should have cleared the write failure")
        self.assertIsNotNone(runner.store.get(Store.WRITE_CHECK_KEY))
        self.assertIn(CODE, runner.halts())
        self.assertIn(CODE, runner.store.get("halts", {}))
        self.assertTrue(runner.block_reason(CODE, True))

    def test_write_check_logs_only_on_state_change(self):
        runner, fake, clock, directory, oid = self._accepted()
        runner.store.health.record("write", sqlite3.OperationalError("database is locked"))
        seq = [False, False, False, True, True, RuntimeError("x"), RuntimeError("y"), False, False]
        with self.assertLogs("v29live", level="INFO") as cm:
            logging.getLogger("v29live").info("start")
            for v in seq:
                kw = {"side_effect": v} if isinstance(v, Exception) else {"return_value": v}
                with patch.object(runner.store, "write_check", **kw), \
                        patch.object(runner.store, "probe_write", return_value=True):
                    runner.heartbeat_once()
        lines = [r.getMessage() for r in cm.records if "db_write_check" in r.getMessage()]
        self.assertEqual(len(lines), 4, lines)       # fail, ok, error, fail
        self.assertIn("실패", lines[0])
        self.assertIn("성공", lines[1])
        self.assertIn("오류", lines[2])
        self.assertIn("실패", lines[3])


class TestUnknownOrderAndManualHaltRelease(_Item73):
    _accepted = OPS.TestRealDbFailureTrader._accepted

    def test_unverified_order_with_unknown_code_blocks_every_symbol(self):
        runner, fake, clock, directory, oid = self._accepted()
        runner.broker._last_seen.clear()                     # 이 주문 행을 한 번도 읽지 못한 경우
        with patch.object(runner.store, "order", side_effect=sqlite3.OperationalError("disk I/O error")), \
                patch.object(runner.broker, "_settle", side_effect=sqlite3.OperationalError("disk I/O error")):
            runner.broker.settle(oid, 0)
        self.assertIsNone(runner.broker.db_unverified()[oid]["code"])
        for code in (CODE, OTHER, "000660"):
            self.assertIn("상태 확인 불가", runner.broker.db_block_reason(code), code)
            self.assertIn("상태 확인 불가", runner.block_reason(code, True), code)
        sent = len(fake.sent_orders())
        got, why = runner.broker.prepare(OTHER, ("B", 10000, 1), clock().date().isoformat(), 600, clock(), 0)
        self.assertIsNone(got)
        self.assertIn("신규 주문 차단", why)
        self.assertEqual(len(fake.sent_orders()), sent)

    def test_db_outage_deadline_halt_survives_recovery_and_restart_cleared_only_by_clear_halt(self):
        runner, fake, clock, directory, oid = self._accepted()
        clock.set(clock() + timedelta(seconds=3600))
        with db_read_outage(runner.store):
            runner.watch_orders(force=True)
        self.assertIn(CODE, runner.halts())
        # DB 복구 -> 대조(취소·DONE) -> 미확인 차단 해제. HALT 는 그대로.
        for _ in range(3):
            clock.set(clock() + timedelta(seconds=30))
            runner.watch_orders(force=True)
            runner.heartbeat_once()
            runner.tick()
        self.assertEqual(runner.broker.db_unverified(), {})
        self.assertIn(CODE, runner.halts())
        self.assertIn(CODE, runner.store.get("halts", {}))
        # 재시작해도 그대로.
        recovered, clock, _ = self.restart(runner, fake, clock, directory, seconds=60, risk=RISK)
        recovered.watch_orders(force=True)
        recovered.heartbeat_once()
        recovered.tick()
        self.assertIn(CODE, recovered.halts())
        self.assertTrue(recovered.block_reason(CODE, True))
        recovered.store.close()
        # 수동 --clear-halt (서비스가 멈춘 상태: 락을 잡을 수 있어야 실행된다).
        cfg_path = os.path.join(directory, "config.json")
        r = subprocess.run([sys.executable, "-X", "utf8", "-m", "v29live", "--config", cfg_path, "--clear-halt", CODE],
                           cwd=REPO, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        s = Store(runner.cfg["db_path"])
        try:
            self.assertNotIn(CODE, s.get("halts", {}))
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main()
