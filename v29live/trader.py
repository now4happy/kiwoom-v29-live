"""v29 엔진을 한 봉씩 진행시키는 얇은 래퍼. 판정 규칙은 engine_v29.py(원본 v29.py 무수정 사본)를 그대로 쓴다.

engine_v29.Engine.run_day 의 봉 루프를 begin_day / on_bar / end_day 로 나눴을 뿐이며,
체결만 바깥(가짜 체결 = 엔진 execute, 실전 = 키움 체결 조회 결과)에서 넣는다.
"""
import json

from . import engine_v29 as v29

FEE = v29.FEE
EPS = v29.EPS


class LedgerError(Exception):
    """엔진 원장과 실제 체결이 맞지 않아 자동으로 진행하면 안 되는 상태."""


def make_cfg(spec):
    """설정 dict -> 엔진 Cfg. F 1년 잠금은 쓰지 않는다(f_lock=False, 원작자 v29 코드와 같은 동작).
    나머지는 엔진 기본값(체결규칙 open, 14:00 진입 차단, STEP2X, 40% 현금 사용)."""
    return v29.Cfg(spec["code"], float(spec["seed"]), bool(spec["etf"]), spec.get("market", "KOSPI"),
                   ratio=float(spec.get("core_ratio", 0.19)), divs=spec.get("dividends") or {}, f_lock=False)


class Trader:
    def __init__(self, cfg, engine=None):
        self.e = engine or v29.Engine(cfg)
        self.op = self.cl = None
        self.pv = self.vv = 0.0
        self.last = None
        self.last_m = None          # 오늘 마지막으로 처리한 봉 라벨(분)
        self.day_open = False

    # ---- run_day 앞부분 ----
    def begin_day(self, day, session=None):
        e = self.e
        e.day, e.di = day, e.di + 1
        e.bucket, e.slot, e.pending = -1, None, None
        div = e.c.divs.get(day, 0)
        if div:
            e.recv += div * e.shares
            e.divs += div * e.shares
        if e.locked():
            e.n["lock_days"] += 1
        self.op, self.cl = session or v29.session(day)
        e.pending = None
        self.pv = self.vv = 0.0
        self.last = None
        self.last_m = None
        self.day_open = True

    # ---- run_day 봉 루프 한 번 ----
    def settle_sim(self, bar):
        """가짜 체결: 엔진 원본 execute (다음 거래 봉 시가 기준 'open' 규칙)."""
        m, o, h, l = bar[:4]
        self.e.execute(m, o, h, l)

    def decide(self, bar):
        """체결 반영이 끝난 뒤의 판정. 반환: 새 주문(pending) 또는 None"""
        m, o, h, l, c, v = bar
        e = self.e
        if e.pending:
            raise LedgerError("이전 주문이 정리되지 않았는데 판정하려 함")
        e.update_ha(o, h, l, c)
        self.pv += (h + l + c) / 3.0 * v
        self.vv += v
        eq = e.equity(c)
        e.peak = max(e.peak, eq)
        e.mdd_min = max(e.mdd_min, 1 - eq / e.peak)
        e.expo_sum += e.shares * c / eq
        e.bars += 1
        if not e.place_sell(h, c):
            e.place_buy(m, c, self.pv / self.vv, self.op)
        if e.pending:
            e.placed = m
        self.last = c
        self.last_m = m
        return e.pending

    def observe(self, bar):
        """주문 정리가 안 끝난 봉: HA·VWAP·지표만 갱신하고 판정하지 않는다(엔진과 달라지는 유일한 경로)."""
        m, o, h, l, c, v = bar
        e = self.e
        e.update_ha(o, h, l, c)
        self.pv += (h + l + c) / 3.0 * v
        self.vv += v
        eq = e.equity(c)
        e.peak = max(e.peak, eq)
        e.mdd_min = max(e.mdd_min, 1 - eq / e.peak)
        e.bars += 1
        self.last = c
        self.last_m = m

    def on_bar_sim(self, bar):
        if self.e.pending:
            self.settle_sim(bar)
        return self.decide(bar)

    # ---- run_day 뒷부분 ----
    def end_day(self):
        e = self.e
        e.pending, e.slot = None, None
        if self.last is not None:
            e.curve.append((e.day, e.equity(self.last), self.last, e.shares, len(e.stack), e.core, e.reserve,
                            e.vault))
        self.day_open = False

    # ---- 실제 체결 결과 반영 (엔진 execute 의 체결 뒤 부분과 같다) ----
    def apply_result(self, m, qty, px):
        """pending 주문의 최종 체결 수량·평균가를 엔진에 넣는다. qty=0 이면 미체결 취소."""
        e = self.e
        od = e.pending
        if od is None:
            raise LedgerError("반영할 주문이 없음")
        side = od[0]
        if qty > 0 and side == "B":
            if qty > od[2]:
                raise LedgerError("주문 수량보다 많이 체결됨 %s > %s" % (qty, od[2]))
            cap = int(e.available() // (px * (1 + FEE)))
            if qty > cap:   # 엔진 fill_buy 가 수량을 잘라 실제 보유와 달라진다
                raise LedgerError("엔진 가용 자금으로 기록할 수 없는 체결 %s주 (가능 %s주)" % (qty, cap))
        elif qty > 0:
            lots = od[2]
            total = sum(x.q for x in lots)
            if qty > total:
                raise LedgerError("매도 주문 수량보다 많이 체결됨 %s > %s" % (qty, total))
        e.pending = None
        if qty <= 0:
            e.n["unfilled_buy" if side == "B" else "unfilled_sell"] += 1
            if side == "B":
                e.n["short_unfilled"] += e.short_pending
            return None
        gap = m - e.placed
        if gap > 1:
            e.n["late_buy" if side == "B" else "late_sell"] += 1
            e.n["late_max"] = max(e.n["late_max"], gap)
        if side == "B":
            e.fill_buy(m, px, qty, od[3], od[4])
            return ("B", qty, px, od[3])
        if qty == total:
            e.fill_sell(m, px, lots, od[3])
        else:                                       # 부분 체결: 주문 층 순서(1층 먼저)대로 배분
            rest, sold = qty, []
            for x in lots:
                if rest <= 0:
                    break
                if x.q <= rest:
                    sold.append(x)
                    rest -= x.q
                else:
                    sold.append(v29.Lot(rest, x.p, x.tier, x.born, x.bday, 0))
                    x.q -= rest
                    rest = 0
            e.fill_sell(m, px, sold, od[3] + "_PART")
        return ("S", qty, px, od[3])

    # ---- 자금 설정 변경 ----
    def apply_capital(self, seed, ratio):
        """시드·코어비율 변경. 보유 층(수량·단가)은 그대로, 다음 매수부터 새 층 크기.
        시드 차액은 코어 60% / 현금 40% 로 더하거나 뺀다. 음수가 되면 현금 -> 금고 순서로 메운다.
        금고까지 모자라면(이미 투입한 돈보다 시드를 줄이면) 거부한다."""
        e = self.e
        if e.pending:
            raise LedgerError("미체결 주문이 있어 지금은 바꿀 수 없음")
        d = float(seed) - e.c.seed
        core, reserve, vault = e.core + 0.6 * d, e.reserve + 0.4 * d, e.vault
        if core < 0:
            reserve, core = reserve + core, 0.0
        if reserve < 0:
            vault, reserve = vault + reserve, 0.0
        if vault < -EPS:
            raise LedgerError("시드를 %s원으로 줄이면 이미 투입한 금액보다 작아짐 (부족 %.0f원)" % (seed, -vault))
        e.core, e.reserve, e.vault = core, reserve, max(vault, 0.0)
        e.c.seed, e.c.ratio = float(seed), float(ratio)
        e.base = e.c.seed * 0.6
        e.budget = e.base * e.c.ratio
        e.peak += d
        return d

    # ---- 상태 저장/복원 ----
    def dump(self):
        e = self.e
        idx = {id(x): i for i, x in enumerate(e.stack)}
        pend = None
        if e.pending:
            if e.pending[0] == "S":
                pend = ["S", e.pending[1], [idx[id(x)] for x in e.pending[2]], e.pending[3]]
            else:
                pend = list(e.pending)
        d = {k: v for k, v in e.__dict__.items() if k not in ("c", "stack", "pending")}
        d["stack"] = [[x.q, x.p, x.tier, x.born, x.bday, x.n] for x in e.stack]
        d["pending"] = pend
        d["cfg"] = dict(e.c.__dict__)
        d["trader"] = dict(op=self.op, cl=self.cl, pv=self.pv, vv=self.vv, last=self.last, last_m=self.last_m,
                           day_open=self.day_open)
        return json.dumps(d, ensure_ascii=False, sort_keys=True)

    @classmethod
    def load(cls, text):
        d = json.loads(text)
        cd = d.pop("cfg")
        cfg = v29.Cfg(cd["symbol"], cd["seed"], cd["etf"], cd["market"])
        cfg.__dict__.update(cd)
        e = v29.Engine(cfg)
        t = d.pop("trader")
        stack = [v29.Lot(*x) for x in d.pop("stack")]
        pend = d.pop("pending")
        for k, v in d.items():
            setattr(e, k, v)
        e.stack = stack
        if e.slot is not None:
            e.slot["key"] = tuple(e.slot["key"])
        for name in ("fills", "trades", "curve", "f_events", "cash_log"):
            setattr(e, name, [tuple(x) for x in getattr(e, name)])
        if pend:
            e.pending = ("S", pend[1], [stack[i] for i in pend[2]], pend[3]) if pend[0] == "S" else tuple(pend)
        tr = cls(cfg, e)
        tr.__dict__.update(t)
        return tr

    # ---- 보기 ----
    def summary(self):
        e = self.e
        return dict(code=e.c.symbol, seed=e.c.seed, ratio=e.c.ratio, layer_budget=e.budget, shares=e.shares,
                    layers=len(e.stack), core=e.core, reserve=e.reserve, vault=e.vault, lock_until=e.lock_until,
                    locked=e.locked(), anchor=e.anchor,
                    stack=[(x.tier, x.q, round(x.p, 2)) for x in e.stack])
