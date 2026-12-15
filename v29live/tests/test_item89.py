"""Offline settlement, restart and shutdown regressions."""
import sqlite3
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from unittest.mock import patch

from v29live.runner import Runner, KST
from v29live.trader import LedgerError
from . import helpers as H


class SafetyTests(unittest.TestCase):
    code = "475050"

    def setUp(self):
        tmp = H.tmpdir()
        self.directory = tmp.__enter__()
        self.addCleanup(tmp.__exit__, None, None, None)
        self.r, _, self.clock = H.make(self.directory, {}, start=datetime(2025, 6, 2, 9, 9, tzinfo=KST))
        self.addCleanup(self.r.store.close)
        self.addCleanup(self.r.stop)
        self.r.start()
        self.t = self.r.traders[self.code]
        self.t.begin_day("2025-06-02", (540, 930))
        self.t.decide((548, 10000, 10020, 9990, 10000, 1000))

    def prepare(self, qty=None):
        oid, why = self.r.broker.prepare(self.code, self.t.e.pending, self.t.e.day, 548, self.clock(), 0)
        self.assertIsNone(why)
        self.r.save(self.code, oid)
        if qty is not None:
            self.assertTrue(self.r.store.mark_done(oid, qty, 10000, self.clock().isoformat()))
        return oid

    def test_ledger_error_retry_and_missing_pending_never_acknowledge(self):
        qty = self.t.e.pending[2] + 1
        oid = self.prepare(qty)
        before = self.t.dump()
        with self.assertRaises(LedgerError):
            self.t.apply_result(555, qty, 10000)
        self.assertEqual(before, self.t.dump())
        order = self.r.store.order(oid)
        with self.assertRaises(LedgerError):
            self.r.watcher._apply_unapplied_order(order, self.clock())
        self.assertEqual(before, self.t.dump())
        self.t.e.pending = None
        self.r.watcher._apply_unapplied_order(order, self.clock())
        self.assertIsNone(self.r.store.order(oid)["applied_at"])
        self.assertEqual(self.r.link(self.code), oid)
        self.assertIn(self.code, self.r.halts())

    def test_failed_save_then_retry_exactly_once(self):
        oid = self.prepare(1)
        before = self.t.dump()
        with patch.object(self.r.store, "save_state", side_effect=sqlite3.OperationalError("locked")):
            with self.assertRaises(sqlite3.Error):
                self.r.apply_order_result(self.code, oid, 1, 10000)
        self.assertEqual(before, self.t.dump())
        self.assertIsNone(self.r.store.order(oid)["applied_at"])
        self.assertEqual(self.r.link(self.code), oid)
        self.assertTrue(self.r.apply_order_result(self.code, oid, 1, 10000))
        self.assertFalse(self.r.apply_order_result(self.code, oid, 1, 10000))
        self.assertEqual(self.t.e.shares, 1)

    def test_resume_failure_and_restart(self):
        with patch.object(self.r.store, "put", side_effect=sqlite3.OperationalError("locked")):
            self.r.pause("operator")
            with self.assertRaises(sqlite3.Error):
                self.r.resume("operator")
            self.assertFalse(self.r.trading_on())
            self.r.stop()
        other = Runner(self.r.cfg)
        self.addCleanup(other.store.close)
        self.assertFalse(other.trading_on())
        other.persist_halts()
        self.assertTrue(other.store.get("paused"))
        other.resume("operator")
        self.assertTrue(other.trading_on())

    def test_missing_telegram_file(self):
        cfg = dict(self.r.cfg, telegram={"token_file": self.directory + "/missing"})
        with self.assertLogs("v29live", level="ERROR"):
            other = Runner(cfg)
        self.addCleanup(other.store.close)
        self.assertFalse(other.tg._token)

    def test_stop_during_token_wait_drains_before_final_heartbeat(self):
        r = self.r
        oid = self.prepare()
        entered, release = threading.Event(), threading.Event()

        def token():
            entered.set()
            release.wait(5)
            return "offline"

        r._quote_pool = ThreadPoolExecutor(1)
        with patch.object(r.client, "ensure_token", token), patch.object(r.client, "_transport") as transport, \
                patch.object(r, "write_heartbeat") as heartbeat:
            future = r._quote_pool.submit(r.broker.send, oid)
            self.assertTrue(entered.wait(2))
            r.request_stop()
            self.assertTrue(r.block_reason(self.code, True))
            stopper = threading.Thread(target=r.stop)
            stopper.start()
            stopper.join(.1)
            self.assertTrue(stopper.is_alive())
            heartbeat.assert_not_called()
            release.set()
            stopper.join(3)
            self.assertFalse(stopper.is_alive())
            self.assertEqual(future.result(), "REJECTED")
            transport.assert_not_called()
            heartbeat.assert_called_once_with(clean_shutdown=True)
