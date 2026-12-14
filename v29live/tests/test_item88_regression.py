"""item 88 실전 전환 전 점검 수정 3건 및 핵심 안전·명세 회귀 오프라인 시험.

검증 범위:
1. kiwoom_client.py:
   - ensure_token() 전송/HTTP/JSON/빈 토큰/만료시각 파싱 오류 -> KiwoomError 변환 및 안전 복구
   - ensure_token() 동시 재발급 중복 방지 (failed_token 비교)
   - query() 마지막 재시도에서의 토큰 오류(8005 등) 재발급 후 1회 재시도 및 재실패 시 무한루프 방지
   - _order() 토큰 발급 실패 시 OrderRejected 변환 (주문 미전송 보장, HALT/SENDING 잔류 없음)
   - Runner 시세 폴링 중 토큰 발급 실패 시 영구 HALT 대신 KiwoomError 카운트 후 복구
2. runner.py:
   - close_day(throttle=True) 미체결 정산 increment_checks=False 및 watch_interval_s 스로틀링
   - close_day() 중 KiwoomError / sqlite3.Error 방어·경고 로그·재시도 예약 (크래시 없음)
   - _poll_one_symbol_quote 연속 오류 paused 기록 및 pause() DB 잠금 시 _unpersisted_pause 메모리 차단,
     경보 로그/알림 발송, 이후 persist_halts() 지연 저장
   - Runner.__init__ 중 alerts 선초기화(None) 및 log() 가드
3. __main__.py & Runner.run_forever():
   - run_forever() 중 tick_quotes 예외 방어·에러 로그/알림·루프 지속 및 정상 종료(clean_shutdown=True)
   - run_forever() 중 치명적 예외 발생 시 clean_shutdown=False 하트비트 기록
   - SIGTERM 수신 시 안전 종료(종료 코드 0, clean_shutdown=True, SingleInstance 락 해제, 시그널 복구)
   - 종료 코드(설정 오류/실전 차단=2, 중복 실행 락=3, 비정상 종료!=0)
4. item 88 핵심 안전·매매 명세 회귀:
   - engine_v29.py 무변경(SHA-256) 및 전략 상수(RATCHET, cutoff=840, ratio=0.19, f_lock=False) 불변
   - 0주 14:00 이후 진입 차단, 개장 7분 쉴드, 데드존(±1% 미매매), T4 5단 래칫·+6% 하드캡
   - 휴장일(전 거래일 봉만 수신) 시 일자 미개시·di=0·오류 0건

모든 시험은 임시 디렉터리·가짜 객체만 사용하며 실전/모의 API 호출이나 주문을 실행하지 않는다.
"""
import contextlib
import hashlib
import io
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from datetime import datetime, timedelta
from unittest.mock import patch

from v29live import __main__ as cli_main
from v29live import config as C
from v29live import engine_v29 as v29
from v29live.broker import DONE, HALT, WAIT
from v29live.kiwoom_client import Client, KiwoomError, OrderRejected
from v29live.lock import SingleInstance
from v29live.runner import KST, Runner
from v29live.trader import LedgerError, Trader, make_cfg

from . import helpers as H
from .fake_kiwoom import FAKE_ACCOUNT, FakeKiwoom

ENGINE_SHA256 = "b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3"  # pragma: allowlist secret


def _bars_for_day(day, count=15, start_m=541, base_px=10000):
    bars = []
    for i in range(count):
        m = start_m + i
        bars.append((day, m, base_px, base_px + 20, base_px - 10, base_px + 5, 1000))
    return bars


class TestKiwoomClientTokenRecovery(unittest.TestCase):
    """kiwoom_client.py 토큰 발급/갱신 오류 처리 및 재시도·안전 복구 회귀 시험."""

    def test_ensure_token_wraps_transport_errors_and_malformed_responses(self):
        cases = [
            ("URLError", lambda: (_ for _ in ()).throw(urllib.error.URLError("dns down"))),
            ("TimeoutError", lambda: (_ for _ in ()).throw(TimeoutError("timed out"))),
            ("ConnectionError", lambda: (_ for _ in ()).throw(ConnectionResetError("reset"))),
            ("OSError", lambda: (_ for _ in ()).throw(OSError("socket fail"))),
            ("ValueError", lambda: (_ for _ in ()).throw(ValueError("bad json"))),
            ("non_dict_list", lambda: (["unexpected"], {})),
            ("non_dict_none", lambda: (None, {})),
            ("empty_token", lambda: ({"return_code": 0, "token": "", "expires_dt": "20991231000000"}, {})),
            ("missing_token", lambda: ({"return_code": 8001, "return_msg": "invalid appkey"}, {})),
        ]
        for name, responder in cases:
            with self.subTest(case=name):
                c = Client("mock", lambda: ("FAKE_KEY", "FAKE_SECRET"),
                           transport=lambda u, b, h, t: responder(),
                           sleep=lambda s: None, call_gap=0)
                with self.assertRaises(KiwoomError) as ctx:
                    c.ensure_token()
                self.assertIn("토큰 발급", str(ctx.exception))
                self.assertIsNone(c.token)
                self.assertEqual(c.token_issues, 0)

    def test_ensure_token_invalid_expiry_falls_back_to_one_hour(self):
        now = [1_750_000_000.0]

        def transport(url, body, headers, timeout):
            return {"return_code": 0, "token": "tok-fallback", "expires_dt": "invalid-dt"}, {}

        c = Client("mock", lambda: ("FAKE_KEY", "FAKE_SECRET"), transport=transport,
                   sleep=lambda s: None, clock=lambda: now[0], call_gap=0, refresh_before=600)
        tok = c.ensure_token()
        self.assertEqual(tok, "tok-fallback")
        self.assertEqual(c.token_exp, now[0] + 3600)
        self.assertEqual(c.token_issues, 1)

        # 만료 600초 전 이전에는 캐시 재사용
        now[0] += 2999
        self.assertEqual(c.ensure_token(), "tok-fallback")
        self.assertEqual(c.token_issues, 1)

        # refresh_before 구간 진입 시 재발급
        now[0] += 1
        self.assertEqual(c.ensure_token(), "tok-fallback")
        self.assertEqual(c.token_issues, 2)

    def test_ensure_token_concurrent_force_refresh_issues_once(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def transport(url, body, headers, timeout):
            calls.append(headers.get("api-id"))
            if len(calls) == 1:
                entered.set()
                release.wait(timeout=2.0)
            return {"return_code": 0, "token": "tok-new", "expires_dt": "20991231000000"}, {}

        c = Client("mock", lambda: ("FAKE_KEY", "FAKE_SECRET"), transport=transport,
                   sleep=lambda s: None, call_gap=0)
        c.token = "tok-old"
        c.token_exp = 9_999_999_999.0

        results = []
        errors = []

        def worker():
            try:
                results.append(c.ensure_token(force=True, failed_token="tok-old"))
            except Exception as e:
                errors.append(e)

        t1 = threading.Thread(target=worker)
        t1.start()
        self.assertTrue(entered.wait(timeout=2.0))
        t2 = threading.Thread(target=worker)
        t2.start()
        # 두 번째 스레드가 _token_lock 대기 상태에 진입할 시간을 잠시 둔 뒤 해제
        threading.Event().wait(0.05)
        release.set()
        t1.join(timeout=2.0)
        t2.join(timeout=2.0)

        self.assertEqual(errors, [])
        self.assertEqual(results, ["tok-new", "tok-new"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(c.token_issues, 1)

    def test_query_retries_once_when_token_error_occurs_on_last_attempt(self):
        seq = []
        token_seq = [0]

        def transport(url, body, headers, timeout):
            api = headers.get("api-id")
            seq.append((api, headers.get("authorization")))
            if api == "au10001":
                token_seq[0] += 1
                return {"return_code": 0, "token": "tok%d" % token_seq[0], "expires_dt": "20991231000000"}, {}
            # retries=3: 처음 2회는 네트워크 타임아웃(i=0->1, i=1->2), 3번째(마지막 i=2)는 토큰 오류 8005
            if len([x for x in seq if x[0] != "au10001"]) <= 2:
                raise TimeoutError("transient timeout")
            if headers.get("authorization") == "Bearer tok1":
                return {"return_code": 8005, "return_msg": "토큰이 유효하지 않습니다"}, {}
            return {"return_code": 0, "100stk_ord_alow_amt": "1000000", "ord_alow_amt": "1000000"}, {"cont-yn": "N"}

        c = Client("mock", lambda: ("FAKE_KEY", "FAKE_SECRET"), transport=transport,
                   sleep=lambda s: None, retries=3, call_gap=0)
        amt = c.orderable_cash()
        self.assertEqual(amt, 1_000_000)
        self.assertEqual(c.token_issues, 2)
        kt_calls = [auth for api, auth in seq if api == "kt00001"]
        self.assertEqual(kt_calls, ["Bearer tok1", "Bearer tok1", "Bearer tok1", "Bearer tok2"])

    def test_query_does_not_loop_if_token_error_persists_after_reissue(self):
        calls = []

        def transport(url, body, headers, timeout):
            api = headers.get("api-id")
            calls.append(api)
            if api == "au10001":
                return {"return_code": 0, "token": "tok%d" % calls.count("au10001"),
                        "expires_dt": "20991231000000"}, {}
            return {"return_code": 8005, "return_msg": "토큰 오류 지속"}, {}

        c = Client("mock", lambda: ("FAKE_KEY", "FAKE_SECRET"), transport=transport,
                   sleep=lambda s: None, retries=3, call_gap=0)
        with self.assertRaises(KiwoomError):
            c.orderable_cash()
        self.assertEqual(calls.count("au10001"), 2)
        self.assertEqual(calls.count("kt00001"), 2)

    def test_query_non_dict_json_raises_kiwoom_error_and_none_headers_safe(self):
        for bad_payload in (["not", "a", "dict"], "plain-text", 12345, None):
            with self.subTest(payload=bad_payload):
                def transport(url, body, headers, timeout, p=bad_payload):
                    if headers.get("api-id") == "au10001":
                        return {"return_code": 0, "token": "tok1", "expires_dt": "20991231000000"}, {}
                    return p, {}

                c = Client("mock", lambda: ("FAKE_KEY", "FAKE_SECRET"), transport=transport,
                           sleep=lambda s: None, retries=2, call_gap=0)
                with self.assertRaises(KiwoomError) as ctx:
                    c.query("kt00001", {"qry_tp": "3"})
                self.assertIn("응답 형식 오류", str(ctx.exception))

        # headers 가 None 이고 return_code == "0" 이어도 (data, {}) 를 안전히 반환한다
        def none_headers_transport(url, body, headers, timeout):
            if headers.get("api-id") == "au10001":
                return {"return_code": 0, "token": "tok1", "expires_dt": "20991231000000"}, {}
            return {"return_code": 0, "100stk_ord_alow_amt": "500000"}, None

        c_ok = Client("mock", lambda: ("FAKE_KEY", "FAKE_SECRET"), transport=none_headers_transport,
                      sleep=lambda s: None, retries=2, call_gap=0)
        data, hdrs = c_ok.query("kt00001", {"qry_tp": "3"})
        self.assertEqual(data["return_code"], 0)
        self.assertEqual(hdrs, {})

    def test_order_token_failure_raises_order_rejected_and_never_sends_or_halts(self):
        sent_apis = []
        fail_token = [False]
        clock = H.Clock(datetime(2025, 6, 2, 9, 8, 3, tzinfo=KST))
        fake = FakeKiwoom({}, clock, label="start")

        def transport(url, body, headers, timeout):
            api = headers.get("api-id")
            if fail_token[0]:
                sent_apis.append(api)
                if api == "au10001":
                    raise urllib.error.URLError("auth server unreachable")
                raise AssertionError("주문 API 가 호출되면 안 됨: %s" % api)
            return fake(url, body, headers, timeout)

        with H.tmpdir() as d:
            cfg = C.load(H.write_cfg(d, mode="mock"))
            client = Client("mock", lambda: ("FAKE_KEY", "FAKE_SECRET"),
                            transport=transport, sleep=lambda s: None,
                            clock=lambda: clock().timestamp(), call_gap=0)
            r = Runner(cfg, client=client, now=clock, sleep=lambda s: None)
            try:
                r.start()
                # 1) 토큰 만료 후 limit_order 직접 호출 시 OrderRejected 변환 & 주문 API 미호출
                client.token = None
                client.token_exp = 0.0
                fail_token[0] = True

                with self.assertRaises(OrderRejected) as ctx:
                    client.limit_order("B", "475050", 1, 10000)
                self.assertIn("토큰 발급 실패", str(ctx.exception))
                self.assertEqual(sent_apis, ["au10001"])

                # 2) Broker.prepare() 이후 send(oid) 직전에 토큰 만료 + 발급 실패 시 REJECTED, HALT/SENDING 잔류 없음
                fail_token[0] = False
                oid, why = r.broker.prepare("475050", ("B", 10000, 1, "ENTRY", 0.0), "2025-06-02", 548,
                                            datetime(2025, 6, 2, 9, 8, tzinfo=KST), 0, None)
                self.assertIsNone(why)
                client.token = None
                client.token_exp = 0.0
                fail_token[0] = True
                state = r.broker.send(oid)
                self.assertEqual(state, "REJECTED")
                self.assertEqual(r.store.order(oid)["state"], "REJECTED")
                self.assertEqual(r.halts(), {})
            finally:
                r.stop()
                r.store.close()

    def test_runner_poll_recovers_after_token_outage_without_halt(self):
        day = "2025-06-02"
        bars = {"475050": _bars_for_day(day, count=10, start_m=541)}
        clock = H.Clock(datetime(2025, 6, 2, 9, 8, 5, tzinfo=KST))
        fake = FakeKiwoom(bars, clock, label="start")
        fail_token = [False]

        def flaky_transport(url, body, headers, timeout):
            if headers.get("api-id") == "au10001" and fail_token[0]:
                raise TimeoutError("token timeout")
            return fake(url, body, headers, timeout)

        with H.tmpdir() as d:
            cfg = C.load(H.write_cfg(d, mode="mock"))
            client = Client("mock", lambda: ("FAKE_KEY", "FAKE_SECRET"),
                            transport=flaky_transport, sleep=lambda s: None,
                            clock=lambda: clock().timestamp(), call_gap=0)
            r = Runner(cfg, client=client, now=clock, sleep=lambda s: None)
            try:
                r.start()
                # 시작 대조 통과 후 토큰 만료 + 장애 주입
                client.token = None
                client.token_exp = 0.0
                fail_token[0] = True

                r.tick_quotes(now=clock())
                self.assertEqual(r.errors, 1)
                self.assertEqual(r.halts(), {})  # KiwoomError 이므로 영구 HALT 안 함

                # 복구 후 다음 분 폴링 시 정상 처리 및 오류 카운트 초기화
                fail_token[0] = False
                clock.set(datetime(2025, 6, 2, 9, 9, 5, tzinfo=KST))
                r.tick_quotes(now=clock())
                self.assertEqual(r.errors, 0)
                self.assertEqual(r.halts(), {})
                self.assertGreater(fake.tokens, 0)
            finally:
                r.stop()
                r.store.close()


class TestRunnerCloseDayAndDbErrorDefense(unittest.TestCase):
    """runner.py close_day 스로틀링 및 DB 오류 시 방어·알림 처리 회귀 시험."""

    def test_init_initializes_alerts_before_telegram_and_guards_log(self):
        with H.tmpdir() as d:
            cfg = C.load(H.write_cfg(d, mode="dryrun"))
            r = Runner(cfg, sleep=lambda s: None)
            try:
                saved_alerts = r.alerts
                r.alerts = None
                # alerts 가 None 인 초기 구간에서도 log("error", notify=True) 가 AttributeError 없이 통과
                r.log("error", "init-early error", notify=True)
                r.alerts = saved_alerts
            finally:
                r.stop()
                r.store.close()

    def test_close_day_throttles_pending_and_does_not_increment_checks(self):
        day = "2025-06-02"
        bars = {"475050": _bars_for_day(day, count=10, start_m=541)}
        with H.tmpdir() as d:
            r, fake, clock = H.make(d, bars, mode="mock", risk={"daily_loss_limit_pct": 100.0, "watch_interval_s": 15})
            try:
                r.start()
                t = r.traders["475050"]
                t.begin_day(day, (540, 930))
                t.decide((548, 10000, 10020, 9990, 10000, 1000))
                self.assertIsNotNone(t.e.pending)

                end_dt = datetime(2025, 6, 2, 15, 45, 0, tzinfo=KST)
                clock.set(end_dt)
                oid, why = r.broker.prepare("475050", t.e.pending, day, 548, end_dt, 0, None)
                self.assertIsNone(why)
                r.save("475050", oid)

                settle_calls = []
                orig_settle = r.broker.settle

                def spy_settle(order_id, own_qty, increment_checks=True, snapshot=None):
                    settle_calls.append(increment_checks)
                    return WAIT, "아직 미체결"

                with patch.object(r.broker, "settle", side_effect=spy_settle):
                    # 1차 장 마감 시도 -> settle(increment_checks=False) 1회 호출
                    r.tick_quotes(now=clock())
                    self.assertEqual(settle_calls, [False])
                    self.assertTrue(t.day_open)
                    self.assertEqual(r.store.order(oid)["checks"], 0)

                    # 1초~14초 동안 매초 호출해도 스로틀로 settle 추가 호출 0회
                    for sec in (1, 5, 10, 14):
                        clock.set(end_dt + timedelta(seconds=sec))
                        r.tick_quotes(now=clock())
                    self.assertEqual(len(settle_calls), 1)
                    self.assertEqual(r.store.order(oid)["checks"], 0)

                    # 15초 경과 -> 재시도 1회
                    clock.set(end_dt + timedelta(seconds=15))
                    r.tick_quotes(now=clock())
                    self.assertEqual(settle_calls, [False, False])

                # throttle=False 는 간격과 무관하게 즉시 정산하고 DONE 이면 장 마감 완료
                with patch.object(r.broker, "settle", return_value=(DONE, 0, 0.0)) as mock_done:
                    r.close_day(day, throttle=False)
                    mock_done.assert_called_once()
                    self.assertEqual(mock_done.call_args.kwargs.get("increment_checks"), False)
                self.assertFalse(t.day_open)
                self.assertIsNone(t.e.pending)
                self.assertNotIn("475050", r._close_retry_at)
                self.assertEqual(r.halts(), {})
            finally:
                r.stop()
                r.store.close()

    def test_close_day_handles_kiwoom_error_and_sqlite_errors_safely(self):
        day = "2025-06-02"
        bars = {"475050": _bars_for_day(day, count=10, start_m=541)}
        with H.tmpdir() as d:
            r, fake, clock = H.make(d, bars, mode="mock", risk={"daily_loss_limit_pct": 100.0, "watch_interval_s": 15})
            try:
                r.start()
                t = r.traders["475050"]
                t.begin_day(day, (540, 930))
                t.decide((548, 10000, 10020, 9990, 10000, 1000))
                clock.set(datetime(2025, 6, 2, 15, 46, 0, tzinfo=KST))
                oid, _ = r.broker.prepare("475050", t.e.pending, day, 548, clock(), 0, None)
                r.save("475050", oid)

                # 1) KiwoomError 발생 시 크래시 없이 경고 기록 + 스로틀 예약
                with patch.object(r.broker, "settle", side_effect=KiwoomError("api down")):
                    r.close_day(day, throttle=True)
                self.assertTrue(t.day_open)
                self.assertIn("475050", r._close_retry_at)
                events = r.store.con.execute("select kind, msg from events order by id desc limit 1").fetchall()
                self.assertEqual(events[0][0], "warning")
                self.assertIn("장 마감 주문 정리 조회 실패", events[0][1])

                # 2) 주문 정리 중 sqlite3.Error 발생 시 크래시 없이 경고 + 스로틀 예약
                clock.set(clock() + timedelta(seconds=16))
                with patch.object(r, "link", side_effect=sqlite3.OperationalError("database is locked")):
                    r.close_day(day, throttle=True)
                self.assertTrue(t.day_open)
                events = r.store.con.execute("select kind, msg from events order by id desc limit 1").fetchall()
                self.assertEqual(events[0][0], "warning")
                self.assertIn("장 마감 주문 정리 DB 오류", events[0][1])

                # 3) save(code, None) 중 sqlite3.Error 발생 시 크래시 없이 경고 기록
                t.e.pending = None
                with patch.object(r, "save", side_effect=sqlite3.OperationalError("database is locked")):
                    r.close_day(day, throttle=False)
                events = r.store.con.execute("select kind, msg from events order by id desc limit 1").fetchall()
                self.assertEqual(events[0][0], "warning")
                self.assertIn("장 마감 상태 저장 DB 오류", events[0][1])
            finally:
                r.stop()
                r.store.close()

    def test_close_day_save_error_rolls_back_end_day_throttles_notifies_and_recovers(self):
        day = "2025-06-02"
        bars = {"475050": _bars_for_day(day, count=10, start_m=541)}
        fallback_sent = []
        clock = H.Clock(datetime(2025, 6, 2, 15, 45, 0, tzinfo=KST))
        with H.tmpdir() as d:
            cfg = C.load(H.write_cfg(d, mode="mock",
                                     risk={"daily_loss_limit_pct": 100.0, "watch_interval_s": 15,
                                           "alert_fallback_webhook": "http://127.0.0.1:9/unused"}))
            fake = FakeKiwoom(bars, clock, label="start")
            client = Client("mock", lambda: ("FAKE_KEY", "FAKE_SECRET"), transport=fake,
                            sleep=lambda s: None, clock=lambda: clock().timestamp(), call_gap=0)
            r = Runner(cfg, client=client, now=clock, sleep=lambda s: None,
                       fallback_transport=lambda url, payload: fallback_sent.append(payload))
            try:
                r.start()
                t = r.traders["475050"]
                t.begin_day(day, (540, 930))
                t.last = 10050
                t.e.slot = {"key": (10, 10000.0), "armed": True, "peak": 10150.0, "floor": 10115.0}
                prev_curve_len = len(t.e.curve)

                save_attempts = [0]
                orig_save = r.save

                def flaky_save(code, oid="keep"):
                    save_attempts[0] += 1
                    if save_attempts[0] == 1:
                        raise sqlite3.OperationalError("database is locked")
                    return orig_save(code, oid)

                with patch.object(r, "save", side_effect=flaky_save):
                    # 1) 첫 close_day 저장 실패 -> end_day 롤백, 스로틀 예약, notify=True 알림 적재
                    r.close_day(day, throttle=True)
                    self.assertEqual(save_attempts[0], 1)
                    self.assertTrue(t.day_open)
                    self.assertEqual(len(t.e.curve), prev_curve_len)
                    self.assertIsNotNone(t.e.slot)
                    self.assertIn(("475050", "save"), r._close_retry_at)
                    r.alerts.flush(now=clock())
                    self.assertTrue(any("장 마감 상태 저장 DB 오류" in p.get("msg", "") for p in fallback_sent))

                    # 2) watch_interval_s 이내 재호출 -> 스로틀로 save 재호출 없음
                    clock.set(clock() + timedelta(seconds=10))
                    r.close_day(day, throttle=True)
                    self.assertEqual(save_attempts[0], 1)

                    # 3) 15초 경과 후 재호출 -> save 성공, day_open=False, curve 1회만 기록, 스로틀 키 정리
                    clock.set(clock() + timedelta(seconds=5))
                    r.close_day(day, throttle=True)
                    self.assertEqual(save_attempts[0], 2)
                    self.assertFalse(t.day_open)
                    self.assertIsNone(t.e.slot)
                    self.assertEqual(len(t.e.curve), prev_curve_len + 1)
                    self.assertNotIn("475050", r._close_retry_at)
                    self.assertNotIn(("475050", "save"), r._close_retry_at)
            finally:
                r.stop()
                r.store.close()

    def test_close_day_ledger_error_halts_symbol_safely(self):
        day = "2025-06-02"
        bars = {"475050": _bars_for_day(day, count=10, start_m=541)}
        with H.tmpdir() as d:
            r, fake, clock = H.make(d, bars, mode="mock", risk={"daily_loss_limit_pct": 100.0, "watch_interval_s": 15})
            try:
                r.start()
                t = r.traders["475050"]
                t.begin_day(day, (540, 930))
                t.decide((548, 10000, 10020, 9990, 10000, 1000))
                clock.set(datetime(2025, 6, 2, 15, 46, 0, tzinfo=KST))
                oid, _ = r.broker.prepare("475050", t.e.pending, day, 548, clock(), 0, None)
                r.save("475050", oid)

                with patch.object(r.broker, "settle", return_value=(DONE, 1, 10000.0)), \
                     patch.object(r, "apply_order_result", side_effect=LedgerError("체결 수량 불일치")):
                    r.close_day(day, throttle=True)

                self.assertIn("475050", r.halts())
                self.assertIn("원장 오류: 체결 수량 불일치", r.halts()["475050"])
                self.assertTrue(t.day_open)
                self.assertEqual(len(t.e.curve), 0)
            finally:
                r.stop()
                r.store.close()

    def test_consecutive_api_errors_db_lock_keeps_memory_pause_alerts_and_flushes(self):
        day = "2025-06-02"
        bars = {"475050": _bars_for_day(day, count=10, start_m=541)}
        clock = H.Clock(datetime(2025, 6, 2, 9, 10, 5, tzinfo=KST))
        fallback_sent = []

        with H.tmpdir() as d:
            path = H.write_cfg(d, mode="mock", risk={"daily_loss_limit_pct": 100.0, "max_consecutive_errors": 2,
                                                      "alert_fallback_webhook": "http://127.0.0.1:9/unused"})
            cfg = C.load(path)
            client = Client("mock", lambda: ("FAKE_KEY", "FAKE_SECRET"),
                            transport=lambda u, b, h, t: (_ for _ in ()).throw(TimeoutError("network down")),
                            sleep=lambda s: None, clock=lambda: clock().timestamp(), call_gap=0)
            r = Runner(cfg, client=client, now=clock, sleep=lambda s: None,
                       fallback_transport=lambda url, payload: fallback_sent.append(payload))
            try:
                r.start()
                orig_put = r.store.put

                def locked_put(k, v):
                    if k == "paused":
                        raise sqlite3.OperationalError("database is locked")
                    return orig_put(k, v)

                with patch.object(r.store, "put", side_effect=locked_put):
                    r._poll_one_symbol_quote("475050", day, clock())
                    self.assertTrue(r.trading_on())
                    clock.set(clock() + timedelta(minutes=1))
                    r._poll_one_symbol_quote("475050", day, clock())

                # DB 쓰기가 잠겨도 메모리 폴백으로 매매 정지 및 주문 차단 유지 + 오류 알림 발송
                self.assertFalse(r.trading_on())
                self.assertIn("매매 OFF", r.status_line())
                self.assertIn("새 주문 멈춤 상태", r.block_reason("475050", True))
                self.assertIsNone(r.store.get("paused"))
                r.alerts.flush(now=clock())
                self.assertTrue(any("API 오류 2회 연속" in p.get("msg", "") for p in fallback_sent))

                # DB 잠금 해제 후 persist_halts() 가 지연 기록 완료
                self.assertEqual(r.persist_halts(), 0)
                self.assertIn("API 오류 2회 연속", r.store.get("paused"))
                self.assertIsNone(r._unpersisted_pause)
                self.assertFalse(r.trading_on())
            finally:
                r.stop()
                r.store.close()

    def test_pause_while_db_locked_falls_back_to_memory_and_flushes(self):
        with H.tmpdir() as d:
            r, _, _ = H.make(d, {}, mode="dryrun")
            try:
                r.start()
                with patch.object(r.store, "put", side_effect=sqlite3.OperationalError("database is locked")):
                    r.pause("operator")
                self.assertFalse(r.trading_on())
                self.assertEqual(r._unpersisted_pause, "operator")
                self.assertEqual(r.persist_halts(), 0)
                self.assertEqual(r.store.get("paused"), "operator")
                self.assertIsNone(r._unpersisted_pause)
            finally:
                r.stop()
                r.store.close()


class TestMainRunForeverAndSigterm(unittest.TestCase):
    """__main__.py 및 Runner.run_forever() 크래시 감지·종료 코드·SIGTERM 안전 종료 회귀 시험."""

    def test_run_forever_survives_tick_exception_logs_error_and_stops_cleanly(self):
        with H.tmpdir() as d:
            fallback_sent = []
            cfg = C.load(H.write_cfg(d, mode="dryrun",
                                     risk={"daily_loss_limit_pct": 100.0,
                                           "alert_fallback_webhook": "http://127.0.0.1:9/unused"}))
            clock = H.Clock(datetime(2025, 6, 2, 18, 0, 0, tzinfo=KST))
            ticks = [0]

            def step_sleep(_s):
                clock.set(clock() + timedelta(seconds=1))
                if ticks[0] >= 2:
                    r.alerts.flush(now=clock())
                    r.request_stop()

            r = Runner(cfg, now=clock, sleep=step_sleep,
                       fallback_transport=lambda url, payload: fallback_sent.append(payload))

            def flaky_tick(nonblocking_multi=True):
                ticks[0] += 1
                if ticks[0] == 1:
                    raise RuntimeError("transient loop boom")
                return 0

            try:
                with patch.object(r, "tick_quotes", side_effect=flaky_tick):
                    r.run_forever()
                self.assertEqual(ticks[0], 2)
                with open(C.resolve_heartbeat_path(cfg), encoding="utf-8") as f:
                    hb = json.load(f)
                self.assertTrue(hb["clean_shutdown"])
                events = r.store.con.execute("select kind, msg from events where kind='error'").fetchall()
                self.assertTrue(any("메인 시세 루프 오류" in msg for _, msg in events))
                alerts = r.store.con.execute("select msg from alerts").fetchall()
                self.assertTrue(any("메인 시세 루프 오류" in msg for (msg,) in alerts))
                self.assertTrue(any("메인 시세 루프 오류" in p.get("msg", "") for p in fallback_sent))
            finally:
                r.store.close()

    def test_run_forever_marks_unclean_shutdown_on_fatal_error(self):
        with H.tmpdir() as d:
            cfg = C.load(H.write_cfg(d, mode="dryrun"))
            r = Runner(cfg, sleep=lambda s: None)
            try:
                with patch.object(r, "start", side_effect=RuntimeError("fatal init failure")):
                    with self.assertRaises(RuntimeError):
                        r.run_forever()
                with open(C.resolve_heartbeat_path(cfg), encoding="utf-8") as f:
                    hb = json.load(f)
                self.assertFalse(hb["clean_shutdown"])
            finally:
                r.store.close()

    def test_run_forever_keyboard_interrupt_stops_cleanly(self):
        with H.tmpdir() as d:
            cfg = C.load(H.write_cfg(d, mode="dryrun"))
            r = Runner(cfg, sleep=lambda s: None)
            try:
                with patch.object(r, "tick_quotes", side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        r.run_forever()
                with open(C.resolve_heartbeat_path(cfg), encoding="utf-8") as f:
                    hb = json.load(f)
                self.assertTrue(hb["clean_shutdown"])
            finally:
                r.store.close()

    def test_early_request_stop_during_start_or_before_start_background_is_preserved(self):
        with H.tmpdir() as d:
            cfg = C.load(H.write_cfg(d, mode="dryrun"))
            r = Runner(cfg, sleep=lambda s: None)
            try:
                orig_start = r.start

                def start_then_sigterm():
                    orig_start()
                    r.request_stop()

                tick_called = [0]
                with patch.object(r, "start", side_effect=start_then_sigterm), \
                     patch.object(r, "tick_quotes", side_effect=lambda **kw: tick_called.__setitem__(0, tick_called[0] + 1)):
                    r.run_forever()

                self.assertTrue(r._stop_requested)
                self.assertTrue(r._stop_event.is_set())
                self.assertEqual(tick_called[0], 0)
                self.assertIsNone(r._hb_thread)
                self.assertIsNone(r._tg_thread)
                with open(C.resolve_heartbeat_path(cfg), encoding="utf-8") as f:
                    hb = json.load(f)
                self.assertTrue(hb["clean_shutdown"])

                # start_background() 단독 호출도 _stop_requested=True 이면 _stop_event 를 지우지 않고 즉시 반환
                r.start_background(start_telegram=True, start_quotes=True)
                self.assertTrue(r._stop_event.is_set())
                self.assertIsNone(r._hb_thread)
                self.assertIsNone(r._tg_thread)
                self.assertIsNone(r._quote_thread)
            finally:
                r.store.close()

    def test_main_sigterm_handler_exits_zero_restores_handler_and_releases_lock(self):
        if not hasattr(signal, "SIGTERM"):
            self.skipTest("SIGTERM not supported")
        import logging
        with H.tmpdir() as d:
            cfg_path = H.write_cfg(d, mode="dryrun")
            cfg = C.load(cfg_path)
            marker_handler = lambda _s, _f: None
            prev = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGTERM, marker_handler)
            try:
                def fake_run_forever(self_runner):
                    os.kill(os.getpid(), signal.SIGTERM)
                    self_runner._stop_event.wait(timeout=2.0)
                    self_runner.write_heartbeat(clean_shutdown=True)
                    self_runner.store.close()

                with patch("logging.basicConfig"), patch("v29live.runner.Runner.run_forever", fake_run_forever):
                    rc = cli_main.main(["--config", cfg_path])
                self.assertEqual(rc, 0)
                self.assertIs(signal.getsignal(signal.SIGTERM), marker_handler)
                with open(C.resolve_heartbeat_path(cfg), encoding="utf-8") as f:
                    hb = json.load(f)
                self.assertTrue(hb["clean_shutdown"])
                # 락이 해제되어 재획득 가능해야 한다
                lk = SingleInstance(cfg["lock_path"]).acquire()
                lk.release()
            finally:
                signal.signal(signal.SIGTERM, prev)

    def test_subprocess_sigterm_clean_shutdown_and_lock_release(self):
        if not hasattr(signal, "SIGTERM"):
            self.skipTest("SIGTERM not supported")
        with H.tmpdir() as d:
            cfg_path = H.write_cfg(
                d,
                mode="dryrun",
                market={"start": "23:58", "end": "23:59"},
                kiwoom={"appkey_file": "", "secretkey_file": "", "call_gap_s": 0},
            )
            cfg = C.load(cfg_path)
            hb_path = C.resolve_heartbeat_path(cfg)
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            proc = subprocess.Popen(
                [sys.executable, "-X", "utf8", "-m", "v29live", "--config", cfg_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            try:
                deadline = threading.Event()
                ready = False
                for _ in range(200):
                    if os.path.exists(hb_path):
                        try:
                            with open(hb_path, encoding="utf-8") as f:
                                hb0 = json.load(f)
                            if hb0.get("phase") == "running" and int(hb0.get("seq") or 0) >= 1:
                                ready = True
                                break
                        except (OSError, ValueError):
                            pass
                    if proc.poll() is not None:
                        break
                    deadline.wait(0.05)
                self.assertIsNone(proc.poll(), "서브프로세스가 조기 종료됨")
                self.assertTrue(ready, "heartbeat running(seq>=1) 상태에 도달하지 못함")

                proc.terminate()
                out, err = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 0, f"stderr={err}")
                with open(hb_path, encoding="utf-8") as f:
                    hb = json.load(f)
                self.assertTrue(hb["clean_shutdown"])
                lk = SingleInstance(cfg["lock_path"]).acquire()
                lk.release()
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)

    def test_subprocess_fatal_crash_exits_nonzero_and_marks_unclean_shutdown(self):
        with H.tmpdir() as d:
            cfg_path = H.write_cfg(
                d,
                mode="dryrun",
                market={"start": "23:58", "end": "23:59"},
                kiwoom={"appkey_file": "", "secretkey_file": "", "call_gap_s": 0},
            )
            cfg = C.load(cfg_path)
            hb_path = C.resolve_heartbeat_path(cfg)
            script = (
                "import sys\n"
                "from unittest.mock import patch\n"
                "from v29live.__main__ import main\n"
                "with patch('v29live.runner.Runner.start', side_effect=RuntimeError('boom')):\n"
                "    sys.exit(main(['--config', sys.argv[1]]))\n"
            )
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            res = subprocess.run(
                [sys.executable, "-X", "utf8", "-c", script, cfg_path],
                capture_output=True,
                text=True,
                env=env,
                timeout=15,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("RuntimeError: boom", res.stderr)
            with open(hb_path, encoding="utf-8") as f:
                hb = json.load(f)
            self.assertFalse(hb["clean_shutdown"])
            lk = SingleInstance(cfg["lock_path"]).acquire()
            lk.release()

    def test_main_exit_codes_for_config_real_blocker_and_lock(self):
        with H.tmpdir() as d:
            err_buf = io.StringIO()
            # 1) 설정 파일 없음 -> 종료 코드 2
            with contextlib.redirect_stderr(err_buf):
                self.assertEqual(cli_main.main(["--config", os.path.join(d, "missing.json")]), 2)

            # 2) mode=real 에서 alert_fallback_webhook 누락 -> 시작 거부 종료 코드 2
            real_cfg = H.write_cfg(d, mode="real", real_confirm="REAL-ORDERS-ON",
                                   risk={"daily_loss_limit_pct": 100.0, "alert_fallback_webhook": ""})
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                self.assertEqual(cli_main.main(["--config", real_cfg]), 2)
            self.assertIn("시작 거부", err_buf.getvalue())

            # 3) 이미 락 점유 중 -> 종료 코드 3
            dry_cfg_path = H.write_cfg(d, mode="dryrun")
            dry_cfg = C.load(dry_cfg_path)
            lk = SingleInstance(dry_cfg["lock_path"]).acquire()
            try:
                err_buf = io.StringIO()
                with contextlib.redirect_stderr(err_buf):
                    self.assertEqual(cli_main.main(["--config", dry_cfg_path]), 3)
            finally:
                lk.release()


class TestItem88CoreSpecAndHolidayRegressions(unittest.TestCase):
    """item 88 점검 범위 핵심 매매 명세·안전 경계 회귀 단언."""

    def test_strategy_constants_and_engine_hash_unchanged(self):
        engine_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine_v29.py")
        with open(engine_path, "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), ENGINE_SHA256)
        self.assertEqual(v29.RATCHET, ((1.35, 1.15), (2.00, 1.65), (3.00, 2.60), (4.00, 3.55), (5.00, 4.50)))
        cfg = make_cfg({"code": "475050", "seed": 1_000_000, "etf": True, "core_ratio": 0.19})
        self.assertEqual((cfg.cutoff, cfg.ratio, cfg.step2x, cfg.cash_use, cfg.f_lock), (840, 0.19, True, True, False))

    def test_opening_shield_deadzone_and_zero_share_cutoff(self):
        # 1) 개장 7분 쉴드 (09:00~09:06 차단, 09:07 첫 매수 허용)
        t = Trader(make_cfg({"code": "475050", "seed": 10_000_000, "etf": True, "core_ratio": 0.19}))
        t.begin_day("2025-06-02", (540, 930))
        for m in (541, 546):
            self.assertIsNone(t.decide((m, 10000, 10020, 9990, 10010, 1000)))
        self.assertIsNotNone(t.decide((547, 10000, 10020, 9990, 10010, 1000)))

        # 2) 0주 상태에서 14:00(840) 이후 ENTRY 차단, 13:59(839)는 허용
        t_late = Trader(make_cfg({"code": "475050", "seed": 10_000_000, "etf": True, "core_ratio": 0.19}))
        t_late.begin_day("2025-06-02", (540, 930))
        self.assertIsNone(t_late.decide((840, 10000, 10020, 9990, 10010, 1000)))
        self.assertIsNone(t_late.decide((850, 10000, 10020, 9990, 10010, 1000)))

        t_before = Trader(make_cfg({"code": "475050", "seed": 10_000_000, "etf": True, "core_ratio": 0.19}))
        t_before.begin_day("2025-06-02", (540, 930))
        pend = t_before.decide((839, 10000, 10020, 9990, 10010, 1000))
        self.assertIsNotNone(pend)
        self.assertEqual(pend[3], "ENTRY")

        # 3) 데드존(±1.00% 내부)에서는 1층 보유 시 추매·매도가 모두 미발동
        t_dead = Trader(make_cfg({"code": "475050", "seed": 10_000_000, "etf": True, "core_ratio": 0.19}))
        t_dead.begin_day("2025-06-02", (540, 930))
        t_dead.decide((547, 10000, 10020, 9990, 10000, 1000))
        t_dead.apply_result(548, 100, 10000)
        # +0.90% / -0.90% 구간: 매수·매도 없음
        self.assertIsNone(t_dead.decide((548, 10000, 10090, 10000, 10080, 1000)))
        self.assertIsNone(t_dead.decide((555, 10000, 10020, 9910, 9910, 1000)))

    def test_t4_ratchet_and_cap6_sell_paths(self):
        # T4 5단 래칫 (예: +2.00% 이상 달성 후 floor=+1.65% 이하로 되돌리면 RATCHET 매도)
        t = Trader(make_cfg({"code": "475050", "seed": 10_000_000, "etf": True, "core_ratio": 0.19}))
        t.begin_day("2025-06-02", (540, 930))
        t.decide((547, 10000, 10020, 9990, 10000, 1000))
        t.apply_result(548, 100, 10000)
        # +1.00%(10100) 점화 (무밑꼬리 양봉 유지: o==l)
        self.assertIsNone(t.decide((548, 10100, 10220, 10100, 10210, 1000)))
        self.assertIsNotNone(t.e.slot)
        self.assertEqual(round(t.e.slot["floor"], 2), 10165.0)
        # floor(+1.65% = 10165) 아래(10150)로 하락 -> RATCHET 매도
        sell_r = t.decide((549, 10180, 10200, 10140, 10150, 1000))
        self.assertIsNotNone(sell_r)
        self.assertEqual((sell_r[0], sell_r[3]), ("S", "RATCHET"))

        # +6.00% 도달 시 CAP6 하드캡 즉시 매도
        t2 = Trader(make_cfg({"code": "475050", "seed": 10_000_000, "etf": True, "core_ratio": 0.19}))
        t2.begin_day("2025-06-02", (540, 930))
        t2.decide((547, 10000, 10020, 9990, 10000, 1000))
        t2.apply_result(548, 100, 10000)
        sell_cap = t2.decide((548, 10100, 10600, 10100, 10600, 1000))
        self.assertIsNotNone(sell_cap)
        self.assertEqual((sell_cap[0], sell_cap[3]), ("S", "CAP6"))

    def test_holiday_ignores_previous_day_bars_without_polluting_state(self):
        prev_day = "2025-06-05"
        holiday = "2025-06-06"  # 현충일(휴장일)
        bars = {"475050": _bars_for_day(prev_day, count=10, start_m=541)}
        clock = H.Clock(datetime(2025, 6, 6, 9, 15, 5, tzinfo=KST))

        class HolidayFakeKiwoom(FakeKiwoom):
            def api_ka10080(self, body):
                # 휴장일에는 전 거래일 봉만 내려온다
                rows = []
                for day, m, o, h, l, c, v in self.bars.get(body["stk_cd"], []):
                    mm = m - 1 if self.label == "start" else m
                    ts = day.replace("-", "") + "%02d%02d00" % divmod(mm, 60)
                    rows.append(dict(cntr_tm=ts, open_pric="+%d" % o, high_pric="+%d" % h, low_pric="-%d" % l,
                                     cur_prc="+%d" % c, trde_qty=str(int(v))))
                rows.reverse()
                return self.ok(stk_min_pole_chart_qry=rows)

        with H.tmpdir() as d:
            fake = HolidayFakeKiwoom(bars, clock, label="start")
            r, _, _ = H.make(d, bars, mode="mock", start=clock(), fake=fake)
            try:
                r.start()
                n = r.tick_quotes(now=clock())
                self.assertEqual(n, 0)
                t = r.traders["475050"]
                self.assertFalse(t.day_open)
                self.assertEqual(t.e.di, -1)
                self.assertEqual(t.e.curve, [])
                self.assertEqual(r.errors, 0)
                self.assertEqual(r.halts(), {})
            finally:
                r.stop()
                r.store.close()


if __name__ == "__main__":
    unittest.main()
