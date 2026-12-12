"""Item 69 fault-injection, concurrency, timing, and external watchdog tests (v29live).

Uses FakeKiwoom + SQLite + loopback HTTP / in-memory transport ONLY.
Zero real or mock Kiwoom orders, zero network access outside loopback.
"""
import ast
import http.server
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
from datetime import timedelta
from unittest.mock import patch

from v29live import __main__ as cli_main
from v29live import config as C
from v29live.alerts import AlertDispatcher, deliver_fallback_channels
from v29live.broker import DONE, HALT, WAIT
from v29live.kiwoom_client import Client, KiwoomError
from v29live.lock import SingleInstance
from v29live.runner import KST, Runner
from v29live.store import Store
from v29live.watchdog import Watchdog, main as watchdog_main

from . import helpers as H
from .test_round2 import BARS, CODE, DAY, START

OTHER = "069500"
THIRD = "122630"
START_NEAR_POLL = START.replace(second=59)  # 09:07:59 -> next_poll at 09:08:00 when bar_settle_s=0


def no_fill(order):
    return 0, 0


class RealDeltaClock:
    """Thread-safe clock advancing monotonically in real wall-clock seconds from base_dt."""

    def __init__(self, base_dt):
        self.base_dt = base_dt
        self._t0 = time.monotonic()
        self._lock = threading.Lock()
        self._frozen_at = None

    def __call__(self):
        with self._lock:
            if self._frozen_at is not None:
                return self._frozen_at
            elapsed = time.monotonic() - self._t0
            return self.base_dt + timedelta(seconds=elapsed)

    def freeze(self, dt):
        with self._lock:
            self._frozen_at = dt

    def shift_to(self, new_base_dt):
        with self._lock:
            self.base_dt = new_base_dt
            self._t0 = time.monotonic()
            self._frozen_at = None


class ThreadSafeFake:
    """Thread-safe wrapper around FakeKiwoom allowing non-blocking pre-call hang hooks."""

    def __init__(self, fake):
        self.fake = fake
        self._lock = threading.Lock()
        self.before_call = None  # optional fn(api_id, body) called OUTSIDE _lock
        self.call_times = []     # [(monotonic_ts, api_id, dict(body))]

    def __call__(self, url, body, headers, timeout):
        api = headers.get("api-id")
        if self.before_call is not None:
            self.before_call(api, dict(body))
        ts = time.monotonic()
        with self._lock:
            self.call_times.append((ts, api, dict(body)))
            return self.fake(url, body, headers, timeout)

    def calls_snapshot(self):
        with self._lock:
            return list(self.fake.calls)

    def call_times_snapshot(self):
        with self._lock:
            return list(self.call_times)

    def api_count(self, api):
        with self._lock:
            return sum(1 for a, _ in self.fake.calls if a == api)

    def sent_orders(self):
        with self._lock:
            return list(self.fake.sent_orders())

    def cancel_ord_nos(self):
        with self._lock:
            return [b["orig_ord_no"].lstrip("0") for a, b in self.fake.calls if a == "kt10003"]

    def first_call_ts(self, api, pred=None, after_ts=0.0):
        with self._lock:
            for ts, a, b in self.call_times:
                if ts >= after_ts and a == api and (pred is None or pred(b)):
                    return ts
        return None


class ControllableTG:
    """Thread-safe Telegram transport stub with independent send/poll hang gates and modes."""

    def __init__(self, mode="ok"):
        self.mode = mode
        self._lock = threading.Lock()
        self.sent = []           # [(monotonic_ts, payload)]
        self.calls = []          # [(monotonic_ts, method)]
        self.seq = 100
        self.poll_gate = None    # threading.Event: if set, wait until released
        self.poll_entered = threading.Event()
        self.send_gate = None    # threading.Event: if set, wait until released
        self.send_entered = threading.Event()
        self.send_delay_s = 0.0

    def __call__(self, method, payload, timeout):
        ts = time.monotonic()
        with self._lock:
            self.calls.append((ts, method))
        if method == "getUpdates":
            if self.poll_gate is not None:
                self.poll_entered.set()
                self.poll_gate.wait(timeout=10.0)
            return {"ok": True, "result": []}
        if method == "sendMessage":
            if self.send_gate is not None:
                self.send_entered.set()
                self.send_gate.wait(timeout=10.0)
            if self.send_delay_s > 0:
                time.sleep(self.send_delay_s)
            with self._lock:
                self.sent.append((time.monotonic(), dict(payload)))
                mode = self.mode
                if mode == "ok":
                    self.seq += 1
                    mid = self.seq
                else:
                    mid = None
            if mode == "exception":
                raise OSError("telegram connection reset")
            if mode == "http500":
                raise urllib.error.HTTPError(
                    "http://127.0.0.1/tg", 500, "Internal Server Error", {}, None
                )
            if mode == "ok_false":
                return {"ok": False, "error_code": 502, "description": "Bad Gateway"}
            if mode == "missing_message_id":
                return {"ok": True, "result": {}}
            return {"ok": True, "result": {"message_id": mid}}
        return {"ok": True, "result": {}}

    def sent_texts(self):
        with self._lock:
            return [(ts, p.get("text", "")) for ts, p in self.sent]

    def first_sent_ts(self, substr):
        with self._lock:
            for ts, p in self.sent:
                if substr in p.get("text", ""):
                    return ts
        return None


class LoopbackWebhook:
    """Local 127.0.0.1 HTTP server for verifiable webhook delivery tests."""

    def __init__(self, status=200, body=b'{"ok":true}'):
        self.status = status
        self.body = body
        self.payloads = []
        self._lock = threading.Lock()
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8")
                with parent._lock:
                    parent.payloads.append((time.monotonic(), json.loads(raw)))
                    st = parent.status
                    bd = parent.body
                self.send_response(st)
                self.end_headers()
                self.wfile.write(bd)

            def log_message(self, fmt, *args):
                return

        self.srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d/alert" % self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()

    def snapshot(self):
        with self._lock:
            return list(self.payloads)


def wait_until(pred, timeout=6.0, interval=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = pred()
        if val:
            return val
        time.sleep(interval)
    return pred()


def record_measurement(scenario, **metrics):
    parts = ["[MEASURE] %s:" % scenario]
    for k, v in metrics.items():
        if isinstance(v, float):
            parts.append("%s=%.3fs" % (k, v))
        else:
            parts.append("%s=%s" % (k, v))
    print(" ".join(parts), flush=True)


class _AsyncBase(unittest.TestCase):
    def open_async_runner(
        self,
        codes=(CODE,),
        directory=None,
        fake=None,
        clock=None,
        base_dt=START_NEAR_POLL,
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
            tg = ControllableTG("ok")
        if clock is None:
            clock = RealDeltaClock(base_dt)
        over.setdefault(
            "telegram",
            {"token": "FAKE-TG-TOKEN", "chat_id": "-100222", "allowed_user_ids": [111]},
        )
        over.setdefault(
            "market",
            {"start": "08:58", "end": "15:40", "bar_label": "auto", "bar_settle_s": 0, "max_quote_age_s": 75},
        )
        over.setdefault(
            "symbols",
            [
                {"code": c, "name": c, "seed": 1_000_000, "core_ratio": 0.19, "market": "KOSPI", "etf": True}
                for c in codes
            ],
        )
        path = H.write_cfg(directory, mode="mock", **over)
        cfg = C.load(path)
        if fake is None:
            fake = H.FakeKiwoom({c: list(BARS) for c in codes}, clock, label="start")
        else:
            fake.now = clock
        ts_fake = ThreadSafeFake(fake)
        client = Client(
            "mock",
            lambda: ("APPKEY-FAKE", "SECRET-FAKE"),
            transport=ts_fake,
            sleep=lambda s: None,
            clock=lambda: clock().timestamp(),
            call_gap=0,
        )
        runner = Runner(
            cfg,
            client=client,
            tg_transport=tg,
            now=clock,
            sleep=time.sleep,
            fallback_transport=fallback_transport,
            fallback_sink=fallback_sink,
        )
        self.addCleanup(runner.store.close)
        self.addCleanup(runner.stop)
        runner.start()
        return runner, ts_fake, fake, clock, directory, tg, cfg

    def assert_zero_duplicates(self, runner, ts_fake, codes=None, check_shares=True):
        rows = runner.store.con.execute(
            "select id, code, bar_m, submitted_at, cancel_at, ord_no, state, applied_at from orders"
        ).fetchall()
        sent = ts_fake.sent_orders()
        self.assertLessEqual(len(sent), sum(r[3] is not None for r in rows), "unlogged order sent")
        per_bar = {}
        for r in rows:
            if r[3] is not None:
                key = (r[1], r[2])
                per_bar[key] = per_bar.get(key, 0) + 1
        for key, cnt in per_bar.items():
            self.assertLessEqual(cnt, 1, "duplicate order for %s" % (key,))

        cancels = ts_fake.cancel_ord_nos()
        self.assertEqual(len(cancels), len(set(cancels)), "duplicate kt10003 cancel: %s" % (cancels,))
        intents = {str(r[5]).lstrip("0") for r in rows if r[4] is not None and r[5]}
        self.assertTrue(set(cancels) <= intents, "cancel sent without cancel_at intent")

        if check_shares:
            target_codes = codes or list(runner.traders)
            halts = runner.halts()
            for c in target_codes:
                if c not in halts:
                    self.assertEqual(
                        runner.traders[c].e.shares,
                        ts_fake.fake.hold.get(c, 0),
                        "ledger mismatch for %s" % c,
                    )


class TestTrueIndependentWatcher(_AsyncBase):
    """할 일 1: 시세 hang, 텔레그램 send/poll hang, 잠금 경합 및 알림/조회 비동기 분리 검증."""

    def test_quote_hang_does_not_block_watcher_cancel_halt_or_alert(self):
        runner, ts_fake, fake, clock, _, tg, _ = self.open_async_runner(
            risk={
                "watch_interval_s": 0.15,
                "order_cancel_after_s": 1.0,
                "cancel_wait_timeout_s": 1.0,
                "unknown_order_timeout_s": 1.0,
                "alert_retry_interval_s": 0.15,
                "heartbeat_interval_s": 0.1,
            }
        )
        fake.fill_policy = no_fill
        fake.hide_order_history = True

        # Place initial order #1 at 09:07:59 -> ACCEPTED.
        runner.tick_quotes()
        oid = runner.link(CODE)
        self.assertIsNotNone(oid)
        self.assertEqual(runner.store.order(oid)["state"], "ACCEPTED")
        t_submit = time.monotonic()

        quote_entered = threading.Event()
        quote_release = threading.Event()
        self.addCleanup(quote_release.set)

        def hook(api, body):
            if api == "ka10080":
                quote_entered.set()
                quote_release.wait(timeout=10.0)

        ts_fake.before_call = hook
        runner.start_background(start_telegram=True, start_quotes=True)

        # Wait until quote thread actually hangs inside minute_bars (ka10080).
        self.assertTrue(wait_until(quote_entered.is_set, timeout=3.0), "quote thread did not enter hang")

        # While minute_bars is STILL hung, watcher must watch, cancel, HALT, and alerts must deliver.
        self.assertTrue(
            wait_until(lambda: CODE in runner.halts(), timeout=5.0),
            "watcher did not HALT while minute_bars hung",
        )
        self.assertTrue(
            wait_until(lambda: tg.first_sent_ts("주문 중지") is not None, timeout=3.0),
            "alert thread did not deliver HALT alert while minute_bars hung",
        )
        self.assertFalse(quote_release.is_set(), "quote hang was released prematurely")

        t_watch = ts_fake.first_call_ts("ka10075", after_ts=t_submit)
        t_cancel = ts_fake.first_call_ts("kt10003", after_ts=t_submit)
        t_alert = tg.first_sent_ts("주문 중지")
        t_halt = time.monotonic()
        self.assertIsNotNone(t_watch)
        self.assertIsNotNone(t_cancel)
        self.assertLess(t_cancel - t_submit, 2.5)
        self.assertLess(t_alert - t_submit, 4.5)

        record_measurement(
            "quote_hang_independent_watch",
            watch_s=t_watch - t_submit,
            cancel_s=t_cancel - t_submit,
            halt_detect_s=t_halt - t_submit,
            alert_s=t_alert - t_submit,
            dup_orders=max(0, len(ts_fake.sent_orders()) - 1),
            dup_cancels=max(0, len(ts_fake.cancel_ord_nos()) - 1),
        )

        quote_release.set()
        self.assert_zero_duplicates(runner, ts_fake, check_shares=False)
        self.assertEqual(len(ts_fake.sent_orders()), 1)
        self.assertEqual(ts_fake.api_count("kt10003"), 1)

    def test_telegram_send_and_poll_hang_do_not_block_watcher(self):
        tg = ControllableTG("ok")
        runner, ts_fake, fake, clock, _, _, _ = self.open_async_runner(
            tg=tg,
            risk={
                "watch_interval_s": 0.15,
                "order_cancel_after_s": 1.0,
                "cancel_wait_timeout_s": 1.0,
                "unknown_order_timeout_s": 1.0,
                "alert_retry_interval_s": 0.15,
            },
        )
        fake.fill_policy = no_fill
        fake.hide_order_history = True

        # Place order before engaging Telegram hang gates, then block BOTH getUpdates and sendMessage.
        runner.tick_quotes()
        oid = runner.link(CODE)
        self.assertEqual(runner.store.order(oid)["state"], "ACCEPTED")

        poll_gate = threading.Event()
        send_gate = threading.Event()
        tg.poll_gate = poll_gate
        tg.send_gate = send_gate
        self.addCleanup(poll_gate.set)
        self.addCleanup(send_gate.set)

        runner.alerts.enqueue("warning", "tg hang probe")
        t_submit = time.monotonic()
        runner.start_background(start_telegram=True, start_quotes=False)
        self.assertTrue(wait_until(tg.poll_entered.is_set, timeout=2.0), "tg poll did not enter hang")
        self.assertTrue(wait_until(tg.send_entered.is_set, timeout=2.0), "tg send did not enter hang")

        # While BOTH tg.poll and tg.sendMessage are hung, watcher must watch, cancel, and HALT.
        self.assertTrue(
            wait_until(lambda: CODE in runner.halts(), timeout=5.0),
            "watcher blocked by hung telegram send/poll",
        )
        t_halt = time.monotonic()
        t_watch = ts_fake.first_call_ts("ka10075", after_ts=t_submit)
        t_cancel = ts_fake.first_call_ts("kt10003", after_ts=t_submit)
        self.assertIsNotNone(t_watch)
        self.assertIsNotNone(t_cancel)
        self.assertFalse(poll_gate.is_set())
        self.assertFalse(send_gate.is_set())

        # HALT alert must already be persisted in SQLite outbox without blocking watcher.
        halt_rows = [r for r in runner.store.recent_alerts(10) if r["code"] == CODE and "주문 중지" in r["msg"]]
        self.assertTrue(halt_rows)

        # Release Telegram hangs -> queued HALT alert delivers cleanly.
        send_gate.set()
        poll_gate.set()
        self.assertTrue(wait_until(lambda: tg.first_sent_ts("주문 중지") is not None, timeout=3.0))
        t_alert = tg.first_sent_ts("주문 중지")

        record_measurement(
            "telegram_send_poll_hang",
            watch_s=t_watch - t_submit,
            cancel_s=t_cancel - t_submit,
            halt_s=t_halt - t_submit,
            alert_after_release_s=t_alert - t_submit,
            dup_orders=max(0, len(ts_fake.sent_orders()) - 1),
            dup_cancels=max(0, len(ts_fake.cancel_ord_nos()) - 1),
        )
        self.assert_zero_duplicates(runner, ts_fake, check_shares=False)

    def test_shared_lock_contention_and_alert_retry_query_decoupling(self):
        # 1) Alert retry slow/blocking + slow order query on CODE must NOT block OTHER symbol's watcher.
        tg = ControllableTG("http500")
        runner, ts_fake, fake, clock, _, _, _ = self.open_async_runner(
            codes=(CODE, OTHER),
            tg=tg,
            risk={
                "watch_interval_s": 0.15,
                "order_cancel_after_s": 1.0,
                "cancel_wait_timeout_s": 1.0,
                "unknown_order_timeout_s": 1.0,
                "alert_retry_interval_s": 0.2,
            },
        )
        fake.fill_policy = no_fill
        runner.tick_quotes()
        oid_slow = runner.link(CODE)
        oid_fast = runner.link(OTHER)
        self.assertIsNotNone(oid_slow)
        self.assertIsNotNone(oid_fast)

        send_gate = threading.Event()
        tg.send_gate = send_gate
        self.addCleanup(send_gate.set)
        runner.alerts.enqueue("warning", "alert retry probe")

        tls = threading.local()
        orig_settle = runner.broker.settle
        orig_check = runner.broker.check_accepted_before_cancel

        def tagged_settle(oid, *a, **kw):
            o = runner.store.order(oid)
            tls.code = o["code"] if o else None
            try:
                return orig_settle(oid, *a, **kw)
            finally:
                tls.code = None

        def tagged_check(oid, *a, **kw):
            o = runner.store.order(oid)
            tls.code = o["code"] if o else None
            try:
                return orig_check(oid, *a, **kw)
            finally:
                tls.code = None

        runner.broker.settle = tagged_settle
        runner.broker.check_accepted_before_cancel = tagged_check

        query_entered = threading.Event()
        query_release = threading.Event()
        self.addCleanup(query_release.set)

        def hook(api, body):
            if api == "ka10075" and getattr(tls, "code", None) == CODE:
                query_entered.set()
                query_release.wait(timeout=10.0)

        ts_fake.before_call = hook
        t0 = time.monotonic()
        runner.start_background(start_telegram=True, start_quotes=False)

        # Wait until BOTH alerts._deliver_lock (in sendMessage) and symbol_lock(CODE) (in ka10075) are held/hung.
        self.assertTrue(wait_until(tg.send_entered.is_set, timeout=2.0), "alerts thread did not enter send")
        self.assertTrue(wait_until(query_entered.is_set, timeout=2.0), "slow symbol did not enter ka10075")

        # Fast symbol OTHER must cancel and reach DONE cleanly while BOTH alerts & CODE query are still hung!
        self.assertTrue(
            wait_until(lambda: runner.store.order(oid_fast)["state"] == "DONE", timeout=4.0),
            "fast symbol watcher was blocked by alert retry or slow symbol query lock",
        )
        t_fast_done = time.monotonic() - t0
        self.assertFalse(query_release.is_set())
        self.assertFalse(send_gate.is_set())
        self.assertEqual(ts_fake.cancel_ord_nos(), [runner.store.order(oid_fast)["ord_no"].lstrip("0")])

        # Also exercise concurrent tick/alerts/heartbeat/prepare contention with zero deadlocks.
        hb = runner.heartbeat_payload()
        self.assertIn(CODE, hb["watcher"]["in_flight_codes"])
        self.assertNotIn(OTHER, hb["watcher"]["in_flight_codes"])

        send_gate.set()
        query_release.set()
        self.assertTrue(wait_until(lambda: runner.store.order(oid_slow)["state"] == "DONE", timeout=4.0))
        record_measurement(
            "lock_contention_decoupling",
            fast_symbol_done_while_slow_and_alert_hung_s=t_fast_done,
            dup_orders=max(0, len(ts_fake.sent_orders()) - 2),
            dup_cancels=max(0, len(ts_fake.cancel_ord_nos()) - 2),
        )
        self.assert_zero_duplicates(runner, ts_fake, codes=(CODE, OTHER))

    def test_concurrent_tick_prepare_send_alert_flush_stress_no_deadlock(self):
        runner, ts_fake, fake, clock, _, tg, _ = self.open_async_runner(
            codes=(CODE, OTHER),
            risk={"watch_interval_s": 0.1, "order_cancel_after_s": 0.5, "alert_retry_interval_s": 0.1},
        )
        fake.partial = 1
        tg.send_delay_s = 0.03
        runner.tick_quotes()

        errors = []
        stop = threading.Event()

        def loop_fn(fn):
            while not stop.is_set():
                try:
                    fn()
                except BaseException as exc:
                    errors.append(exc)
                time.sleep(0.01)

        threads = [
            threading.Thread(target=loop_fn, args=(lambda: runner.watcher.poll_once(force=True),)),
            threading.Thread(target=loop_fn, args=(lambda: runner.alerts.flush(),)),
            threading.Thread(target=loop_fn, args=(lambda: runner.tick_quotes(nonblocking_multi=True),)),
            threading.Thread(target=loop_fn, args=(lambda: runner.heartbeat_payload(),)),
        ]
        for th in threads:
            th.start()
        time.sleep(0.8)
        stop.set()
        for th in threads:
            th.join(timeout=3.0)
            self.assertFalse(th.is_alive(), "thread deadlocked during concurrent stress")

        self.assertEqual(errors, [])
        self.assert_zero_duplicates(runner, ts_fake, codes=(CODE, OTHER))


class TestExternalWatchdogAndFallback(unittest.TestCase):
    """할 일 2: 외부 생존 감시(Watchdog)와 대체 알림 실제 전달 검증 및 빈 기본값 동작."""

    def _make_cfg(self, d, **over):
        over.setdefault("telegram", {"token": "FAKE-TG-TOKEN", "chat_id": "-100222", "allowed_user_ids": [111]})
        over.setdefault(
            "risk",
            {
                "daily_loss_limit_pct": 100.0,
                "heartbeat_stale_s": 2.0,
                "watch_interval_s": 0.5,
                "query_failure_alert_s": 5.0,
                "max_consecutive_errors": 3,
                "alert_failure_escalate_count": 2,
                "watchdog_alert_cooldown_s": 30.0,
            },
        )
        path = H.write_cfg(d, mode="mock", **over)
        return path, C.load(path)

    def test_watchdog_detects_real_subprocess_crash_and_clean_shutdown(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        wh = LoopbackWebhook()
        self.addCleanup(wh.close)
        cfg_path, cfg = self._make_cfg(
            tmp.name,
            risk={
                "daily_loss_limit_pct": 100.0,
                "heartbeat_stale_s": 5.0,
                "watch_interval_s": 1.0,
                "alert_fallback_webhook": wh.url,
            },
        )
        ready_flag = os.path.join(tmp.name, "child.ready")
        child_code = (
            "import json, os, sys, time\n"
            "from v29live import config as C\n"
            "from v29live.lock import SingleInstance\n"
            "from v29live.store import Store\n"
            "cfg = C.load(sys.argv[1])\n"
            "lk = SingleInstance(cfg['lock_path']).acquire()\n"
            "st = Store(cfg['db_path'])\n"
            "st.new_order('475050', 'B', 10, 10000, 'ACCEPTED', '2025-06-02T09:07:03+09:00', '2025-06-02', 547, 'mock')\n"
            "hb_path = C.resolve_heartbeat_path(cfg)\n"
            "with open(hb_path, 'w', encoding='utf-8') as f:\n"
            "    json.dump({'pid': os.getpid(), 'epoch': time.time(), 'clean_shutdown': False, "
            "'watcher': {'epoch': time.time()}, 'quote_loop': {'epoch': time.time(), 'errors': 0}}, f)\n"
            "open(sys.argv[2], 'w').write('ready')\n"
            "time.sleep(30)\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", child_code, cfg_path, ready_flag],
            cwd=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        )
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        self.assertTrue(wait_until(lambda: os.path.exists(ready_flag), timeout=5.0), "child did not become ready")

        # While alive and fresh, Watchdog sees healthy=True.
        tg_ok = ControllableTG("ok")
        wd = Watchdog(cfg, tg_transport=tg_ok)
        live_report = wd.check_once()
        self.assertTrue(live_report["running"])
        self.assertEqual(live_report["incidents"], [])

        # Kill child abruptly (SIGKILL) -> Watchdog + CLI --watchdog-once must detect PROCESS_DOWN.
        proc.kill()
        proc.wait(timeout=5)
        down_report = wd.check_once()
        kinds = [i["kind"] for i in down_report["incidents"]]
        self.assertIn("PROCESS_DOWN", kinds)
        self.assertFalse(down_report["running"])
        self.assertEqual(down_report["db"]["open_orders"], 1)
        self.assertTrue(any("PROCESS_DOWN" in txt for _, txt in tg_ok.sent_texts()))

        # CLI --watchdog-once exit code 1 when unhealthy.
        rc_unhealthy = cli_main.main(["--config", cfg_path, "--watchdog-once"])
        self.assertEqual(rc_unhealthy, 1)

        # Clean shutdown with 0 open orders -> healthy=True, CLI exit code 0.
        st = Store(cfg["db_path"])
        st.mark_done(1, 0, 0.0, "2025-06-02T09:08:00+09:00")
        st.close()
        with open(C.resolve_heartbeat_path(cfg), "w", encoding="utf-8") as f:
            json.dump({"pid": proc.pid, "epoch": time.time(), "clean_shutdown": True}, f)
        clean_report = wd.check_once()
        self.assertTrue(clean_report["healthy"])
        # item 70: 사라졌다는 이유만으로 바로 알리지 않는다 (연속 2회 관측). 정상 종료 해제는 RECOVERED 가 아니라 CLEARED.
        self.assertFalse(any("PROCESS_DOWN 해소" in txt or "CLEARED:PROCESS_DOWN" in txt for _, txt in tg_ok.sent_texts()))
        wd.check_once()
        self.assertTrue(any("CLEARED:PROCESS_DOWN" in txt for _, txt in tg_ok.sent_texts()))
        self.assertFalse(any("RECOVERED:" in txt for _, txt in tg_ok.sent_texts()))
        rc_healthy = cli_main.main(["--config", cfg_path, "--watchdog-once"])
        self.assertEqual(rc_healthy, 0)

    def test_watchdog_detects_hang_db_lock_watcher_hang_kiwoom_and_telegram_outage(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        wh = LoopbackWebhook()
        self.addCleanup(wh.close)
        _, cfg = self._make_cfg(
            tmp.name,
            risk={
                "daily_loss_limit_pct": 100.0,
                "heartbeat_stale_s": 2.0,
                "watch_interval_s": 0.5,
                "query_failure_alert_s": 5.0,
                "max_consecutive_errors": 3,
                "alert_failure_escalate_count": 2,
                "watchdog_alert_cooldown_s": 60.0,
                "alert_fallback_webhook": wh.url,
            },
        )
        base_dt = START
        clock = RealDeltaClock(base_dt)
        clock.freeze(base_dt)
        hb_path = C.resolve_heartbeat_path(cfg)
        st = Store(cfg["db_path"])
        self.addCleanup(st.close)

        def write_hb(hb_epoch, w_epoch=None, oldest_inf=0.0, q_epoch=None, q_errs=0, q_last_err=None):
            with open(hb_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "pid": 99999,
                        "at": clock().isoformat(timespec="seconds"),
                        "epoch": hb_epoch,
                        "started_at": base_dt.isoformat(timespec="seconds"),
                        "clean_shutdown": False,
                        "watcher": {
                            "alive": True,
                            "epoch": hb_epoch if w_epoch is None else w_epoch,
                            "oldest_in_flight_s": oldest_inf,
                            "in_flight_codes": [CODE] if oldest_inf > 0 else [],
                        },
                        "quote_loop": {
                            "epoch": hb_epoch if q_epoch is None else q_epoch,
                            "errors": q_errs,
                            "last_error": q_last_err,
                        },
                    },
                    f,
                )

        tg_ok = ControllableTG("ok")
        wd = Watchdog(cfg, now=clock, tg_transport=tg_ok, pid_alive_fn=lambda pid: True, lock_held_fn=lambda: True)
        now_ep = base_dt.timestamp()

        # 1) Stale heartbeat -> PROCESS_HANG
        write_hb(now_ep - 10.0)
        rep = wd.check_once(now=base_dt)
        self.assertIn("PROCESS_HANG", [i["kind"] for i in rep["incidents"]])

        # 2) Corrupted heartbeat -> PROCESS_HANG
        with open(hb_path, "w", encoding="utf-8") as f:
            f.write("{corrupt-json")
        rep = wd.detect(now=base_dt)
        self.assertIn("PROCESS_HANG", [i["kind"] for i in rep["incidents"]])

        # 3) SQLite exclusive DB lock -> PROCESS_HANG ("SQLite DB 잠금 정지 감지")
        write_hb(now_ep)
        st.con.execute("pragma locking_mode=EXCLUSIVE")
        st.con.execute("begin exclusive")
        st.con.execute("insert or replace into kv(key,value) values('lock_probe','1')")
        try:
            rep = wd.detect(now=base_dt)
            msgs = [i["msg"] for i in rep["incidents"] if i["kind"] == "PROCESS_HANG"]
            self.assertTrue(any("SQLite DB 잠금" in m for m in msgs), rep)
        finally:
            st.con.execute("commit")
            st.con.execute("pragma locking_mode=NORMAL")
            st.con.execute("begin immediate")
            st.con.execute("commit")

        # 4) Watcher hang via oldest_in_flight_s > watch_stale_s -> WATCHER_HANG
        write_hb(now_ep, oldest_inf=5.0)
        rep = wd.detect(now=base_dt)
        self.assertIn("WATCHER_HANG", [i["kind"] for i in rep["incidents"]])

        # 5) Watcher hang via overdue order in DB -> WATCHER_HANG
        oid = st.new_order(
            CODE, "B", 10, 10000, "ACCEPTED",
            (base_dt - timedelta(seconds=30)).isoformat(timespec="seconds"),
            DAY, 547, "mock",
        )
        st.update_order(oid, watch_deadline_at=(base_dt - timedelta(seconds=10)).isoformat(timespec="seconds"))
        write_hb(now_ep, oldest_inf=0.0)
        rep = wd.detect(now=base_dt)
        self.assertIn("WATCHER_HANG", [i["kind"] for i in rep["incidents"]])

        # 6) Kiwoom order-query failure -> KIWOOM_OUTAGE
        st.update_order(
            oid,
            watch_deadline_at=(base_dt + timedelta(seconds=60)).isoformat(timespec="seconds"),
            query_fail_since=(base_dt - timedelta(seconds=10)).isoformat(timespec="seconds"),
            query_fail_count=3,
        )
        rep = wd.detect(now=base_dt)
        self.assertIn("KIWOOM_OUTAGE", [i["kind"] for i in rep["incidents"]])

        # 7) Quote loop hang -> QUOTE_LOOP_HANG
        st.mark_done(oid, 0, 0.0, base_dt.isoformat(timespec="seconds"))
        write_hb(now_ep, q_epoch=now_ep - 200.0)
        rep = wd.detect(now=base_dt)
        self.assertIn("QUOTE_LOOP_HANG", [i["kind"] for i in rep["incidents"]])

        # 7b) Quote loop errors -> KIWOOM_OUTAGE
        st.mark_done(oid, 0, 0.0, base_dt.isoformat(timespec="seconds"))
        write_hb(now_ep, q_errs=3, q_last_err="ka10080 timeout")
        rep = wd.detect(now=base_dt)
        self.assertIn("KIWOOM_OUTAGE", [i["kind"] for i in rep["incidents"]])

        # 8) Telegram outage -> TELEGRAM_OUTAGE & Watchdog bypasses TG directly to webhook!
        write_hb(now_ep)
        st.put(
            "alert_stats",
            {
                "consecutive_failures": 2,
                "first_failed_at": (base_dt - timedelta(seconds=10)).isoformat(timespec="seconds"),
                "last_error": "HTTPError 500",
                "escalated": True,
                "last_fallback_status": "SENT",
            },
        )
        wh_before = len(wh.snapshot())
        tg_before = len(tg_ok.sent_texts())
        rep = wd.check_once(now=base_dt)
        self.assertIn("TELEGRAM_OUTAGE", [i["kind"] for i in rep["incidents"]])
        self.assertEqual(len(tg_ok.sent_texts()), tg_before, "Watchdog tried TG during TELEGRAM_OUTAGE")
        self.assertGreater(len(wh.snapshot()), wh_before, "Watchdog did not route to fallback webhook")
        tg_notes = [n for n in rep["notifications"] if n["kind"] == "TELEGRAM_OUTAGE"]
        self.assertTrue(tg_notes and tg_notes[0]["channel"] == "webhook" and tg_notes[0]["delivered"])

        # Cooldown suppresses duplicate notify on immediate re-check, and state persists on reload.
        wh_mid = len(wh.snapshot())
        t5 = base_dt + timedelta(seconds=5)
        write_hb(t5.timestamp())
        rep2 = wd.check_once(now=t5)
        # TELEGRAM_OUTAGE 는 쿨다운으로 재전송 안 됨. item 70: 같은 pid 의 PROCESS_HANG 해소는 연속 2회 관측 뒤에만
        # RECOVERED 로 알린다 (8단계에서 1회, 여기서 2회째).
        self.assertEqual([n["kind"] for n in rep2["notifications"]], ["RECOVERED:PROCESS_HANG"])
        self.assertEqual(len(wh.snapshot()), wh_mid + 1)
        self.assertIn("정합성을 확정하지 않습니다", wh.snapshot()[-1][1]["msg"])

        wd2 = Watchdog(cfg, now=clock, tg_transport=tg_ok, pid_alive_fn=lambda pid: True, lock_held_fn=lambda: True)
        t6 = base_dt + timedelta(seconds=6)
        write_hb(t6.timestamp())
        rep3 = wd2.check_once(now=t6)
        self.assertEqual(rep3["notifications"], [])

    def test_fallback_delivery_verification_vs_log_only_and_failures(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        fb_log = os.path.join(tmp.name, "fallback.jsonl")

        # Case A: Webhook HTTP 200 {"ok": true} -> SENT / delivered=True
        wh_ok = LoopbackWebhook(status=200, body=b'{"ok":true}')
        self.addCleanup(wh_ok.close)
        _, cfg_ok = self._make_cfg(
            tmp.name,
            risk={
                "daily_loss_limit_pct": 100.0,
                "alert_fallback_webhook": wh_ok.url,
                "alert_fallback_log_path": fb_log,
            },
        )
        st = Store(cfg_ok["db_path"])
        self.addCleanup(st.close)
        clock = RealDeltaClock(START)
        clock.freeze(START)
        tg_fail = ControllableTG("exception")
        disp_ok = AlertDispatcher(
            Runner(cfg_ok, tg_transport=tg_fail, now=clock).tg, st, cfg_ok, clock
        )
        self.assertFalse(disp_ok.dispatch("error", "webhook ok test", code=CODE, critical=True))
        row_ok = st.recent_alerts(1)[0]
        self.assertEqual(row_ok["fallback_status"], "SENT")
        self.assertIsNotNone(row_ok["fallback_sent_at"])
        self.assertTrue(st.get("alert_stats")["last_fallback_delivered"])
        self.assertEqual(len(wh_ok.snapshot()), 1)

        # Case B: Webhook {"ok": false} and HTTP 500 -> ERROR / delivered=False
        for status, body, expect_err in (
            (200, b'{"ok":false}', "webhook:ok=false"),
            (500, b"boom", "webhook:HTTPError"),
        ):
            with self.subTest(status=status, body=body):
                wh_bad = LoopbackWebhook(status=status, body=body)
                self.addCleanup(wh_bad.close)
                sub_dir = os.path.join(tmp.name, "sub_%d" % status)
                os.makedirs(sub_dir, exist_ok=True)
                _, cfg_bad = self._make_cfg(
                    sub_dir,
                    risk={"daily_loss_limit_pct": 100.0, "alert_fallback_webhook": wh_bad.url},
                )
                r_bad = Runner(cfg_bad, tg_transport=tg_fail, now=clock)
                self.addCleanup(r_bad.store.close)
                self.assertFalse(r_bad.alerts.dispatch("error", "webhook fail test", code=CODE, critical=True))
                row_bad = r_bad.store.recent_alerts(1)[0]
                self.assertEqual(row_bad["fallback_status"], "ERROR:" + expect_err)
                self.assertIsNone(row_bad["fallback_sent_at"])
                self.assertFalse(r_bad.store.get("alert_stats")["last_fallback_delivered"])
                self.assertIn("대체 전달 실패", r_bad.status_line())

        # Case C: Fallback log path ONLY (no webhook, no sink) -> LOGGED_ONLY / delivered=False!
        sub_log = os.path.join(tmp.name, "log_only")
        os.makedirs(sub_log, exist_ok=True)
        only_log = os.path.join(sub_log, "only.jsonl")
        _, cfg_log = self._make_cfg(
            sub_log,
            risk={"daily_loss_limit_pct": 100.0, "alert_fallback_log_path": only_log},
        )
        r_log = Runner(cfg_log, tg_transport=tg_fail, now=clock)
        self.addCleanup(r_log.store.close)
        self.assertFalse(r_log.alerts.dispatch("error", "log only test", code=CODE, critical=True))
        row_log = r_log.store.recent_alerts(1)[0]
        self.assertEqual(row_log["fallback_status"], "LOGGED_ONLY")
        self.assertIsNone(row_log["fallback_sent_at"])
        self.assertFalse(r_log.store.get("alert_stats")["last_fallback_delivered"])
        self.assertIn("로그만 기록됨, 외부 미전달", r_log.status_line())
        self.assertTrue(os.path.exists(only_log))

        # Watchdog also classifies LOGGED_ONLY as delivered=False, channel="logged_only"
        wd_log = Watchdog(cfg_log, now=clock, tg_transport=tg_fail)
        n_res = wd_log._notify("PROCESS_DOWN", "test", START)
        self.assertEqual(n_res["channel"], "logged_only")
        self.assertEqual(n_res["status"], "LOGGED_ONLY")
        self.assertFalse(n_res["delivered"])

        # Case D: Partial failure (webhook OK, file log unwritable directory) -> PARTIAL:..., delivered=True
        bad_file = os.path.join(tmp.name, "dir_not_file")
        os.makedirs(bad_file, exist_ok=True)
        fb_status, ext_ok, errs = deliver_fallback_channels(
            {"msg": "partial"}, fallback_webhook=wh_ok.url, fallback_log_path=bad_file
        )
        self.assertTrue(fb_status.startswith("PARTIAL:file:"))
        self.assertTrue(ext_ok)
        self.assertTrue(errs)

    def test_empty_fallback_defaults_warnings_and_no_channel_behavior(self):
        # Verify DEFAULTS and config.example.json keep fallback defaults empty.
        self.assertEqual(C.DEFAULTS["risk"]["alert_fallback_webhook"], "")
        self.assertEqual(C.DEFAULTS["risk"]["alert_fallback_log_path"], "")
        ex_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.example.json")
        with open(ex_path, encoding="utf-8") as f:
            ex = json.load(f)
        self.assertEqual(ex["risk"]["alert_fallback_webhook"], "")
        self.assertEqual(ex["risk"]["alert_fallback_log_path"], "")

        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        # 1) Empty fallback + disabled TG -> 3 warnings, NO_CHANNEL / UNCONFIGURED
        cfg_path = H.write_cfg(tmp.name, mode="dryrun", telegram={})
        cfg = C.load(cfg_path)
        warnings = C.alert_warnings(cfg)
        self.assertEqual(len(warnings), 3)

        clock = RealDeltaClock(START)
        clock.freeze(START)
        runner = Runner(cfg, now=clock)
        self.addCleanup(runner.store.close)
        runner.start()
        events = [r[0] for r in runner.store.con.execute("select msg from events").fetchall()]
        for w in warnings:
            self.assertIn(w, events)
        self.assertIn("⚠️", runner.system_info())

        row_nc = runner.store.recent_alerts(1)[0]
        self.assertEqual(row_nc["status"], "NO_CHANNEL")
        self.assertEqual(row_nc["fallback_status"], "UNCONFIGURED")
        self.assertIsNone(row_nc["fallback_sent_at"])
        self.assertIn("대체 경로 미설정", runner.status_line())

        wd = Watchdog(cfg, now=clock)
        det = wd.detect(now=START)
        self.assertFalse(det["fallback_configured"])
        self.assertEqual(det["fallback_warnings"], warnings)
        n_res = wd._notify("PROCESS_DOWN", "empty default check", START)
        self.assertEqual(n_res["channel"], "unconfigured")
        self.assertEqual(n_res["status"], "UNCONFIGURED")
        self.assertFalse(n_res["delivered"])

        # 2) Invalid webhook URL and colliding log path are rejected at config validation.
        with self.assertRaises(C.ConfigError):
            C.load(H.write_cfg(tmp.name, risk={"daily_loss_limit_pct": 100.0, "alert_fallback_webhook": "ftp://bad"}))
        with self.assertRaises(C.ConfigError):
            C.load(H.write_cfg(tmp.name, risk={"daily_loss_limit_pct": 100.0, "alert_fallback_log_path": cfg["db_path"]}))


class TestFaultInjectionTimingsAndInvariants(_AsyncBase):
    """할 일 3: 장애 주입 시나리오별 감시·HALT·알림 실측 시간 및 중복 주문·중복 취소 0건 검증."""

    def test_measured_order_query_hang_and_watchdog_detection(self):
        wh = LoopbackWebhook()
        self.addCleanup(wh.close)
        runner, ts_fake, fake, clock, _, tg, cfg = self.open_async_runner(
            codes=(CODE,),
            risk={
                "watch_interval_s": 0.15,
                "order_cancel_after_s": 1.0,
                "cancel_wait_timeout_s": 1.0,
                "unknown_order_timeout_s": 1.0,
                "query_failure_alert_s": 0.5,
                "max_consecutive_errors": 2,
                "heartbeat_interval_s": 0.1,
                "heartbeat_stale_s": 0.4,
                "alert_fallback_webhook": wh.url,
            },
        )
        fake.fill_policy = no_fill
        runner.tick_quotes()
        oid = runner.link(CODE)
        t_submit = time.monotonic()

        q_entered = threading.Event()
        q_release = threading.Event()
        self.addCleanup(q_release.set)

        def hook(api, body):
            if api == "ka10075":
                q_entered.set()
                q_release.wait(timeout=10.0)

        ts_fake.before_call = hook
        runner.start_background(start_telegram=False, start_quotes=False)
        self.assertTrue(wait_until(q_entered.is_set, timeout=3.0))

        # Wait for Watchdog to detect WATCHER_HANG while order query is hung (> watch_stale_s = 1.5s).
        wd = Watchdog(cfg, now=clock, tg_transport=tg, pid_alive_fn=lambda p: True, lock_held_fn=lambda: True)
        rep = None
        t_wd_start = time.monotonic()
        while time.monotonic() - t_wd_start < 4.0:
            r = wd.check_once(now=clock())
            if any(i["kind"] == "WATCHER_HANG" for i in r["incidents"]):
                rep = r
                break
            time.sleep(0.1)
        self.assertIsNotNone(rep, "Watchdog did not detect hung order query as WATCHER_HANG")
        t_wd_detect = time.monotonic()

        # Simulate hung query timing out with KiwoomError until deadline -> HALT + alert.
        with patch.object(runner.client, "open_orders", side_effect=KiwoomError("ka10075 read timeout")):
            q_release.set()
            self.assertTrue(wait_until(lambda: CODE in runner.halts(), timeout=4.0))
        t_halt = time.monotonic()
        self.assertTrue(wait_until(lambda: tg.first_sent_ts("주문 중지") is not None, timeout=3.0))
        t_alert = tg.first_sent_ts("주문 중지")

        record_measurement(
            "order_query_hang_with_watchdog",
            watchdog_hang_detect_s=t_wd_detect - t_submit,
            halt_s=t_halt - t_submit,
            alert_s=t_alert - t_submit,
            dup_orders=max(0, len(ts_fake.sent_orders()) - 1),
            dup_cancels=max(0, len(ts_fake.cancel_ord_nos()) - 1),
        )
        self.assert_zero_duplicates(runner, ts_fake, check_shares=False)

    def test_measured_combined_simultaneous_hang_and_webhook_fallback(self):
        wh = LoopbackWebhook()
        self.addCleanup(wh.close)
        tg = ControllableTG("exception")
        runner, ts_fake, fake, clock, _, _, cfg = self.open_async_runner(
            codes=(CODE, OTHER),
            tg=tg,
            risk={
                "watch_interval_s": 0.15,
                "order_cancel_after_s": 1.0,
                "cancel_wait_timeout_s": 1.0,
                "unknown_order_timeout_s": 1.0,
                "alert_retry_interval_s": 0.2,
                "alert_failure_escalate_count": 2,
                "heartbeat_interval_s": 0.1,
                "heartbeat_stale_s": 0.6,
                "alert_fallback_webhook": wh.url,
            },
        )
        fake.fill_policy = no_fill
        fake.hide_order_history = True
        runner.tick_quotes()
        oid_slow = runner.link(CODE)
        oid_fast = runner.link(OTHER)
        t_submit = time.monotonic()

        poll_gate = threading.Event()
        send_gate = threading.Event()
        tg.poll_gate = poll_gate
        tg.send_gate = send_gate
        self.addCleanup(poll_gate.set)
        self.addCleanup(send_gate.set)
        runner.alerts.enqueue("warning", "combined hang tg probe")

        tls = threading.local()
        orig_settle = runner.broker.settle
        orig_check = runner.broker.check_accepted_before_cancel

        def wrap_fn(fn):
            def inner(oid, *a, **kw):
                o = runner.store.order(oid)
                tls.code = o["code"] if o else None
                try:
                    return fn(oid, *a, **kw)
                finally:
                    tls.code = None
            return inner

        runner.broker.settle = wrap_fn(orig_settle)
        runner.broker.check_accepted_before_cancel = wrap_fn(orig_check)

        quote_entered = threading.Event()
        quote_release = threading.Event()
        slow_q_entered = threading.Event()
        slow_q_release = threading.Event()
        self.addCleanup(quote_release.set)
        self.addCleanup(slow_q_release.set)

        def hook(api, body):
            if api == "ka10080":
                quote_entered.set()
                quote_release.wait(timeout=10.0)
            elif api == "ka10075" and getattr(tls, "code", None) == CODE:
                slow_q_entered.set()
                slow_q_release.wait(timeout=10.0)

        ts_fake.before_call = hook
        runner.start_background(start_telegram=True, start_quotes=True)

        # Confirm all 4 hangs are simultaneously active: quote, tg poll, tg send, CODE query.
        self.assertTrue(wait_until(quote_entered.is_set, timeout=3.0))
        self.assertTrue(wait_until(tg.poll_entered.is_set, timeout=3.0))
        self.assertTrue(wait_until(tg.send_entered.is_set, timeout=3.0))
        self.assertTrue(wait_until(slow_q_entered.is_set, timeout=3.0))

        # OTHER must still watch, cancel, and HALT without waiting on ANY of the 4 hangs.
        self.assertTrue(wait_until(lambda: OTHER in runner.halts(), timeout=5.0))
        t_other_halt = time.monotonic()
        t_other_watch = ts_fake.first_call_ts("ka10075", after_ts=t_submit)
        t_other_cancel = ts_fake.first_call_ts(
            "kt10003", lambda b: b.get("stk_cd") == OTHER, after_ts=t_submit
        )

        # Unblock tg send (which raises OSError -> triggers fallback webhook delivery).
        send_gate.set()
        self.assertTrue(
            wait_until(lambda: any("주문 중지" in p.get("msg", "") for _, p in wh.snapshot()), timeout=4.0)
        )
        t_webhook = next(ts for ts, p in wh.snapshot() if "주문 중지" in p.get("msg", ""))

        record_measurement(
            "combined_4way_hang",
            other_watch_s=t_other_watch - t_submit,
            other_cancel_s=t_other_cancel - t_submit,
            other_halt_s=t_other_halt - t_submit,
            fallback_webhook_s=t_webhook - t_submit,
            dup_orders=max(0, len(ts_fake.sent_orders()) - 2),
            dup_cancels=max(0, len(ts_fake.cancel_ord_nos()) - 1),
        )
        quote_release.set()
        slow_q_release.set()
        poll_gate.set()
        self.assert_zero_duplicates(runner, ts_fake, codes=(CODE, OTHER), check_shares=False)

    def test_multi_symbol_concurrent_delay_timings_and_invariants(self):
        codes = (CODE, OTHER, THIRD)
        runner, ts_fake, fake, clock, _, tg, _ = self.open_async_runner(
            codes=codes,
            risk={
                "watch_interval_s": 0.15,
                "order_cancel_after_s": 1.0,
                "cancel_wait_timeout_s": 1.0,
                "unknown_order_timeout_s": 1.0,
                "alert_retry_interval_s": 0.15,
            },
        )
        fake.fill_policy = no_fill
        fake.hide_order_history = True
        runner.tick_quotes()
        oids = {c: runner.link(c) for c in codes}
        for c in codes:
            self.assertIsNotNone(oids[c])
        t_submit = time.monotonic()

        tls = threading.local()
        orig_settle = runner.broker.settle
        orig_check = runner.broker.check_accepted_before_cancel

        def wrap_fn(fn):
            def inner(oid, *a, **kw):
                o = runner.store.order(oid)
                tls.code = o["code"] if o else None
                try:
                    return fn(oid, *a, **kw)
                finally:
                    tls.code = None
            return inner

        runner.broker.settle = wrap_fn(orig_settle)
        runner.broker.check_accepted_before_cancel = wrap_fn(orig_check)

        q1_entered = threading.Event()
        q1_release = threading.Event()
        q2_entered = threading.Event()
        q2_release = threading.Event()
        self.addCleanup(q1_release.set)
        self.addCleanup(q2_release.set)

        def hook(api, body):
            if api == "ka10080" and body.get("stk_cd") == CODE:
                q1_entered.set()
                q1_release.wait(timeout=10.0)
            elif api == "ka10075" and getattr(tls, "code", None) == OTHER:
                q2_entered.set()
                q2_release.wait(timeout=10.0)

        ts_fake.before_call = hook
        runner.start_background(start_telegram=True, start_quotes=True)
        self.assertTrue(wait_until(q1_entered.is_set, timeout=3.0))
        self.assertTrue(wait_until(q2_entered.is_set, timeout=3.0))

        # CODE (quote hung) and THIRD (clean) must both cancel -> HALT -> alert while OTHER query is hung!
        self.assertTrue(wait_until(lambda: CODE in runner.halts() and THIRD in runner.halts(), timeout=5.0))
        t_fast_halts = time.monotonic()
        self.assertTrue(
            wait_until(
                lambda: tg.first_sent_ts(CODE + " 주문 중지") is not None
                and tg.first_sent_ts(THIRD + " 주문 중지") is not None,
                timeout=3.0,
            )
        )
        t_fast_alerts = time.monotonic()
        self.assertNotIn(OTHER, runner.halts())
        t_c1_cancel = ts_fake.first_call_ts("kt10003", lambda b: b.get("stk_cd") == CODE, after_ts=t_submit)
        t_c3_cancel = ts_fake.first_call_ts("kt10003", lambda b: b.get("stk_cd") == THIRD, after_ts=t_submit)

        # Release OTHER query hang -> OTHER also cancels and HALTs cleanly.
        q1_release.set()
        q2_release.set()
        self.assertTrue(wait_until(lambda: OTHER in runner.halts(), timeout=5.0))
        t_other_halt = time.monotonic()

        record_measurement(
            "multi_symbol_concurrent_delay",
            code1_cancel_s=(t_c1_cancel - t_submit) if t_c1_cancel else -1.0,
            code3_cancel_s=(t_c3_cancel - t_submit) if t_c3_cancel else -1.0,
            code1_and_3_halt_s=t_fast_halts - t_submit,
            code1_and_3_alert_s=t_fast_alerts - t_submit,
            code2_halt_after_release_s=t_other_halt - t_submit,
            dup_orders=max(0, len(ts_fake.sent_orders()) - 3),
            dup_cancels=max(0, len(ts_fake.cancel_ord_nos()) - 3),
        )
        self.assertEqual(len(ts_fake.sent_orders()), 3)
        self.assertEqual(ts_fake.api_count("kt10003"), 3)
        self.assert_zero_duplicates(runner, ts_fake, codes=codes, check_shares=False)

    def test_restart_during_outage_restores_deadlines_and_recovers(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        wh = LoopbackWebhook()
        self.addCleanup(wh.close)
        risk_cfg = {
            "watch_interval_s": 0.15,
            "order_cancel_after_s": 1.0,
            "cancel_wait_timeout_s": 2.0,
            "unknown_order_timeout_s": 1.0,
            "query_failure_alert_s": 0.5,
            "max_consecutive_errors": 3,
            "alert_retry_interval_s": 0.5,
            "alert_failure_escalate_count": 1,
            "heartbeat_interval_s": 0.1,
            "heartbeat_stale_s": 0.5,
            "alert_fallback_webhook": wh.url,
        }
        tg_fail = ControllableTG("exception")
        runner, ts_fake, fake, clock, directory, _, cfg = self.open_async_runner(
            directory=tmp.name, tg=tg_fail, risk=risk_cfg
        )
        fake.fill_policy = no_fill
        fake.hide_order_history = True
        runner.tick_quotes()
        oid = runner.link(CODE)
        orig_order = runner.store.order(oid)

        # Wait for cancel (1.0s), leaving ~2.0s before watch_deadline_at.
        runner.start_background(start_telegram=False, start_quotes=False)
        self.assertTrue(wait_until(lambda: runner.store.order(oid)["state"] == "CANCELING", timeout=3.0))
        pre_cancel_at = runner.store.order(oid)["cancel_at"]
        pre_deadline = runner.store.order(oid)["watch_deadline_at"]
        self.assertEqual(ts_fake.api_count("kt10003"), 1)

        # Simulate abrupt process crash (stop threads without clean shutdown heartbeat).
        runner._stop_event.set()
        runner.watcher.stop()
        runner.alerts.stop()
        for attr in ("_hb_thread", "_tg_thread", "_quote_thread"):
            th = getattr(runner, attr)
            if th is not None and th.is_alive():
                th.join(timeout=2.0)
            setattr(runner, attr, None)
        runner.store.close()

        # Watchdog detects PROCESS_DOWN during outage and routes via fallback webhook.
        wd = Watchdog(cfg, now=clock, tg_transport=tg_fail, pid_alive_fn=lambda p: False, lock_held_fn=lambda: False)
        rep_down = wd.check_once(now=clock())
        self.assertIn("PROCESS_DOWN", [i["kind"] for i in rep_down["incidents"]])
        self.assertTrue(any("PROCESS_DOWN" in p.get("msg", "") for _, p in wh.snapshot()))

        # Restart after 0.5s with Telegram recovered -> deadlines preserved, HALT fires on original deadline!
        time.sleep(0.5)
        t_restart = time.monotonic()
        tg_ok = ControllableTG("ok")
        recovered, ts_fake2, _, clock2, _, _, cfg2 = self.open_async_runner(
            directory=directory, fake=fake, clock=clock, tg=tg_ok, risk=risk_cfg
        )
        restored = recovered.store.order(oid)
        self.assertEqual(restored["state"], "CANCELING")
        self.assertEqual(restored["cancel_at"], pre_cancel_at)
        self.assertEqual(restored["watch_deadline_at"], pre_deadline)

        # Keep order history hidden so restored watch_deadline_at expires -> HALT without re-canceling!
        recovered.start_background(start_telegram=True, start_quotes=False)
        self.assertTrue(wait_until(lambda: CODE in recovered.halts(), timeout=4.0))
        t_halt = time.monotonic()
        self.assertTrue(wait_until(lambda: recovered.alerts.status_summary()["pending_count"] == 0, timeout=3.0))
        t_alert = tg_ok.first_sent_ts("주문 중지")
        self.assertIsNotNone(t_alert)

        # item 70: 중단 뒤 새 실행은 '복구'가 아니라 '재가동'으로 알린다 (주문 정합성 확정 아님).
        wd2 = Watchdog(cfg2, now=clock2, tg_transport=tg_ok, pid_alive_fn=lambda p: True, lock_held_fn=lambda: True)
        rep_up = wd2.check_once(now=clock2())
        up_kinds = [n["kind"] for n in rep_up["notifications"]]
        self.assertIn("PROCESS_RESTARTED", up_kinds)
        self.assertFalse([k for k in up_kinds if k.startswith("RECOVERED:")], up_kinds)

        record_measurement(
            "restart_during_outage",
            restart_to_halt_s=t_halt - t_restart,
            restart_to_alert_flush_s=t_alert - t_restart,
            dup_orders=max(0, len(ts_fake2.sent_orders()) - 1),
            dup_cancels=max(0, len(ts_fake2.cancel_ord_nos()) - 1),
        )
        self.assertEqual(len(ts_fake2.sent_orders()), 1)
        self.assertEqual(ts_fake2.api_count("kt10003"), 1)
        self.assert_zero_duplicates(recovered, ts_fake2, check_shares=False)

    def test_partial_fill_cancel_race_under_background_threads(self):
        for scenario in ("partial_then_cancel", "full_fill_before_cancel", "full_fill_at_cancel", "partial_conflict_halt"):
            with self.subTest(scenario=scenario):
                runner, ts_fake, fake, clock, _, tg, _ = self.open_async_runner(
                    risk={
                        "watch_interval_s": 0.15,
                        "order_cancel_after_s": 1.0,
                        "cancel_wait_timeout_s": 1.2,
                        "unknown_order_timeout_s": 1.0,
                        "alert_retry_interval_s": 0.15,
                    }
                )
                fake.fill_policy = no_fill
                runner.tick_quotes()
                oid = runner.link(CODE)
                ord_no = runner.store.order(oid)["ord_no"]
                o_fake = fake.orders[ord_no]
                t_submit = time.monotonic()

                if scenario == "partial_then_cancel":
                    o_fake["remain"] -= 3
                    fake.fill_rows.extend([(ord_no, CODE, 2, 9995), (ord_no, CODE, 1, 10000)])
                    fake.hold[CODE] = 3
                    fake.cash -= (2 * 9995 + 10000) * 1.0007
                elif scenario == "full_fill_before_cancel":
                    qty = o_fake["qty"]
                    o_fake["remain"] = 0
                    fake.fill_rows.append((ord_no, CODE, qty, 10000))
                    fake.hold[CODE] = qty
                    fake.cash -= qty * 10000 * 1.0007
                elif scenario == "full_fill_at_cancel":
                    orig_kt10003 = fake.api_kt10003

                    def fill_right_before_cancel(body):
                        qty = o_fake["qty"]
                        o_fake["remain"] = 0
                        fake.fill_rows.append((ord_no, CODE, qty, 10000))
                        fake.hold[CODE] = qty
                        fake.cash -= qty * 10000 * 1.0007
                        return orig_kt10003(body)

                    fake.api_kt10003 = fill_right_before_cancel
                else:
                    o_fake["remain"] -= 2
                    fake.fill_rows.append((ord_no, CODE, 2, 10000))
                    fake.hold[CODE] = 5  # mismatch with expected 2 -> conflict HALT

                # Block minute_bars so only background watcher + alert threads drive reconciliation.
                q_release = threading.Event()
                self.addCleanup(q_release.set)
                ts_fake.before_call = lambda api, body: q_release.wait(timeout=10.0) if api == "ka10080" else None
                runner.start_background(start_telegram=True, start_quotes=True)

                if scenario in ("partial_then_cancel", "full_fill_before_cancel", "full_fill_at_cancel"):
                    self.assertTrue(
                        wait_until(lambda: runner.store.order(oid)["state"] == "DONE", timeout=4.0)
                    )
                    self.assertTrue(wait_until(lambda: runner.link(CODE) is None, timeout=2.0))
                    t_end = time.monotonic()
                    self.assertTrue(wait_until(lambda: tg.first_sent_ts("체결") is not None, timeout=3.0))
                    t_alert = tg.first_sent_ts("체결")
                    self.assertNotIn(CODE, runner.halts())
                    expected_qty = 3 if scenario == "partial_then_cancel" else o_fake["qty"]
                    self.assertEqual(runner.traders[CODE].e.shares, expected_qty)
                    self.assert_zero_duplicates(runner, ts_fake, check_shares=True)
                else:
                    self.assertTrue(wait_until(lambda: CODE in runner.halts(), timeout=5.0))
                    t_end = time.monotonic()
                    self.assertTrue(wait_until(lambda: tg.first_sent_ts("주문 중지") is not None, timeout=3.0))
                    t_alert = tg.first_sent_ts("주문 중지")
                    self.assertEqual(runner.traders[CODE].e.shares, 0)
                    self.assert_zero_duplicates(runner, ts_fake, check_shares=False)

                t_watch = ts_fake.first_call_ts("ka10075", after_ts=t_submit)
                t_cancel = ts_fake.first_call_ts("kt10003", after_ts=t_submit)
                expected_cancels = 0 if scenario == "full_fill_before_cancel" else 1
                self.assertEqual(len(ts_fake.sent_orders()), 1)
                self.assertEqual(ts_fake.api_count("kt10003"), expected_cancels)
                record_measurement(
                    "partial_race_" + scenario,
                    watch_s=(t_watch - t_submit) if t_watch else -1.0,
                    cancel_s=(t_cancel - t_submit) if t_cancel else -1.0,
                    finish_or_halt_s=t_end - t_submit,
                    alert_s=t_alert - t_submit,
                    cancels=expected_cancels,
                    dup_orders=0,
                    dup_cancels=0,
                )
                q_release.set()


class TestPython310Ast(_AsyncBase):
    def test_python310_ast_all_files(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        checked = 0
        for dirpath, _, filenames in os.walk(root):
            for name in filenames:
                if name.endswith(".py"):
                    p = os.path.join(dirpath, name)
                    with open(p, encoding="utf-8") as f:
                        ast.parse(f.read(), filename=p, feature_version=(3, 10))
                    checked += 1
        self.assertGreaterEqual(checked, 25)


if __name__ == "__main__":
    unittest.main()
