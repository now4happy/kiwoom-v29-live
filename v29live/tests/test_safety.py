"""안전장치 시험 (가짜 키움 서버만 사용, 네트워크·키 파일 없음)."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from v29live import config as C
from v29live import engine_v29 as v29
from v29live.kiwoom_client import Client, KiwoomError
from v29live.lock import AlreadyRunning, SingleInstance
from v29live.runner import KST
from v29live.trader import LedgerError, Trader, make_cfg

from . import helpers as H
from .fake_kiwoom import synth_csv

DAYS = ["2025-06-02", "2025-06-04", "2025-06-05"]


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        p = synth_csv(os.path.join(self.td.name, "s.csv"), DAYS, seed=2, drift=-0.0002)
        self.csv = p
        self.bars, self.days = H.fake_bars(p)
        self.d = os.path.join(self.td.name, "run")
        os.makedirs(self.d)

    def tearDown(self):
        for r in getattr(self, "_runners", []):
            r.store.close()
        self.td.cleanup()

    def runner(self, **kw):
        r, fake, clock = H.make(self.d, self.bars, **kw)
        self.__dict__.setdefault("_runners", []).append(r)
        return r, fake, clock

    def ref(self):
        return v29.run(self.csv, v29.Cfg("475050", 60_000_000, True, "KOSPI", ratio=0.19, f_lock=False), "2025-12-31")


class Orders(Base):
    def test_partial_fill_recorded_exactly(self):
        r, fake, clock = self.runner()
        fake.partial = 100                      # 매 주문 최대 100주만 체결
        r.start()
        H.run_days(r, clock, self.days)
        e = r.traders["475050"].e
        self.assertEqual(fake.hold.get("475050", 0), e.shares)
        self.assertTrue(any(f[2] == "B" and f[4] == 100 for f in e.fills))
        self.assertEqual(r.halts(), {})
        partial_sells = [t for t in e.trades if t[1].endswith("_PART")]
        self.assertTrue(all(x.q > 0 for x in e.stack))
        if [f for f in e.fills if f[2] == "S"]:
            self.assertTrue(partial_sells or all(f[4] <= 100 for f in e.fills if f[2] == "S"))

    def test_timeout_after_accept_no_resend(self):
        # Opt-in regression: response-lost auto-link only when risk.unknown_order_link="sole_candidate".
        r, fake, clock = self.runner(risk=dict(H.SOLE_CANDIDATE))
        fake.timeout_after_accept = 1
        r.start()
        H.run_days(r, clock, self.days[:1])
        rows = r.store.con.execute("select state, note from orders order by id").fetchall()
        self.assertTrue(any("응답 불명 -> 조회로 주문번호 확인" in (n or "") for s, n in rows))
        sent = fake.sent_orders()
        self.assertEqual(len(sent), len([s for s, n in rows if s != "BLOCKED"]))   # 같은 주문 재전송 없음
        self.assertEqual(fake.hold.get("475050", 0), r.traders["475050"].e.shares)
        self.assertEqual(r.halts(), {})

    def test_timeout_before_accept_halts_symbol(self):
        r, fake, clock = self.runner()
        fake.timeout_before_accept = 1
        r.start()
        H.run_days(r, clock, self.days[:1])
        states = [s for (s,) in r.store.con.execute("select state from orders order by id")]
        self.assertEqual(states, ["HALT"])
        self.assertIn("475050", r.halts())
        self.assertEqual(len(fake.sent_orders()), 1)
        self.assertEqual(fake.hold.get("475050", 0), r.traders["475050"].e.shares)

    def test_reject_is_not_retried(self):
        r, fake, clock = self.runner()
        fake.reject_next = 1
        r.start()
        H.run_days(r, clock, self.days[:1])
        states = [s for (s,) in r.store.con.execute("select state from orders order by id")]
        self.assertEqual(states[0], "REJECTED")
        self.assertEqual(fake.hold.get("475050", 0), r.traders["475050"].e.shares)

    def test_stale_quote_blocks(self):
        r, fake, clock = self.runner()
        r.cfg["market"]["max_quote_age_s"] = 0      # 모든 시세를 오래된 것으로
        r.start()
        H.run_days(r, clock, self.days[:1])
        self.assertEqual(fake.sent_orders(), [])
        notes = [n for (n,) in r.store.con.execute("select note from orders")]
        self.assertTrue(notes and all("오래된 시세" in n for n in notes))

    def test_cash_short_blocks_buy(self):
        r, fake, clock = self.runner()
        fake.cash = 1000
        r.start()
        H.run_days(r, clock, self.days[:1])
        self.assertEqual(fake.sent_orders(), [])
        self.assertTrue(all("주문가능금액 부족" in n for (n,) in r.store.con.execute("select note from orders")))

    def test_sell_over_orderable_blocked(self):
        r, fake, clock = self.runner()
        r.start()
        t = r.traders["475050"]
        t.begin_day("2025-06-02", (540, 930))
        t.e.stack = [v29.Lot(10, 10000.0, 1, 0, 0)]
        t.e.pending = ("S", 10100, [t.e.stack[0]], "RATCHET")
        fake.hold["475050"] = 10
        fake.orders["9999999"] = dict(ord_no="9999999", code="475050", side="S", qty=5, remain=5, price=11000,
                                      at=clock(), kind="order")   # 미체결 매도 5주 -> 매매가능 5
        r.store.con.execute("insert into orders(code,side,qty,state,ord_no) values('475050','S',5,'DONE','9999999')")
        fake.orders["9999999"]["remain"] = 0
        fake.hold["475050"] = 10
        clock.set(datetime(2025, 6, 2, 10, 0, 5, tzinfo=KST))
        reason, info = r.broker._checks("475050", "S", 11, 10100, 10)
        self.assertIn("매도 11주 > 매매가능", reason)

    def test_daily_loss_limit_stops_new_orders(self):
        r, fake, clock = self.runner(risk={"daily_loss_limit_krw": 1, "daily_loss_limit_pct": None})
        r.start()
        H.run_days(r, clock, self.days[:2])
        self.assertTrue(r.store.get("day_halt"))
        notes = [n for (n,) in r.store.con.execute("select note from orders where state='BLOCKED'")]
        self.assertTrue(any("일일 손실 한도" in n for n in notes))


class Conflicts(Base):
    def test_foreign_holdings_at_start_halts(self):
        r, fake, clock = self.runner()
        fake.hold["475050"] = 10           # 매직스플릿·수동 보유 흉내
        r.start()
        H.run_days(r, clock, self.days[:1])
        self.assertIn("475050", r.halts())
        self.assertEqual(fake.sent_orders(), [])

    def test_foreign_open_order_halts(self):
        r, fake, clock = self.runner()
        fake.foreign_open = [dict(ord_no="7777777", stk_cd="475050", io_tp_nm="+매수", ord_qty="1", oso_qty="1",
                                  ord_pric="100")]
        r.start()
        self.assertIn("475050", r.halts())
        H.run_days(r, clock, self.days[:1])
        self.assertEqual(fake.sent_orders(), [])

    def test_holdings_change_midway_halts(self):
        r, fake, clock = self.runner()
        r.start()

        def meddle(t):
            if t.hour == 11 and t.minute == 0:
                fake.hold["475050"] = fake.hold.get("475050", 0) + 3   # 다른 프로그램이 같은 종목을 삼
        H.run_days(r, clock, self.days[:2], after_tick=meddle)
        self.assertIn("475050", r.halts())
        self.assertIn("CONFLICT", " ".join(n for (n,) in r.store.con.execute("select note from orders")))

    def test_exclude_symbols_refused(self):
        with self.assertRaises(C.ConfigError):
            H.make(self.d, self.bars, exclude_symbols=["475050"])


class Restart(Base):
    def test_restart_midday_restores_and_matches_uninterrupted(self):
        r1, fake, clock = self.runner()
        r1.start()
        stop = datetime(2025, 6, 4, 11, 17, 3, tzinfo=KST)
        H.run_days(r1, clock, self.days, stop_at=stop)
        r1.store.close()
        self._runners.remove(r1)
        # 재시작: 같은 DB, 같은 가짜 서버(보유·미체결 그대로)
        r2, fake2, clock2 = H.make(self.d, self.bars, fake=fake, start=stop)
        self._runners.append(r2)
        r2.start()
        self.assertEqual(r2.halts(), {})
        rest = [d for d in self.days if d >= "2025-06-04"]
        t = stop
        while t.date().isoformat() <= rest[-1]:
            if 8 * 60 + 58 <= t.hour * 60 + t.minute <= 15 * 60 + 41:
                clock2.set(t)
                r2.tick()
            t += timedelta(minutes=1)
        e = r2.traders["475050"].e
        self.assertEqual(fake.hold.get("475050", 0), e.shares)
        self.assertEqual(self.ref().fills, e.fills)   # 재시작 사이에 봉을 놓치지 않으면 결과가 같다

    def test_restart_with_mismatch_halts_and_alerts(self):
        r1, fake, clock = self.runner()
        r1.start()
        H.run_days(r1, clock, self.days[:1])
        r1.store.close()
        self._runners.remove(r1)
        fake.hold["475050"] = fake.hold.get("475050", 0) + 1
        r2, _, _ = H.make(self.d, self.bars, fake=fake, start=datetime(2025, 6, 4, 8, 58, 3, tzinfo=KST))
        self._runners.append(r2)
        r2.start()
        self.assertIn("475050", r2.halts())
        kinds = [k for (k,) in r2.store.con.execute("select kind from events")]
        self.assertIn("error", kinds)

    def test_unlinked_engine_pending_halts(self):
        r1, fake, clock = self.runner()
        r1.start()
        t = r1.traders["475050"]
        t.e.pending = ("B", 10000, 5, "ENTRY", 0.0)
        r1.save("475050", None)
        r1.store.close()
        self._runners.remove(r1)
        r2, _, _ = H.make(self.d, self.bars, fake=fake)
        self._runners.append(r2)
        r2.start()
        self.assertIn("475050", r2.halts())


class LockAndConfig(unittest.TestCase):
    def test_single_instance(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.lock")
            a = SingleInstance(p).acquire()
            with self.assertRaises(AlreadyRunning):
                SingleInstance(p).acquire()
            a.release()
            SingleInstance(p).acquire().release()

    def cfg(self, **sym):
        with tempfile.TemporaryDirectory() as d:
            base = {"code": "475050", "seed": 1_000_000, "etf": True, "market": "KOSPI"}
            base.update(sym)
            raw = {"symbols": [{k: v for k, v in base.items() if v is not None}]}
            p = os.path.join(d, "c.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump(raw, f)
            return C.load(p)

    def test_defaults_are_dryrun(self):
        c = self.cfg()
        self.assertEqual(c["mode"], "dryrun")
        self.assertEqual(c["symbols"][0]["core_ratio"], 0.19)

    def test_seed_required_and_minimum(self):
        with self.assertRaises(C.ConfigError):
            self.cfg(seed=None)
        with self.assertRaises(C.ConfigError):
            self.cfg(seed=499_999)
        self.assertEqual(self.cfg(seed=500_000)["symbols"][0]["seed"], 500_000)

    def test_real_needs_explicit_confirm(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.json")
            for extra, ok in (({"mode": "real"}, False), ({"mode": "real", "real_confirm": "yes"}, False),
                              ({"mode": "real", "real_confirm": C.REAL_CONFIRM, "account_no": "0000000001"}, True)):
                raw = dict(extra, symbols=[{"code": "475050", "seed": 1_000_000, "etf": True}])
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(raw, f)
                if ok:
                    self.assertEqual(C.load(p)["mode"], "real")
                else:
                    with self.assertRaises(C.ConfigError):
                        C.load(p)

    def test_real_requires_account_no(self):
        """mode=real refuses to start without account_no; dryrun/mock may leave it empty (fake values only)."""
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.json")

            def load(**extra):
                raw = dict(extra, symbols=[{"code": "475050", "seed": 1_000_000, "etf": True}])
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(raw, f)
                return C.load(p)

            real = {"mode": "real", "real_confirm": C.REAL_CONFIRM}
            for missing in ({}, {"account_no": ""}, {"account_no": "   "}):
                with self.subTest(real=missing), self.assertRaises(C.ConfigError) as ctx:
                    load(**real, **missing)
                self.assertIn("account_no", str(ctx.exception))
            self.assertEqual(load(**real, account_no="0000000001")["account_no"], "0000000001")
            self.assertEqual(load(**real, account_no="00000000-01")["mode"], "real")
            for mode in ("dryrun", "mock"):
                with self.subTest(mode=mode):
                    self.assertEqual(load(mode=mode)["account_no"], "")
                    self.assertEqual(load(mode=mode, account_no="")["account_no"], "")

    def test_etf_flag_must_be_explicit(self):
        with self.assertRaises(C.ConfigError):
            self.cfg(etf=None)

    def test_example_config_valid(self):
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.example.json")
        c = C.load(p)
        s = c["symbols"][0]
        self.assertEqual((s["code"], s["seed"], s["core_ratio"], s["etf"]), ("475050", 1_000_000, 0.19, True))
        self.assertEqual(c["mode"], "dryrun")


class Seed(unittest.TestCase):
    def trader(self, seed):
        return Trader(make_cfg({"code": "475050", "seed": seed, "etf": True, "core_ratio": 0.19}))

    def test_one_million_layer_is_114000(self):
        e = self.trader(1_000_000).e
        self.assertEqual((e.base, e.core, e.reserve, round(e.budget)), (600_000, 600_000, 400_000, 114_000))

    def test_order_qty_never_zero_at_475050_prices(self):
        for seed in (500_000, 1_000_000):
            for px in (6000, 7905, 8195, 12990, 20000):
                t = self.trader(seed)
                t.begin_day("2026-07-01", (540, 930))
                t.e.anchor = 0
                t.e.place_buy(560, px, px * 2, 540)          # 0주 진입 (HA 없음 -> 통과)
                self.assertIsNotNone(t.e.pending, (seed, px))
                self.assertGreaterEqual(t.e.pending[2], 1)
        t = self.trader(1_000_000)
        t.begin_day("2026-07-01", (540, 930))
        t.e.place_buy(560, 8195, 9000, 540)
        self.assertEqual(t.e.pending[2], 13)                 # 114,000 // 8,195 = 13주 (약 14주는 8,140원 이하일 때)
        t = self.trader(1_000_000)
        t.begin_day("2026-07-01", (540, 930))
        t.e.place_buy(560, 8140, 9000, 540)
        self.assertEqual(t.e.pending[2], 14)

    def test_increase_seed_while_holding(self):
        t = self.trader(1_000_000)
        e = t.e
        e.stack = [v29.Lot(13, 8000.0, 1, 0, 0)]
        e.core -= 13 * 8000 * 1.0007
        core0, res0 = e.core, e.reserve
        d = t.apply_capital(2_000_000, 0.19)
        self.assertEqual(d, 1_000_000)
        self.assertAlmostEqual(e.core, core0 + 600_000)
        self.assertAlmostEqual(e.reserve, res0 + 400_000)
        self.assertEqual(round(e.budget), 228_000)
        self.assertEqual([(x.q, x.p) for x in e.stack], [(13, 8000.0)])   # 보유 층 그대로

    def test_decrease_seed_uses_reserve_then_vault_then_refuses(self):
        t = self.trader(2_000_000)
        e = t.e
        e.core, e.reserve, e.vault = 100_000.0, 800_000.0, 50_000.0
        t.apply_capital(1_000_000, 0.19)           # 코어 -600k -> -500k, 현금 -400k -> 400k-500k = -100k, 금고 50k-100k<0
        self.fail("거부되어야 함")

    def test_decrease_seed_refused_when_below_invested(self):
        t = self.trader(2_000_000)
        e = t.e
        e.core, e.reserve, e.vault = 100_000.0, 800_000.0, 50_000.0
        with self.assertRaises(LedgerError):
            t.apply_capital(1_000_000, 0.19)
        self.assertEqual(e.c.seed, 2_000_000)                # 거부되면 아무것도 바뀌지 않음
        t.apply_capital(1_500_000, 0.19)                    # 코어 -300k -> -200k, 현금 -200k -> 400k, 금고 그대로
        self.assertEqual((e.core, e.reserve, e.vault), (0.0, 400_000.0, 50_000.0))

    def test_ratio_change_changes_next_layer_only(self):
        t = self.trader(1_000_000)
        t.e.stack = [v29.Lot(13, 8000.0, 1, 0, 0)]
        t.apply_capital(1_000_000, 0.25)
        self.assertEqual(round(t.e.budget), 150_000)
        self.assertEqual(t.e.stack[0].q, 13)

    def test_change_refused_with_pending_order(self):
        t = self.trader(1_000_000)
        t.e.pending = ("B", 8000, 13, "ENTRY", 0.0)
        with self.assertRaises(LedgerError):
            t.apply_capital(2_000_000, 0.19)


Seed.test_decrease_seed_uses_reserve_then_vault_then_refuses = None   # 아래 시험으로 대체(설명용 남김 방지)
del Seed.test_decrease_seed_uses_reserve_then_vault_then_refuses


class SeedViaConfigRestart(Base):
    def test_config_seed_change_applies_at_restart(self):
        r1, fake, clock = self.runner(seed=1_000_000)
        r1.start()
        self.assertEqual(round(r1.traders["475050"].e.budget), 114_000)
        r1.store.close()
        self._runners.remove(r1)
        H.write_cfg(self.d, seed=2_000_000)
        r2, _, _ = H.make(self.d, self.bars, fake=fake, seed=2_000_000)
        self._runners.append(r2)
        r2.start()
        e = r2.traders["475050"].e
        self.assertEqual((e.c.seed, round(e.budget), round(e.core), round(e.reserve)),
                         (2_000_000, 228_000, 1_200_000, 800_000))
        logs = r2.store.con.execute("select source, state from settings_log").fetchall()
        self.assertIn(("config-file", "QUEUED"), logs)
        self.assertIn(("apply", "APPLIED"), logs)


class Client_(unittest.TestCase):
    def test_browser_ua_on_every_call_and_token_reuse(self):
        now = [datetime(2025, 6, 2, 9, 0, tzinfo=KST)]
        from .fake_kiwoom import FakeKiwoom
        fake = FakeKiwoom({}, lambda: now[0])
        c = Client("mock", lambda: ("A", "B"), transport=fake, sleep=lambda s: None,
                   clock=lambda: now[0].timestamp(), call_gap=0)
        c.orderable_cash()
        c.holdings()
        c.open_orders()
        self.assertEqual(fake.tokens, 1)                     # 토큰 재사용
        self.assertTrue(all(u.startswith("Mozilla/5.0") for u in fake.uas))
        self.assertEqual(fake.calls[0][0], "au10001")
        now[0] += timedelta(hours=23, minutes=55)            # 만료 10분 전 안쪽 -> 재발급
        c.orderable_cash()
        self.assertEqual(fake.tokens, 2)
        self.assertNotIn("au10002", [a for a, _ in fake.calls])   # 토큰 폐기는 부르지 않는다

    def test_token_refresh_uses_kst_expiry_on_utc_host(self):
        from .fake_kiwoom import FakeKiwoom

        class UTCSystemDatetime(datetime):
            def timestamp(self):
                # Simulate a UTC host's treatment of naive datetimes.
                if self.tzinfo is None:
                    return self.replace(tzinfo=timezone.utc).timestamp()
                return super().timestamp()

        now = datetime(2025, 6, 2, tzinfo=timezone.utc)
        fake = FakeKiwoom({}, lambda: now)
        client = Client("mock", lambda: ("A", "B"), transport=fake,
                        clock=lambda: now.timestamp(), call_gap=0)
        expiry = datetime(2025, 6, 3, tzinfo=timezone.utc)
        refresh_at = expiry - timedelta(seconds=client.refresh_before)

        with patch("v29live.kiwoom_client.datetime", UTCSystemDatetime):
            client.ensure_token()
            self.assertEqual(client.token_exp, expiry.timestamp())
            self.assertEqual(fake.tokens, 1)

            now = refresh_at - timedelta(seconds=1)
            client.ensure_token()
            self.assertEqual(fake.tokens, 1)

            now = refresh_at
            client.ensure_token()
            self.assertEqual(fake.tokens, 2)
            self.assertEqual(client.token_exp, (now + timedelta(hours=24)).timestamp())
            client.ensure_token()
            self.assertEqual(fake.tokens, 2)

    def test_token_error_reissues_once(self):
        now = datetime(2025, 6, 2, 9, 0, tzinfo=KST)
        from .fake_kiwoom import FakeKiwoom
        fake = FakeKiwoom({}, lambda: now)
        c = Client("mock", lambda: ("A", "B"), transport=fake, sleep=lambda s: None, clock=lambda: now.timestamp(),
                   call_gap=0)
        fake.token_error_once = True
        c.orderable_cash()
        self.assertEqual(fake.tokens, 2)

    def test_query_retry_is_bounded(self):
        calls = []

        def broken(url, body, headers, timeout):
            calls.append(url)
            if url.endswith("/oauth2/token"):
                return {"return_code": 0, "token": "t", "expires_dt": "20991231000000"}, {}
            raise TimeoutError()
        c = Client("mock", lambda: ("A", "B"), transport=broken, sleep=lambda s: None, retries=3, call_gap=0)
        with self.assertRaises(KiwoomError):
            c.orderable_cash()
        self.assertEqual(len(calls), 1 + 3)

    def test_order_never_retried_on_timeout(self):
        calls = []

        def broken(url, body, headers, timeout):
            calls.append(headers.get("api-id"))
            if url.endswith("/oauth2/token"):
                return {"return_code": 0, "token": "t", "expires_dt": "20991231000000"}, {}
            raise TimeoutError()
        c = Client("mock", lambda: ("A", "B"), transport=broken, sleep=lambda s: None, call_gap=0)
        from v29live.kiwoom_client import OrderUnknown
        with self.assertRaises(OrderUnknown):
            c.limit_order("B", "475050", 1, 8000)
        self.assertEqual(calls.count("kt10000"), 1)

    def test_real_host_needs_explicit_allow(self):
        with self.assertRaises(KiwoomError):
            Client("real", lambda: ("A", "B"))

    def test_build_client_env_selection(self):
        from v29live.runner import build_client
        base = C._merge(C.DEFAULTS, {"symbols": [{"code": "475050", "seed": 1_000_000, "etf": True}]})
        c = build_client(C.validate(base), lambda *a: None)
        self.assertEqual(c.env, "mock")                     # 기본 dryrun -> 모의 시세


if __name__ == "__main__":
    unittest.main()
