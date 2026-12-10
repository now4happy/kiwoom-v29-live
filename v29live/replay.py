"""1분봉 CSV 를 Trader 로 한 봉씩 돌린다(가짜 체결). 재현 시험과 드라이런 확인용. 주문·네트워크 없음.

  python3 -X utf8 -m v29live.replay --csv 475050.csv --code 475050 --seed 60000000 --etf --out fills.csv
"""
import argparse
import csv
import json

from . import engine_v29 as v29
from .trader import Trader


def replay(path, cfg, end="9999-12-31", roundtrip_every=0, on_bar=None):
    """roundtrip_every>0 이면 그 봉 수마다 상태를 JSON 으로 저장했다가 다시 읽어 이어 간다(재시작 복원 시험)."""
    t = Trader(cfg)
    k = 0
    for day, reg, _ext in v29.read_days(path, end, cfg.nxt, cfg.start):
        t.begin_day(day)
        for bar in reg:
            t.on_bar_sim(bar)
            if on_bar:
                on_bar(t, bar)
            k += 1
            if roundtrip_every and k % roundtrip_every == 0:
                t = Trader.load(t.dump())
        t.end_day()
    return t.e


def fills_rows(e):
    return [(d, "%02d:%02d" % divmod(m, 60), a, b, c, int(p), n) for d, m, a, b, c, p, n in e.fills]


def write_fills(path, e):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["date", "min", "side", "path", "qty", "price", "layers"])
        w.writerows(fills_rows(e))


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--csv", required=True)
    p.add_argument("--code", required=True)
    p.add_argument("--seed", type=float, required=True)
    p.add_argument("--ratio", type=float, default=0.19)
    p.add_argument("--market", default="KOSPI")
    p.add_argument("--etf", action="store_true")
    p.add_argument("--end", default="9999-12-31")
    p.add_argument("--div", action="append", default=[])
    p.add_argument("--out")
    a = p.parse_args(argv)
    cfg = v29.Cfg(a.code, a.seed, a.etf, a.market, ratio=a.ratio,
                  divs={d: float(v) for d, v in (x.split("=") for x in a.div)})
    e = replay(a.csv, cfg, a.end)
    if a.out:
        write_fills(a.out, e)
    print(json.dumps(dict(buy=e.n["buy"], sell=e.n["sell"], shares=e.shares, layers=len(e.stack),
                          core=round(e.core), reserve=round(e.reserve), vault=round(e.vault)), ensure_ascii=False))


if __name__ == "__main__":
    main()
