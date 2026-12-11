import json
import os
import tempfile
from datetime import datetime, timedelta

from v29live import config as C
from v29live.kiwoom_client import Client
from v29live.runner import KST, Runner

from .fake_kiwoom import FAKE_ACCOUNT, FakeKiwoom, bars_from_csv


# Explicit opt-in for the non-default response-lost auto-link policy (default is "halt").
SOLE_CANDIDATE = {"unknown_order_link": "sole_candidate"}


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t

    def set(self, t):
        self.t = t


def write_cfg(d, mode="mock", seed=60_000_000, code="475050", **over):
    raw = {"mode": mode, "quote_env": "mock", "account_no": FAKE_ACCOUNT, "db_path": os.path.join(d, "v29.db"), "db_synchronous": "NORMAL",
           "lock_path": os.path.join(d, "v29.lock"), "log_path": os.path.join(d, "v29.log"),
           "kiwoom": {"appkey_file": "", "secretkey_file": "", "call_gap_s": 0},
           "risk": {"daily_loss_limit_pct": 100.0},
           "telegram": over.pop("telegram", {}),
           "symbols": [{"code": code, "name": "ACE KPOP포커스", "seed": seed, "core_ratio": 0.19,
                        "market": "KOSPI", "etf": True}]}
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(raw.get(k), dict):
            raw[k].update(v)
        else:
            raw[k] = v
    p = os.path.join(d, "config.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False, indent=2)
    return p


def make(d, bars, mode="mock", label="start", start=None, tg=None, fake=None, **over):
    path = write_cfg(d, mode=mode, **over)
    cfg = C.load(path)
    clock = Clock(start or datetime(2024, 1, 30, 8, 58, 3, tzinfo=KST))
    fake = fake or FakeKiwoom(bars, clock, label=label)
    fake.now = clock
    client = Client("mock", lambda: ("APPKEY-FAKE", "SECRET-FAKE"), transport=fake, sleep=lambda s: None,
                    clock=lambda: clock().timestamp(), call_gap=0)
    r = Runner(cfg, client=client, tg_transport=tg, now=clock, sleep=lambda s: None)
    return r, fake, clock


def fake_bars(csv_path, code="475050", start=None, end="9999-12-31"):
    days = bars_from_csv(csv_path, start, end)
    return {code: [(d, *b) for d, reg in days.items() for b in reg]}, sorted(days)


def run_days(r, clock, days, stop_at=None, after_tick=None):
    """각 날 08:58:03 ~ 15:40:03 을 1분씩 진행하며 tick."""
    for day in days:
        t = datetime.strptime(day, "%Y-%m-%d").replace(hour=8, minute=58, second=3, tzinfo=KST)
        endt = t.replace(hour=16, minute=46)          # 수능일(16:30 마감) 포함
        while t <= endt:
            clock.set(t)
            if stop_at and t >= stop_at:
                return False
            r.tick()
            if after_tick:
                after_tick(t)
            t += timedelta(minutes=1)
    return True


def tmpdir():
    return tempfile.TemporaryDirectory(prefix="v29live-test-")
