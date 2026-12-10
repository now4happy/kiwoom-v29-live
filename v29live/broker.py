"""키움 주문 수명주기: 주문 전 확인 -> 기록장 SENDING -> 전송 -> (다음 봉) 잔량 취소 -> 체결 확인.

규칙
- 주문 응답 불명(타임아웃 등)은 다시 보내지 않는다. 미체결(ka10075)·주문내역(kt00007)에서 같은 주문을 찾는다.
- 체결 수량·평균가는 체결(ka10076)의 해당 주문번호 합계. 주문내역(kt00007)의 체결수량과 다르면 확정하지 않는다.
- 주문가능수량(매도: 매매가능수량, 매수: 100%종목주문가능금액)을 넘는 주문은 보내지 않는다.
- 계좌 보유수량이 이 프로그램 DB 수량과 다르거나, 같은 종목에 이 프로그램 것이 아닌 미체결이 있으면
  다른 프로그램(매직스플릿)·수동 주문과 겹친 것으로 보고 그 종목 주문을 멈춘다.
"""
from datetime import datetime

from .kiwoom_client import KiwoomError, OrderRejected, OrderUnknown
from .trader import FEE

DONE, WAIT, HALT = "done", "wait", "halt"


def _join(a, b):
    return "%s | %s" % (a, b) if a else b


def _no(x):
    return str(x or "").strip().lstrip("0")


class Broker:
    def __init__(self, client, store, cfg, log, now):
        self.c, self.s, self.cfg, self.log, self.now = client, store, cfg, log, now
        self.mode = cfg["mode"]
        self.account = "%s(%s)" % (cfg.get("account_label") or "계좌", "real" if self.mode == "real" else "mock")

    def _ts(self):
        return self.now().isoformat(timespec="seconds")

    # ---------- 주문 전 ----------
    def prepare(self, code, od, day, m, quote_end, own_qty, blocked_reason=None):
        """-> (order_id, None) 보낼 준비 완료 / (order_id, 사유) 보내지 않음(BLOCKED 로 기록)."""
        side = od[0]
        price = int(od[1])
        qty = od[2] if side == "B" else sum(x.q for x in od[2])
        reason = blocked_reason
        info = ""
        if not reason:
            age = (self.now() - quote_end).total_seconds()
            if age > self.cfg["market"]["max_quote_age_s"] or age < -5:
                reason = "오래된 시세 (%.0f초)" % age
        if not reason:
            try:
                reason, info = self._checks(code, side, qty, price, own_qty)
            except KiwoomError as e:
                reason = "주문 전 조회 실패: %s" % e
        state = "BLOCKED" if reason else "SENDING"
        oid = self.s.new_order(code, side, qty, price, state, self._ts(), day, m, self.mode, reason or info)
        if reason:
            self.log("warning", "[ORDER-SKIP] %s %s %s주 @%s: %s" % (code, side, qty, price, reason))
        else:
            self.log("info", "[ORDER-PRE] mode=%s 계좌=%s 종목=%s %s %s주 지정가 %s원 봉=%s %02d:%02d 시각=%s %s" % (
                self.mode, self.account, code, "매수" if side == "B" else "매도", qty, format(price, ","),
                day, m // 60, m % 60, self._ts(), info))
        return oid, reason

    def _checks(self, code, side, qty, price, own_qty):
        opens = [o for o in self.c.open_orders() if o["code"] == code]
        if opens:
            mine = self.s.known_ord_nos()
            foreign = [o for o in opens if _no(o["ord_no"]) not in mine]
            return ("CONFLICT:같은 종목에 이 프로그램 것이 아닌 미체결 %d건" % len(foreign) if foreign
                    else "같은 종목 미체결 %d건 남음" % len(opens)), ""
        hold = self.c.holdings()
        rq, able = hold.get(code, (0, 0))
        if rq != own_qty:
            return "CONFLICT:계좌 보유 %s주 != DB %s주 (다른 프로그램·수동 거래 의심)" % (rq, own_qty), ""
        if side == "S":
            if qty > able or qty > own_qty:
                return "매도 %s주 > 매매가능 %s주 / DB %s주" % (qty, able, own_qty), ""
            return "", "매매가능 %s주 미체결 0 보유(계좌/DB) %s/%s" % (able, rq, own_qty)
        cash = self.c.orderable_cash()
        need = qty * price * (1 + FEE)
        reserve = float(self.cfg["risk"].get("min_cash_reserve_krw") or 0)
        if need + reserve > cash:
            return "주문가능금액 부족 %.0f < %.0f(+보존 %.0f)" % (cash, need, reserve), ""
        return "", "주문가능금액 %s원 미체결 0 보유(계좌/DB) %s/%s" % (format(int(cash), ","), rq, own_qty)

    # ---------- 전송 ----------
    def send(self, oid):
        o = self.s.order(oid)
        try:
            ord_no = self.c.limit_order(o["side"], o["code"], int(o["qty"]), int(o["price"]))
        except OrderRejected as e:
            self.s.update_order(oid, state="REJECTED", note=str(e))
            self.log("error", "[ORDER-REJECTED] #%s %s: %s" % (oid, o["code"], e))
            return "REJECTED"
        except OrderUnknown as e:
            self.s.update_order(oid, state="UNKNOWN", note=str(e))
            self.log("error", "[ORDER-UNKNOWN] #%s %s: %s (재전송하지 않고 조회로 확인)" % (oid, o["code"], e))
            return "UNKNOWN"
        self.s.update_order(oid, state="ACCEPTED", ord_no=ord_no)
        self.log("info", "[ORDER-ACCEPTED] #%s %s 주문번호 %s" % (oid, o["code"], ord_no))
        return "ACCEPTED"

    # ---------- 다음 봉: 정리 ----------
    def settle(self, oid):
        """-> (DONE, qty, avg_px) / (WAIT, 사유) / (HALT, 사유)"""
        o = self.s.order(oid)
        st = o["state"]
        if st in ("BLOCKED", "REJECTED", "NOT_FOUND"):
            return DONE, 0, 0.0
        if st == "DONE":
            return DONE, int(o["filled_qty"] or 0), float(o["avg_px"] or 0)
        checks = int(o["checks"] or 0) + 1
        self.s.update_order(oid, checks=checks)
        risk = self.cfg["risk"]
        ymd = (o["bar_day"] or self._ts()[:10]).replace("-", "")
        if st in ("SENDING", "UNKNOWN"):
            opens = self.c.open_orders()
            hist = self.c.order_history(ymd)
            mine = self.s.known_ord_nos()
            cand = {}
            for r in opens + hist:
                if (r["code"] == o["code"] and r["side"] == o["side"] and r["qty"] == o["qty"]
                        and int(r["price"]) == int(o["price"]) and _no(r["ord_no"]) not in mine
                        and not _no(r.get("orig"))):
                    cand[_no(r["ord_no"])] = r["ord_no"]
            if len(cand) > 1:
                return HALT, "응답 불명 주문 후보가 %d건 (자동 판단 불가)" % len(cand)
            if len(cand) == 1:
                ord_no = list(cand.values())[0]
                self.s.update_order(oid, state="ACCEPTED", ord_no=ord_no, note="응답 불명 -> 조회로 주문번호 확인")
                self.log("warning", "[ORDER-FOUND] #%s 응답 불명 주문을 주문번호 %s 로 확인" % (oid, ord_no))
                st = "ACCEPTED"
            elif checks >= risk["unknown_order_grace_bars"]:
                self.s.update_order(oid, state="NOT_FOUND", filled_qty=0)
                self.log("warning", "[ORDER-NOT-FOUND] #%s %d회 조회에도 없음 -> 미접수로 처리" % (oid, checks))
                return DONE, 0, 0.0
            else:
                return WAIT, "응답 불명 주문 확인 중 (%d회)" % checks
        o = self.s.order(oid)
        if o["state"] == "ACCEPTED":
            try:
                self.c.cancel(o["code"], o["ord_no"])
                self.s.update_order(oid, state="CANCELING")
            except OrderRejected as e:      # 이미 전량 체결 등. 조회로 확인
                self.s.update_order(oid, state="CANCELING", note=_join(o["note"], "취소 거부: %s" % e))
            except OrderUnknown as e:
                self.s.update_order(oid, state="CANCELING", note=_join(o["note"], "취소 응답 불명: %s" % e))
        opens = self.c.open_orders()
        if any(_no(r["ord_no"]) == _no(o["ord_no"]) and r["remain"] > 0 for r in opens):
            if checks >= risk["cancel_wait_bars"] + risk["unknown_order_grace_bars"]:
                return HALT, "취소 후에도 미체결 잔량이 남음 (주문번호 %s)" % o["ord_no"]
            return WAIT, "취소 확인 대기"
        fills = [f for f in self.c.fills() if _no(f["ord_no"]) == _no(o["ord_no"])]
        qty = sum(f["qty"] for f in fills)
        amt = sum(f["qty"] * f["price"] for f in fills)
        hist = [h for h in self.c.order_history(ymd) if _no(h["ord_no"]) == _no(o["ord_no"])]
        if hist and hist[0]["filled"] != qty:
            if checks >= risk["cancel_wait_bars"] + risk["unknown_order_grace_bars"]:
                return HALT, "체결 수량 불일치 (ka10076 %s / kt00007 %s)" % (qty, hist[0]["filled"])
            return WAIT, "체결 수량 대조 대기"
        if qty > o["qty"]:
            return HALT, "주문 수량보다 많은 체결 %s > %s" % (qty, o["qty"])
        avg = amt / qty if qty else 0.0
        self.s.update_order(oid, state="DONE", filled_qty=qty, avg_px=avg)
        if 0 < qty < o["qty"]:
            self.log("warning", "[PARTIAL] #%s %s %s/%s주 체결 @%.2f" % (oid, o["code"], qty, o["qty"], avg))
        return DONE, qty, avg

    # ---------- 시작 시 대조 ----------
    def startup_check(self, code, own_qty, linked_oid):
        """-> 사유('' 이면 정상). 미체결이 이 프로그램 것인지, 보유수량이 DB와 같은지."""
        db_open = [o for o in self.s.open_orders(code) if o["id"] != linked_oid]
        if db_open:
            return "DB에 엔진과 연결되지 않은 미정리 주문 #%s (수동 확인 필요)" % db_open[0]["id"]
        opens = [o for o in self.c.open_orders() if o["code"] == code]
        mine = self.s.known_ord_nos()
        foreign = [o for o in opens if _no(o["ord_no"]) not in mine]
        if foreign:
            return "CONFLICT:이 프로그램 것이 아닌 미체결 %d건" % len(foreign)
        if linked_oid is None:
            rq, _ = self.c.holdings().get(code, (0, 0))
            if rq != own_qty:
                return "CONFLICT:계좌 보유 %s주 != DB %s주" % (rq, own_qty)
        return ""


def kst_now_factory(tz):
    return lambda: datetime.now(tz)
