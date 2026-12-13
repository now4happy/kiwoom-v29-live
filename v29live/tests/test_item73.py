"""Item 73 (1/3단계 구현 워커가 넣은 시험): DB 읽기 불가 시 실패 폐쇄·WAL 작업 사본·legacy_check 엄격화·오탐 대책.

확인하는 것:
1. DB 를 읽을 수 없고(주문 읽기 실패) 메모리에 취소 응답도 없을 때, 기한이 지나면 WAIT 를 반복하지 않고 HALT 한다
   (b258dea 의 _settle_db_error 는 주문 읽기 실패 + 메모리 응답 없음이면 기한과 상관없이 WAIT).
   그 동안 같은 종목 신규 주문은 DB 를 거치지 않고(메모리) 막히고, heartbeat 의 db.order_unverified 로 감시견이
   ORDER_UNVERIFIED 경보를 대체 웹훅으로 보낸다. DB 가 돌아오면 중복 취소 없이 키움 주문·체결·잔고와 대조하고,
   그 뒤에만 경보가 풀린다 (해제 근거를 메시지에 적는다). 재시작 뒤에도 중복 취소 0건.
2. WAL 이 남은(체크포인트되지 않은) 격리 DB 에서 legacy_check copy 가 원본·WAL 을 바꾸지 않고 최신 행을 포함한 사본을
   만든다. 원본을 WAL 없이 immutable 로 열면 최신 행을 놓친다는 것도 보인다.
3. legacy_check report 가 필수 스키마 누락·알 수 없는 주문 상태·kv 손상을 종료 코드 3 으로, HALT·엔진 연결 불일치를
   1 로 돌려준다 (0 으로 통과시키지 않음).
4. DB_UNAVAILABLE 오탐 대책: 실패 한 번 뒤 시도가 없는 idle 상태를 경보하지 않고, 이미 난 경보는 잠금 확인만으로
   풀지 않는다. 실제 쓰기 성공(heartbeat 의 write_check)으로만 풀고, 해제 메시지에 근거를 구분해 적는다.
   감시견 재시작 뒤에도 경보를 유지한다.

DB 읽기 불가는 Store 읽기 메서드가 sqlite3.OperationalError 를 내도록 패치해 만든다 (매매 프로세스 자신의 연결이 열린
채로 다른 연결이 읽기까지 막는 잠금은 WAL 에서 잡을 수 없다). 쓰기 잠금 시험은 실제 다른 프로세스의 SQLite 잠금을 쓴다.
가짜 키움·임시 SQLite·메모리 전송만 쓴다. 실제/모의 키움·텔레그램·외부 네트워크 호출 0건, 실전 DB·설정 접근 0건.
"""
import contextlib
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from datetime import timedelta
from unittest.mock import patch

from v29live import config as C
from v29live import legacy_check as LC
from v29live.broker import DONE, HALT, WAIT
from v29live.lock import SingleInstance
from v29live.store import Store
from v29live.watchdog import UNVERIFIED_KEY, Watchdog

from . import helpers as H
from .test_cancel_watcher import _TGStub, no_fill
from .test_item71_cancel_record import RISK, HeldDbLocker, _Item71
from .test_round2 import CODE

WEBHOOK = "http://127.0.0.1:9/unused"
READ_ERR = sqlite3.OperationalError("disk I/O error")


def _sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


@contextlib.contextmanager
def db_read_outage(store, err=READ_ERR):
    """매매 프로세스의 DB 읽기를 모두 실패시킨다 (쓰기 메서드는 그대로: 읽기 없이 쓰는 경로는 없음을 같이 본다)."""
    with patch.object(store, "order", side_effect=err), \
            patch.object(store, "open_orders", side_effect=err), \
            patch.object(store, "unapplied_orders", side_effect=err), \
            patch.object(store, "get", side_effect=err), \
            patch.object(store, "known_ord_nos", side_effect=err):
        yield


class _Item73(_Item71):
    def make_watchdog(self, directory, clock, running, sink, state="wd-state.json"):
        cfg = C.load(os.path.join(directory, "config.json"))
        cfg["risk"]["alert_fallback_webhook"] = WEBHOOK
        return Watchdog(cfg, now=clock, tg_transport=_TGStub("exception"),
                        fallback_transport=lambda url, payload: sink.append(payload),
                        pid_alive_fn=lambda p: running, lock_held_fn=lambda: running,
                        state_path=os.path.join(directory, state))

    @staticmethod
    def kinds(rep):
        return [i["kind"] for i in rep["incidents"]]

    @staticmethod
    def sent(sink, kind):
        return [p for p in sink if p.get("kind") == kind]

    def hb_writer(self, runner, clock, payload=None, db=None):
        """매매 프로세스가 살아 있다고 보이도록 신선한 heartbeat 파일을 쓴다 (payload 를 고정해 두면 그대로)."""
        path = C.resolve_heartbeat_path(runner.cfg)

        def write(override=None):
            p = dict(override or payload or runner.heartbeat_payload())
            p["epoch"] = clock().timestamp()
            p["at"] = clock().isoformat(timespec="seconds")
            p["watcher"] = dict(p.get("watcher") or {}, epoch=p["epoch"])
            if db is not None:
                p["db"] = db()
            with open(path, "w", encoding="utf-8") as f:
                json.dump(p, f)
            return p
        return write


class TestDbReadOutageFailClosed(_Item73):
    def _accepted(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        fake.fill_policy = no_fill
        runner.tick()
        oid = runner.link(CODE)
        self.assertEqual(runner.store.order(oid)["state"], "ACCEPTED")
        runner.watch_orders()      # 감시기가 미정리 주문 목록을 한 번 읽음 (마지막 목록)
        return runner, fake, clock, directory, oid

    def test_order_read_failure_past_deadline_halts_instead_of_waiting(self):
        runner, fake, clock, directory, oid = self._accepted()
        orders_before = len(fake.sent_orders())
        clock.set(clock() + timedelta(seconds=3600))       # 취소 기한·총 기한 모두 지남
        with db_read_outage(runner.store):
            runner.watch_orders(force=True)
            self.assertIn(CODE, runner.halts(), "WAIT forever past deadline while the order row is unreadable")
            reason = runner.halts()[CODE]
            self.assertIn("경과 시간 초과", reason)
            self.assertIn(oid, runner.broker.db_unverified())
            # 신규 주문 차단은 DB 를 읽지 않고 판정된다 (get·new_order 가 실패해도).
            self.assertIn("상태 확인 불가", runner.block_reason(CODE, True))
            with patch.object(runner.store, "new_order", side_effect=READ_ERR):
                oid2, why = runner.broker.prepare(CODE, ("B", 10000, 1), clock().date().isoformat(), 600,
                                                  clock(), 0)
            self.assertIsNone(oid2)
            self.assertIn("신규 주문 차단", why)
            for _ in range(3):
                clock.set(clock() + timedelta(seconds=60))
                runner.tick()
                runner.watch_orders(force=True)
        self.assertEqual(len(fake.sent_orders()), orders_before, "new order sent while DB unreadable")
        self.assertEqual(self.cancel_count(fake), 0, "cancel sent without a recorded cancel intent")

    def test_step_path_settle_without_snapshot_uses_last_seen_row(self):
        """Runner.step 경로의 settle 은 snapshot 을 넘기지 않는다: 감시기 목록 읽기·send() 가 남긴 마지막 행으로 판정."""
        runner, fake, clock, directory, oid = self._accepted()
        clock.set(clock() + timedelta(seconds=3600))
        with patch.object(runner.store, "order", side_effect=READ_ERR):
            res = runner.broker.settle(oid, 0, increment_checks=False)
        self.assertEqual(res[0], HALT, res)
        self.assertIn("마지막으로 읽은 행 있음", res[1])
        self.assertEqual(self.cancel_count(fake), 0)

    def test_gate_on_order_already_closed_in_db_is_released_by_clean_list_read(self):
        """DB 오류 처리 중 주문이 이미 DONE 으로 기록돼 있었다(_settle_db_error 의 '이미 DONE' WAIT). 그 주문은 미정리 목록에
        없어 다시 settle 되지 않으므로, 깨끗한 목록 읽기가 DB 행(DONE)을 확인해 차단을 푼다 (영구 차단 방지)."""
        runner, fake, clock, directory, oid = self._accepted()
        runner.store.mark_done(oid, 0, 0.0, clock().isoformat(timespec="seconds"))
        with patch.object(runner.broker, "_settle", side_effect=READ_ERR):
            res = runner.broker.settle(oid, 0)
        self.assertEqual(res[0], WAIT)
        self.assertIn("이미 DONE", res[1])
        self.assertTrue(runner.broker.db_block_reason(CODE))
        runner.watch_orders()
        self.assertIsNone(runner.broker.db_block_reason(CODE))
        self.assertEqual(self.cancel_count(fake), 0)

    def test_order_read_failure_before_deadline_waits_but_blocks(self):
        runner, fake, clock, directory, oid = self._accepted()
        clock.set(clock() + timedelta(seconds=20))          # 취소 시각(60초) 전
        with db_read_outage(runner.store):
            res = runner.broker.settle(oid, 0, increment_checks=False,
                                       snapshot=runner.watcher._last_open[oid])
            self.assertEqual(res[0], WAIT, res)
            self.assertIn("신규 주문 차단", res[1])
            self.assertTrue(runner.broker.db_block_reason(CODE))
        self.assertNotIn(CODE, runner.halts())
        self.assertEqual(self.cancel_count(fake), 0)

    def test_canceling_ok_recorded_then_read_outage_halts_at_deadline_without_recancel(self):
        runner, fake, clock, directory, oid = self._accepted()
        clock.set(clock() + timedelta(seconds=60))
        o = runner.store.order(oid)
        self.assertTrue(runner.store.claim_cancel(oid, clock().isoformat(timespec="seconds")))
        runner.client.cancel(CODE, o["ord_no"])               # 취소 1건 (응답 정상)
        runner.store.record_cancel_response(oid, "OK")
        runner.watch_orders()                                 # 마지막 목록에 CANCELING 행
        self.assertEqual(self.cancel_count(fake), 1)
        clock.set(clock() + timedelta(seconds=600))
        with db_read_outage(runner.store):
            runner.watch_orders(force=True)
            runner.watch_orders(force=True)
        self.assertIn(CODE, runner.halts())
        self.assertEqual(self.cancel_count(fake), 1, "duplicate cancel during DB outage")

        # 프로세스가 죽고(메모리 차단 사라짐) DB 가 정상인 상태로 재시작: 중복 취소 없이 키움 조회로 정리.
        recovered, clock, _ = self.restart(runner, fake, clock, directory, seconds=30, risk=RISK)
        recovered.watch_orders(force=True)
        recovered.watch_orders(force=True)
        row = recovered.store.order(oid)
        self.assertEqual(row["state"], "DONE")
        self.assertEqual(row["filled_qty"], 0)
        self.assertEqual(self.cancel_count(fake), 1, "duplicate cancel after restart")
        self.assertEqual(recovered.broker.db_unverified(), {})
        self.assert_clean_invariants(recovered, fake)

    def test_order_list_read_failure_uses_last_list_and_alerts_until_reconciled(self):
        runner, fake, clock, directory, oid = self._accepted()
        sink = []
        wd = self.make_watchdog(directory, clock, running=True, sink=sink)
        hb = self.hb_writer(runner, clock)
        hb()
        self.assertNotIn(UNVERIFIED_KEY, self.kinds(wd.check_once(now=clock(), ping=False)))

        clock.set(clock() + timedelta(seconds=3600))
        with db_read_outage(runner.store):
            # 전용 감시 스레드의 주기(배경 디스패치)도 마지막 목록으로 이어 간다.
            runner.watcher._pool = __import__("concurrent.futures").futures.ThreadPoolExecutor(max_workers=2)
            try:
                runner.watcher._dispatch_background_cycle()
                runner.watcher._pool.shutdown(wait=True)
            finally:
                runner.watcher._pool = None
            self.assertIn(CODE, runner.halts())
            self.assertIn(oid, runner.broker.db_unverified())
            payload = runner.heartbeat_payload()
            self.assertEqual([u["id"] for u in payload["db"]["order_unverified"]], [oid])
            self.assertIn("disk I/O error", payload["db"]["open_read_fail"])
            hb(payload)
            rep = wd.check_once(now=clock(), ping=False)
            self.assertNotIn(UNVERIFIED_KEY, self.kinds(rep), "alerted before the 30s grace")
            clock.set(clock() + timedelta(seconds=31))
            hb(runner.heartbeat_payload())
            rep = wd.check_once(now=clock(), ping=False)
        self.assertIn(UNVERIFIED_KEY, self.kinds(rep))
        msg = self.sent(sink, UNVERIFIED_KEY)[0]["msg"]
        self.assertIn("#%s" % oid, msg)
        self.assertIn("신규 주문을 막고", msg)

        # DB 복구: 잠금·읽기 정상만으로는 아직 대조 전이라 경보 유지
        rep = wd.check_once(now=clock() + timedelta(seconds=5), ping=False)
        self.assertIn(UNVERIFIED_KEY, wd._state["active"])
        self.assertFalse(self.sent(sink, "RECOVERED:" + UNVERIFIED_KEY))

        # 대조: 기한이 지난 ACCEPTED -> 취소 1건 -> 키움에서 취소 확인 -> DONE(0주). 두 번째 감시는 취소를 다시 보내지 않음.
        runner.watch_orders(force=True)
        runner.watch_orders(force=True)
        self.assertEqual(runner.store.order(oid)["state"], "DONE")
        self.assertEqual(self.cancel_count(fake), 1)
        self.assertEqual(runner.broker.db_unverified(), {})
        self.assertIn(CODE, runner.halts(), "HALT must stay until a person clears it")
        self.assertIn(CODE, runner.store.get("halts", {}), "memory HALT not persisted after DB recovery")
        for _ in range(2):
            clock.set(clock() + timedelta(seconds=10))
            hb()
            wd.check_once(now=clock(), ping=False)
        rec = self.sent(sink, "RECOVERED:" + UNVERIFIED_KEY)
        self.assertTrue(rec, [p.get("kind") for p in sink])
        self.assertIn("다시 대조", rec[0]["msg"])
        self.assertIn("계좌 대조는 이 알림으로 확정되지 않음", rec[0]["msg"])
        self.assert_clean_invariants(runner, fake)

    def test_transient_bookkeeping_failure_marks_then_clears_without_alert(self):
        runner, fake, clock, directory, oid = self._accepted()
        sink = []
        wd = self.make_watchdog(directory, clock, running=True, sink=sink)
        hb = self.hb_writer(runner, clock)
        clock.set(clock() + timedelta(seconds=20))
        locked = sqlite3.OperationalError("database is locked")
        with patch.object(runner.store, "update_order", side_effect=locked):
            res = runner.broker.check_accepted_before_cancel(oid, 0)
        self.assertEqual(res[0], WAIT)
        self.assertIn(oid, runner.broker.db_unverified())
        hb()
        self.assertNotIn(UNVERIFIED_KEY, self.kinds(wd.check_once(now=clock(), ping=False)))
        clock.set(clock() + timedelta(seconds=5))
        res = runner.broker.check_accepted_before_cancel(oid, 0)
        self.assertEqual(res[0], WAIT)          # 미체결 대기 (DB 정상)
        self.assertEqual(runner.broker.db_unverified(), {})
        self.assertIsNone(runner.broker.db_block_reason(CODE))
        hb()
        wd.check_once(now=clock(), ping=False)
        self.assertFalse([p for p in sink if UNVERIFIED_KEY in str(p.get("kind"))])


class TestDbAlertFalsePositiveAndClearing(_Item73):
    """DB_UNAVAILABLE: idle 오탐 없음, 경보는 실제 쓰기 성공으로만 해제, 해제 근거 구분, 감시견 재시작 뒤 유지."""

    def _setup(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        sink = []
        wd = self.make_watchdog(directory, clock, running=True, sink=sink)
        return runner, clock, directory, sink, wd

    def _db(self, t0, **kw):
        d = {"write_fail_since": None, "write_fail_count": 0, "read_fail_since": None, "read_fail_count": 0,
             "probe_fail_since": None, "probe_fail_count": 0, "last_error": "OperationalError: database is locked",
             "last_error_at": t0, "last_write_ok_at": None, "write_last_fail_at": None, "read_last_fail_at": None,
             "probe_last_fail_at": None, "last_probe_ok_at": None, "last_read_ok_at": None, "store_busy": False,
             "order_unverified": [], "open_read_fail": None}
        d.update(kw)
        return d

    def test_single_write_failure_then_idle_with_free_lock_does_not_alert(self):
        runner, clock, directory, sink, wd = self._setup()
        t0 = clock().timestamp()
        state = {"db": self._db(t0, write_fail_since=t0, write_fail_count=1, write_last_fail_at=t0,
                                last_probe_ok_at=t0 + 5)}
        hb = self.hb_writer(runner, clock, db=lambda: state["db"])
        clock.set(clock() + timedelta(seconds=70))
        hb()
        rep = wd.check_once(now=clock(), ping=False)
        self.assertNotIn("DB_UNAVAILABLE", self.kinds(rep), "idle after one failure (lock free) alerted")
        # 같은 상황인데 잠금이 풀린 것을 한 번도 확인하지 못했으면(잠금 확인 성공 없음) 이어지는 장애로 본다.
        state["db"] = self._db(t0, write_fail_since=t0, write_fail_count=1, write_last_fail_at=t0)
        hb()
        self.assertIn("DB_UNAVAILABLE", self.kinds(wd.check_once(now=clock(), ping=False)))

    def test_single_read_failure_then_idle_does_not_alert(self):
        runner, clock, directory, sink, wd = self._setup()
        t0 = clock().timestamp()
        db = self._db(t0, read_fail_since=t0, read_fail_count=1, read_last_fail_at=t0)
        hb = self.hb_writer(runner, clock, db=lambda: db)
        clock.set(clock() + timedelta(seconds=70))
        hb()
        self.assertNotIn("DB_UNAVAILABLE", self.kinds(wd.check_once(now=clock(), ping=False)))
        # 이전 형식 heartbeat(마지막 실패 시각 없음)는 이어지는 것으로 본다 (item 72 동작 유지).
        db.pop("read_last_fail_at")
        hb()
        self.assertIn("DB_UNAVAILABLE", self.kinds(wd.check_once(now=clock(), ping=False)))

    def test_active_alert_kept_on_lock_probe_only_cleared_by_real_write_with_evidence(self):
        runner, clock, directory, sink, wd = self._setup()
        t0 = clock().timestamp()
        state = {"db": self._db(t0, write_fail_since=t0, write_fail_count=3, write_last_fail_at=t0)}
        hb = self.hb_writer(runner, clock, db=lambda: state["db"])
        clock.set(clock() + timedelta(seconds=31))
        hb()
        self.assertIn("DB_UNAVAILABLE", self.kinds(wd.check_once(now=clock(), ping=False)))
        self.assertTrue(self.sent(sink, "DB_UNAVAILABLE"))
        # 잠금 해제(잠금 확인 성공)만 관측, 실제 쓰기 없음, 마지막 실패는 오래됨 -> 경보 유지·해제 알림 없음
        state["db"] = dict(state["db"], last_probe_ok_at=t0 + 40)
        for _ in range(4):
            clock.set(clock() + timedelta(seconds=30))
            hb()
            rep = wd.check_once(now=clock(), ping=False)
            self.assertIn("DB_UNAVAILABLE", self.kinds(rep))
        self.assertIn("실제 쓰기 성공은 아직 없음", rep["incidents"][-1]["msg"] if rep["incidents"] else "")
        self.assertFalse(self.sent(sink, "RECOVERED:DB_UNAVAILABLE"))
        # 감시견 재시작: 상태 파일에서 경보를 이어받고 해제하지 않음
        sink2 = []
        wd2 = self.make_watchdog(directory, clock, running=True, sink=sink2)
        clock.set(clock() + timedelta(seconds=10))
        hb()
        rep = wd2.check_once(now=clock(), ping=False)
        self.assertIn("DB_UNAVAILABLE", wd2._state["active"])
        self.assertFalse([p for p in sink2 if str(p.get("kind")).startswith("RECOVERED")])
        # 실제 쓰기 성공 -> 실패 기록 해제 -> 2회 연속 관측 뒤 해제, 근거: 실제 쓰기 성공
        state["db"] = self._db(t0, last_write_ok_at=clock().timestamp(), last_probe_ok_at=clock().timestamp())
        for _ in range(2):
            clock.set(clock() + timedelta(seconds=10))
            hb()
            wd2.check_once(now=clock(), ping=False)
        rec = self.sent(sink2, "RECOVERED:DB_UNAVAILABLE")
        self.assertTrue(rec, [p.get("kind") for p in sink2])
        self.assertIn("실제 DB 쓰기 성공", rec[0]["msg"])
        self.assertIn("계좌 대조는 이 알림으로 확정되지 않음", rec[0]["msg"])

    def test_watchdog_read_lock_recovery_says_no_write_evidence(self):
        runner, clock, directory, sink, wd = self._setup()
        t0 = clock().timestamp()
        hb = self.hb_writer(runner, clock, db=lambda: self._db(t0))
        hb()
        wd.check_once(now=clock(), ping=False)
        with patch.object(wd, "_inspect_db", wraps=wd._inspect_db) as insp:
            def locked(now_dt):
                out = Watchdog._inspect_db(wd, now_dt)
                out["db_locked"] = True
                return out
            insp.side_effect = locked
            for _ in range(4):
                clock.set(clock() + timedelta(seconds=11))
                hb()
                wd.check_once(now=clock(), ping=False)
        self.assertIn("DB_UNAVAILABLE", wd._state["active"])
        for _ in range(2):
            clock.set(clock() + timedelta(seconds=10))
            hb()
            wd.check_once(now=clock(), ping=False)
        rec = self.sent(sink, "RECOVERED:DB_UNAVAILABLE")
        self.assertTrue(rec)
        self.assertIn("근거: 감시견 읽기 정상뿐", rec[0]["msg"])

    def test_watchdog_restart_after_gap_does_not_reuse_stale_read_fail_since(self):
        """item 72 교차 검증의 관찰: 감시견이 읽기 실패 중 멈췄다 한참 뒤 다시 뜨면, 남은 read_fail_since 때문에 첫 짧은 잠금도
        바로 경보했다. 직전 점검이 오래전이면 다시 센다. 단 이미 경보 중이면 다시 세는 동안에도 유지한다."""
        runner, clock, directory, sink, wd = self._setup()
        hb = self.hb_writer(runner, clock, db=lambda: self._db(clock().timestamp()))

        def locked(w):
            orig = Watchdog._inspect_db

            def f(now_dt):
                out = orig(w, now_dt)
                out["db_locked"] = True
                return out
            return patch.object(w, "_inspect_db", side_effect=f)

        hb()
        with locked(wd):
            wd.check_once(now=clock(), ping=False)          # 잠김 관측 시작 (경보 전)
        self.assertIsNotNone(wd._state["db"]["read_fail_since"])
        clock.set(clock() + timedelta(seconds=3600))        # 감시견이 1시간 멈춤
        wd2 = self.make_watchdog(directory, clock, running=True, sink=sink)
        hb()
        with locked(wd2):
            rep = wd2.check_once(now=clock(), ping=False)
        self.assertNotIn("DB_UNAVAILABLE", self.kinds(rep), "stale read_fail_since alerted right after restart")
        with locked(wd2):
            for _ in range(4):
                clock.set(clock() + timedelta(seconds=11))
                hb()
                rep = wd2.check_once(now=clock(), ping=False)
        self.assertIn("DB_UNAVAILABLE", self.kinds(rep))
        # 경보 중 감시견이 다시 멈췄다 뜸: 다시 세는 동안에도 경보 유지, RECOVERED 없음
        clock.set(clock() + timedelta(seconds=3600))
        wd3 = self.make_watchdog(directory, clock, running=True, sink=sink)
        with locked(wd3):
            for _ in range(3):
                clock.set(clock() + timedelta(seconds=10))
                hb()
                rep = wd3.check_once(now=clock(), ping=False)
                self.assertIn("DB_UNAVAILABLE", self.kinds(rep))
        self.assertFalse(self.sent(sink, "RECOVERED:DB_UNAVAILABLE"))

    def test_real_lock_write_failure_then_release_without_writes_heartbeat_write_check(self):
        """실제 다른 프로세스의 쓰기 잠금. 쓰기 실패 1회 뒤 잠금이 풀리고 매매 쓰기가 없어도, heartbeat 의 write_check 가
        실제 쓰기로 실패 기록을 지운다 (busy timeout 을 0.1초로 줄여 빨리 실패시킴)."""
        runner, clock, directory, sink, wd = self._setup()
        locker = HeldDbLocker(os.path.join(directory, "v29.db"))
        self.addCleanup(locker.release)
        locker.acquire()
        raw = runner.store.con._con
        raw.execute("pragma busy_timeout=100")
        try:
            with self.assertRaises(sqlite3.OperationalError):
                runner.store.put("item73_probe", 1)
        finally:
            raw.execute("pragma busy_timeout=%d" % Store.BUSY_TIMEOUT_MS)
        runner.heartbeat_once()           # 잠금 중: probe 실패, write_check 안 함
        snap = runner.store.health.snapshot()
        self.assertIsNotNone(snap["write_fail_since"])
        self.assertIsNotNone(snap["probe_fail_since"])
        self.assertIsNone(runner.store.get("db_write_check"))
        locker.release()
        runner.heartbeat_once()           # 잠금 해제: probe 성공 -> 실제 쓰기 확인
        snap = runner.store.health.snapshot()
        self.assertIsNone(snap["write_fail_since"])
        self.assertIsNotNone(snap["last_write_ok_at"])
        self.assertIsNotNone(runner.store.get("db_write_check"))
        runner.heartbeat_once()           # 실패 기록이 없으면 더 쓰지 않음
        self.assertEqual(runner.store.get("db_write_check"), clock().isoformat(timespec="seconds"))

    def test_trader_restart_drops_unverified_with_restart_notice_not_recovered(self):
        runner, clock, directory, sink, wd = self._setup()
        t0 = clock().timestamp()
        unv = [{"id": 7, "code": CODE, "since": (clock() - timedelta(seconds=60)).isoformat(), "reason": "test"}]
        hb = self.hb_writer(runner, clock, db=lambda: self._db(t0, order_unverified=unv))
        hb()
        self.assertIn(UNVERIFIED_KEY, self.kinds(wd.check_once(now=clock(), ping=False)))
        # 감시견 재시작 뒤에도 유지
        wd = self.make_watchdog(directory, clock, running=True, sink=sink)
        clock.set(clock() + timedelta(seconds=10))
        hb()
        wd.check_once(now=clock(), ping=False)
        self.assertIn(UNVERIFIED_KEY, wd._state["active"])
        # 매매 프로세스 재시작 (새 pid·시작 시각): 메모리 목록이 사라진다 -> 복구 알림이 아니라 재가동 알림에 '해제(복구 아님)'
        payload = runner.heartbeat_payload()
        payload["pid"] = payload["pid"] + 1
        payload["started_at"] = (clock() + timedelta(seconds=11)).isoformat(timespec="seconds")
        hb2 = self.hb_writer(runner, clock, payload=payload, db=lambda: self._db(t0))
        clock.set(clock() + timedelta(seconds=20))
        hb2()
        wd.check_once(now=clock(), ping=False)
        self.assertFalse(self.sent(sink, "RECOVERED:" + UNVERIFIED_KEY))
        restarted = self.sent(sink, "PROCESS_RESTARTED")
        self.assertTrue(restarted)
        self.assertIn(UNVERIFIED_KEY, restarted[-1]["msg"])
        self.assertIn("복구 아님", restarted[-1]["msg"])


WAL_WRITER = r"""
import os, sqlite3, sys
sys.path.insert(0, sys.argv[2])
from v29live.store import Store
s = Store(sys.argv[1])
s.con.execute("pragma wal_autocheckpoint=0")
s.con.execute("pragma wal_checkpoint(TRUNCATE)")      # 여기까지는 본 파일에 반영
oid = s.new_order("475050", "B", 3, 100, "ACCEPTED", "2026-12-13T09:00:00+09:00", "2026-12-13", 540, "mock")
s.update_order(oid, ord_no="0000123", submitted_at="2026-12-13T09:00:01+09:00")
s.put("link:475050", oid)
s.put("item73_latest", "only-in-wal")
os._exit(0)          # 닫지 않고 종료: 체크포인트되지 않은 WAL 이 남는다 (비정상 종료와 같은 디스크 상태)
"""


class TestLegacyCopyWithWal(unittest.TestCase):
    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.orig_dir = os.path.join(self.dir, "service")
        self.work_dir = os.path.join(self.dir, "work")
        os.mkdir(self.orig_dir)
        os.mkdir(self.work_dir)
        self.src = os.path.join(self.orig_dir, "v29.db")
        repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        subprocess.run([sys.executable, "-c", WAL_WRITER, self.src, repo], check=True, timeout=60)

    def listing(self):
        return {n: _sha(os.path.join(self.orig_dir, n)) for n in sorted(os.listdir(self.orig_dir))}

    def test_isolated_db_with_uncheckpointed_wal(self):
        self.assertTrue(os.path.getsize(self.src + "-wal") > 0, "test setup: no WAL frames left")
        before = self.listing()
        # 위험 시연: WAL 을 떼고 원본을 immutable 로 열면 체크포인트되지 않은 최신 행을 놓친다.
        con = sqlite3.connect(LC._uri(self.src, immutable=True), uri=True)
        try:
            self.assertEqual(con.execute("select count(*) from orders").fetchone()[0], 0)
        finally:
            con.close()
        dst = os.path.join(self.work_dir, "v29-work.db")
        info = LC.make_copy(self.src, dst)
        self.assertTrue(info["wal_present"])
        self.assertEqual(self.listing(), before, "original db/-wal/-shm changed or files added")
        self.assertTrue(os.path.exists(self.src + "-wal"), "WAL removed from the original")
        for suffix in ("-wal", "-shm", "-journal"):
            self.assertFalse(os.path.exists(dst + suffix))
        self.assertEqual(os.listdir(self.work_dir), ["v29-work.db"], "staging files left behind")
        rep = LC.report(dst)
        self.assertEqual([r["id"] for r in rep["open_orders"]], [1])
        self.assertEqual(rep["engine_links"], {"475050": 1})
        self.assertEqual(rep["link_halt_mismatches"], [])
        self.assertEqual(rep["exit_code"], LC.EXIT_RECONCILE)
        # 사본 복구: 사본은 새 코드가 그대로 열 수 있고(스키마·행 유지) WAL 에만 있던 값도 들어 있다.
        restored = os.path.join(self.work_dir, "restored.db")
        LC.make_copy(dst, restored)
        s = Store(restored)
        try:
            self.assertEqual(s.get("item73_latest"), "only-in-wal")
            self.assertEqual(s.order(1)["ord_no"], "0000123")
        finally:
            s.close()
        self.assertEqual(self.listing(), before)

    def test_refuses_while_lock_held_and_when_source_changes_during_copy(self):
        lock_path = os.path.join(self.orig_dir, "v29.lock")
        dst = os.path.join(self.work_dir, "v29-work.db")
        with SingleInstance(lock_path):
            with self.assertRaises(LC.RefuseError):
                LC.make_copy(self.src, dst, lock_path=lock_path)
        self.assertFalse(os.path.exists(dst))
        real_copy = LC.shutil.copyfile

        def copy_then_write(a, b):
            out = real_copy(a, b)
            if a.endswith("-wal"):
                with open(a, "ab") as f:        # 복사 중 누가 WAL 에 씀
                    f.write(b"\0" * 16)
            return out

        with patch.object(LC.shutil, "copyfile", side_effect=copy_then_write):
            with self.assertRaises(LC.RefuseError):
                LC.make_copy(self.src, dst, lock_path=lock_path)
        self.assertFalse(os.path.exists(dst), "partial copy left behind")
        self.assertEqual(os.listdir(self.work_dir), [])
        self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", dst, "--lock", lock_path]), 0)

    def test_report_refuses_original_with_wal(self):
        with self.assertRaises(LC.RefuseError):
            LC.report(self.src)
        self.assertEqual(LC.main(["report", "--db", self.src]), LC.EXIT_REFUSE)


class TestLegacyReportStrict(unittest.TestCase):
    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def store_db(self, name="clean.db"):
        p = os.path.join(self.dir, name)
        Store(p).close()
        return p

    def raw(self, p, *sql):
        con = sqlite3.connect(p)
        for q in sql:
            con.execute(q)
        con.commit()
        con.close()
        return p

    def test_clean_db_exit_zero_states_it_is_not_a_safety_check(self):
        p = self.store_db()
        rep = LC.report(p)
        self.assertEqual(rep["exit_code"], LC.EXIT_OK)
        self.assertIn("안전 점검 완료 아님", LC.format_text(rep))
        self.assertEqual(LC.main(["report", "--db", p]), 0)

    def test_missing_required_columns_is_undecidable(self):
        p = self.raw(os.path.join(self.dir, "old.db"),
                     "create table orders (id integer primary key, code text, side text, qty integer, price real,"
                     " state text, ord_no text, created_at text, filled_qty integer)",
                     "create table kv (key text primary key, value text)",
                     "insert into orders(code,side,qty,price,state) values('475050','B',1,100,'DONE')")
        rep = LC.report(p)
        self.assertIn("orders.settled_at", rep["schema_missing"])
        self.assertIn("orders.applied_at", rep["schema_missing"])
        self.assertEqual(rep["open_orders"], [])        # 미정리 주문은 없지만 0 이 아니다
        self.assertEqual(LC.main(["report", "--db", p]), LC.EXIT_UNDECIDABLE)

    def test_missing_kv_table_is_undecidable(self):
        p = self.raw(os.path.join(self.dir, "nokv.db"),
                     "create table orders (id integer primary key, code text, side text, qty integer, price real,"
                     " state text, ord_no text, created_at text, filled_qty integer, settled_at text,"
                     " applied_at text)")
        rep = LC.report(p)
        self.assertEqual(rep["schema_missing"], ["표 kv"])
        self.assertEqual(LC.main(["report", "--db", p]), LC.EXIT_UNDECIDABLE)

    def test_unknown_order_states_are_undecidable(self):
        for bad in ("NOT_FOUND", "WEIRD", None):
            p = self.store_db("state-%s.db" % bad)
            con = sqlite3.connect(p)
            con.execute("insert into orders(code,side,qty,price,state) values('475050','B',1,100,?)", (bad,))
            con.commit()
            con.close()
            rep = LC.report(p)
            self.assertEqual([u["state"] for u in rep["unknown_states"]], [bad])
            self.assertEqual(rep["exit_code"], LC.EXIT_UNDECIDABLE, bad)
            self.assertIn("알 수 없는 주문 상태", LC.format_text(rep))

    def test_malformed_halts_is_undecidable(self):
        p = self.raw(self.store_db("bad-kv.db"), "insert into kv values('halts','not json')")
        self.assertEqual(LC.report(p)["exit_code"], LC.EXIT_UNDECIDABLE)

    def test_halt_without_open_orders_is_not_zero(self):
        p = self.raw(self.store_db("halt.db"), "insert into kv values('halts','{\"475050\": \"test\"}')")
        rep = LC.report(p)
        self.assertEqual(rep["open_orders"], [])
        self.assertEqual(rep["exit_code"], LC.EXIT_RECONCILE)

    def test_link_and_halt_mismatches(self):
        p = self.store_db("links.db")
        s = Store(p)
        a = s.new_order("475050", "B", 1, 100, "ACCEPTED", "2026-12-13T09:00:00", "2026-12-13", 540, "mock")
        b = s.new_order("069500", "B", 1, 100, "HALT", "2026-12-13T09:00:00", "2026-12-13", 540, "mock")
        s.put("link:475050", 999)          # 없는 주문
        s.put("link:069500", a)            # 다른 종목 주문
        s.put("link:000660", "x")          # 형식 오류
        s.close()
        rep = LC.report(p)
        kinds = sorted((m["kind"], m["code"]) for m in rep["link_halt_mismatches"])
        self.assertEqual(kinds, sorted([
            (LC.LINK_MISSING_ORDER, "475050"), (LC.LINK_CODE_MISMATCH, "069500"), (LC.LINK_BAD_VALUE, "000660"),
            (LC.UNLINKED_OPEN, "475050"), (LC.UNLINKED_OPEN, "069500"), (LC.HALT_ORDER_NO_KV, "069500")]))
        self.assertEqual(rep["exit_code"], LC.EXIT_RECONCILE)
        self.assertIn("연결·HALT 불일치", LC.format_text(rep))
        self.assertEqual(b, 2)


class TestMeasureToolPreparation(unittest.TestCase):
    """다음 워커의 운영 크기 측정 준비: 작은 크기·짧은 잠금으로 도구가 돌고, 합성 DB 가 아니면 거부하는지만 본다."""

    def test_synth_measure_copy_time_and_refuse_non_synthetic(self):
        from v29live import measure_db_lock as M
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, "synth.db")
        info = M.synth(db, orders=200, events=500, alerts=50)
        self.assertEqual(info["orders"], 200)
        with self.assertRaises(M.Refuse):
            M.synth(db)
        other = os.path.join(tmp.name, "not-synthetic.db")
        Store(other).close()
        before = _sha(other)
        for fn in (M.measure, M.copy_time):
            with self.assertRaises(M.Refuse):
                fn(other)
        self.assertEqual(M.main(["measure", "--db", other]), 2)
        self.assertEqual(_sha(other), before)
        out = M.measure(db, hold_s=2.0)
        self.assertFalse(out["probe_write"]["result"], out)        # 잠금 중 0.2초 확인은 실패
        self.assertEqual(out["put_prod_busy_timeout"]["result"], "ok", out)   # 2초 잠금은 10초 busy 안에 풀림
        self.assertEqual(out["put_after_release"]["result"], "ok")
        ct = M.copy_time(db)
        self.assertEqual(ct["report_exit_code"], LC.EXIT_OK)
        self.assertEqual(sorted(os.listdir(tmp.name)), sorted(["synth.db", "synth.db.synthetic", "not-synthetic.db",
                                                               "synth.db-wal", "synth.db-shm"]
                                                              if os.path.exists(db + "-wal") else
                                                              ["synth.db", "synth.db.synthetic", "not-synthetic.db"]))


if __name__ == "__main__":
    unittest.main()
