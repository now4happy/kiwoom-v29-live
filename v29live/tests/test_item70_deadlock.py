"""Item 70 할 일 3: 교착·지연 시험 (운영 설정값 그대로).

단축 시간값 시험(test_independent_monitoring, test_item70)과 달리 여기서는 시간 관련 설정을 바꾸지 않는다.
- 설정: config.DEFAULTS 의 risk·market·kiwoom 값 그대로 (watch_interval_s=15, order_cancel_after_s=180,
  heartbeat_interval_s=5, heartbeat_stale_s=30, kiwoom timeout_s=10·query_retries=3·call_gap_s=0.4,
  db_synchronous=FULL, SQLite busy timeout 10초(store.py 고정값), 텔레그램 timeout 10초, 대체 웹훅 timeout 5초).
- 시계: 실제 경과 시간으로 흐르는 가짜 시계. 주문 기한(180초)은 시계를 앞으로 옮겨 도달시킨다(시간값은 그대로).
- 네트워크 지연: 127.0.0.1 에서 연결은 받지만 응답하지 않는 소켓(Blackhole)에 실제 urllib 요청을 보내
  운영 timeout 만큼 실제로 막히게 한다. 외부 네트워크·실제/모의 키움·텔레그램 호출 0건.
- DB 잠금: 별도 프로세스가 같은 SQLite 파일에 BEGIN IMMEDIATE 를 잡고 있는다 (운영 중 sqlite3 셸·백업 도구 흉내).

준비 단계(최초 주문 접수)만 call_gap 0 으로 빠르게 하고, 측정 구간은 운영값 0.4초로 되돌린다.
"""
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.request
from datetime import timedelta

from v29live import config as C
from v29live.broker import RECOVERY_CONFLICT
from v29live.kiwoom_client import Client
from v29live.runner import Runner

from . import helpers as H
from . import test_independent_monitoring as M
from .test_round2 import BARS, CODE

OTHER = M.OTHER
TG_CFG = {"token": "FAKE-TG-TOKEN", "chat_id": "-100222", "allowed_user_ids": [111]}

LOCKER = r"""
import sqlite3, sys, time
con = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=1)
con.execute('begin immediate')
open(sys.argv[2], 'w').write('locked')
time.sleep(float(sys.argv[3]))
con.execute('rollback')
con.close()
"""


class Blackhole:
    """127.0.0.1 TCP 서버: 연결을 받고 요청을 커널 버퍼에 둔 채 응답하지 않는다 (실제 소켓 수준 장시간 지연)."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(256)
        self.url = "http://127.0.0.1:%d" % self.sock.getsockname()[1]
        self._conns = []
        self._lock = threading.Lock()
        self._closed = False
        self.thread = threading.Thread(target=self._accept, name="blackhole", daemon=True)
        self.thread.start()

    def _accept(self):
        while not self._closed:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with self._lock:
                self._conns.append(conn)

    def close(self):
        self._closed = True
        try:
            self.sock.close()
        except OSError:
            pass
        with self._lock:
            conns, self._conns = self._conns, []
        for c in conns:
            try:
                c.close()
            except OSError:
                pass


def stalled_post(url, payload, timeout):
    """실제 urllib POST. Blackhole 이 응답하지 않으므로 timeout 초 뒤 TimeoutError/URLError 가 난다."""
    import json
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


class RoutedKiwoom:
    """route(api, body) 가 참인 키움 호출만 Blackhole 로 보내 실제 timeout 을 겪게 한다. 나머지는 가짜 키움."""

    def __init__(self, ts_fake, blackhole):
        self.ts_fake = ts_fake
        self.blackhole = blackhole
        self.route = None
        self._lock = threading.Lock()
        self.stalled = []  # (api, stk_cd, thread, started, ended, error)

    def __call__(self, url, body, headers, timeout):
        api = headers.get("api-id")
        route = self.route
        if route is not None and route(api, body):
            t0 = time.monotonic()
            err = None
            try:
                return stalled_post(self.blackhole.url + "/" + str(api), body, timeout)
            except Exception as e:
                err = type(e).__name__
                raise
            finally:
                with self._lock:
                    self.stalled.append((api, body.get("stk_cd"), threading.current_thread().name, t0,
                                         time.monotonic(), err))
        return self.ts_fake(url, body, headers, timeout)

    def stalled_snapshot(self):
        with self._lock:
            return list(self.stalled)


class StallTG(M.ControllableTG):
    """hang_methods 의 텔레그램 호출은 Blackhole 로 실제 전송해 운영 timeout(10초) 동안 막힌다."""

    def __init__(self, blackhole=None, hang_methods=()):
        super().__init__("ok")
        self.blackhole = blackhole
        self.hang_methods = set(hang_methods)
        self.send_threads = []
        self.stall_durations = []

    def __call__(self, method, payload, timeout):
        if method == "sendMessage":
            with self._lock:
                self.send_threads.append(threading.current_thread().name)
        if method in self.hang_methods and self.blackhole is not None:
            t0 = time.monotonic()
            try:
                return stalled_post(self.blackhole.url + "/tg/" + method, payload, timeout)
            finally:
                with self._lock:
                    self.stall_durations.append((method, time.monotonic() - t0))
        return super().__call__(method, payload, timeout)


class Sampler:
    """heartbeat 파일 mtime, 감시기 루프 seq 의 변화 간격(실제 초)을 0.05초마다 기록한다."""

    def __init__(self, runner, hb_path):
        self.runner = runner
        self.hb_path = hb_path
        self.hb_gaps = []
        self.watch_gaps = []
        self._stop = threading.Event()
        self.th = threading.Thread(target=self._run, name="sampler", daemon=True)

    def start(self):
        self.th.start()
        return self

    def _run(self):
        try:
            last_m = os.stat(self.hb_path).st_mtime
        except OSError:
            last_m = None
        last_seq = self.runner.watcher._loop_seq
        last_seq_t = time.monotonic()
        last_hb_t = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            try:
                m = os.stat(self.hb_path).st_mtime
            except OSError:
                m = None
            if m is not None and m != last_m:
                self.hb_gaps.append(now - last_hb_t)
                last_m = m
                last_hb_t = now
            seq = self.runner.watcher._loop_seq
            if seq != last_seq:
                self.watch_gaps.append(now - last_seq_t)
                last_seq = seq
                last_seq_t = now
            time.sleep(0.05)
        now = time.monotonic()
        self.hb_gaps.append(now - last_hb_t)      # 마지막 갱신 뒤 지금까지 (멈춘 채 끝난 경우 포함)
        self.watch_gaps.append(now - last_seq_t)

    def stop(self):
        self._stop.set()
        self.th.join(3.0)

    def max_hb_gap(self):
        return max(self.hb_gaps or [0.0])

    def max_watch_gap(self):
        return max(self.watch_gaps or [0.0])


class TimedAlerts:
    """runner.alerts.enqueue_or_dispatch 호출 시간을 스레드별로 잰다 (동기 전송 회귀 감지)."""

    def __init__(self, alerts):
        self.alerts = alerts
        self.orig = alerts.enqueue_or_dispatch
        self.calls = []  # (thread, seconds, exc)
        self._inflight = {}  # token -> (thread, started)
        self._lock = threading.Lock()
        alerts.enqueue_or_dispatch = self

    def __call__(self, *a, **kw):
        t0 = time.monotonic()
        token = object()
        name = threading.current_thread().name
        with self._lock:
            self._inflight[token] = (name, t0)
        exc = None
        try:
            return self.orig(*a, **kw)
        except BaseException as e:
            exc = repr(e)
            raise
        finally:
            with self._lock:
                self._inflight.pop(token, None)
                self.calls.append((name, time.monotonic() - t0, exc))

    def snapshot(self):
        """끝난 호출 + 아직 돌아오지 않은 호출(지금까지 걸린 시간, exc='IN-FLIGHT')."""
        now = time.monotonic()
        with self._lock:
            return list(self.calls) + [(n, now - t0, "IN-FLIGHT") for n, t0 in self._inflight.values()]


def ops_risk(**over):
    r = dict(C.DEFAULTS["risk"])
    r.update(over)
    return r


class _OpsBase(M._AsyncBase):
    """운영 설정값 그대로의 Runner. 키움 Client 도 build_client 와 같은 timeout·재시도·간격·실제 sleep 을 쓴다."""

    def open_ops_runner(self, codes=(CODE,), tg=None, risk=None, blackhole=None):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        d = tmp.name
        clock = M.RealDeltaClock(M.START_NEAR_POLL)
        tg = tg or StallTG()
        market = dict(C.DEFAULTS["market"])
        market["special_sessions"] = {}
        path = H.write_cfg(
            d, mode="mock", db_synchronous=C.DEFAULTS["db_synchronous"],
            heartbeat_path=os.path.join(d, "v29.heartbeat.json"),
            kiwoom=dict(C.DEFAULTS["kiwoom"]), market=market, risk=risk or ops_risk(), telegram=dict(TG_CFG),
            symbols=[{"code": c, "name": c, "seed": 1_000_000, "core_ratio": 0.19, "market": "KOSPI", "etf": True}
                     for c in codes],
        )
        cfg = C.load(path)
        for key in ("watch_interval_s", "order_cancel_after_s", "cancel_wait_timeout_s", "heartbeat_interval_s",
                    "heartbeat_stale_s", "alert_retry_interval_s", "query_failure_alert_s"):
            self.assertEqual(cfg["risk"][key], C.DEFAULTS["risk"][key], key)
        self.assertEqual(cfg["kiwoom"], C.DEFAULTS["kiwoom"])
        fake = H.FakeKiwoom({c: list(BARS) for c in codes}, clock, label="start")
        fake.fill_policy = M.no_fill
        ts_fake = M.ThreadSafeFake(fake)
        bh = blackhole or Blackhole()
        self.addCleanup(bh.close)
        routed = RoutedKiwoom(ts_fake, bh)
        k = cfg["kiwoom"]
        client = Client("mock", lambda: ("APPKEY-FAKE", "SECRET-FAKE"), transport=routed, sleep=time.sleep,
                        clock=lambda: clock().timestamp(), timeout=k["timeout_s"], retries=k["query_retries"],
                        call_gap=0, refresh_before=k["token_refresh_before_s"])
        runner = Runner(cfg, client=client, tg_transport=tg, now=clock, sleep=time.sleep)
        self.addCleanup(runner.store.close)
        self.addCleanup(runner.stop, 0.5)
        runner.start()
        runner.tick_quotes()                       # 준비: 종목마다 지정가 1건 접수 (call_gap 0)
        client.call_gap = k["call_gap_s"]          # 측정 구간은 운영값
        oids = {c: runner.link(c) for c in codes}
        for c, oid in oids.items():
            self.assertIsNotNone(oid, c)
            self.assertEqual(runner.store.order(oid)["state"], "ACCEPTED")
        return runner, ts_fake, routed, clock, d, tg, cfg, oids, bh

    def make_cancel_due(self, clock):
        """시계를 order_cancel_after_s(180초) + 1초 앞으로 옮긴다. 시간 설정값은 그대로."""
        clock.shift_to(clock() + timedelta(seconds=float(C.DEFAULTS["risk"]["order_cancel_after_s"]) + 1))
        return time.monotonic()

    def cancel_ts(self, ts_fake, oid_ord_no, after):
        return ts_fake.first_call_ts("kt10003", pred=lambda b: b.get("orig_ord_no", "").lstrip("0") == oid_ord_no,
                                     after_ts=after)


def start_locker(db_path, d, hold_s):
    flag = os.path.join(d, "locked")
    p = subprocess.Popen([sys.executable, "-c", LOCKER, db_path, flag, str(hold_s)])
    deadline = time.monotonic() + 10
    while not os.path.exists(flag):
        if time.monotonic() > deadline or p.poll() is not None:
            raise AssertionError("locker process did not take the DB lock")
        time.sleep(0.02)
    return p, time.monotonic()


@unittest.skipIf(os.name == "nt", "실제 프로세스 간 SQLite 잠금 시험은 POSIX 에서만 돌린다")
class TestSharedDbLockProductionTimeouts(_OpsBase):
    """운영 중 다른 프로세스(셸·백업)가 같은 SQLite 에 쓰기 잠금을 잡는 경우. busy timeout 은 운영값 10초."""

    def _probe(self, runner, out, key):
        def run():
            t0 = time.monotonic()
            try:
                runner.log("error", "DB 잠금 중 알림 %s" % key, notify=True, dedup_key=key)
                out[key] = ("ok", time.monotonic() - t0, None)
            except Exception as e:
                out[key] = ("raised", time.monotonic() - t0, repr(e))
        th = threading.Thread(target=run, name="probe-" + key, daemon=True)
        th.start()
        return th

    def test_lock_shorter_than_busy_timeout_delays_but_loses_nothing(self):
        """잠금 6초(< busy 10초): 지연만 있고 오류·유실·스레드 정지·heartbeat 정지(30초) 없음."""
        runner, ts_fake, _, clock, d, tg, cfg, oids, _ = self.open_ops_runner()
        oid = oids[CODE]
        ord_no = runner.store.order(oid)["ord_no"].lstrip("0")
        runner.start_background(start_telegram=True, start_quotes=False)
        sampler = Sampler(runner, C.resolve_heartbeat_path(cfg)).start()
        self.addCleanup(sampler.stop)
        self.assertTrue(M.wait_until(lambda: os.path.exists(C.resolve_heartbeat_path(cfg)), timeout=8.0))

        hold = 6.0
        locker, t_lock = start_locker(cfg["db_path"], d, hold)
        self.addCleanup(locker.kill)
        t_due = self.make_cancel_due(clock)
        out = {}
        probe = self._probe(runner, out, "p6")
        probe.join(hold + 12.0)
        locker.wait(timeout=hold + 10)
        t_release = time.monotonic()

        self.assertEqual(out.get("p6", ("missing",))[0], "ok", out)
        self.assertTrue(M.wait_until(lambda: self.cancel_ts(ts_fake, ord_no, t_due) is not None, timeout=20.0),
                        "cancel not sent after DB lock released")
        self.assertTrue(M.wait_until(lambda: runner.store.order(oid)["state"] == "DONE", timeout=20.0))
        self.assertTrue(M.wait_until(lambda: tg.first_sent_ts("DB 잠금 중 알림 p6") is not None, timeout=15.0),
                        "alert raised during DB lock was not delivered")
        time.sleep(1.0)
        sampler.stop()
        for name, alive in (("watcher", runner.watcher.is_running()), ("alerts", runner.alerts.is_running()),
                            ("telegram", runner._tg_thread.is_alive()), ("heartbeat", runner._hb_thread.is_alive())):
            self.assertTrue(alive, "%s thread died during DB lock" % name)
        self.assertLess(sampler.max_hb_gap(), float(cfg["risk"]["heartbeat_stale_s"]))
        # busy timeout(10초) 안의 잠금은 기다려서 기록돼야 한다: 이벤트 행·아웃박스 직접 적재(메모리 우회 없음).
        with runner.store._lock:
            ev = runner.store.con.execute("select count(*) from events where msg like ?",
                                          ("%DB 잠금 중 알림 p6%",)).fetchone()[0]
        self.assertEqual(ev, 1, "event row lost although lock was shorter than busy timeout")
        self.assertEqual(runner.alerts.unpersisted_count(), 0)
        self.assertEqual(ts_fake.api_count("kt10003"), 1)
        self.assert_zero_duplicates(runner, ts_fake)
        M.record_measurement(
            "ops_db_lock_6s", probe_log_s=out["p6"][1], lock_hold_s=t_release - t_lock,
            cancel_after_due_s=self.cancel_ts(ts_fake, ord_no, t_due) - t_due,
            alert_after_release_s=tg.first_sent_ts("DB 잠금 중 알림 p6") - t_release,
            max_hb_gap_s=sampler.max_hb_gap(), max_watch_loop_gap_s=sampler.max_watch_gap(),
        )

    def _thread_problems(self, runner):
        problems = []
        for name, alive in (("watcher", runner.watcher.is_running()), ("alerts", runner.alerts.is_running()),
                            ("telegram", runner._tg_thread.is_alive()), ("heartbeat", runner._hb_thread.is_alive())):
            if not alive:
                problems.append("%s thread died after DB lock > busy timeout" % name)
        return problems

    def test_lock_longer_than_two_busy_timeouts_does_not_kill_watcher(self):
        """잠금 24초(> busy 10초 x2): 감시기 주기의 쓰기가 실패하고, 그 오류를 기록하는 쓰기도 실패해도 감시 스레드는 살아 있어야 한다.

        재시작 직후 이전 버전 행처럼 watch_deadline_at 이 빈 주문을 두면 감시기 주 루프가 잠금 중에 쓰기를 한다.
        """
        runner, ts_fake, _, clock, d, tg, cfg, oids, _ = self.open_ops_runner()
        oid = oids[CODE]
        ord_no = runner.store.order(oid)["ord_no"].lstrip("0")
        runner.store.update_order(oid, watch_deadline_at=None)
        hold = 24.0
        locker, t_lock = start_locker(cfg["db_path"], d, hold)
        self.addCleanup(locker.kill)
        runner.start_background(start_telegram=True, start_quotes=False)
        sampler = Sampler(runner, C.resolve_heartbeat_path(cfg)).start()
        self.addCleanup(sampler.stop)
        t_due = self.make_cancel_due(clock)
        locker.wait(timeout=hold + 10)
        t_release = time.monotonic()

        problems = self._thread_problems(runner)
        if not M.wait_until(lambda: self.cancel_ts(ts_fake, ord_no, t_due) is not None, timeout=20.0):
            problems.append("cancel not sent within 20s after long DB lock released")
        elif not M.wait_until(lambda: runner.store.order(oid)["state"] == "DONE", timeout=20.0):
            problems.append("order not settled after long DB lock released")
        sampler.stop()
        self.assertEqual(problems, [])
        self.assertEqual(ts_fake.api_count("kt10003"), 1)
        self.assert_zero_duplicates(runner, ts_fake)
        M.record_measurement(
            "ops_db_lock_24s_watcher", lock_hold_s=t_release - t_lock,
            cancel_after_release_s=self.cancel_ts(ts_fake, ord_no, t_due) - t_release,
            max_hb_gap_s=sampler.max_hb_gap(), max_watch_loop_gap_s=sampler.max_watch_gap(),
        )

    def test_lock_longer_than_busy_timeout_does_not_lose_alert(self):
        """잠금 24초(> busy 10초 x2): 다른 스레드의 runner.log(..., notify=True) 가 예외를 내거나 알림을 잃으면 안 된다.

        이벤트 행 쓰기(10초)와 아웃박스 쓰기(10초)가 둘 다 busy timeout 으로 실패하는 길이다. 잠금이 20초보다 짧으면
        아웃박스 쓰기가 잠금 해제 뒤 성공해 메모리 보관 경로를 거치지 않는다.
        """
        runner, ts_fake, _, clock, d, tg, cfg, oids, _ = self.open_ops_runner()
        runner.start_background(start_telegram=True, start_quotes=False)
        self.assertTrue(M.wait_until(lambda: tg.first_sent_ts("v29 시작") is not None, timeout=8.0))
        hold = 24.0
        locker, t_lock = start_locker(cfg["db_path"], d, hold)
        self.addCleanup(locker.kill)
        out = {}
        probe = self._probe(runner, out, "p24")
        locker.wait(timeout=hold + 10)
        t_release = time.monotonic()
        probe.join(25.0)
        self.assertFalse(probe.is_alive(), "runner.log blocked after DB lock released")
        unpersisted_at_release = runner.alerts.unpersisted_count()

        problems = []
        if out.get("p24", ("missing",))[0] != "ok":
            problems.append("runner.log raised under DB lock: %s" % (out,))
        problems += self._thread_problems(runner)
        if not M.wait_until(lambda: tg.first_sent_ts("DB 잠금 중 알림 p24") is not None, timeout=20.0):
            problems.append("alert raised during DB lock was lost")
        self.assertEqual(problems, [])
        M.record_measurement(
            "ops_db_lock_24s_alert", probe_log_s=out["p24"][1], unpersisted_at_release=unpersisted_at_release, lock_hold_s=t_release - t_lock,
            alert_after_release_s=tg.first_sent_ts("DB 잠금 중 알림 p24") - t_release,
        )


class TestWorkerSaturationProductionTimeouts(_OpsBase):
    """작업자 포화: 풀 크기를 넘는 종목이 운영 timeout 으로 실제 막혀도 다른 경로가 제때 돈다."""

    def test_quote_pool_saturated_by_stalled_quotes_does_not_delay_watcher(self):
        """시세 풀(종목 9개 -> 8 작업자)을 ka10080 실제 지연(10초 x 3회 + 재시도 대기)으로 모두 채운다."""
        codes = [CODE, OTHER] + ["%06d" % (300100 + i) for i in range(7)]
        runner, ts_fake, routed, clock, d, tg, cfg, oids, _ = self.open_ops_runner(codes=codes)
        quote_workers = max(2, min(8, len(runner.traders) + 1))
        self.assertEqual(quote_workers, 8)
        stalled_codes = set(codes[:quote_workers])
        routed.route = lambda api, body: api == "ka10080" and body.get("stk_cd") in stalled_codes
        timed = TimedAlerts(runner.alerts)
        runner.start_background(start_telegram=True, start_quotes=True)
        sampler = Sampler(runner, C.resolve_heartbeat_path(cfg)).start()
        self.addCleanup(sampler.stop)

        self.assertTrue(M.wait_until(
            lambda: runner._quote_pool is not None and len(runner._quote_inflight) >= quote_workers, timeout=10.0), "quote pool not saturated")
        # 포화 확인: 막힌 시세 작업 8개가 모두 진행 중
        self.assertTrue(M.wait_until(lambda: stalled_codes <= set(runner._quote_inflight), timeout=10.0))
        t_due = self.make_cancel_due(clock)
        ord_nos = {c: runner.store.order(oids[c])["ord_no"].lstrip("0") for c in codes}
        self.assertTrue(M.wait_until(
            lambda: all(self.cancel_ts(ts_fake, ord_nos[c], t_due) is not None for c in codes), timeout=25.0),
            "watcher cancels delayed while quote pool saturated")
        cancel_s = {c: self.cancel_ts(ts_fake, ord_nos[c], t_due) - t_due for c in codes}
        self.assertTrue(M.wait_until(lambda: all(runner.store.order(o)["state"] == "DONE" for o in oids.values()),
                                     timeout=20.0))
        still_saturated = stalled_codes <= set(runner._quote_inflight)
        sampler.stop()
        self.assertTrue(still_saturated, "stall ended before watcher finished; saturation not exercised")
        # 운영 call_gap 0.4초로 9건 취소 + 조회가 직렬화되므로 상한은 감시 주기(15초)로 둔다.
        self.assertLess(max(cancel_s.values()), float(cfg["risk"]["watch_interval_s"]), cancel_s)
        self.assertLess(sampler.max_hb_gap(), float(cfg["risk"]["heartbeat_interval_s"]) + 2.0)
        self.assertLess(sampler.max_watch_gap(), 2.0)
        slow = [(th, s) for th, s, _ in timed.snapshot() if th != "v29-alerts" and s > 0.5]
        self.assertEqual(slow, [], "alert enqueue blocked caller threads")
        self.assertEqual(ts_fake.api_count("kt10003"), len(codes))
        self.assert_zero_duplicates(runner, ts_fake)
        M.record_measurement(
            "ops_quote_pool_saturated", quote_workers=quote_workers, stalled=len(stalled_codes),
            max_cancel_after_due_s=max(cancel_s.values()), min_cancel_after_due_s=min(cancel_s.values()),
            max_hb_gap_s=sampler.max_hb_gap(), max_watch_loop_gap_s=sampler.max_watch_gap(),
        )

    def test_watcher_pool_saturated_by_stalled_cancels_is_bounded(self):
        """감시 풀(종목 17개 -> 16 작업자)을 kt10003 실제 지연(주문 timeout 10초, 재시도 없음) 16건으로 채운다.

        마지막 정상 종목의 취소는 작업자 하나가 timeout 으로 풀릴 때까지 기다린다. 상한은 운영 조회 장애 알림 기준
        (query_failure_alert_s=60초) 안이어야 하고, 감시 루프·heartbeat·알림 적재는 그동안 멈추지 않아야 한다.
        """
        codes = ["%06d" % (300100 + i) for i in range(17)]
        runner, ts_fake, routed, clock, d, tg, cfg, oids, _ = self.open_ops_runner(codes=codes)
        workers = max(4, min(16, len(cfg["symbols"]) + 2))
        self.assertEqual(workers, 16)
        stalled_codes = set(codes[:workers])
        healthy = codes[-1]
        routed.route = lambda api, body: api == "kt10003" and body.get("stk_cd") in stalled_codes
        timed = TimedAlerts(runner.alerts)
        runner.start_background(start_telegram=True, start_quotes=False)
        sampler = Sampler(runner, C.resolve_heartbeat_path(cfg)).start()
        self.addCleanup(sampler.stop)
        t_due = self.make_cancel_due(clock)
        ord_no = runner.store.order(oids[healthy])["ord_no"].lstrip("0")

        self.assertTrue(M.wait_until(lambda: len(runner.watcher.liveness_snapshot()["in_flight_codes"]) >= workers,
                                     timeout=15.0), "watcher pool not saturated")
        limit = float(cfg["risk"]["query_failure_alert_s"])
        self.assertTrue(M.wait_until(lambda: self.cancel_ts(ts_fake, ord_no, t_due) is not None, timeout=limit),
                        "healthy symbol cancel starved beyond %.0fs by saturated watcher pool" % limit)
        t_healthy = self.cancel_ts(ts_fake, ord_no, t_due) - t_due
        self.assertTrue(M.wait_until(lambda: all(c in runner.halts() for c in stalled_codes), timeout=40.0),
                        "stalled cancels did not end in HALT")
        sampler.stop()
        stalls = routed.stalled_snapshot()
        self.assertEqual(len(stalls), len(stalled_codes), "each stalled cancel must be sent exactly once")
        durations = [e - s for _, _, _, s, e, _ in stalls]
        self.assertGreaterEqual(min(durations), float(cfg["kiwoom"]["timeout_s"]) - 0.5, "stall shorter than timeout")
        self.assertLess(sampler.max_hb_gap(), float(cfg["risk"]["heartbeat_interval_s"]) + 2.0)
        self.assertLess(sampler.max_watch_gap(), 2.0)
        slow = [(th, s) for th, s, _ in timed.snapshot() if th != "v29-alerts" and s > 0.5]
        self.assertEqual(slow, [], "alert enqueue blocked watcher workers")
        # 정상 종목 취소는 막힌 작업자 하나가 timeout 으로 풀릴 때 전송되므로, 막힌 취소들의 HALT 와 같은 순간에 일어난다.
        # 취소 확인(DONE)은 그 뒤 감시에서 기록되므로 잠깐 기다린다 (item 72 교차 검증에서 바로 단정해 1회 실패한 경합).
        self.assertTrue(M.wait_until(lambda: runner.store.order(oids[healthy])["state"] == "DONE", timeout=15.0),
                        runner.store.order(oids[healthy])["state"])
        self.assertEqual(runner.store.order(oids[healthy])["state"], "DONE")
        self.assertNotIn(healthy, runner.halts())
        cancels = ts_fake.cancel_ord_nos()
        self.assertEqual(len(cancels), len(set(cancels)))
        M.record_measurement(
            "ops_watcher_pool_saturated", workers=workers, stalled=len(stalled_codes),
            healthy_cancel_after_due_s=t_healthy, stall_min_s=min(durations), stall_max_s=max(durations),
            max_hb_gap_s=sampler.max_hb_gap(), max_watch_loop_gap_s=sampler.max_watch_gap(),
        )


class TestLongNetworkStallAndAsyncAlerts(_OpsBase):
    """텔레그램·대체 웹훅·키움 시세가 실제 소켓에서 운영 timeout 동안 막힌다. 알림이 동기 전송이면 실패한다."""

    def test_stalled_telegram_webhook_and_quotes_do_not_block_watcher_heartbeat_or_callers(self):
        bh = Blackhole()
        tg = StallTG(bh, hang_methods=("sendMessage", "getUpdates"))
        risk = ops_risk(alert_fallback_webhook=bh.url + "/webhook", expect_watchdog=True)
        runner, ts_fake, routed, clock, d, _, cfg, oids, _ = self.open_ops_runner(
            codes=(CODE, OTHER), tg=tg, risk=risk, blackhole=bh)
        # A: 재시작 대조에서 확인 불가로 표시된 주문 -> 감시기 주 루프가 on_halt -> 알림을 낸다.
        a_oid, b_oid = oids[CODE], oids[OTHER]
        runner.store.claim_halt(a_oid, RECOVERY_CONFLICT + "시험: 재시작 대조 불일치", clock().isoformat(), True)
        b_ord_no = runner.store.order(b_oid)["ord_no"].lstrip("0")
        routed.route = lambda api, body: api == "ka10080" and body.get("stk_cd") == CODE
        timed = TimedAlerts(runner.alerts)
        with tg._lock:
            tg.send_threads.clear()
            tg.stall_durations.clear()       # 준비 단계(start 의 시작 알림) 지연은 측정에서 뺀다
        # 감시견 상태 파일 없음 + 유예(120초) 경과 -> heartbeat 스레드도 critical 알림을 낸다.
        t_due = self.make_cancel_due(clock)
        runner._started_at = (clock() - timedelta(seconds=200)).isoformat(timespec="seconds")
        t_start = time.monotonic()
        runner.start_background(start_telegram=True, start_quotes=True)
        sampler = Sampler(runner, C.resolve_heartbeat_path(cfg)).start()
        self.addCleanup(sampler.stop)

        self.assertTrue(M.wait_until(lambda: CODE in runner.halts(), timeout=3.0), "A not halted promptly")
        self.assertTrue(M.wait_until(lambda: self.cancel_ts(ts_fake, b_ord_no, t_due) is not None, timeout=5.0),
                        "B cancel delayed behind stalled alert send")
        t_cancel_b = self.cancel_ts(ts_fake, b_ord_no, t_due) - t_due
        # 관찰 구간: 텔레그램 전송 1회(10초) + 대체 웹훅(5초) + 여유 2초. 동기 전송 회귀라면 이 동안 호출 스레드가 막힌다.
        window = 10.0 + 5.0 + 2.0
        time.sleep(max(0.0, window - (time.monotonic() - t_start)))
        sampler.stop()
        self.assertTrue(any(m == "sendMessage" for m, _ in tg.stall_durations),
                        "telegram send did not stall for the operational timeout in the window")

        tg_send = [s for m, s in tg.stall_durations if m == "sendMessage"]
        self.assertGreaterEqual(tg_send[0], 9.5, "stall shorter than operational telegram timeout")
        calls = timed.snapshot()
        callers = {th for th, _, _ in calls}
        self.assertTrue(any(th.startswith("v29-watch") for th in callers) or "v29-watcher" in callers, callers)
        self.assertIn("v29-heartbeat", callers)
        slow = [(th, round(s, 3)) for th, s, _ in calls if s > 0.5]
        self.assertEqual(slow, [], "alert path blocked caller threads (synchronous send regression)")
        with tg._lock:
            send_threads = set(tg.send_threads)
        self.assertEqual(send_threads, {"v29-alerts"}, "sendMessage outside alert thread: %s" % send_threads)
        self.assertLess(t_cancel_b, 3.0)
        self.assertLess(sampler.max_watch_gap(), 2.0)
        self.assertLess(sampler.max_hb_gap(), float(cfg["risk"]["heartbeat_interval_s"]) + 2.0)
        self.assertTrue(runner.watcher.is_running() and runner.alerts.is_running())
        self.assertEqual(ts_fake.api_count("kt10003"), 1)
        M.record_measurement(
            "ops_network_stall_async_alerts", tg_send_stall_s=tg_send[0], b_cancel_after_due_s=t_cancel_b,
            max_alert_enqueue_s=max(s for _, s, _ in calls), alert_callers=",".join(sorted(callers)),
            max_hb_gap_s=sampler.max_hb_gap(), max_watch_loop_gap_s=sampler.max_watch_gap(),
        )


if __name__ == "__main__":
    unittest.main()
