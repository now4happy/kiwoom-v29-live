"""Item 70: 감시견 배포·수신 확인, SIGKILL 뒤 복구 알림 구분, 알림 동기 전송 회귀 방지.

가짜 키움(FakeKiwoom)·SQLite·127.0.0.1 loopback HTTP·메모리 transport 만 쓴다.
실제·모의 키움 주문 0건, 외부 네트워크 0건. 자식 프로세스는 실제 flock 과 SIGKILL 을 쓴다.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from unittest.mock import patch

from v29live import __main__ as cli_main
from v29live import config as C
from v29live.watchdog import RECOVERY_DISCLAIMER, Watchdog, sd_notify

from . import helpers as H
from . import test_independent_monitoring as M
from .test_round2 import CODE, START

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SYSTEMD_DIR = os.path.join(REPO_ROOT, "v29live", "systemd")

CHILD = r"""
import json, os, sys, tempfile, time
from v29live import config as C
from v29live.lock import SingleInstance
cfg = C.load(sys.argv[1])
spec = json.loads(sys.argv[3])
stop_flag = sys.argv[4]
lk = SingleInstance(cfg['lock_path']).acquire()
hb_path = C.resolve_heartbeat_path(cfg)

def write(hb):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(hb_path))
    with os.fdopen(fd, 'w') as f:
        json.dump(hb, f)
    os.replace(tmp, hb_path)

now = time.time()
hb = {'pid': os.getpid(), 'epoch': now + spec.get('epoch_offset', 0.0), 'started_at': spec['started_at'],
      'phase': 'running', 'clean_shutdown': False,
      'watcher': {'epoch': now}, 'quote_loop': {'epoch': now, 'errors': 0}}
if spec.get('write_hb', True):
    write(hb)
open(sys.argv[2], 'w').write('ready')
deadline = time.time() + 60
while time.time() < deadline:
    if os.path.exists(stop_flag):
        hb['clean_shutdown'] = True
        hb['phase'] = 'stopped'
        hb['epoch'] = time.time()
        write(hb)
        lk.release()
        sys.exit(0)
    time.sleep(0.05)
"""


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def kinds(rep):
    return [n["kind"] for n in rep["notifications"]]


class _ChildMixin:
    def make_cfg(self, d, **risk):
        r = {"daily_loss_limit_pct": 100.0, "heartbeat_stale_s": 5.0, "watch_interval_s": 1.0}
        r.update(risk)
        path = H.write_cfg(
            d, mode="mock", risk=r,
            telegram={"token": "FAKE-TG-TOKEN", "chat_id": "-100222", "allowed_user_ids": [111]},
        )
        return path, C.load(path)

    def spawn(self, cfg_path, d, started_at, **spec):
        n = len(getattr(self, "_children", []))
        ready = os.path.join(d, "child%d.ready" % n)
        stop = os.path.join(d, "child%d.stop" % n)
        spec["started_at"] = started_at
        proc = subprocess.Popen(
            [sys.executable, "-c", CHILD, cfg_path, ready, json.dumps(spec), stop], cwd=REPO_ROOT,
        )
        self._children = getattr(self, "_children", []) + [proc]
        def reap():
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
        self.addCleanup(reap)
        self.assertTrue(M.wait_until(lambda: os.path.exists(ready), timeout=10.0), "child not ready")
        return proc, stop

    @staticmethod
    def sigkill(proc):
        proc.kill()  # SIGKILL on POSIX
        proc.wait(timeout=5)


@unittest.skipIf(os.name == "nt", "SIGKILL/flock semantics are POSIX-only")
class TestSigkillRecoveryClassification(_ChildMixin, unittest.TestCase):
    """할 일 2: SIGKILL 뒤 중단·재시작·정상 종료를 구분하고, 키가 사라졌다는 이유만으로 RECOVERED 를 내지 않는다."""

    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        self.cfg_path, self.cfg = self.make_cfg(self.d)
        self.tg = M.ControllableTG("ok")

    def wd(self, **kw):
        return Watchdog(self.cfg, tg_transport=self.tg, **kw)

    def all_sent(self):
        return [t for _, t in self.tg.sent_texts()]

    def test_hang_then_sigkill_reports_down_not_recovered_hang(self):
        """이전 검증에서 재현된 결함: 멈춤 중 SIGKILL 하면 RECOVERED:PROCESS_HANG 이 함께 나갔다."""
        proc, _ = self.spawn(self.cfg_path, self.d, "2025-06-02T09:00:00+09:00", epoch_offset=-100.0)
        wd = self.wd()
        rep = wd.check_once()
        self.assertEqual(rep["process"]["state"], "HUNG")
        self.assertIn("PROCESS_HANG", kinds(rep))

        self.sigkill(proc)
        for _ in range(3):
            rep = wd.check_once()
            self.assertEqual(rep["process"]["state"], "DOWN")
            self.assertNotIn("RECOVERED:PROCESS_HANG", kinds(rep))
        down_msgs = [t for t in self.all_sent() if "PROCESS_DOWN" in t]
        self.assertTrue(down_msgs)
        self.assertIn("PROCESS_HANG 은 복구가 아님", down_msgs[0])
        self.assertFalse([t for t in self.all_sent() if "RECOVERED:" in t], self.all_sent())

        # pid 재사용(살아 있는 다른 프로세스가 같은 pid) 이어도 락이 풀려 있으면 DOWN 이다.
        wd_reuse = self.wd(pid_alive_fn=lambda pid: True)
        rep = wd_reuse.check_once()
        self.assertFalse(rep["running"])
        self.assertEqual(rep["process"]["state"], "DOWN")

        # 재가동: 복구(RECOVERED)가 아니라 재가동(PROCESS_RESTARTED)으로, 정합성 미확정 문구와 함께.
        self.spawn(self.cfg_path, self.d, "2025-06-02T09:05:00+09:00")
        rep = wd.check_once()
        self.assertEqual(rep["process"]["state"], "RUNNING")
        self.assertIn("PROCESS_RESTARTED", kinds(rep))
        restart_msg = [t for t in self.all_sent() if "PROCESS_RESTARTED" in t][-1]
        self.assertIn(RECOVERY_DISCLAIMER, restart_msg)
        self.assertIn("중단(DOWN) 관측 뒤", restart_msg)
        self.assertIn("복구 아님", restart_msg)
        for _ in range(2):
            rep = wd.check_once()
            self.assertEqual(rep["notifications"], [])
        self.assertFalse([t for t in self.all_sent() if "RECOVERED:" in t], self.all_sent())

    def test_restart_between_polls_is_detected_as_restart(self):
        """SIGKILL 과 재시작이 감시 주기 사이에 모두 지나가도 재가동으로 알린다 (조용히 넘어가지 않음)."""
        proc, _ = self.spawn(self.cfg_path, self.d, "2025-06-02T09:00:00+09:00")
        wd = self.wd()
        rep = wd.check_once()
        self.assertEqual(rep["process"]["state"], "RUNNING")
        self.assertEqual(rep["notifications"], [])
        self.sigkill(proc)
        self.spawn(self.cfg_path, self.d, "2025-06-02T09:00:40+09:00")
        rep = wd.check_once()
        self.assertIn("PROCESS_RESTARTED", kinds(rep))
        self.assertIn("정상 종료 기록 없이", [t for t in self.all_sent() if "PROCESS_RESTARTED" in t][-1])

    def test_clean_stop_then_start_is_not_restart_or_recovery(self):
        proc, stop = self.spawn(self.cfg_path, self.d, "2025-06-02T09:00:00+09:00")
        wd = self.wd()
        self.assertEqual(wd.check_once()["process"]["state"], "RUNNING")
        open(stop, "w").close()
        proc.wait(timeout=10)
        self.assertEqual(proc.returncode, 0)
        rep = wd.check_once()
        self.assertEqual(rep["process"]["state"], "STOPPED_CLEAN")
        self.assertTrue(rep["healthy"])
        self.assertEqual(kinds(rep), ["PROCESS_STOPPED"])
        self.assertEqual(wd.check_once()["notifications"], [])

        self.spawn(self.cfg_path, self.d, "2025-06-03T08:58:00+09:00")
        rep = wd.check_once()
        self.assertEqual(kinds(rep), ["PROCESS_STARTED"])
        self.assertFalse([t for t in self.all_sent() if "RECOVERED:" in t or "PROCESS_RESTARTED" in t])

    def test_sigkill_with_open_order_then_clean_record_is_cleared_not_recovered(self):
        from v29live.store import Store
        st = Store(self.cfg["db_path"])
        oid = st.new_order(CODE, "B", 10, 10000, "ACCEPTED", "2025-06-02T09:07:03+09:00", "2025-06-02", 547, "mock")
        st.close()
        proc, _ = self.spawn(self.cfg_path, self.d, "2025-06-02T09:00:00+09:00")
        wd = self.wd()
        wd.check_once()
        self.sigkill(proc)
        rep = wd.check_once()
        self.assertIn("PROCESS_DOWN", [i["kind"] for i in rep["incidents"]])
        # 사람이 주문을 정리하고 정상 종료 기록을 남긴 경우: CLEARED 이지 RECOVERED 가 아니다.
        st = Store(self.cfg["db_path"])
        st.mark_done(oid, 0, 0.0, "2025-06-02T09:08:00+09:00")
        st.close()
        with open(C.resolve_heartbeat_path(self.cfg), "w", encoding="utf-8") as f:
            json.dump({"pid": proc.pid, "epoch": time.time(), "clean_shutdown": True}, f)
        self.assertEqual(wd.check_once()["notifications"], [])  # 1회째: 확인 대기
        rep = wd.check_once()
        self.assertEqual(kinds(rep), ["CLEARED:PROCESS_DOWN"])
        self.assertIn(RECOVERY_DISCLAIMER, self.all_sent()[-1])

    def test_new_process_starting_with_old_heartbeat_is_not_hang(self):
        proc, _ = self.spawn(self.cfg_path, self.d, "2025-06-02T09:00:00+09:00", epoch_offset=-100.0)
        wd = self.wd()
        wd.check_once()
        self.sigkill(proc)
        # 새 프로세스가 락은 잡았지만 아직 heartbeat 를 쓰지 않음 (시작 대조 조회 중)
        self.spawn(self.cfg_path, self.d, "2025-06-02T09:01:00+09:00", write_hb=False)
        rep = wd.check_once()
        self.assertEqual(rep["process"]["state"], "STARTING")
        self.assertNotIn("PROCESS_HANG", [i["kind"] for i in rep["incidents"]])
        self.assertNotIn("QUOTE_LOOP_HANG", [i["kind"] for i in rep["incidents"]])
        self.assertFalse([k for k in kinds(rep) if k.startswith("RECOVERED:")])
        # 유예를 넘기면 멈춤으로 본다
        wd.start_grace_s = 0.0
        rep = wd.detect()
        msgs = [i["msg"] for i in rep["incidents"] if i["kind"] == "PROCESS_HANG"]
        self.assertTrue(msgs and "시작 단계" in msgs[0], rep["incidents"])


class TestRecoveryNeedsPositiveEvidence(unittest.TestCase):
    """프로세스를 관측할 수 없는 동안(중단·멈춤) 사라진 장애 키는 RECOVERED 를 내지 않는다."""

    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        path = H.write_cfg(
            tmp.name, mode="mock",
            risk={"daily_loss_limit_pct": 100.0, "heartbeat_stale_s": 5.0, "max_consecutive_errors": 3},
            telegram={"token": "FAKE-TG-TOKEN", "chat_id": "-100222", "allowed_user_ids": [111]},
        )
        self.cfg = C.load(path)
        self.hb_path = C.resolve_heartbeat_path(self.cfg)
        self.alive = {"v": True}
        self.tg = M.ControllableTG("ok")
        self.wd = Watchdog(self.cfg, tg_transport=self.tg, pid_alive_fn=lambda p: self.alive["v"],
                           lock_held_fn=lambda: self.alive["v"])

    def write_hb(self, now_dt, q_errs=0, stale=0.0):
        ep = now_dt.timestamp() - stale
        with open(self.hb_path, "w", encoding="utf-8") as f:
            json.dump({"pid": 4242, "epoch": ep, "started_at": START.isoformat(), "clean_shutdown": False,
                       "watcher": {"epoch": ep}, "quote_loop": {"epoch": ep, "errors": q_errs, "last_error": "x"}}, f)

    def test_outage_key_kept_while_process_down_or_hung(self):
        t = START
        self.write_hb(t, q_errs=5)
        self.assertIn("KIWOOM_OUTAGE", kinds(self.wd.check_once(now=t)))
        # 프로세스 멈춤: 시세 오류 카운터가 갱신되지 않는 동안 키가 사라져도 복구 아님
        t += timedelta(seconds=10)
        self.write_hb(t, q_errs=0, stale=10.0)
        for _ in range(3):
            rep = self.wd.check_once(now=t)
            self.assertEqual(rep["process"]["state"], "HUNG")
            self.assertNotIn("RECOVERED:KIWOOM_OUTAGE", kinds(rep))
        # 프로세스 중단(SIGKILL 모사)
        self.alive["v"] = False
        for _ in range(3):
            rep = self.wd.check_once(now=t)
            self.assertEqual(rep["process"]["state"], "DOWN")
            self.assertFalse([k for k in kinds(rep) if k.startswith("RECOVERED:")], kinds(rep))
        self.assertIn("KIWOOM_OUTAGE", self.wd._state["active"])

    def test_same_process_recovery_requires_two_fresh_observations(self):
        t = START
        self.write_hb(t, q_errs=5)
        self.wd.check_once(now=t)
        t += timedelta(seconds=1)
        self.write_hb(t, q_errs=0)
        self.assertEqual(self.wd.check_once(now=t)["notifications"], [])
        t += timedelta(seconds=1)
        self.write_hb(t, q_errs=0)
        rep = self.wd.check_once(now=t)
        self.assertEqual(kinds(rep), ["RECOVERED:KIWOOM_OUTAGE"])
        self.assertIn(RECOVERY_DISCLAIMER, self.tg.sent_texts()[-1][1])
        # 재발하면 확인 카운터는 초기화된다
        self.write_hb(t, q_errs=5)
        self.wd.check_once(now=t)
        self.write_hb(t, q_errs=0)
        self.wd.check_once(now=t)
        self.write_hb(t, q_errs=5)
        self.wd.check_once(now=t)
        self.write_hb(t, q_errs=0)
        self.assertEqual(self.wd.check_once(now=t)["notifications"], [])


class TestAlertsNeverSynchronousInBackground(M._AsyncBase):
    """할 일 3 일부: 알림이 동기 전송으로 바뀌는 회귀를 잡는다."""

    class ThreadRecordingTG:
        def __init__(self, inner):
            self.inner = inner
            self.send_threads = []
            self._lock = threading.Lock()

        def __call__(self, method, payload, timeout):
            if method == "sendMessage":
                with self._lock:
                    self.send_threads.append(threading.current_thread().name)
            return self.inner(method, payload, timeout)

    def test_log_from_any_thread_returns_while_telegram_send_blocked(self):
        inner = M.ControllableTG("ok")
        tg = self.ThreadRecordingTG(inner)
        runner, *_ = self.open_async_runner(tg=tg)
        with tg._lock:
            tg.send_threads.clear()
        gate = threading.Event()
        inner.send_gate = gate
        self.addCleanup(gate.set)
        runner.start_background(start_telegram=False, start_quotes=False)
        self.assertTrue(runner.alerts.async_mode)

        # 1) 알림 스레드를 텔레그램 전송에서 막아 둔다
        runner.log("error", "first blocked alert", notify=True, dedup_key="p1")
        self.assertTrue(inner.send_entered.wait(3.0))

        # 2) 메인 스레드와 '감시기' 이름의 스레드에서 알림을 내도 즉시 돌아와야 한다
        t0 = time.monotonic()
        runner.log("error", "main thread alert", notify=True, dedup_key="p2")
        main_s = time.monotonic() - t0
        elapsed = {}

        def watcher_like():
            t1 = time.monotonic()
            runner.log("error", "watcher thread alert", notify=True, dedup_key="p3")
            elapsed["w"] = time.monotonic() - t1

        th = threading.Thread(target=watcher_like, name="v29-watcher-probe")
        th.start()
        th.join(2.0)
        self.assertFalse(th.is_alive(), "watcher thread blocked on telegram send (synchronous alert regression)")
        self.assertLess(main_s, 0.5)
        self.assertLess(elapsed["w"], 0.5)
        print("[MEASURE] alert_enqueue_while_tg_blocked: main_s=%.4fs watcher_s=%.4fs" % (main_s, elapsed["w"]))

        gate.set()
        self.assertTrue(M.wait_until(lambda: runner.alerts.status_summary()["pending_count"] == 0, timeout=5.0))
        with tg._lock:
            threads = set(tg.send_threads)
        self.assertEqual(threads, {"v29-alerts"}, "telegram sendMessage called outside alert thread: %s" % threads)

    def test_dead_alert_thread_queues_only_and_watchdog_detects(self):
        inner = M.ControllableTG("ok")
        runner, _, _, clock, _, _, cfg = self.open_async_runner(tg=inner)
        runner.start_background(start_telegram=False, start_quotes=False)
        # 알림 스레드가 예기치 않게 죽은 상황을 만든다 (stop() 이 아님: async_mode 유지)
        al = runner.alerts
        th = al._thread
        al._stop.set()
        al._wake.set()
        th.join(3.0)
        al._stop.clear()
        self.assertFalse(al.is_running())
        self.assertTrue(al.async_mode)

        sent_before = len(inner.sent_texts())
        t0 = time.monotonic()
        runner.log("error", "alert while worker dead", notify=True, dedup_key="dead1")
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(len(inner.sent_texts()), sent_before, "fell back to synchronous send")
        self.assertEqual(al.sync_fallback_refused, 1)
        self.assertGreaterEqual(al.status_summary()["pending_count"], 1)

        # tick() 도 호출 스레드에서 flush 하지 않는다
        with patch.object(al, "flush", side_effect=AssertionError("synchronous flush in tick")):
            runner.tick()

        runner.write_heartbeat()
        hb = read_json(C.resolve_heartbeat_path(cfg))
        self.assertFalse(hb["alerts"]["alive"])
        self.assertTrue(hb["alerts"]["async_mode"])
        wd = Watchdog(cfg, now=clock, tg_transport=M.ControllableTG("ok"),
                      pid_alive_fn=lambda p: True, lock_held_fn=lambda: True)
        rep = wd.detect(now=clock())
        self.assertIn("ALERT_WORKER_DOWN", [i["kind"] for i in rep["incidents"]])

    def test_explicit_stop_restores_synchronous_dispatch(self):
        inner = M.ControllableTG("ok")
        runner, *_ = self.open_async_runner(tg=inner)
        runner.start_background(start_telegram=False, start_quotes=False)
        runner.alerts.stop()
        self.assertFalse(runner.alerts.async_mode)
        before = len(inner.sent_texts())
        self.assertTrue(runner.alerts.enqueue_or_dispatch("info", "after stop"))
        self.assertEqual(len(inner.sent_texts()), before + 1)


class TestFallbackChannelProbeAndReceipt(unittest.TestCase):
    """할 일 1: 대체 알림 채널의 전달·수신 확인과 중단 감지."""

    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        self.wh = M.LoopbackWebhook(status=500, body=b"down")
        self.addCleanup(self.wh.close)
        path = H.write_cfg(
            self.d, mode="mock",
            risk={"daily_loss_limit_pct": 100.0, "alert_fallback_webhook": self.wh.url,
                  "fallback_probe_interval_s": 60, "fallback_receipt_max_age_h": 24},
            telegram={"token": "FAKE-TG-TOKEN", "chat_id": "-100222", "allowed_user_ids": [111]},
        )
        self.cfg_path = path
        self.cfg = C.load(path)
        self.tg = M.ControllableTG("ok")

    def wd(self):
        return Watchdog(self.cfg, tg_transport=self.tg, pid_alive_fn=lambda p: False, lock_held_fn=lambda: False)

    def test_probe_failure_alerts_via_telegram_and_recovers(self):
        wd = self.wd()
        rep = wd.check_once(now=START)
        self.assertIn("FALLBACK_OUTAGE", [i["kind"] for i in rep["incidents"]])
        notes = [n for n in rep["notifications"] if n["kind"] == "FALLBACK_OUTAGE"]
        self.assertEqual(notes[0]["channel"], "telegram")
        self.assertTrue(notes[0]["delivered"])
        probes = [p for _, p in self.wh.snapshot() if p.get("type") == "probe"]
        self.assertEqual(len(probes), 1)
        # 점검 주기 안에서는 다시 보내지 않는다
        wd.check_once(now=START + timedelta(seconds=10))
        self.assertEqual(len([p for _, p in self.wh.snapshot() if p.get("type") == "probe"]), 1)
        # 웹훅 복구 → 다음 점검 성공 → 2회 연속 관측 뒤 RECOVERED (프로세스 상태와 무관)
        self.wh.status, self.wh.body = 200, b'{"ok":true}'
        t = START + timedelta(seconds=61)
        self.assertEqual(wd.check_once(now=t)["notifications"], [])
        rep = wd.check_once(now=t + timedelta(seconds=1))
        self.assertIn("RECOVERED:FALLBACK_OUTAGE", kinds(rep))

    def test_real_alert_fallback_error_after_last_probe_is_outage(self):
        self.wh.status, self.wh.body = 200, b'{"ok":true}'
        wd = self.wd()
        self.assertTrue(wd.check_once(now=START)["healthy"])
        from v29live.store import Store
        st = Store(self.cfg["db_path"])
        self.addCleanup(st.close)
        st.put("alert_stats", {"consecutive_failures": 0, "last_failure_at": (START + timedelta(seconds=5)).isoformat(),
                               "last_fallback_status": "ERROR:webhook:HTTPError"})
        rep = wd.detect(now=START + timedelta(seconds=6))
        self.assertIn("FALLBACK_OUTAGE", [i["kind"] for i in rep["incidents"]])

    def test_receipt_confirmation_flow(self):
        self.wh.status, self.wh.body = 200, b'{"ok":true}'
        wd = self.wd()
        st = wd.fallback_receipt_status(START)
        self.assertFalse(st["ok"])
        self.assertIn("수신 확인 기록 없음", wd.detect(now=START)["deploy_warnings"][-1])

        res = wd.send_fallback_test(now_dt=START)
        self.assertTrue(res["ok"])
        msg = [p for _, p in self.wh.snapshot() if p.get("type") == "receipt_test"][-1]["msg"]
        self.assertIn(res["nonce"], msg)
        # 보냈다는 것만으로는 확인이 아니다
        self.assertFalse(wd.fallback_receipt_status(START)["ok"])
        ok, _ = wd.confirm_fallback_receipt("WRONG", now_dt=START)
        self.assertFalse(ok)
        ok, _ = wd.confirm_fallback_receipt(res["nonce"].lower(), now_dt=START)
        self.assertTrue(ok)
        self.assertTrue(wd.fallback_receipt_status(START + timedelta(hours=1))["ok"])
        # 같은 코드 재사용 불가
        self.assertFalse(wd.confirm_fallback_receipt(res["nonce"], now_dt=START)[0])
        # 기한 초과
        late = wd.fallback_receipt_status(START + timedelta(hours=25))
        self.assertFalse(late["ok"])
        self.assertIn("지남", late["reason"])
        # 웹훅 주소가 바뀌면 다시 확인해야 한다
        wh2 = M.LoopbackWebhook()
        self.addCleanup(wh2.close)
        cfg2 = read_json(self.cfg_path)
        cfg2["risk"]["alert_fallback_webhook"] = wh2.url
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg2, f)
        wd2 = Watchdog(C.load(self.cfg_path), tg_transport=self.tg, pid_alive_fn=lambda p: False,
                       lock_held_fn=lambda: False)
        self.assertIn("바뀜", wd2.fallback_receipt_status(START)["reason"])

    def test_receipt_test_send_failure_cannot_be_confirmed(self):
        wd = self.wd()  # webhook returns 500
        res = wd.send_fallback_test(now_dt=START)
        self.assertFalse(res["ok"])
        ok, why = wd.confirm_fallback_receipt(res["nonce"], now_dt=START)
        self.assertFalse(ok)
        self.assertIn("실패", why)

    def test_cli_fallback_test_and_confirm(self):
        self.wh.status, self.wh.body = 200, b'{"ok":true}'
        self.assertEqual(cli_main.main(["--config", self.cfg_path, "--fallback-test"]), 0)
        nonce = read_json(C.resolve_fallback_receipt_path(self.cfg))["nonce"]
        self.assertEqual(cli_main.main(["--config", self.cfg_path, "--fallback-confirm", "NOPE"]), 1)
        self.assertEqual(cli_main.main(["--config", self.cfg_path, "--fallback-confirm", nonce]), 0)


class TestWatchdogOwnLiveness(unittest.TestCase):
    """할 일 1: 감시견 자체 중단을 외부에서 감지하는 경로 (sd_notify, dead-man ping, 매매 프로세스 쪽 확인)."""

    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name

    def cfg(self, **risk):
        r = {"daily_loss_limit_pct": 100.0}
        r.update(risk)
        return C.load(H.write_cfg(self.d, mode="mock", risk=r))

    def test_run_forever_sends_ready_and_watchdog_only_after_successful_checks(self):
        sent = []
        wd = Watchdog(self.cfg(), pid_alive_fn=lambda p: False, lock_held_fn=lambda: False,
                      notify_fn=sent.append, sleep=lambda s: None)
        wd.run_forever(max_cycles=3)
        self.assertEqual(sent, ["READY=1", "WATCHDOG=1", "WATCHDOG=1", "WATCHDOG=1"])
        sent.clear()
        with patch.object(wd, "check_once", side_effect=RuntimeError("boom")):
            wd.run_forever(max_cycles=2)
        self.assertEqual(sent, [], "WATCHDOG=1 sent although checks failed")

    @unittest.skipIf(os.name == "nt", "AF_UNIX datagram")
    def test_sd_notify_real_unix_socket(self):
        sock_dir = tempfile.mkdtemp(prefix="v29n-")
        self.addCleanup(lambda: __import__("shutil").rmtree(sock_dir, ignore_errors=True))
        path = os.path.join(sock_dir, "n.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(srv.close)
        srv.bind(path)
        srv.settimeout(2.0)
        self.assertTrue(sd_notify("WATCHDOG=1", env={"NOTIFY_SOCKET": path}))
        self.assertEqual(srv.recv(64), b"WATCHDOG=1")
        self.assertFalse(sd_notify("WATCHDOG=1", env={}))

    def test_deadman_ping_interval_failure_incident_and_manual_once_does_not_ping(self):
        calls = []
        state = {"err": None}

        def ping(url):
            calls.append(url)
            return state["err"]

        cfg = self.cfg(watchdog_ping_url="https://ping.invalid/abc", watchdog_ping_interval_s=30,
                       alert_failure_escalate_count=2)
        wd = Watchdog(cfg, pid_alive_fn=lambda p: False, lock_held_fn=lambda: False, ping_transport=ping)
        wd.check_once(now=START)
        wd.check_once(now=START + timedelta(seconds=10))
        self.assertEqual(len(calls), 1)
        wd.check_once(now=START + timedelta(seconds=40), ping=False)
        self.assertEqual(len(calls), 1, "manual --once must not ping the dead-man switch")
        state["err"] = "ping:URLError"
        wd.check_once(now=START + timedelta(seconds=41))
        wd.check_once(now=START + timedelta(seconds=80))
        rep = wd.detect(now=START + timedelta(seconds=81))
        self.assertIn("DEADMAN_PING_FAIL", [i["kind"] for i in rep["incidents"]])
        self.assertEqual(wd._state["watchdog"]["seq"], 5)

    def test_empty_ping_url_warns(self):
        self.assertTrue(C.watchdog_warnings(self.cfg()))
        self.assertEqual(C.watchdog_warnings(self.cfg(watchdog_ping_url="https://ping.invalid/x")), [])
        with self.assertRaises(C.ConfigError):
            self.cfg(watchdog_ping_url="ftp://x")
        with self.assertRaises(C.ConfigError):
            self.cfg(expect_watchdog="yes")

    def test_runner_detects_missing_or_stale_watchdog(self):
        clock = H.Clock(START)
        cfg = self.cfg(expect_watchdog=True, watchdog_stale_s=60)
        from v29live.runner import Runner
        r = Runner(cfg, now=clock, sleep=lambda s: None)
        self.addCleanup(r.store.close)
        r._started_at = START.isoformat()
        # 시작 직후 유예 안에서는 알리지 않는다
        self.assertFalse(r.check_watchdog_alive(now=START + timedelta(seconds=10)))
        self.assertEqual(r.store.recent_alerts(5), [])
        # 유예 뒤 감시견 상태 파일 없음 → 알림 적재
        clock.set(START + timedelta(seconds=61))
        self.assertFalse(r.check_watchdog_alive(now=clock()))
        self.assertTrue(any("감시견" in a["msg"] for a in r.store.recent_alerts(5)))
        # 감시견이 생존 기록을 남기면 정상
        wd = Watchdog(cfg, now=clock, pid_alive_fn=lambda p: False, lock_held_fn=lambda: False)
        wd.check_once(now=clock())
        self.assertTrue(r.check_watchdog_alive(now=clock() + timedelta(seconds=5)))
        self.assertTrue(r.heartbeat_payload()["watchdog_seen"]["ok"])
        # 감시견 기록이 오래되면 다시 의심
        self.assertFalse(r.check_watchdog_alive(now=clock() + timedelta(seconds=61)))

    def test_expect_watchdog_default_only_real(self):
        self.assertFalse(C.expect_watchdog(self.cfg()))
        self.assertTrue(C.expect_watchdog({"mode": "real", "risk": {"expect_watchdog": None}}))
        self.assertFalse(C.expect_watchdog({"mode": "real", "risk": {"expect_watchdog": False}}))


class TestRealStartBlockedWithoutFallbackWebhook(unittest.TestCase):
    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name

    def path(self, **risk):
        r = {"daily_loss_limit_pct": 100.0}
        r.update(risk)
        return H.write_cfg(self.d, mode="real", real_confirm=C.REAL_CONFIRM, quote_env="real", risk=r)

    def test_real_start_refused_before_lock_or_network(self):
        p = self.path()
        self.assertTrue(C.real_start_blockers(C.load(p)))
        with patch("v29live.runner.build_client", side_effect=AssertionError("must not build client")):
            self.assertEqual(cli_main.main(["--config", p]), 2)
        self.assertFalse(os.path.exists(os.path.join(self.d, "v29.lock")))
        self.assertEqual(cli_main.main(["--config", p, "--check"]), 1)

    def test_explicit_override_or_webhook_clears_blocker(self):
        self.assertEqual(C.real_start_blockers(C.load(self.path(allow_real_without_fallback_webhook=True))), [])
        self.assertEqual(C.real_start_blockers(C.load(self.path(alert_fallback_webhook="https://hook.invalid/x"))), [])
        with self.assertRaises(C.ConfigError):
            C.load(self.path(allow_real_without_fallback_webhook="yes"))

    def test_non_real_modes_not_blocked(self):
        for mode in ("dryrun", "mock"):
            p = H.write_cfg(self.d, mode=mode)
            self.assertEqual(C.real_start_blockers(C.load(p)), [])


class TestSystemdUnitFiles(unittest.TestCase):
    """할 일 1: 감시견 전용 유닛이 매매 유닛과 독립적으로 시작·재시작되도록 작성됐는지 (파일 정적 검사)."""

    @staticmethod
    def parse(name):
        out = {}
        section = None
        with open(os.path.join(SYSTEMD_DIR, name), encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("[") and line.endswith("]"):
                    section = line[1:-1]
                    continue
                k, _, v = line.partition("=")
                out.setdefault((section, k), []).append(v)
        return out

    def test_watchdog_unit_independent_and_supervised(self):
        u = self.parse("kiwoom-v29-live-watchdog.service")
        self.assertEqual(u[("Service", "Type")], ["notify"])
        self.assertEqual(u[("Service", "Restart")], ["always"])
        self.assertTrue(float(u[("Service", "WatchdogSec")][0]) > 0)
        self.assertIn("v29live.watchdog", u[("Service", "ExecStart")][0])
        self.assertIn("kiwoom-v29-live-alert@", u[("Unit", "OnFailure")][0])
        for key in ("Requires", "BindsTo", "PartOf", "Requisite"):
            self.assertNotIn(("Unit", key), u, "watchdog unit must not be bound to trader unit")
        trader = self.parse("kiwoom-v29-live.service")
        for key in ("Requires", "BindsTo", "PartOf", "Requisite"):
            self.assertNotIn(("Unit", key), trader)
        self.assertIn("kiwoom-v29-live-alert@", trader[("Unit", "OnFailure")][0])
        alert = self.parse("kiwoom-v29-live-alert@.service")
        self.assertEqual(alert[("Service", "Type")], ["oneshot"])
        self.assertIn("--notify-unit-failure %i", alert[("Service", "ExecStart")][0])

    def test_unit_files_have_no_personal_data(self):
        import re
        for name in os.listdir(SYSTEMD_DIR):
            with open(os.path.join(SYSTEMD_DIR, name), encoding="utf-8") as f:
                txt = f.read()
            self.assertNotIn("/home/", txt, name)
            self.assertIsNone(re.search(r"\b\d{8,}\b", txt), name)
            self.assertNotRegex(txt, r"(?i)token\s*=", name)

    def test_status_cli_is_read_only(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        wh = M.LoopbackWebhook()
        self.addCleanup(wh.close)
        p = H.write_cfg(tmp.name, mode="mock", risk={"daily_loss_limit_pct": 100.0, "alert_fallback_webhook": wh.url})
        cfg = C.load(p)
        with open(C.resolve_heartbeat_path(cfg), "w", encoding="utf-8") as f:
            json.dump({"pid": 999999, "epoch": time.time(), "clean_shutdown": False}, f)
        from v29live.watchdog import main as wd_main
        self.assertEqual(cli_main.main(["--config", p, "--watchdog-status"]), 1)  # PROCESS_DOWN
        self.assertFalse(os.path.exists(C.resolve_watchdog_state_path(cfg)), "status must not write state")
        self.assertEqual(wh.snapshot(), [], "status must not send alerts or probes")
        self.assertEqual(wd_main(["--config", p, "--status"]), 1)

    def test_notify_unit_failure_cli_uses_fallback(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        wh = M.LoopbackWebhook()
        self.addCleanup(wh.close)
        p = H.write_cfg(tmp.name, mode="mock", risk={"daily_loss_limit_pct": 100.0, "alert_fallback_webhook": wh.url})
        from v29live.watchdog import main as wd_main
        self.assertEqual(wd_main(["--config", p, "--notify-unit-failure", "kiwoom-v29-live-watchdog.service"]), 0)
        self.assertTrue(any("UNIT_FAILED" in pl["msg"] for _, pl in wh.snapshot()))


if __name__ == "__main__":
    unittest.main()
