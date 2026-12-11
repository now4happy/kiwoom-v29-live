"""재현 시험: 같은 1분봉 입력에서 실전 프로그램의 판정·체결이 엔진(engine_v29 = 원본 v29.py)과 같은지.

- 합성 데이터: 항상 실행.
- 실제 475050 데이터: V29_REPRO_CSV(원본 1분봉 CSV)와 V29_REPRO_FILLS(원본 ZIP out/fills_475050.csv)가 있으면 실행.
"""
import filecmp
import hashlib
import os
import tempfile
import unittest

from v29live import engine_v29 as v29
from v29live import replay
from v29live.trader import Trader, make_cfg

from . import helpers as H
from .fake_kiwoom import synth_csv

ENGINE_SHA256 = "b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3"   # pragma: allowlist secret (public checksum of the original src/v29.py)
DAYS = ["2025-06-%02d" % d for d in (2, 4, 5, 9, 10, 11, 12, 13, 16, 17, 18, 19, 20, 23, 24, 25, 26, 27, 30)]


def same(e1, e2):
    return e1.fills == e2.fills and e1.trades == e2.trades and e1.curve == e2.curve and e1.n == e2.n


class EngineCopy(unittest.TestCase):
    def test_engine_is_unmodified_copy(self):
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine_v29.py")
        with open(p, "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), ENGINE_SHA256)

    def test_live_cfg_has_no_f_lock(self):
        cfg = make_cfg({"code": "475050", "seed": 1_000_000, "etf": True, "core_ratio": 0.19})
        self.assertFalse(cfg.f_lock)
        self.assertEqual((cfg.rule, cfg.cutoff, cfg.step2x, cfg.cash_use, cfg.nxt), ("open", 840, True, True, False))


class SyntheticRepro(unittest.TestCase):
    """합성 데이터 여러 개: Trader 한 봉씩 == Engine.run, 상태 JSON 저장/복원을 섞어도 같음."""

    def check(self, seed, drift, f_lock):
        with tempfile.TemporaryDirectory() as d:
            p = synth_csv(os.path.join(d, "s.csv"), DAYS, seed=seed, drift=drift)
            mk = lambda: v29.Cfg("TEST01", 20_000_000, False, "KOSDAQ", ratio=0.19, f_lock=f_lock)
            e1 = v29.run(p, mk(), "2025-12-31")
            e2 = replay.replay(p, mk(), "2025-12-31", roundtrip_every=37)
            self.assertTrue(same(e1, e2), (seed, drift, f_lock))
            self.assertGreater(e1.n["buy"], 3)
            return e1

    def test_many(self):
        for seed, drift in ((1, -0.00002), (2, -0.0002), (3, 0.0001), (4, -0.0004), (5, 0.0)):
            for f_lock in (False, True):
                self.check(seed, drift, f_lock)


@unittest.skipUnless(os.environ.get("V29_REPRO_CSV"), "V29_REPRO_CSV 가 없으면 실제 데이터 재현은 건너뜀")
class RealDataRepro(unittest.TestCase):
    def test_475050_fills_byte_identical(self):
        csv = os.environ["V29_REPRO_CSV"]
        cfg = lambda f_lock=True: v29.Cfg("475050", 60_000_000, True, "KOSPI", ratio=0.19,
                                          divs={"2025-04-29": 5, "2026-04-29": 60}, f_lock=f_lock)
        e1 = v29.run(csv, cfg(), "2026-11-26")
        e2 = replay.replay(csv, cfg(), "2026-11-26", roundtrip_every=997)
        self.assertTrue(same(e1, e2))
        ref = os.environ.get("V29_REPRO_FILLS")
        if ref:
            with tempfile.TemporaryDirectory() as d:
                out = os.path.join(d, "fills.csv")
                replay.write_fills(out, e2)
                self.assertTrue(filecmp.cmp(out, ref, shallow=False))
        e3 = v29.run(csv, cfg(False), "2026-11-26")
        e4 = replay.replay(csv, cfg(False), "2026-11-26", roundtrip_every=991)
        self.assertTrue(same(e3, e4))


class RunnerRepro(unittest.TestCase):
    """실행기 전체(가짜 키움 분봉 -> 판정 -> 모의 주문 -> 취소·체결 조회 -> 엔진 반영)가 엔진과 같은 체결을 내는지."""

    def run_mode(self, mode, label):
        with tempfile.TemporaryDirectory() as d:
            p = synth_csv(os.path.join(d, "s.csv"), DAYS[:8], seed=2, drift=-0.0002)
            ref = v29.run(p, v29.Cfg("475050", 60_000_000, True, "KOSPI", ratio=0.19, f_lock=False), "2025-12-31")
            bars, days = H.fake_bars(p)
            with H.tmpdir() as d2:
                r, fake, clock = H.make(d2, bars, mode=mode, label=label)
                r.start()
                H.run_days(r, clock, days)
                e = r.traders["475050"].e
                self.assertEqual(ref.fills, e.fills)
                self.assertEqual(ref.trades, e.trades)
                self.assertEqual(r.halts(), {})
                if mode == "mock":
                    self.assertEqual(fake.hold.get("475050", 0), e.shares)
                    self.assertEqual(r.store.get("bar_label"), label)
                else:
                    self.assertEqual(fake.sent_orders(), [])
                r.store.close()
                return ref

    def test_mock_start_label(self):
        ref = self.run_mode("mock", "start")
        self.assertGreater(ref.n["buy"], 3)

    def test_mock_end_label(self):
        self.run_mode("mock", "end")

    def test_special_sessions_csat_and_late_open(self):
        """수능일(10:00~16:30)·연초(10:00 개장)도 엔진과 같다(루프가 15:40 에 끝나지 않음)."""
        with tempfile.TemporaryDirectory() as d:
            days = ["2025-11-12", "2025-11-13", "2025-11-14", "2025-12-30", "2026-01-02", "2026-01-05"]
            p = synth_csv(os.path.join(d, "s.csv"), days, seed=7, drift=-0.0003)
            ref = v29.run(p, v29.Cfg("475050", 60_000_000, True, "KOSPI", ratio=0.19, f_lock=False), "2026-12-31")
            self.assertTrue(any(f[0] == "2025-11-13" for f in ref.fills))     # 수능일에도 체결이 있는 데이터
            bars, ds = H.fake_bars(p)
            with H.tmpdir() as d2:
                r, fake, clock = H.make(d2, bars, mode="mock")
                r.start()
                H.run_days(r, clock, ds)
                self.assertEqual(ref.fills, r.traders["475050"].e.fills)
                r.store.close()

    def test_dryrun_sends_nothing(self):
        self.run_mode("dryrun", "start")


class SevenLayersNoF(unittest.TestCase):
    """F 없음: 7층이 차도 멈추지 않는다. 엔진은 8층을 만들지 않고 2번째·맨 위 층을 합쳐 7층을 유지하며 추매를 계속한다."""

    def test_seven_full_then_more_buys_and_reload(self):
        t = Trader(make_cfg({"code": "475050", "seed": 60_000_000, "etf": True, "core_ratio": 0.19}))
        t.begin_day("2025-06-02", (540, 930))
        px = 10000
        m = 548
        # 하락: 10분 칸마다 추매
        for i in range(140):
            px = px * 0.995
            p = int(px // 5 * 5)
            bar = (m, p, int(p * 1.03), p - 10, p - 5, 1000)   # 윗꼬리: 무머리 음봉 아님
            t.on_bar_sim(bar)
            m += 1
            if m > 925:
                t.end_day()
                t.begin_day("2025-06-03" if t.e.day == "2025-06-02" else "2025-06-04", (540, 930))
                m = 548
        e = t.e
        buys = [f for f in e.fills if f[2] == "B"]
        self.assertLessEqual(len(e.stack), 7)
        self.assertGreater(len(buys), 7)                 # 7층 뒤에도 매수 계속
        self.assertGreater(e.n["merges"], 0)             # 8층 대신 병합
        self.assertEqual(e.lock_until, "")
        self.assertFalse(e.locked())
        layers_at_buy = [f[6] for f in buys]
        self.assertEqual(max(layers_at_buy), 7)
        # 반등: 매도 후 1층 공석 재장전
        for i in range(260):
            px = px * (1.004 if i < 120 else 0.996)
            p = int(px // 5 * 5)
            t.on_bar_sim((m, p, p + 10, p - 5, p + 5, 1000) if i < 120 else (m, p, int(p * 1.03), p - 10, p - 5, 1000))
            m += 1
            if m > 925:
                t.end_day()
                t.begin_day("2025-06-%02d" % (5 + i // 300), (540, 930))
                m = 548
        sells = [f for f in e.fills if f[2] == "S"]
        reloads = [f for f in e.fills if f[3] == "RELOAD"]
        self.assertTrue(sells)
        self.assertTrue(reloads)
        self.assertGreater(e.fills.index(reloads[0]), e.fills.index(sells[0]))


if __name__ == "__main__":
    unittest.main()
