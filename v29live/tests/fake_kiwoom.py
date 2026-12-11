"""가짜 키움 서버(전송 함수). 네트워크를 쓰지 않는다. 실전 호스트 요청이 오면 바로 실패시킨다.

- 분봉: 시험이 정한 '지금' 이전에 끝난 봉 + 진행 중 봉 1개를 준다(키움 표기 start/end 선택).
- 주문: 지정가 접수. 체결은 fill_policy 가 정한다. 기본값은 엔진 원본과 같은 규칙
  (주문 뒤 첫 거래 봉의 시가가 지정가 이내면 그 시가(호가 반올림), 아니면 미체결).
- 장애 주입: timeout_after_accept / timeout_before_accept / reject_next / token_error_once
"""
import json
from datetime import datetime, timedelta, timezone

from v29live import engine_v29 as v29

KST = timezone(timedelta(hours=9))
BROWSER_UA_PREFIX = "Mozilla/5.0"
FAKE_ACCOUNT = "0000000001"                   # 가짜 계좌번호(실계좌 아님)


class FakeKiwoom:
    def __init__(self, bars_by_code, now, label="start", etf=True, market="KOSPI", cash=10 ** 10, holdings=None):
        """bars_by_code: {code: [(day 'YYYY-MM-DD', m(엔진 라벨=끝 분), o,h,l,c,v)]}"""
        self.bars = bars_by_code
        self.now = now
        self.label = label
        self.etf, self.market = etf, market
        self.cash = cash
        self.hold = dict(holdings or {})          # code -> qty
        self.orders = {}                          # ord_no -> dict
        self.fill_rows = []
        self.calls = []                           # (api_id, body)
        self.hosts = set()
        self.uas = set()
        self.seq = 1000
        self.timeout_after_accept = 0
        self.timeout_before_accept = 0
        self.hide_open_orders = False
        self.hide_order_history = False
        self.delay_fills = False
        self.timeout_before_cancel = False
        self.timeout_after_cancel = False
        self.omit_sellable_quantity = False
        self.reject_next = 0
        self.token_error_once = False
        self.tokens = 0
        self.fill_policy = self.engine_rule
        self.partial = None                       # 정수면 그 수량까지만 체결
        self.foreign_open = []                    # 다른 프로그램 미체결 흉내

    # ---- 시각 ----
    def _end(self, day, m):
        return datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=KST) + timedelta(minutes=m)

    def _index(self, code):
        idx = self.__dict__.setdefault("_idx", {})
        if code not in idx:
            by_day = {}
            for b in self.bars.get(code, []):
                by_day.setdefault(b[0], []).append((self._end(b[0], b[1]), b))
            idx[code] = by_day
        return idx[code]

    def visible(self, code):
        """오늘(시험 시각 기준) 봉 중 끝난 것 + 진행 중 1개. 실제 키움은 최근 약 900봉을 준다."""
        now = self.now()
        out = []
        for end, b in self._index(code).get(now.date().isoformat(), []):
            if end - timedelta(minutes=1) <= now:
                out.append(b)
        return out

    # ---- 전송 ----
    def __call__(self, url, body, headers, timeout):
        host = url.split("/")[2]
        self.hosts.add(host)
        if host != "mockapi.kiwoom.com":
            raise AssertionError("가짜 서버 밖 호스트 요청: " + host)
        ua = headers.get("User-Agent", "")
        self.uas.add(ua)
        if not ua.startswith(BROWSER_UA_PREFIX):
            return {"return_code": 400, "return_msg": "Request Blocked"}, {}
        path = "/" + "/".join(url.split("/")[3:])
        api = headers.get("api-id")
        self.calls.append((api, dict(body)))
        if path == "/oauth2/token":
            self.tokens += 1
            exp = (self.now().astimezone(KST) + timedelta(hours=24)).strftime("%Y%m%d%H%M%S")
            return {"return_code": 0, "token": "tok%d" % self.tokens, "expires_dt": exp}, {}
        if not headers.get("authorization", "").startswith("Bearer tok"):
            return {"return_code": 3, "return_msg": "no token"}, {}
        if self.token_error_once and api not in ("kt10000", "kt10001", "kt10003"):
            self.token_error_once = False
            return {"return_code": 8005, "return_msg": "토큰이 유효하지 않습니다"}, {}
        fn = getattr(self, "api_" + api)
        return fn(body)

    def ok(self, **kw):
        return dict(return_code=0, return_msg="정상", **kw), {"cont-yn": "N"}

    # ---- 조회 ----
    def api_ka10080(self, body):
        code = body["stk_cd"]
        rows = []
        for day, m, o, h, l, c, v in self.visible(code):
            mm = m - 1 if self.label == "start" else m
            ts = day.replace("-", "") + "%02d%02d00" % divmod(mm, 60)
            rows.append(dict(cntr_tm=ts, open_pric="+%d" % o, high_pric="+%d" % h, low_pric="-%d" % l,
                             cur_prc="+%d" % c, trde_qty=str(int(v))))
        rows.reverse()                            # 키움은 최근 것부터
        return self.ok(stk_min_pole_chart_qry=rows)

    def api_kt00001(self, body):
        return self.ok(**{"100stk_ord_alow_amt": "%015d" % int(self.cash), "ord_alow_amt": str(int(self.cash))})

    def api_kt00018(self, body):
        held = {}
        for c, q in self.hold.items():
            held[c] = q
        rows = []
        for c, q in held.items():
            if q:
                locked = sum(o["remain"] for o in self.orders.values() if o["code"] == c and o["side"] == "S")
                rows.append(dict(stk_cd="A" + c, rmnd_qty=str(q), trde_able_qty=str(q - locked)))
        if self.omit_sellable_quantity:
            for row in rows:
                del row["trde_able_qty"]
        return self.ok(acnt_evlt_remn_indv_tot=rows)

    def api_ka10075(self, body):
        if self.hide_open_orders:
            return self.ok(oso=[])
        rows = [dict(ord_no=o["ord_no"], stk_cd=o["code"], io_tp_nm="+매수" if o["side"] == "B" else "-매도",
                     ord_qty=str(o["qty"]), oso_qty=str(o["remain"]), ord_pric=str(o["price"]),
                     tm=o["at"].strftime("%H%M%S"), stex_tp=o.get("exchange", "1"),
                     acnt_no=o.get("account", FAKE_ACCOUNT))
                for o in self.orders.values() if o["remain"] > 0]
        rows += self.foreign_open
        return self.ok(oso=rows)

    def api_ka10076(self, body):
        if self.delay_fills:
            return self.ok(cntr=[])
        return self.ok(cntr=[dict(ord_no=r[0], stk_cd=r[1], cntr_qty=str(r[2]), cntr_pric=str(r[3]))
                             for r in self.fill_rows])

    def api_kt00007(self, body):
        if self.hide_order_history:
            return self.ok(acnt_ord_cntr_prps_dtl=[])
        rows = []
        for o in self.orders.values():
            if o.get("kind") == "cancel":
                rows.append(dict(ord_no=o["ord_no"], stk_cd=o["code"], io_tp_nm="매수취소", ord_qty="0",
                                 cntr_qty="0", cntr_uv="0", ord_remnq="0", ord_uv="0", ori_ord=o["orig"]))
                continue
            filled = sum(r[2] for r in self.fill_rows if r[0] == o["ord_no"])
            amt = sum(r[2] * r[3] for r in self.fill_rows if r[0] == o["ord_no"])
            rows.append(dict(ord_no=o["ord_no"], stk_cd="A" + o["code"],
                             io_tp_nm="+매수" if o["side"] == "B" else "-매도", ord_qty=str(o["qty"]),
                             cntr_qty=str(filled), cntr_uv=str(int(amt / filled) if filled else 0),
                             ord_remnq=str(o["remain"]), ord_uv=str(o["price"]), ori_ord="",
                             ord_tm=o["at"].strftime("%H:%M:%S"), dmst_stex_tp=o.get("exchange", "KRX"),
                             comm_ord_tp=o.get("channel", "REST API")))   # kt00007 명세에는 acnt_no 가 없다
        return self.ok(acnt_ord_cntr_prps_dtl=rows)

    # ---- 주문 ----
    def _accept(self, side, body):
        self.seq += 1
        no = "%07d" % self.seq
        o = dict(ord_no=no, code=body["stk_cd"], side=side, qty=int(body["ord_qty"]), remain=int(body["ord_qty"]),
                 price=int(body["ord_uv"]), at=self.now(), kind="order")
        assert body["trde_tp"] == "0" and body["dmst_stex_tp"] == "KRX"
        self.orders[no] = o
        return no

    def _order(self, side, body):
        if self.reject_next:
            self.reject_next -= 1
            return {"return_code": 1517, "return_msg": "입력 값 형식 오류(가짜)"}, {}
        if self.timeout_before_accept:
            self.timeout_before_accept -= 1
            raise TimeoutError("timed out")
        no = self._accept(side, body)
        if self.timeout_after_accept:
            self.timeout_after_accept -= 1
            raise TimeoutError("timed out")
        return self.ok(ord_no=no)

    def api_kt10000(self, body):
        return self._order("B", body)

    def api_kt10001(self, body):
        return self._order("S", body)

    def api_kt10003(self, body):
        if self.timeout_before_cancel:
            raise TimeoutError("cancel response unavailable")
        o = self.orders.get(body["orig_ord_no"])
        if not o:
            return {"return_code": 1, "return_msg": "원주문 없음"}, {}
        self.match(o)                              # 취소 직전까지 체결된 것 반영
        if o["remain"] <= 0:
            return {"return_code": 1, "return_msg": "취소할 잔량 없음"}, {}
        o["remain"] = 0
        self.seq += 1
        no = "%07d" % self.seq
        self.orders[no] = dict(ord_no=no, code=o["code"], side=o["side"], qty=0, remain=0, price=0,
                               kind="cancel", orig=o["ord_no"], at=self.now())
        if self.timeout_after_cancel:
            raise TimeoutError("cancel response lost after acceptance")
        return self.ok(ord_no=no)

    # ---- 체결 ----
    def match(self, o):
        if o.get("matched") or o["remain"] <= 0:
            return
        q, px = self.fill_policy(o)
        if q is None:
            return                                 # 아직 판단할 봉 없음
        o["matched"] = True
        if self.partial is not None:
            q = min(q, self.partial)
        if q <= 0:
            return
        o["remain"] -= q
        self.fill_rows.append((o["ord_no"], o["code"], q, px))
        if o["side"] == "B":
            self.hold[o["code"]] = self.hold.get(o["code"], 0) + q
            self.cash -= q * px * 1.0007
        else:
            self.hold[o["code"]] = self.hold.get(o["code"], 0) - q
            self.cash += q * px * (1 - 0.0007)

    def engine_rule(self, o):
        """주문 뒤 첫 거래 봉(이미 끝난 것)에 엔진 limit_fill('open') 을 적용."""
        now = self.now()
        for end, (day, m, op, h, l, c, v) in self._index(o["code"]).get(o["at"].date().isoformat(), []):
            if end <= o["at"]:
                continue
            if end > now:
                return None, 0                     # 다음 거래 봉이 아직 안 끝남
            if day != o["at"].date().isoformat():
                return 0, 0
            px = v29.limit_fill(o["side"], "open", o["price"], op, h, l)
            if px is None:
                return 0, 0
            t = v29.tick(px, self.etf, day, self.market)
            import math
            px = math.ceil(px / t - 1e-9) * t if o["side"] == "B" else math.floor(px / t + 1e-9) * t
            return o["qty"], px
        return None, 0

    def sent_orders(self):
        return [c for c in self.calls if c[0] in ("kt10000", "kt10001")]


def bars_from_csv(path, start=None, end="9999-12-31"):
    """Toss CSV -> {day: [(m,o,h,l,c,v)]} (엔진 read_days 와 같은 걸러내기)."""
    out = {}
    for day, reg, _ in v29.read_days(path, end, False, start):
        out[day] = reg
    return out


def synth_csv(path, days, seed=1, start_px=10000.0, drift=-0.00002, vol=0.0025):
    """결정적 합성 1분봉 CSV (Toss 형식). 일부 분은 거래량 0."""
    import random
    rnd = random.Random(seed)
    px = start_px
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("timestamp,open,high,low,close,volume\n")
        for day in days:
            op, cl = v29.session(day)                 # 수능일·연초 개장 시각 반영
            for m in range(op + 1, cl + 1):
                o = px
                c = max(100.0, o * (1 + drift + rnd.gauss(0, vol)))
                h = max(o, c) * (1 + abs(rnd.gauss(0, vol / 2)))
                l = min(o, c) * (1 - abs(rnd.gauss(0, vol / 2)))
                v = 0 if rnd.random() < 0.03 else rnd.randint(100, 5000)
                tick = 5 if o >= 2000 else 1
                o, h, l, c = (round(x / tick) * tick for x in (o, h, l, c))
                h, l = max(h, o, c), min(l, o, c)
                f.write("%sT%02d:%02d:00.000+09:00,%d,%d,%d,%d,%d\n" % (day, m // 60, m % 60, o, h, l, c, v))
                px = c
    return path


def dumps(x):
    return json.dumps(x, ensure_ascii=False)
