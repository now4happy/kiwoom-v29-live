"""v29.0 (Case 113) 단일 통합 T4 엔진 — 국내 1분봉 백테스트. 주문·네트워크 기능 없음. 표준 라이브러리만 사용.
원본: pipios4006-boop/pipiosToss_bot @23a16d5 (규칙만 재작성), 이슈 #425.
시점 규칙: 봉 j 가 끝나면 판정 → 지정가(60초 유효) → 다음 거래 봉에서 체결/취소."""
import math
from datetime import date, timedelta

FEE = 0.0007
EPS = 1e-6
RATCHET = ((1.35, 1.15), (2.00, 1.65), (3.00, 2.60), (4.00, 3.55), (5.00, 4.50))
CSAT = {"2023-11-16", "2024-11-14", "2025-11-13", "2026-11-19"}       # 10:00~16:30
LATE_OPEN = {"2023-01-02", "2024-01-02", "2025-01-02", "2026-01-02"}  # 연초 10:00 개장
NXT_START = "2025-03-04"
AUCTION_LAG = 5     # NXT_START 이후 개별주 종가 단일가 봉 라벨은 15:31(지연 시 15:33). 시간외 첫 봉은 15:41
DUST_BUDGET = DUST_L1 = 0.30


def sell_tax(day, etf):
    if etf:
        return 0.0
    return {"2022": 0.0023, "2023": 0.0020, "2024": 0.0018, "2025": 0.0015, "2026": 0.0020}[day[:4]]


def tick(px, etf, day, market):
    if etf:
        return 1 if px < 2000 else 5
    if day >= "2023-01-25":
        tbl, top = ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)), 1000
    elif market == "KOSDAQ":
        tbl, top = ((1000, 1), (5000, 5), (10000, 10), (50000, 50)), 100
    else:
        tbl, top = ((1000, 1), (5000, 5), (10000, 10), (50000, 50), (100000, 100), (500000, 500)), 1000
    for lim, t in tbl:
        if px < lim:
            return t
    return top


def limit_fill(side, rule, limit, o, h, l):
    """open = 다음 봉 시가가 지정가 이내일 때만 / reach = 봉이 닿으면 / through = 봉이 넘어서면"""
    s = 1 if side == "B" else -1
    if s * (o - limit) <= EPS:
        return o
    gap = s * (limit - (l if side == "B" else h))
    if (rule == "reach" and gap >= -EPS) or (rule == "through" and gap > EPS):
        return limit
    return None


def ladder(lots):
    return -1.0 if lots <= 4 else -2.0 if lots <= 8 else -3.5 if lots <= 10 else -5.5


def read_days(path, end, nxt=False, start=None):
    """-> (day, regular[(m,o,h,l,c,v)], extra[...]) ; m = 봉 라벨(분). 거래량 0 봉은 버림."""
    day, reg, ext = None, [], []
    with open(path, encoding="utf-8") as f:
        next(f)
        for line in f:
            ts, o, h, l, c, v = line.rstrip("\n").split(",")
            d = ts[:10]
            if d > end:
                break
            if start and d < start:
                continue
            if d != day:
                if reg:
                    yield day, reg, ext
                day, reg, ext = d, [], []
            v = float(v)
            if v <= 0:
                continue
            m = int(ts[11:13]) * 60 + int(ts[14:16])
            op, cl = session(d)
            bar = (m, float(o), float(h), float(l), float(c), v)
            if op < m <= cl + (AUCTION_LAG if d >= NXT_START else 0):
                reg.append(bar)
            elif nxt and d >= NXT_START and (m > cl + 10 or 480 < m <= op - 10):
                ext.append(bar)
    if reg:
        yield day, reg, ext


def session(d):
    if d in CSAT:
        return 600, 990
    if d in LATE_OPEN:
        return 600, 930
    return 540, 930


class Lot:
    __slots__ = ("q", "p", "tier", "born", "bday", "n")

    def __init__(self, q, p, tier, born, bday, n=1):
        self.q, self.p, self.tier, self.born, self.bday, self.n = q, p, tier, born, bday, n

    @property
    def cost(self):
        return self.q * self.p


def relabel(ups, keep_vacant=None):
    """상단층(낮은 단가 먼저). 7층 초과는 L2_L7_MERGE_SORT: 2번째와 맨 위를 병합."""
    ups = list(ups)
    if not ups:
        return []
    vacant = ups[0].tier >= 3 if keep_vacant is None else keep_vacant
    start = 3 if vacant else 2
    merged = 0
    while len(ups) > 7 - (start - 1) and len(ups) >= 3:
        a, b = ups[1], ups[-1]
        q = a.q + b.q
        m = Lot(q, (a.cost + b.cost) / q, 7, (a.born * a.q + b.born * b.q) / q, (a.bday * a.q + b.bday * b.q) / q, a.n + b.n)
        ups = [ups[0]] + ups[2:-1] + [m]
        ups.sort(key=lambda x: x.p)
        merged += 1
    for i, x in enumerate(ups):
        x.tier = min(7, i + start)
    return ups


class Cfg:
    def __init__(self, symbol, seed, etf, market="KOSPI", ratio=0.19, rule="open", ha_literal=False,
                 f_lock=True, cutoff=840, nxt=False, divs=None, start=None, f_rearm=True, step2x=True, cash_use=True):
        self.symbol, self.seed, self.etf, self.market, self.ratio = symbol, seed, etf, market, ratio
        self.divs, self.start = dict(divs or {}), start          # divs: {분배락일: 1주당 원(세전)}
        self.rule, self.ha_literal, self.f_lock, self.cutoff, self.nxt = rule, ha_literal, f_lock, cutoff, nxt
        self.f_rearm, self.step2x, self.cash_use = f_rearm, step2x, cash_use


class Engine:
    def __init__(self, cfg):
        self.c = cfg
        self.base = cfg.seed * 0.6
        self.budget = self.base * cfg.ratio
        self.core, self.reserve, self.vault, self.recv = self.base, cfg.seed - self.base, 0.0, 0.0
        self.stack = []
        self.anchor = self.cmin = 0.0
        self.ratchet = 0
        self.bucket = -1
        self.slot = None
        self.pending = None
        self.ha_o = self.ha_c = None
        self.bear = self.bull = False
        self.day, self.di = "", -1
        self.lock_until, self.f_done = "", False
        self.fills, self.trades, self.curve, self.f_events = [], [], [], []
        self.n = dict(buy=0, sell=0, unfilled_buy=0, unfilled_sell=0, cash_short=0, grads=0, wma_grads=0,
                      max_layers=0, merges=0, lock_days=0, off_sell=0, short_orders=0, short_unfilled=0,
                      step2x_orders=0, step2x_buys=0, late_buy=0, late_sell=0, late_max=0)
        self.cash_log, self.blocked_days = [], []       # 코어 부족분 투입 원장 / 현금까지 모자라 못 산 날
        self.placed, self.short_pending, self.step_pending = 0, False, False
        self.peak_use, self.peak_use_day = 0.0, ""      # 최대 (보유 원가+수수료)/코어 60%
        self.peak = cfg.seed
        self.mdd_min = 0.0
        self.expo_sum = 0.0
        self.bars = 0
        self.divs = 0.0

    # ---------- 상태 ----------
    @property
    def shares(self):
        return sum(x.q for x in self.stack)

    def equity(self, px):
        return self.core + self.reserve + self.vault + self.recv + self.shares * px

    @property
    def lots(self):
        return sum(x.n for x in self.stack)        # 매수 회차 수(병합층은 합산)

    @property
    def l1(self):
        return self.stack[0] if self.stack and self.stack[0].tier == 1 else None

    def locked(self):
        return bool(self.lock_until) and self.day < self.lock_until

    def update_ha(self, o, h, l, c):
        hc = (o + h + l + c) / 4.0
        ho = (o + c) / 2.0 if self.ha_o is None else (self.ha_o + self.ha_c) / 2.0
        self.ha_o, self.ha_c = ho, hc
        r = round(ho, 2)
        self.bear = hc < ho - 1e-9 and h <= r + EPS      # 무머리(윗꼬리 없는) HA 음봉
        self.bull = hc >= ho - 1e-9 and l >= r - EPS     # 무밑꼬리 HA 양봉

    def ha_ok(self):
        # 원본: 무머리 HA 음봉이면 매수 보류. ha_literal = 지시문 문구를 거꾸로 읽은 민감도.
        return self.bear if self.c.ha_literal else not self.bear

    def ceil_tick(self, px):
        t = tick(px, self.c.etf, self.day, self.c.market)
        return math.ceil(px / t - 1e-9) * t

    def floor_tick(self, px):
        t = tick(px, self.c.etf, self.day, self.c.market)
        return math.floor(px / t + 1e-9) * t

    def target(self, px, pct=1.0):
        return self.ceil_tick(px * (1 + pct / 100.0))

    # ---------- 매도 판정 ----------
    def sell_signal(self, h, c, off):
        s = self.stack
        l1 = self.l1
        ups = s[1:] if l1 else s
        has_l2 = bool(ups) and ups[0].tier < 3
        inv = ups[1:] if has_l2 else ups
        if inv:
            q = sum(x.q for x in inv)
            t = self.target(sum(x.cost for x in inv) / q)
            if h >= t - EPS:
                self.slot = None
                return list(s), t, "WMA"
        sold, floors, why = [], [], ""
        if off and l1:
            t1 = self.target(l1.p)
            if h >= t1 - EPS:
                sold, floors, why = [l1], [t1], "OFF_L1"
        if has_l2 and (off or not l1):
            t2 = self.target(ups[0].p)
            if off and l1:
                t2 = max(t2, self.target(l1.p))
            if h >= t2 - EPS:
                sold = ([l1] if l1 else []) + [ups[0]]
                floors.append(t2)
                why = "L2"
        if l1 and not off:
            fl = self.trail(l1, h, c)
            if fl is not None:
                floor, why = fl
                sold, floors = [l1], [floor]
                if has_l2:
                    t2 = self.target(ups[0].p)
                    if t2 <= floor + EPS or c >= t2 - EPS:
                        sold.append(ups[0])
                        floors.append(t2)
        if not sold:
            return None
        return sold, max(floors), why

    def trail(self, l1, h, c):
        arm = self.target(l1.p, 1.0)
        cap = self.target(l1.p, 6.0)
        key = (l1.q, round(l1.p, 4))
        if self.slot is None or self.slot["key"] != key:
            self.slot = dict(key=key, armed=False, peak=0.0, floor=0.0)
        st = self.slot
        trig = ""
        first = False
        if not st["armed"]:
            if h < arm - EPS:
                return None
            st.update(armed=True, peak=h)
            first = True
        st["peak"] = max(st["peak"], h)
        gain = (st["peak"] / l1.p - 1) * 100
        for tg, lk in RATCHET:
            if gain >= tg - 1e-9:
                st["floor"] = max(st["floor"], self.target(l1.p, lk))
        if st["peak"] >= cap - EPS and h >= cap - EPS:
            trig = "CAP6"
        elif st["floor"] > 0 and c < st["floor"] - EPS:
            trig = "RATCHET"
        elif not first and not self.bull:
            trig = "HA_EXIT"
        if not trig:
            return None
        if c < arm - EPS:                       # '허락보다 용서': +1% 밑이면 주문 없이 해제
            st.update(armed=False, peak=0.0, floor=0.0)
            return None
        lock = st["floor"] or arm
        if trig == "CAP6" and c >= cap - EPS:
            floor = cap
        elif c >= lock - EPS:
            floor = max(lock, self.floor_tick(c * 0.998))
        else:
            floor = lock
        return floor, trig

    def place_sell(self, h, c, off=False):
        if not self.stack or self.locked():
            return False
        sig = self.sell_signal(h, c, off)
        if not sig:
            return False
        lots, floor, why = sig
        limit = floor
        if c > floor * 1.005:
            limit = max(floor, self.floor_tick(c * 0.997))
        self.pending = ("S", self.ceil_tick(limit), lots, why)
        self.slot = None
        return True

    # ---------- 매수 판정 ----------
    def place_buy(self, m, c, vwap, op):
        if self.locked():
            return
        shield = m <= op + 6
        l1 = self.l1
        stepped = 0.0
        if not self.stack:
            if m >= self.c.cutoff + (op - 540) or shield or not self.ha_ok():
                return
            path, ref = "ENTRY", (self.anchor or c)
        elif l1 is None:
            ceil = min(x.p for x in self.stack)
            ref = min(self.anchor, ceil) if self.anchor else ceil
            if c > ceil + EPS or (c / ref - 1) * 100 > -1.0 + 1e-9:
                return
            if shield or not self.ha_ok() or c > vwap + EPS:
                return
            path = "RELOAD"
        else:
            if m < op + 7:
                return
            b = (m - (op + 7)) // 10
            if b <= self.bucket:
                return
            lots = max(self.lots, self.ratchet)
            ref = min(x for x in (l1.p, self.anchor, self.cmin) if x > 0)
            dip = (c / ref - 1) * 100 <= ladder(lots) + 1e-9
            step2x = False
            if not dip and self.c.step2x and (len(self.stack) <= 2 and self.core / self.base >= 0.20
                            and l1.p / max(self.cmin, 0.01) >= 2.0 and c <= l1.p * 0.85):
                dip, stepped, ref, step2x = True, l1.p * 0.85, l1.p * 0.85, True
            if not dip:
                self.bucket = b          # 게이트 소모
                return
            if not self.ha_ok():
                return                   # 게이트 미소모, 다음 분
            path = "ADD"
        qty = max(1, int(min(self.budget // ref, self.budget // c)))
        fee = 1 + 2 * FEE
        avail = self.available()
        dust = max(c * fee, self.budget * DUST_BUDGET, (l1.cost * DUST_L1 if path == "ADD" else 0))
        qty = min(qty, int(avail // (c * fee)))
        if avail < dust - EPS or qty <= 0:
            self.n["cash_short"] += 1
            if not self.blocked_days or self.blocked_days[-1] != self.day:
                self.blocked_days.append(self.day)
            return
        limit = self.floor_tick(c)                     # 지정가는 KRX 호가 단위(내림)
        self.short_pending = qty * limit * (1 + FEE) > self.core + EPS
        self.n["short_orders"] += self.short_pending
        self.step_pending = path == "ADD" and step2x
        self.n["step2x_orders"] += self.step_pending
        self.pending = ("B", limit, qty, path, stepped)
        self.bucket = max(self.bucket, (m - (op + 7)) // 10)

    def available(self):
        return self.core + (self.reserve + self.vault if self.c.cash_use else 0.0)

    # ---------- 체결 ----------
    def execute(self, m, o, h, l):
        od, self.pending = self.pending, None
        side, limit = od[0], od[1]
        px = limit_fill(side, self.c.rule, limit, o, h, l)
        if px is None:
            self.n["unfilled_buy" if side == "B" else "unfilled_sell"] += 1
            if side == "B":
                self.n["short_unfilled"] += self.short_pending
            return
        # 통합시세의 호가 밖 가격은 불리한 쪽 KRX 호가로: 매수 올림, 매도 내림 (지정가는 호가 위라 넘지 않음)
        px = self.ceil_tick(px) if side == "B" else self.floor_tick(px)
        gap = m - self.placed
        if gap > 1:
            self.n["late_buy" if side == "B" else "late_sell"] += 1
            self.n["late_max"] = max(self.n["late_max"], gap)
        if side == "B":
            self.fill_buy(m, px, od[2], od[3], od[4])
        else:
            self.fill_sell(m, px, od[2], od[3])

    def fill_buy(self, m, px, qty, path, stepped):
        qty = min(qty, int(self.available() // (px * (1 + FEE))))
        if qty <= 0:
            return
        cost = qty * px * (1 + FEE)
        had = self.core
        short = cost - had
        if short > EPS:                                 # 코어 고갈: 40% 현금 -> 그래도 모자라면 수익 금고
            r = min(short, self.reserve)
            v = min(short - r, self.vault)
            self.reserve -= r
            self.vault -= v
            self.core += r + v
            self.cash_log.append((self.day, m, path, cost, had, r, v, self.reserve, len(self.stack)))
        self.core -= cost
        self.n["step2x_buys"] += self.step_pending
        invested = (sum(x.cost for x in self.stack) + qty * px) * (1 + FEE) / self.base
        if invested > self.peak_use:
            self.peak_use, self.peak_use_day = invested, self.day
        new = Lot(qty, px, 1, date.fromisoformat(self.day).toordinal(), self.di)
        was_empty = not self.stack
        if was_empty:
            self.stack = [new]
        elif self.l1 is None:
            before = len(self.stack)
            ups = relabel(self.stack)
            self.n["merges"] += before - len(ups)
            self.stack = [new] + ups
        else:
            before = len(self.stack)
            ups = relabel(self.stack, keep_vacant=False)
            self.n["merges"] += before - len(ups)
            self.stack = [new] + ups
        self.anchor = px
        if was_empty or self.cmin <= 0:
            self.cmin = px
            self.ratchet = self.lots
        elif stepped:
            self.cmin = min(stepped, px)
            self.ratchet = self.lots
        else:
            self.cmin = min(self.cmin, px)
            self.ratchet = max(self.ratchet, self.lots)
        self.n["buy"] += 1
        self.n["max_layers"] = max(self.n["max_layers"], len(self.stack))
        self.fills.append((self.day, m, "B", path, qty, px, len(self.stack)))
        if self.c.f_lock and len(self.stack) >= 7 and not self.f_done:
            self.f_done = True
            self.lock_until = (date.fromisoformat(self.day) + timedelta(days=365)).isoformat()
            self.f_events.append((self.day, self.lock_until, self.shares))

    def fill_sell(self, m, px, lots, why):
        tax = sell_tax(self.day, self.c.etf)
        had_l1 = self.l1
        sold_l1 = had_l1 is not None and had_l1 in lots
        today = date.fromisoformat(self.day).toordinal()
        qty = 0
        for x in lots:
            proceeds = x.q * px * (1 - FEE - tax)
            self.core += proceeds
            self.trades.append((self.day, why, x.tier, x.q, x.p, px, proceeds - x.cost * (1 + FEE),
                                today - x.born, self.di - x.bday))
            qty += x.q
        rest = [x for x in self.stack if x not in lots]
        if rest:
            if had_l1 is not None and not sold_l1:
                self.stack = [rest[0]] + relabel(rest[1:])
            else:
                self.stack = relabel(rest)
            self.ratchet = max(self.lots, self.ratchet)
            self.anchor = px if (self.l1 is None or sold_l1) else self.l1.p
        else:
            self.stack = []
            self.anchor, self.cmin, self.ratchet, self.f_done, self.lock_until = px, 0.0, 0, False, ""
            self.n["grads"] += 1
            pool = self.core + self.reserve
            self.core = min(pool, self.base)
            self.reserve = min(pool - self.core, self.c.seed - self.base)
            self.vault += pool - self.core - self.reserve
        if self.c.f_rearm and len(self.stack) < 7:
            self.f_done = False                         # 7층 밑으로 내려가면 다음 7층 완성 때 다시 잠금
        self.n["sell"] += 1
        if why == "WMA":
            self.n["wma_grads"] += 1
        op, cl = session(self.day)
        if why.startswith("OFF") or m > cl + AUCTION_LAG or m <= op:
            self.n["off_sell"] += 1
        self.fills.append((self.day, m, "S", why, qty, px, len(self.stack)))

    # ---------- 하루 ----------
    def run_day(self, day, reg, ext):
        self.day, self.di = day, self.di + 1
        self.bucket, self.slot, self.pending = -1, None, None
        div = self.c.divs.get(day, 0)
        if div:
            self.recv += div * self.shares
            self.divs += div * self.shares
        if self.locked():
            self.n["lock_days"] += 1
        op, cl = session(day)
        for bar in [b for b in ext if b[0] <= op]:
            self.off_bar(bar)
        self.pending = None
        pv = vv = 0.0
        last = None
        for m, o, h, l, c, v in reg:
            if self.pending:
                self.execute(m, o, h, l)
            self.update_ha(o, h, l, c)
            pv += (h + l + c) / 3.0 * v
            vv += v
            eq = self.equity(c)
            self.peak = max(self.peak, eq)
            self.mdd_min = max(self.mdd_min, 1 - eq / self.peak)
            self.expo_sum += self.shares * c / eq
            self.bars += 1
            if not self.place_sell(h, c):
                self.place_buy(m, c, pv / vv, op)
            if self.pending:
                self.placed = m
            last = c
        self.pending, self.slot = None, None
        for bar in [b for b in ext if b[0] > cl]:
            self.off_bar(bar)
        self.pending = None
        self.curve.append((day, self.equity(last), last, self.shares, len(self.stack), self.core, self.reserve,
                           self.vault))

    def off_bar(self, bar):
        m, o, h, l, c, v = bar
        if self.pending:
            self.execute(m, o, h, l)
        if self.place_sell(h, c, off=True):
            self.placed = m


def mdd(values, start):
    peak, worst, at, pk_day, span = start, 0.0, "", "", ("", "")
    for d, v in values:
        if v >= peak:
            peak, pk_day = v, d
        if 1 - v / peak > worst:
            worst, span = 1 - v / peak, (pk_day, d)
    return worst, span


def pf(vals):
    g = sum(x for x in vals if x > 0)
    b = -sum(x for x in vals if x < 0)
    return (g / b) if b > 0 else None


def metrics(e):
    cfg = e.c
    d0, d1, last = e.curve[0][0], e.curve[-1][0], e.curve[-1][2]
    final = e.curve[-1][1]
    ret = final / cfg.seed - 1
    years = (date.fromisoformat(d1) - date.fromisoformat(d0)).days / 365.25
    cagr = (final / cfg.seed) ** (1 / years) - 1
    md, span = mdd([(r[0], r[1]) for r in e.curve], cfg.seed)
    pnl = [t[6] for t in e.trades]
    wins = [x for x in pnl if x > 0]
    losses = [x for x in pnl if x <= 0]
    unreal = [x.q * last - x.cost * (1 + FEE) for x in e.stack]
    extra = [e.divs] if e.divs else []
    econ = pf(pnl + unreal + extra)                                  # 평가손익을 층별로
    econ_net = pf(pnl + ([sum(unreal)] if unreal else []) + extra)   # 평가손익을 하나로 상계
    aw = sum(wins) / len(wins) if wins else None
    al = sum(losses) / len(losses) if losses else None
    cd = sorted(t[7] for t in e.trades)
    td = sorted(t[8] for t in e.trades)

    def q(a, f):
        return a[min(len(a) - 1, int(f * len(a)))] if a else None

    years_ret, prev = {}, cfg.seed
    for i, r in enumerate(e.curve):
        if i + 1 == len(e.curve) or e.curve[i + 1][0][:4] != r[0][:4]:
            years_ret[r[0][:4]] = r[1] / prev - 1
            prev = r[1]
    why = {}
    for t in e.trades:
        a = why.setdefault(t[1], [0, 0.0])
        a[0] += 1
        a[1] += t[6]
    paths = {}
    for f in e.fills:
        if f[2] == "B":
            paths[f[3]] = paths.get(f[3], 0) + 1
    hold_hist = {}
    for x in td:
        k = "당일" if x < 1 else "1~5일" if x <= 5 else "6~20일" if x <= 20 else "21~60일" if x <= 60 else "61일+"
        hold_hist[k] = hold_hist.get(k, 0) + 1
    ret_hist = {}
    for t in e.trades:
        r = t[6] / (t[3] * t[4]) * 100
        k = ("<-10%" if r < -10 else "-10~-3%" if r < -3 else "-3~0%" if r <= 0 else "0~1%" if r < 1 else
             "1~2%" if r < 2 else "2~4%" if r < 4 else "4%+")
        ret_hist[k] = ret_hist.get(k, 0) + 1
    n = dict(e.n)
    return dict(
        symbol=cfg.symbol, seed=cfg.seed, ratio=cfg.ratio, rule=cfg.rule, start=d0, end=d1, days=len(e.curve),
        final=final, ret=ret, cagr=cagr, mdd=md, mdd_span=span, mdd_min=e.mdd_min,
        ret_mdd=ret / md if md else None, calmar=cagr / md if md else None,
        calmar_min=cagr / e.mdd_min if e.mdd_min else None,
        pf_task=pf(pnl), pf_econ=econ, pf_econ_net=econ_net, win_rate=len(wins) / len(pnl) if pnl else None,
        avg_win=aw, avg_loss=al, payoff=(aw / -al) if wins and losses and al else None,
        trades=len(pnl), n_win=len(wins), n_loss=len(losses), realized=sum(pnl), unrealized=sum(unreal),
        divs=e.divs, exposure=e.expo_sum / e.bars,
        hold_cal_mean=sum(cd) / len(cd) if cd else None, hold_cal_median=q(cd, 0.5), hold_cal_p90=q(cd, 0.9),
        hold_cal_max=cd[-1] if cd else None, hold_td_mean=sum(td) / len(td) if td else None,
        hold_hist=hold_hist, ret_hist=ret_hist, by_reason=why, buy_paths=paths, years=years_ret,
        end_shares=e.shares, end_price=last, end_value=e.shares * last,
        end_layers=[(x.tier, x.q, round(x.p, 1), date.fromordinal(int(x.born)).isoformat()) for x in e.stack],
        end_core=e.core, end_reserve=e.reserve, end_vault=e.vault, f_events=e.f_events,
        cash_uses=len(e.cash_log), cash_reserve_sum=sum(x[5] for x in e.cash_log),
        cash_vault_sum=sum(x[6] for x in e.cash_log), cash_days=sorted({x[0] for x in e.cash_log}),
        blocked_days=e.blocked_days, peak_use=e.peak_use, peak_use_day=e.peak_use_day,
        min_reserve=min([x[7] for x in e.cash_log], default=cfg.seed - e.base),
        core_base=e.base, layer_budget=e.budget, **n)


def buy_hold(path, cfg, end):
    """첫 거래 봉 시가에 시드 전액 매수 후 보유 (수수료 포함, 분배금 포함)."""
    cash = q = None
    divs = 0.0
    curve, peak, worst_min = [], cfg.seed, 0.0
    for day, reg, _ in read_days(path, end, start=cfg.start):
        if q is None:
            t = tick(reg[0][1], cfg.etf, day, cfg.market)
            px = math.ceil(reg[0][1] / t - 1e-9) * t
            q = int(cfg.seed // (px * (1 + FEE)))
            cash = cfg.seed - q * px * (1 + FEE)
        divs += cfg.divs.get(day, 0) * q
        for b in reg:
            eq = cash + divs + q * b[4]
            peak = max(peak, eq)
            worst_min = max(worst_min, 1 - eq / peak)
        curve.append((day, eq))
    final = curve[-1][1]
    years = (date.fromisoformat(curve[-1][0]) - date.fromisoformat(curve[0][0])).days / 365.25
    cagr = (final / cfg.seed) ** (1 / years) - 1
    md, span = mdd(curve, cfg.seed)
    return dict(final=final, ret=final / cfg.seed - 1, cagr=cagr, mdd=md, mdd_span=span, mdd_min=worst_min,
                ret_mdd=(final / cfg.seed - 1) / md, calmar=cagr / md, calmar_min=cagr / worst_min, shares=q)


def run(path, cfg, end):
    e = Engine(cfg)
    for day, reg, ext in read_days(path, end, cfg.nxt, cfg.start):
        e.run_day(day, reg, ext)
    return e
