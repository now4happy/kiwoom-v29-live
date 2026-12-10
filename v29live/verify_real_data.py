"""실제 1분봉 CSV 로 재현 검증 (네트워크·주문 없음, 가짜 키움만).

  python3 -X utf8 -m v29live.verify_real_data --csv 475050_1min_2024-2026_raw.csv \
      --ref-fills out/fills_475050.csv --out verify_out [--runner]

1) 엔진(engine_v29.Engine.run) vs Trader 한 봉씩(상태 JSON 저장/복원 섞음): 체결·거래·일별자산·카운터 동일
2) 원본 ZIP 의 fills_475050.csv 와 바이트 비교 (F 잠금 켬 = 원본 백테스트 기준안)
3) F 잠금 켬/끔 지표 비교 (실전은 끔)
4) 시드 1,000,000원(실전 초기값), F 끔 지표
5) --runner: 실행기 전체(가짜 키움 분봉·모의 주문·취소·체결 조회)를 전체 기간 돌려 엔진 체결과 비교
"""
import argparse
import filecmp
import hashlib
import json
import os
import tempfile
import time

from . import engine_v29 as v29
from . import replay

DIVS = {"2025-04-29": 5, "2026-04-29": 60}
END = "2026-11-26"


def cfg(seed=60_000_000, f_lock=True):
    return v29.Cfg("475050", seed, True, "KOSPI", ratio=0.19, divs=DIVS, f_lock=f_lock)


def pick(m):
    keys = ("ret", "cagr", "mdd", "mdd_min", "calmar", "final", "buy", "sell", "trades", "win_rate", "pf_task",
            "realized", "unrealized", "max_layers", "merges", "lock_days", "cash_uses", "end_shares", "end_layers",
            "unfilled_buy", "unfilled_sell", "cash_short", "f_events")
    return {k: m[k] for k in keys}


def runner_full(csv, seed):
    import logging
    logging.disable(logging.WARNING)
    from .tests import helpers as H
    ref = v29.run(csv, v29.Cfg("475050", seed, True, "KOSPI", ratio=0.19, f_lock=False), END)
    bars, days = H.fake_bars(csv, end=END)
    with tempfile.TemporaryDirectory() as d:
        r, fake, clock = H.make(d, bars, mode="mock", seed=seed)
        r.start()
        H.run_days(r, clock, days)
        e = r.traders["475050"].e
        res = dict(days=len(days), ref_fills=len(ref.fills), live_fills=len(e.fills), fills_equal=ref.fills == e.fills,
                   trades_equal=ref.trades == e.trades, fake_holdings=fake.hold.get("475050", 0),
                   db_shares=e.shares, orders_sent=len(fake.sent_orders()), halts=r.halts(),
                   order_states=dict(r.store.con.execute("select state, count(*) from orders group by state")))
        diff = [(a, b) for a, b in zip(ref.fills, e.fills) if a != b]
        res["first_diff"] = diff[0] if diff else None
        r.store.close()
    return res


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--csv", required=True)
    p.add_argument("--ref-fills")
    p.add_argument("--out", required=True)
    p.add_argument("--runner", action="store_true")
    p.add_argument("--runner-only", type=int, help="실행기 검증만 이 시드로")
    a = p.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    t0 = time.time()
    if a.runner_only:
        res = runner_full(a.csv, a.runner_only)
        res["elapsed_s"] = round(time.time() - t0)
        with open(os.path.join(a.out, "runner_%d.json" % a.runner_only), "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1, default=str)
        print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
        return
    with open(a.csv, "rb") as f:
        res = {"csv_sha256": hashlib.sha256(f.read()).hexdigest()}
    e1 = v29.run(a.csv, cfg(), END)
    e2 = replay.replay(a.csv, cfg(), END, roundtrip_every=997)
    res["lock_on_engine_vs_trader_equal"] = (e1.fills == e2.fills and e1.trades == e2.trades and e1.curve == e2.curve
                                             and e1.n == e2.n)
    out = os.path.join(a.out, "fills_475050_replay.csv")
    replay.write_fills(out, e2)
    if a.ref_fills:
        res["fills_csv_byte_identical_to_zip"] = filecmp.cmp(out, a.ref_fills, shallow=False)
    e3 = v29.run(a.csv, cfg(f_lock=False), END)
    e4 = replay.replay(a.csv, cfg(f_lock=False), END, roundtrip_every=991)
    res["lock_off_engine_vs_trader_equal"] = (e3.fills == e4.fills and e3.trades == e4.trades and e3.curve == e4.curve
                                              and e3.n == e4.n)
    res["metrics_lock_on_60m"] = pick(v29.metrics(e1))
    res["metrics_lock_off_60m"] = pick(v29.metrics(e3))
    e5 = v29.run(a.csv, cfg(1_000_000, False), END)
    res["metrics_lock_off_1m"] = pick(v29.metrics(e5))
    res["first_fills_1m"] = e5.fills[:5]
    if a.runner:
        res["runner_mock_full_60m"] = runner_full(a.csv, 60_000_000)
        res["runner_mock_full_1m"] = runner_full(a.csv, 1_000_000)
    res["elapsed_s"] = round(time.time() - t0)
    with open(os.path.join(a.out, "verify_real_data.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1, default=str)
    print(json.dumps(res, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
