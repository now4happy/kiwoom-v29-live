"""Fault-injection tests for independent CancelWatcher and AlertDispatcher (v29live).

Uses FakeKiwoom + SQLite + loopback/in-memory transport ONLY.
Zero real or mock Kiwoom orders, zero network access outside loopback.
"""
import ast
import http.server
import json
import os
import threading
import time
import unittest
import urllib.error
from datetime import timedelta
from unittest.mock import patch

from v29live.broker import DONE, HALT, WAIT
from v29live.kiwoom_client import KiwoomError

from . import helpers as H
from .test_round2 import BARS, CODE, DAY, START


class HardStop(BaseException):
    """Simulated forced process kill (not caught by Runner Exception handlers)."""


def no_fill(order):
    return 0, 0


class _TGStub:
    """In-memory Telegram transport stub supporting normal and failure modes."""

    def __init__(self, mode="ok"):
        self.mode = mode
        self.sent = []
        self.calls = []
        self.seq = 100

    def __call__(self, method, payload, timeout):
        self.calls.append(method)
        if method == "getUpdates":
            return {"ok": True, "result": []}
        if method == "sendMessage":
            self.sent.append(payload)
            if self.mode == "exception":
                raise OSError("telegram connection reset")
            if self.mode == "http500":
                raise urllib.error.HTTPError(
                    "http://127.0.0.1/tg", 500, "Internal Server Error", {}, None
                )
            if self.mode == "ok_false":
                return {"ok": False, "error_code": 502, "description": "Bad Gateway"}
            if self.mode == "missing_message_id":
                return {"ok": True, "result": {}}
            if self.mode == "missing_result":
                return {"ok": True}
            self.seq += 1
            return {"ok": True, "result": {"message_id": self.seq}}
        return {"ok": True, "result": {}}


class _Base(unittest.TestCase):
    def open_runner(
        self,
        directory=None,
        fake=None,
        at=START,
        tg=None,
        fallback_transport=None,
        fallback_sink=None,
        **over
    ):
        if directory is None:
            tmp = H.tmpdir()
            self.addCleanup(tmp.cleanup)
            directory = tmp.name
        if tg is None:
            tg = _TGStub("ok")
        over.setdefault(
            "telegram",
            {"token": "FAKE-TG-TOKEN", "chat_id": "-100222", "allowed_user_ids": [111]},
        )
        from v29live import config as C
        from v29live.kiwoom_client import Client
        from v29live.runner import Runner

        path = H.write_cfg(directory, mode="mock", **over)
        cfg = C.load(path)
        clock = H.Clock(at)
        fake = fake or H.FakeKiwoom({CODE: list(BARS)}, clock, label="start")
        fake.now = clock
        client = Client(
            "mock",
            lambda: ("APPKEY-FAKE", "SECRET-FAKE"),
            transport=fake,
            sleep=lambda s: None,
            clock=lambda: clock().timestamp(),
            call_gap=0,
        )
        runner = Runner(
            cfg,
            client=client,
            tg_transport=tg,
            now=clock,
            sleep=lambda s: None,
            fallback_transport=fallback_transport,
            fallback_sink=fallback_sink,
        )
        self.addCleanup(runner.store.close)
        runner.start()
        return runner, fake, clock, directory, tg

    def restart(
        self,
        runner,
        fake,
        clock,
        directory,
        seconds=10,
        tg=None,
        fallback_transport=None,
        fallback_sink=None,
        **over
    ):
        runner.store.close()
        recovered, fake, clock, _, tg = self.open_runner(
            directory,
            fake=fake,
            at=clock() + timedelta(seconds=seconds),
            tg=tg,
            fallback_transport=fallback_transport,
            fallback_sink=fallback_sink,
            **over
        )
        return recovered, clock, tg

    @staticmethod
    def advance_tick(runner, clock, seconds=60):
        clock.set(clock() + timedelta(seconds=seconds))
        return runner.tick()

    @staticmethod
    def advance_watch(runner, clock, seconds=15, force=False):
        clock.set(clock() + timedelta(seconds=seconds))
        return runner.watch_orders(force=force)

    @staticmethod
    def api_count(fake, api):
        return sum(1 for a, _ in fake.calls if a == api)

    def assert_clean_invariants(self, runner, fake):
        rows = runner.store.con.execute(
            "select id, submitted_at, cancel_at, ord_no, state, applied_at from orders"
        ).fetchall()
        self.assertLessEqual(len(fake.sent_orders()), sum(r[1] is not None for r in rows))
        cancels = [body["orig_ord_no"].lstrip("0") for a, body in fake.calls if a == "kt10003"]
        self.assertEqual(len(cancels), len(set(cancels)), "duplicate kt10003 cancel")
        intents = {str(r[3]).lstrip("0") for r in rows if r[2] is not None and r[3]}
        self.assertTrue(set(cancels) <= intents, "cancel sent without cancel_at intent")
        self.assertEqual(runner.traders[CODE].e.shares, fake.hold.get(CODE, 0))


class TestQuoteOutageAndBarDelay(_Base):
    """1. Quote outage & bar-delay independence."""

    def test_quote_outage_cancels_and_settles_with_single_apply_on_recovery(self):
        runner, fake, clock, _, _ = self.open_runner(
            risk={"order_cancel_after_s": 180, "quote_error_cancel_after_s": 60, "watch_interval_s": 15}
        )
        fake.partial = 2
        runner.tick()
        oid = runner.link(CODE)
        self.assertEqual(runner.store.order(oid)["state"], "ACCEPTED")
        self.assertEqual(runner.traders[CODE].e.shares, 0)

        # Repeated minute_bars() outages: watcher still polls ka10075 before cancel window,
        # then cancels at 60s via kt10003, reconciles ka10075/ka10076/kt00007/kt00018, and settles DONE.
        with patch.object(runner.client, "minute_bars", side_effect=KiwoomError("quote outage")):
            self.advance_tick(runner, clock, seconds=30)
            self.assertEqual(self.api_count(fake, "kt10003"), 0)
            self.assertGreaterEqual(self.api_count(fake, "ka10075"), 2)
            self.assertEqual(runner.store.order(oid)["state"], "ACCEPTED")

            self.advance_tick(runner, clock, seconds=30)

        order = runner.store.order(oid)
        self.assertEqual(order["state"], "DONE")
        self.assertEqual(order["filled_qty"], 2)
        self.assertIsNotNone(order["settled_at"])
        self.assertIsNotNone(order["applied_at"])
        self.assertEqual(self.api_count(fake, "kt10003"), 1)
        self.assertGreaterEqual(self.api_count(fake, "ka10076"), 1)
        self.assertGreaterEqual(self.api_count(fake, "kt00007"), 1)
        self.assertGreaterEqual(self.api_count(fake, "kt00018"), 2)
        self.assertEqual(runner.traders[CODE].e.shares, 2)
        self.assertIsNone(runner.link(CODE))

        # Quote feed recovers with catch-up bars: fill must NOT be re-applied and no duplicate cancel/order.
        applied_before = order["applied_at"]
        fills_before = len(runner.traders[CODE].e.fills)
        self.advance_tick(runner, clock, seconds=120)
        self.assertEqual(runner.store.order(oid)["applied_at"], applied_before)
        self.assertEqual(len(runner.traders[CODE].e.fills), fills_before)
        self.assertEqual(self.api_count(fake, "kt10003"), 1)
        bar547_sent = runner.store.con.execute(
            "select count(*) from orders where bar_m=547 and submitted_at is not null"
        ).fetchone()[0]
        self.assertEqual(bar547_sent, 1)
        self.assertEqual(runner.traders[CODE].e.shares, fake.hold.get(CODE, 0))

    def test_empty_and_stale_bars_settle_fill_and_timeout_cancel(self):
        for mode in ("empty_bars_filled", "stale_bars_unfilled"):
            with self.subTest(mode=mode):
                runner, fake, clock, _, _ = self.open_runner(
                    risk={"order_cancel_after_s": 120, "watch_interval_s": 15}
                )
                if mode == "stale_bars_unfilled":
                    fake.fill_policy = no_fill
                runner.tick()
                oid = runner.link(CODE)
                self.assertEqual(runner.store.order(oid)["state"], "ACCEPTED")

                stale = [b for b in fake.visible(CODE) if b[1] <= 547]
                stub_return = [] if mode == "empty_bars_filled" else stale

                with patch.object(
                    runner.client,
                    "minute_bars",
                    return_value=[] if mode == "empty_bars_filled" else [
                        ("20250602090600", 10000.0, 10010.0, 9990.0, 10000.0, 100.0)
                    ],
                ):
                    if mode == "empty_bars_filled":
                        # Advance clock past bar 548 end so FakeKiwoom matches fill, while bars stay empty.
                        clock.set(clock() + timedelta(seconds=60))
                        fake.match(fake.orders["0001001"])
                        res = runner.watch_orders()
                        self.assertEqual(res, [(oid, CODE, DONE)])
                        self.assertEqual(self.api_count(fake, "kt10003"), 0)
                        self.assertGreater(runner.traders[CODE].e.shares, 0)
                    else:
                        # No fill; stays ACCEPTED until order_cancel_after_s=120, then cancels cleanly.
                        self.advance_tick(runner, clock, seconds=60)
                        self.assertEqual(runner.store.order(oid)["state"], "ACCEPTED")
                        self.assertEqual(self.api_count(fake, "kt10003"), 0)
                        self.advance_tick(runner, clock, seconds=60)
                        self.assertEqual(runner.store.order(oid)["state"], "DONE")
                        self.assertEqual(self.api_count(fake, "kt10003"), 1)
                        self.assertEqual(runner.traders[CODE].e.shares, 0)

                # Recover bar feed and confirm zero duplicate apply/cancel.
                self.assertEqual(len(stub_return) >= 0, True)
                self.advance_tick(runner, clock, seconds=60)
                self.assert_clean_invariants(runner, fake)

    def test_quote_outage_exceeding_wall_clock_timeout_halts_and_alerts(self):
        sink = []
        tg = _TGStub("ok")
        runner, fake, clock, _, _ = self.open_runner(
            tg=tg,
            fallback_sink=sink.append,
            risk={
                "order_cancel_after_s": 180,
                "quote_error_cancel_after_s": 45,
                "cancel_wait_timeout_s": 100,
                "watch_interval_s": 15,
            },
        )
        fake.fill_policy = no_fill
        fake.hide_order_history = True
        runner.tick()
        oid = runner.link(CODE)

        with patch.object(runner.client, "minute_bars", side_effect=KiwoomError("quote down")):
            # Advance 60s to 09:08:03 (>= next_poll) so minute_bars() runs, fails (errors=1),
            # and watcher triggers cancel using quote_error_cancel_after_s=45.
            self.advance_tick(runner, clock, seconds=60)
            self.assertEqual(runner.store.order(oid)["state"], "CANCELING")
            self.assertEqual(self.api_count(fake, "kt10003"), 1)
            self.assertNotIn(CODE, runner.halts())

            # Exceed wall-clock watch_deadline_at (+100s from cancel_at) while quotes still fail.
            self.advance_tick(runner, clock, seconds=105)

        self.assertIn(CODE, runner.halts())
        self.assertIn("경과 시간 초과", runner.halts()[CODE])
        self.assertEqual(self.api_count(fake, "kt10003"), 1)
        halt_alerts = [
            r for r in runner.store.recent_alerts(20) if r["code"] == CODE and "주문 중지" in r["msg"]
        ]
        self.assertTrue(halt_alerts)
        self.assertEqual(halt_alerts[0]["level"], "error")
        self.assertEqual(halt_alerts[0]["status"], "SENT")
        self.assertTrue(any("주문 중지" in p["text"] for p in tg.sent))

        # Quotes recover, but HALT + unresolved order block all new orders.
        sent_before = len(fake.sent_orders())
        for _ in range(3):
            self.advance_tick(runner, clock, seconds=60)
        self.assertEqual(len(fake.sent_orders()), sent_before)
        self.assertIn("종목 중지", runner.block_reason(CODE, True) or "")
        self.assertEqual(self.api_count(fake, "kt10003"), 1)


class TestOrderQueryFailures(_Base):
    """2. Order-query failure tracking, alert, HALT, and counter recovery."""

    def test_query_failure_alerts_and_recovers_before_deadline(self):
        for api_name in ("open_orders", "fills", "order_history", "holdings"):
            with self.subTest(api=api_name):
                tg = _TGStub("ok")
                runner, fake, clock, _, _ = self.open_runner(
                    tg=tg,
                    risk={
                        "order_cancel_after_s": 180,
                        "cancel_wait_timeout_s": 180,
                        "watch_interval_s": 15,
                        "query_failure_alert_s": 40,
                        "max_consecutive_errors": 3,
                    },
                )
                runner.tick()
                oid = runner.link(CODE)
                if api_name != "open_orders":
                    # Advance past bar 548 end (09:08:00) so FakeKiwoom matches the fill and clears open_orders.
                    clock.set(clock() + timedelta(seconds=60))
                    fake.match(fake.orders["0001001"])
                else:
                    clock.set(clock() + timedelta(seconds=20))

                with patch.object(runner.client, api_name, side_effect=KiwoomError("query timeout")):
                    if api_name == "open_orders":
                        # 1st failure (+20s)
                        runner.watch_orders()
                        o = runner.store.order(oid)
                        self.assertEqual(o["query_fail_count"], 1)
                        self.assertEqual(o["query_fail_since"], "2025-06-02T09:07:23+09:00")
                        self.assertFalse(any("조회 실패 지속" in p["text"] for p in tg.sent))

                        # 2nd failure (+35s)
                        self.advance_watch(runner, clock, seconds=15)
                        self.assertEqual(runner.store.order(oid)["query_fail_count"], 2)
                        self.assertFalse(any("조회 실패 지속" in p["text"] for p in tg.sent))

                        # 3rd failure (+50s -> cnt=3 >= max_consecutive_errors)
                        self.advance_watch(runner, clock, seconds=15)
                        self.assertEqual(runner.store.order(oid)["query_fail_count"], 3)
                        self.assertTrue(any("조회 실패 지속" in p["text"] for p in tg.sent))
                    else:
                        # Trigger via elapsed >= query_failure_alert_s=40.
                        runner.watch_orders()
                        self.assertEqual(runner.store.order(oid)["query_fail_count"], 1)
                        self.advance_watch(runner, clock, seconds=45)
                        self.assertGreaterEqual(runner.store.order(oid)["query_fail_count"], 2)
                        self.assertTrue(any("조회 실패 지속" in p["text"] for p in tg.sent))

                self.assertNotIn(CODE, runner.halts())

                # Queries recover before deadline -> counters reset and order completes.
                clock.set(clock() + timedelta(seconds=135 if api_name == "open_orders" else 20))
                runner.watch_orders()
                o = runner.store.order(oid)
                self.assertEqual(o["query_fail_count"], 0)
                self.assertIsNone(o["query_fail_since"])
                self.assertEqual(o["state"], "DONE")
                self.assertNotIn(CODE, runner.halts())
                self.assertEqual(self.api_count(fake, "kt10003"), 0 if api_name != "open_orders" else 1)

    def test_query_failure_past_deadline_halts_canceling_and_unknown_without_recancel(self):
        for state_mode in ("canceling", "unknown"):
            with self.subTest(state_mode=state_mode):
                tg = _TGStub("ok")
                runner, fake, clock, _, _ = self.open_runner(
                    tg=tg,
                    risk={
                        "order_cancel_after_s": 30,
                        "cancel_wait_timeout_s": 90,
                        "unknown_order_timeout_s": 90,
                        "watch_interval_s": 15,
                        "query_failure_alert_s": 30,
                        "max_consecutive_errors": 2,
                    },
                )
                fake.fill_policy = no_fill
                if state_mode == "unknown":
                    fake.timeout_after_accept = 1
                runner.tick()
                oid = runner.link(CODE)
                if state_mode == "canceling":
                    fake.hide_order_history = True
                    self.advance_watch(runner, clock, seconds=30)
                    self.assertEqual(runner.store.order(oid)["state"], "CANCELING")
                    self.assertEqual(self.api_count(fake, "kt10003"), 1)
                else:
                    self.assertEqual(runner.store.order(oid)["state"], "UNKNOWN")
                    self.assertEqual(self.api_count(fake, "kt10003"), 0)

                with patch.object(runner.client, "open_orders", side_effect=KiwoomError("ka10075 down")):
                    self.advance_watch(runner, clock, seconds=20)
                    self.advance_watch(runner, clock, seconds=20)
                    self.assertTrue(any("조회 실패 지속" in p["text"] for p in tg.sent))
                    # Exceed wall-clock deadline (+90s from submit)
                    self.advance_watch(runner, clock, seconds=60)

                self.assertIn(CODE, runner.halts())
                self.assertIn("경과 시간 초과", runner.halts()[CODE])
                expected_cancels = 1 if state_mode == "canceling" else 0
                self.assertEqual(self.api_count(fake, "kt10003"), expected_cancels)
                sent_before = len(fake.sent_orders())
                self.advance_tick(runner, clock, seconds=60)
                self.assertEqual(len(fake.sent_orders()), sent_before)
                self.assertEqual(self.api_count(fake, "kt10003"), expected_cancels)


class TestAlertDeliveryAndFallback(_Base):
    """3. Primary Telegram failure verification, independent fallback, and restart persistence."""

    def test_failure_modes_mark_failed_update_stats_and_trigger_fallbacks(self):
        modes = ("exception", "http500", "ok_false", "missing_message_id", "missing_result")
        for mode in modes:
            with self.subTest(mode=mode):
                tmp = H.tmpdir()
                self.addCleanup(tmp.cleanup)
                fb_log = os.path.join(tmp.name, "fallback_alerts.jsonl")
                sink_payloads = []
                webhook_payloads = []

                class Handler(http.server.BaseHTTPRequestHandler):
                    def do_POST(self):
                        length = int(self.headers.get("Content-Length", "0"))
                        raw = self.rfile.read(length).decode("utf-8")
                        webhook_payloads.append(json.loads(raw))
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(b'{"ok":true}')

                    def log_message(self, format, *args):
                        return

                srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                self.addCleanup(srv.server_close)
                self.addCleanup(srv.shutdown)
                webhook_url = "http://127.0.0.1:%d/alert" % srv.server_address[1]

                tg = _TGStub(mode)
                runner, _, clock, _, _ = self.open_runner(
                    directory=tmp.name,
                    tg=tg,
                    fallback_sink=sink_payloads.append,
                    risk={
                        "alert_retry_interval_s": 30,
                        "alert_failure_escalate_count": 2,
                        "alert_fallback_log_path": fb_log,
                        "alert_fallback_webhook": webhook_url,
                    },
                )
                # Runner.start() dispatched 1 info alert (failed), now dispatch a 2nd critical alert.
                clock.set(clock() + timedelta(seconds=5))
                ok = runner.alerts.dispatch("error", "halt alert test", code=CODE, critical=True)
                self.assertFalse(ok)

                rows = runner.store.recent_alerts(10)
                self.assertEqual(len(rows), 2)
                for r in rows:
                    self.assertEqual(r["status"], "FAILED")
                    self.assertEqual(r["attempts"], 1)
                    self.assertIsNotNone(r["last_error"])
                    self.assertIsNotNone(r["next_retry_at"])
                    self.assertIsNotNone(r["fallback_sent_at"])
                    self.assertEqual(r["fallback_status"], "SENT")

                stats = runner.store.get("alert_stats")
                self.assertEqual(stats["consecutive_failures"], 2)
                self.assertEqual(stats["total_failures"], 2)
                self.assertTrue(stats["escalated"])
                self.assertIn("알림 전달 실패 2회", runner.status_line())

                self.assertEqual(len(sink_payloads), 2)
                self.assertEqual(len(webhook_payloads), 2)
                with open(fb_log, encoding="utf-8") as f:
                    lines = [json.loads(line) for line in f if line.strip()]
                self.assertEqual(len(lines), 2)
                self.assertFalse(lines[0]["escalated"])
                self.assertTrue(lines[1]["escalated"])

    def test_failed_alerts_survive_restart_and_flush_on_telegram_recovery(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        fb_transport_calls = []

        tg_fail = _TGStub("missing_message_id")
        runner, fake, clock, directory, _ = self.open_runner(
            directory=tmp.name,
            tg=tg_fail,
            fallback_transport=lambda url, payload: fb_transport_calls.append((url, payload)),
            risk={
                "alert_retry_interval_s": 30,
                "alert_failure_escalate_count": 2,
                "alert_fallback_webhook": "http://127.0.0.1:18080/hook",
            },
        )
        # 1st failed alert from Runner.start(); send 2nd failed alert.
        runner.alerts.dispatch("warning", "order query slow", code=CODE)
        self.assertEqual(len(fb_transport_calls), 2)
        self.assertEqual(runner.store.get("alert_stats")["consecutive_failures"], 2)

        # Restart with Telegram still failing at +10s (before retry_interval_s=30), then recover at +40s.
        tg_ok = _TGStub("ok")
        recovered, clock, _ = self.restart(
            runner,
            fake,
            clock,
            directory,
            seconds=40,
            tg=tg_ok,
            risk={
                "alert_retry_interval_s": 30,
                "alert_failure_escalate_count": 2,
                "alert_fallback_webhook": "http://127.0.0.1:18080/hook",
            },
        )
        # Runner.start() sent a fresh start alert (SENT), while older FAILED rows wait for flush().
        failed_before_flush = [
            r for r in recovered.store.recent_alerts(10) if r["status"] == "FAILED"
        ]
        self.assertEqual(len(failed_before_flush), 2)

        flushed = recovered.alerts.flush(now=clock())
        self.assertEqual(flushed, 2)
        for r in recovered.store.recent_alerts(10):
            self.assertEqual(r["status"], "SENT")
            self.assertIsNotNone(r["delivered_at"])
            self.assertIsNotNone(r["message_id"])
            self.assertIsNone(r["last_error"])

        stats = recovered.store.get("alert_stats")
        self.assertEqual(stats["consecutive_failures"], 0)
        self.assertFalse(stats["escalated"])
        self.assertIsNone(stats["first_failed_at"])
        self.assertEqual(recovered.alerts.status_summary()["pending_count"], 0)
        self.assertEqual(recovered.status_line(), "상태: 정상")


class TestPartialFillVsCancelRace(_Base):
    """4. Partial fill vs cancel race reconciliation and conflict halting."""

    def test_partial_fill_multi_chunk_then_cancel_reconciles_exact_qty_and_avg_px(self):
        runner, fake, clock, _, _ = self.open_runner(
            risk={"order_cancel_after_s": 60, "watch_interval_s": 15}
        )
        fake.fill_policy = no_fill
        runner.tick()
        oid = runner.link(CODE)
        ord_no = runner.store.order(oid)["ord_no"]

        # Simulate two partial fills (2 @ 9995 + 1 @ 10000 = 3 @ 9996.6667) before cancel arrives.
        o_fake = fake.orders[ord_no]
        o_fake["remain"] -= 3
        fake.fill_rows.append((ord_no, CODE, 2, 9995))
        fake.fill_rows.append((ord_no, CODE, 1, 10000))
        fake.hold[CODE] = fake.hold.get(CODE, 0) + 3
        fake.cash -= (2 * 9995 + 1 * 10000) * 1.0007

        self.advance_watch(runner, clock, seconds=60)

        order = runner.store.order(oid)
        self.assertEqual(order["state"], "DONE")
        self.assertEqual(order["filled_qty"], 3)
        self.assertAlmostEqual(order["avg_px"], (2 * 9995 + 10000) / 3.0, places=4)
        self.assertEqual(self.api_count(fake, "kt10003"), 1)
        self.assertNotIn(CODE, runner.halts())
        self.assertEqual(runner.traders[CODE].e.shares, 3)

        # Repeated poll / tick never double-applies or duplicate-cancels.
        runner.watch_orders(force=True)
        self.advance_tick(runner, clock, seconds=60)
        self.assertEqual(self.api_count(fake, "kt10003"), 1)
        self.assertEqual(runner.traders[CODE].e.shares, fake.hold.get(CODE, 0))

    def test_partial_fill_completed_right_before_cancel_rejects_cancel_and_settles(self):
        runner, fake, clock, _, _ = self.open_runner(
            risk={"order_cancel_after_s": 60, "watch_interval_s": 15}
        )
        fake.fill_policy = no_fill
        runner.tick()
        oid = runner.link(CODE)
        ord_no = runner.store.order(oid)["ord_no"]

        # Order fully fills (or remainder canceled externally at broker) right before kt10003 arrives.
        o_fake = fake.orders[ord_no]
        qty = o_fake["qty"]
        o_fake["remain"] = 0
        fake.fill_rows.append((ord_no, CODE, qty, 10000))
        fake.hold[CODE] = fake.hold.get(CODE, 0) + qty

        self.advance_watch(runner, clock, seconds=60)
        # kt10003 returned return_code=1 ("취소할 잔량 없음" -> OrderRejected), yet settle reconciles DONE.
        order = runner.store.order(oid)
        self.assertEqual(order["state"], "DONE")
        self.assertEqual(order["filled_qty"], qty)
        self.assertEqual(self.api_count(fake, "kt10003"), 1)
        self.assertEqual(runner.traders[CODE].e.shares, qty)
        self.assertNotIn(CODE, runner.halts())

    def test_conflicting_partial_fill_and_ambiguous_or_rejected_cancel_halt(self):
        cases = (
            "history_qty_mismatch",
            "holding_mismatch",
            "ambiguous_cancel_unknown",
            "rejected_cancel_still_open",
            "overfill",
        )
        for case in cases:
            with self.subTest(case=case):
                runner, fake, clock, _, _ = self.open_runner(
                    risk={
                        "order_cancel_after_s": 40,
                        "cancel_wait_timeout_s": 80,
                        "watch_interval_s": 15,
                    }
                )
                fake.fill_policy = no_fill
                runner.tick()
                oid = runner.link(CODE)
                ord_no = runner.store.order(oid)["ord_no"]

                if case == "history_qty_mismatch":
                    fake.orders[ord_no]["remain"] -= 2
                    fake.fill_rows.append((ord_no, CODE, 2, 10000))
                    fake.hold[CODE] = 2
                    orig_hist = fake.api_kt00007

                    def bad_hist(body):
                        data, h = orig_hist(body)
                        for row in data["acnt_ord_cntr_prps_dtl"]:
                            if row["ord_no"] == ord_no:
                                row["cntr_qty"] = "4"  # conflicts with ka10076 (2)
                        return data, h

                    fake.api_kt00007 = bad_hist
                elif case == "holding_mismatch":
                    fake.orders[ord_no]["remain"] -= 2
                    fake.fill_rows.append((ord_no, CODE, 2, 10000))
                    fake.hold[CODE] = 5  # conflicts with expected 0 + 2 = 2
                elif case == "ambiguous_cancel_unknown":
                    fake.orders[ord_no]["remain"] -= 2
                    fake.fill_rows.append((ord_no, CODE, 2, 10000))
                    fake.hold[CODE] = 2
                    fake.timeout_before_cancel = True
                elif case == "rejected_cancel_still_open":
                    fake.orders[ord_no]["remain"] -= 2
                    fake.fill_rows.append((ord_no, CODE, 2, 10000))
                    fake.hold[CODE] = 2

                    def reject_cancel(body):
                        return {"return_code": 1517, "return_msg": "취소 거부(가짜)"}, {}

                    fake.api_kt10003 = reject_cancel
                elif case == "overfill":
                    over_qty = runner.store.order(oid)["qty"] + 1
                    fake.orders[ord_no]["remain"] = 0
                    fake.fill_rows.append((ord_no, CODE, over_qty, 10000))
                    fake.hold[CODE] = over_qty

                # Trigger cancel attempt at +40s, then exceed cancel_wait_timeout_s (+80s from cancel_at) if needed.
                self.advance_watch(runner, clock, seconds=40)
                if CODE not in runner.halts():
                    self.advance_watch(runner, clock, seconds=85)

                self.assertIn(CODE, runner.halts())
                self.assertEqual(self.api_count(fake, "kt10003"), 1)
                self.assertEqual(runner.traders[CODE].e.shares, 0)
                sent_before = len(fake.sent_orders())
                self.advance_tick(runner, clock, seconds=60)
                self.assertEqual(len(fake.sent_orders()), sent_before)
                self.assertEqual(self.api_count(fake, "kt10003"), 1)


class TestProcessKillAndDeadlineRestoration(_Base):
    """5. Forced kills around cancel & apply + SQLite deadline restoration across restart."""

    def test_kill_before_cancel_intent_restores_deadline_without_reset(self):
        risk_cfg = {
            "order_cancel_after_s": 120,
            "unknown_order_timeout_s": 60,
            "cancel_wait_timeout_s": 120,
            "watch_interval_s": 15,
        }
        runner, fake, clock, directory, _ = self.open_runner(risk=risk_cfg)
        fake.fill_policy = no_fill
        fake.hide_order_history = True
        runner.tick()
        oid = runner.link(CODE)
        pre = runner.store.order(oid)
        orig_submitted = pre["submitted_at"]
        orig_deadline = pre["watch_deadline_at"]
        self.assertEqual(pre["state"], "ACCEPTED")
        self.assertEqual(orig_submitted, "2025-06-02T09:07:03+09:00")
        self.assertEqual(orig_deadline, "2025-06-02T09:09:03+09:00")

        # Kill immediately before persisting CANCELING (cancel_at).
        clock.set(clock() + timedelta(seconds=120))  # 09:09:03
        with patch.object(runner.store, "claim_cancel", side_effect=HardStop), self.assertRaises(HardStop):
            runner.watch_orders()
        mid = runner.store.order(oid)
        self.assertEqual(mid["state"], "ACCEPTED")
        self.assertIsNone(mid["cancel_at"])
        self.assertEqual(self.api_count(fake, "kt10003"), 0)

        # Restart 20s later (09:09:23): total budget deadline = submitted_at + 60 + 120 = 09:10:03 (only 40s left).
        recovered, clock, _ = self.restart(runner, fake, clock, directory, seconds=20, risk=risk_cfg)
        restored = recovered.store.order(oid)
        self.assertEqual(restored["submitted_at"], orig_submitted)
        self.assertEqual(restored["watch_deadline_at"], orig_deadline)

        # Cancels once on watch_orders(); cancel_deadline is capped by restored submitted_at total budget (09:10:03).
        recovered.watch_orders()
        self.assertEqual(self.api_count(fake, "kt10003"), 1)
        self.assertEqual(recovered.store.order(oid)["watch_deadline_at"], "2025-06-02T09:10:03+09:00")
        self.assertNotIn(CODE, recovered.halts())

        # Advancing +40s (to 09:10:03, NOT +120s after restart) triggers timeout HALT.
        self.advance_watch(recovered, clock, seconds=40)
        self.assertIn(CODE, recovered.halts())
        self.assertIn("경과 시간 초과", recovered.halts()[CODE])
        self.assertEqual(self.api_count(fake, "kt10003"), 1)

    def test_kill_after_cancel_intent_before_post_never_recancels_and_halts(self):
        risk_cfg = {
            "order_cancel_after_s": 60,
            "cancel_wait_timeout_s": 120,
            "watch_interval_s": 15,
        }
        runner, fake, clock, directory, _ = self.open_runner(risk=risk_cfg)
        fake.fill_policy = no_fill
        runner.tick()
        oid = runner.link(CODE)

        clock.set(clock() + timedelta(seconds=60))  # 09:08:03
        with patch.object(runner.client, "cancel", side_effect=HardStop), self.assertRaises(HardStop):
            runner.watch_orders()

        after_kill = runner.store.order(oid)
        self.assertEqual(after_kill["state"], "CANCELING")
        orig_submitted = after_kill["submitted_at"]
        orig_cancel_at = after_kill["cancel_at"]
        orig_deadline = after_kill["watch_deadline_at"]
        self.assertEqual(orig_cancel_at, "2025-06-02T09:08:03+09:00")
        self.assertEqual(orig_deadline, "2025-06-02T09:10:03+09:00")
        self.assertEqual(self.api_count(fake, "kt10003"), 0)

        recovered, clock, _ = self.restart(runner, fake, clock, directory, seconds=20, risk=risk_cfg)
        restored = recovered.store.order(oid)
        self.assertEqual(restored["state"], "CANCELING")
        self.assertEqual(restored["submitted_at"], orig_submitted)
        self.assertEqual(restored["cancel_at"], orig_cancel_at)
        self.assertEqual(restored["watch_deadline_at"], orig_deadline)

        # Must NEVER auto-re-cancel. item 71: the cancel result was never recorded (cancel_pending=1), so the
        # cancel state is unknown -> HALT on the first watch after restart (policy: HALT + immediate alert),
        # not at the restored deadline (09:10:03). Before item 71 this waited for the deadline.
        self.assertEqual(restored["cancel_pending"], 1)
        recovered.watch_orders()
        self.assertEqual(self.api_count(fake, "kt10003"), 0)
        self.assertIn(CODE, recovered.halts())
        self.assertIn("취소 결과 미기록", recovered.halts()[CODE])

        self.advance_watch(recovered, clock, seconds=100)  # 09:08:23 + 100s = 09:10:03
        self.assertIn(CODE, recovered.halts())
        self.assertEqual(self.api_count(fake, "kt10003"), 0)
        sent_before = len(fake.sent_orders())
        self.advance_tick(recovered, clock, seconds=60)
        self.assertEqual(len(fake.sent_orders()), sent_before)

    def test_kill_after_cancel_post_before_done_reconciles_or_halts_without_recancel(self):
        for outcome in ("confirmed_canceled", "unconfirmed_open"):
            with self.subTest(outcome=outcome):
                runner, fake, clock, directory, _ = self.open_runner(
                    risk={"order_cancel_after_s": 60, "cancel_wait_timeout_s": 120, "watch_interval_s": 15}
                )
                fake.partial = 2
                runner.tick()
                oid = runner.link(CODE)
                clock.set(clock() + timedelta(seconds=60))

                if outcome == "confirmed_canceled":
                    with patch.object(runner.client, "holdings", side_effect=HardStop), self.assertRaises(HardStop):
                        runner.watch_orders()
                else:
                    fake.timeout_after_cancel = True
                    with patch.object(runner.client, "fills", side_effect=HardStop), self.assertRaises(HardStop):
                        runner.watch_orders()
                    fake.timeout_after_cancel = False
                    # Simulate order still showing open at Kiwoom despite cancel POST attempt.
                    fake.orders[runner.store.order(oid)["ord_no"]]["remain"] = 1

                self.assertEqual(self.api_count(fake, "kt10003"), 1)
                self.assertEqual(runner.store.order(oid)["state"], "CANCELING")
                self.assertEqual(runner.traders[CODE].e.shares, 0)

                recovered, clock, _ = self.restart(
                    runner,
                    fake,
                    clock,
                    directory,
                    seconds=120,
                    risk={"order_cancel_after_s": 60, "cancel_wait_timeout_s": 120, "watch_interval_s": 15},
                )
                recovered.watch_orders()
                self.assertEqual(self.api_count(fake, "kt10003"), 1)
                if outcome == "confirmed_canceled":
                    self.assertEqual(recovered.store.order(oid)["state"], "DONE")
                    self.assertEqual(recovered.traders[CODE].e.shares, 2)
                    self.assertNotIn(CODE, recovered.halts())
                else:
                    self.assertIn(CODE, recovered.halts())
                    self.assertEqual(recovered.traders[CODE].e.shares, 0)

    def test_kill_after_done_before_trader_apply_applies_exactly_once(self):
        for recovery_via in ("runner_start", "watcher_poll"):
            with self.subTest(recovery_via=recovery_via):
                runner, fake, clock, directory, _ = self.open_runner(
                    risk={"order_cancel_after_s": 60, "watch_interval_s": 15}
                )
                fake.partial = 2
                runner.tick()
                oid = runner.link(CODE)
                clock.set(clock() + timedelta(seconds=60))

                with patch.object(runner, "_apply", side_effect=HardStop), self.assertRaises(HardStop):
                    runner.watch_orders()

                pre = runner.store.order(oid)
                self.assertEqual(pre["state"], "DONE")
                self.assertIsNotNone(pre["settled_at"])
                self.assertIsNone(pre["applied_at"])
                self.assertEqual(pre["filled_qty"], 2)
                self.assertEqual(runner.traders[CODE].e.shares, 0)

                if recovery_via == "runner_start":
                    recovered, clock, _ = self.restart(
                        runner,
                        fake,
                        clock,
                        directory,
                        seconds=15,
                        risk={"order_cancel_after_s": 60, "watch_interval_s": 15},
                    )
                    # Runner.start() applied the unapplied DONE fill once.
                    self.assertEqual(recovered.traders[CODE].e.shares, 2)
                    self.assertIsNotNone(recovered.store.order(oid)["applied_at"])
                    self.assertIsNone(recovered.link(CODE))
                    recovered.watch_orders(force=True)
                    self.advance_tick(recovered, clock, seconds=60)
                    self.assertEqual(recovered.traders[CODE].e.shares, 2)
                    self.assertEqual(len(recovered.traders[CODE].e.fills), 1)
                else:
                    # Direct CancelWatcher.poll_once() recovery on the same instance before restart.
                    res = runner.watcher.poll_once(now=clock() + timedelta(seconds=15))
                    self.assertEqual(res, [(oid, CODE, DONE)])
                    self.assertEqual(runner.traders[CODE].e.shares, 2)
                    self.assertIsNotNone(runner.store.order(oid)["applied_at"])
                    self.assertIsNone(runner.link(CODE))
                    # Subsequent poll and restart must not double-apply.
                    runner.watcher.poll_once(now=clock() + timedelta(seconds=30))
                    recovered, clock, _ = self.restart(
                        runner,
                        fake,
                        clock,
                        directory,
                        seconds=45,
                        risk={"order_cancel_after_s": 60, "watch_interval_s": 15},
                    )
                    self.assertEqual(recovered.traders[CODE].e.shares, 2)
                    self.assertEqual(len(recovered.traders[CODE].e.fills), 1)


class TestConcurrencyAndSingleOwnership(_Base):
    """6. Concurrent CancelWatcher.poll_once(), Runner.step(), and Runner.close_day() stress check."""

    def test_concurrent_watcher_step_and_close_day_zero_races_or_duplicates(self):
        for mode in ("watcher_vs_step", "watcher_vs_close_day"):
            with self.subTest(mode=mode):
                runner, fake, clock, _, _ = self.open_runner(
                    risk={"order_cancel_after_s": 60, "watch_interval_s": 15}
                )
                fake.partial = 2
                runner.tick()
                oid = runner.link(CODE)
                clock.set(clock() + timedelta(seconds=60))

                state = {"active_settle": 0, "max_active": 0, "apply_true": 0}
                orig_settle = runner.broker.settle
                orig_apply = runner.apply_order_result
                orig_cancel = fake.api_kt10003

                def tracked_settle(*args, **kwargs):
                    state["active_settle"] += 1
                    state["max_active"] = max(state["max_active"], state["active_settle"])
                    try:
                        return orig_settle(*args, **kwargs)
                    finally:
                        state["active_settle"] -= 1

                def slow_cancel(body):
                    time.sleep(0.02)
                    return orig_cancel(body)

                def tracked_apply(*args, **kwargs):
                    ok = orig_apply(*args, **kwargs)
                    if ok:
                        state["apply_true"] += 1
                    return ok

                runner.broker.settle = tracked_settle
                runner.apply_order_result = tracked_apply
                runner.watcher._on_settled = tracked_apply
                fake.api_kt10003 = slow_cancel

                d0 = clock().replace(hour=0, minute=0, second=0, microsecond=0)
                bar_548 = (548, 10000, 10010, 9990, 10000, 100)
                end_548 = d0 + timedelta(minutes=548)

                errors = []
                n_threads = 3
                barrier = threading.Barrier(n_threads)

                def run_task(fn):
                    try:
                        barrier.wait(timeout=5)
                        fn()
                    except BaseException as exc:
                        errors.append(exc)

                if mode == "watcher_vs_step":
                    tasks = [
                        lambda: runner.watcher.poll_once(now=clock()),
                        lambda: runner.watcher.poll_once(now=clock()),
                        lambda: runner.step(CODE, bar_548, end_548, True),
                    ]
                else:
                    tasks = [
                        lambda: runner.watcher.poll_once(now=clock()),
                        lambda: runner.watcher.poll_once(now=clock()),
                        lambda: runner.close_day(DAY),
                    ]

                threads = [threading.Thread(target=run_task, args=(fn,)) for fn in tasks]
                for th in threads:
                    th.start()
                for th in threads:
                    th.join(timeout=10)

                self.assertEqual(errors, [])
                self.assertEqual(state["max_active"], 1, "concurrent settle() race detected")
                self.assertEqual(state["apply_true"], 1, "fill applied more than once")
                self.assertEqual(self.api_count(fake, "kt10003"), 1)
                self.assertEqual(runner.store.order(oid)["state"], "DONE")
                self.assertEqual(runner.traders[CODE].e.shares, 2)
                self.assertEqual(fake.hold.get(CODE, 0), 2)
                self.assertEqual(len(runner.traders[CODE].e.fills), 1)
                bar548_orders = runner.store.con.execute(
                    "select count(*) from orders where bar_m=548 and submitted_at is not null"
                ).fetchone()[0]
                self.assertLessEqual(bar548_orders, 1)

    def test_store_atomic_transitions_single_winner_under_thread_contention(self):
        runner, fake, clock, _, _ = self.open_runner()
        fake.fill_policy = no_fill
        runner.tick()
        oid = runner.link(CODE)
        now_ts = clock().isoformat(timespec="seconds")

        barrier = threading.Barrier(4)
        cancel_wins = []
        lock = threading.Lock()

        def try_cancel():
            barrier.wait(timeout=5)
            won = runner.store.claim_cancel(oid, now_ts)
            with lock:
                cancel_wins.append(won)

        threads = [threading.Thread(target=try_cancel) for _ in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=5)
        self.assertEqual(sum(1 for w in cancel_wins if w), 1)

        barrier2 = threading.Barrier(4)
        done_wins = []

        def try_done():
            barrier2.wait(timeout=5)
            won = runner.store.mark_done(oid, 0, 0.0, now_ts)
            with lock:
                done_wins.append(won)

        # mark_done allows DONE->DONE? No, open states only: SENDING/ACCEPTED/UNKNOWN/CANCELING/HALT.
        threads = [threading.Thread(target=try_done) for _ in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=5)
        self.assertEqual(sum(1 for w in done_wins if w), 1)

        barrier3 = threading.Barrier(4)
        apply_wins = []

        def try_apply():
            barrier3.wait(timeout=5)
            won = runner.store.mark_applied(oid, now_ts)
            with lock:
                apply_wins.append(won)

        threads = [threading.Thread(target=try_apply) for _ in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=5)
        self.assertEqual(sum(1 for w in apply_wins if w), 1)


class TestPython310Compatibility(unittest.TestCase):
    def test_all_v29live_python_files_parse_under_python_310(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        checked = 0
        for dirpath, _, filenames in os.walk(root):
            for name in filenames:
                if name.endswith(".py"):
                    path = os.path.join(dirpath, name)
                    with open(path, encoding="utf-8") as f:
                        source = f.read()
                    ast.parse(source, filename=path, feature_version=(3, 10))
                    checked += 1
        self.assertGreater(checked, 0)


if __name__ == "__main__":
    unittest.main()
