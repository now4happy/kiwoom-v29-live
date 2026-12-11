"""키움 주문 수명주기: 주문 전 확인 -> 기록장 SENDING -> 전송 -> (다음 봉) 잔량 취소 -> 체결 확인.

규칙
- 주문 응답 불명(타임아웃 등)은 다시 보내지 않는다. 미체결(ka10075)·주문내역(kt00007)에서 같은 주문을 찾는다.
- 체결 수량·평균가는 체결(ka10076)의 해당 주문번호 합계. 주문내역(kt00007)의 체결수량과 다르면 확정하지 않는다.
- 주문가능수량(매도: 매매가능수량, 매수: 100%종목주문가능금액)을 넘는 주문은 보내지 않는다.
- 계좌 보유수량이 이 프로그램 DB 수량과 다르거나, 같은 종목에 이 프로그램 것이 아닌 미체결이 있으면
  다른 프로그램(매직스플릿)·수동 주문과 겹친 것으로 보고 그 종목 주문을 멈춘다.
"""
import re
from datetime import datetime
from math import isfinite

from .kiwoom_client import KST, KiwoomError, OrderRejected, OrderUnknown
from .trader import FEE

DONE, WAIT, HALT = "done", "wait", "halt"
SUBMIT_WINDOW_S = 10
RECOVERY_CONFLICT = "CONFLICT:"
REST_CHANNELS = {"REST API", "RESTAPI"}


def candidate_time(ymd, value):
    value = value.replace(":", "")
    try:
        if re.fullmatch(r"[0-9]{6}", value):
            value = ymd + value
        if re.fullmatch(r"[0-9]{14}", value):
            return datetime.strptime(value, "%Y%m%d%H%M%S").replace(tzinfo=KST)
    except ValueError:
        pass
    return None


def _join(a, b):
    return "%s | %s" % (a, b) if a else b


def _no(x):
    return str(x or "").strip().lstrip("0")


class Broker:
    def __init__(self, client, store, cfg, log, now):
        self.c, self.s, self.cfg, self.log, self.now = client, store, cfg, log, now
        self.mode = cfg["mode"]
        self.account_no = (cfg.get("account_no") or "").replace("-", "")
        self.account = "%s(%s)" % (cfg.get("account_label") or "계좌", "real" if self.mode == "real" else "mock")

    def _ts(self):
        return self.now().isoformat(timespec="seconds")

    # ---------- 주문 전 ----------
    def prepare(self, code, od, day, m, quote_end, own_qty, blocked_reason=None):
        """-> (order_id, None) 보낼 준비 완료 / (order_id, 사유) 보내지 않음(BLOCKED 로 기록)."""
        side = od[0]
        price = int(od[1])
        qty = od[2] if side == "B" else sum(x.q for x in od[2])
        reason = blocked_reason or self.s.get("halts", {}).get(code)
        if not reason and self.s.open_orders(code):
            reason = "미정리 주문이 남아 있음"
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
        if not reason:
            # Broker reads (and their retries) take time: the quote must still be fresh when the order is sent.
            age = (self.now() - quote_end).total_seconds()
            if age > self.cfg["market"]["max_quote_age_s"]:
                reason = "주문 전 조회 중 시세가 오래됨 (%.0f초)" % age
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
            if able is None:
                return "매매가능수량(trde_able_qty) 누락 또는 형식 오류", ""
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
        if not self.s.mark_submitting(oid, self._ts()):
            return self.s.order(oid)["state"]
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

    def _unknown_candidates(self, order, ymd, opens, hist, mine):
        """Match by order number, requiring consistent identity across all available observations.

        Field evidence (Kiwoom REST spec): ka10075 rows carry acnt_no/stex_tp/stex_tp_txt/sor_yn and kt00007 rows
        carry dmst_stex_tp/comm_ord_tp but no account number. Both queries are scoped to the token's account.
        - account: every observed acnt_no must equal account_no; an observed acnt_no with no configured
          account_no cannot be verified -> conflict. Absent everywhere -> token account scope only.
        - exchange: at least one row must state the exchange and every stated exchange must be KRX.
        - channel: the kt00007 row must state comm_ord_tp and it must be a REST channel.
        A missing exchange or channel is missing evidence and is treated as a conflict (HALT, no link).
        """
        at = order["submitted_at"]
        if not at:
            return {}, set()
        submitted = datetime.fromisoformat(at).astimezone(KST)
        grouped = {}
        history_ids = {_no(r["ord_no"]) for r in hist}
        for row in opens + hist:
            no = _no(row["ord_no"])
            if no and no not in mine:
                grouped.setdefault(no, []).append(row)

        candidates, conflicts = {}, set()
        for no, rows in grouped.items():
            same_order = [r["code"] == order["code"] and r["side"] == order["side"]
                          and r["qty"] == order["qty"] and r["price"] == order["price"]
                          and not _no(r.get("orig")) for r in rows]
            if not any(same_order):
                continue
            observed_times = [candidate_time(ymd, r["order_time"]) for r in rows if r["order_time"]]
            in_window = [t is not None and -1 <= (t - submitted).total_seconds() <= SUBMIT_WINDOW_S
                         for t in observed_times]
            if not observed_times or any(t is None for t in observed_times):
                conflicts.add(no)
                continue
            if not any(in_window):
                continue
            accounts = {r["account"] for r in rows if r["account"]}
            wrong_account = bool(accounts) and (len(accounts) > 1 or accounts != {self.account_no})
            exchanges = {ex for r in rows for ex in r["exchanges"]}
            channels = [r["channel"] for r in hist if _no(r["ord_no"]) == no]
            not_rest = any(ch not in REST_CHANNELS for ch in channels)     # '' (missing) is not REST either
            if (not all(same_order) or not all(in_window) or wrong_account
                    or exchanges != {"KRX"} or not_rest):
                conflicts.add(no)
            elif no in history_ids:
                candidates[no] = rows[0]["ord_no"]
        return candidates, conflicts

    # ---------- 다음 봉: 정리 ----------
    def settle(self, oid, own_qty):
        """-> (DONE, qty, avg_px) / (WAIT, 사유) / (HALT, 사유)"""
        o = self.s.order(oid)
        st = o["state"]
        if st in ("BLOCKED", "REJECTED"):
            return DONE, 0, 0.0
        if st == "HALT" and (o["note"] or "").startswith(RECOVERY_CONFLICT):
            return HALT, o["note"][len(RECOVERY_CONFLICT):]
        if st == "DONE":
            return DONE, int(o["filled_qty"] or 0), float(o["avg_px"] or 0)
        checks = int(o["checks"] or 0) + 1
        self.s.update_order(oid, checks=checks)
        risk = self.cfg["risk"]
        unknown = st in ("SENDING", "UNKNOWN", "HALT", "NOT_FOUND")
        limit = risk["unknown_order_grace_bars"]
        if not unknown:
            limit += risk["cancel_wait_bars"]

        def unresolved(reason, force_halt=False):
            if force_halt or checks >= limit:
                if unknown and not self.s.order(oid)["ord_no"]:
                    self.s.update_order(oid, state="HALT")
                return HALT, reason
            return WAIT, reason

        ymd = (o["bar_day"] or o["created_at"][:10]).replace("-", "")
        try:
            if unknown:
                opens = self.c.open_orders()
                hist = self.c.order_history(ymd)
                mine = self.s.known_ord_nos()
                cand, conflicts = self._unknown_candidates(o, ymd, opens, hist, mine)
                foreign_opens = {_no(row["ord_no"]) for row in opens
                                 if row["code"] == o["code"] and _no(row["ord_no"]) not in mine}
                # Any other order of this account on the managed symbol today (not ours, not a cancel of ours)
                # breaks the operating rule that managed symbols are not shared, so ownership cannot be inferred.
                foreign_hist = {_no(row["ord_no"]) for row in hist
                                if row["code"] == o["code"] and _no(row["ord_no"]) not in mine
                                and _no(row.get("orig")) not in mine}
                # Unconfirmed open rows may represent an order missing from history.
                # Wait for history if a single plausible open row is still propagating.
                overlap = len(cand.keys() | foreign_opens | foreign_hist) > 1
                if conflicts or overlap:
                    reason = "응답 불명 주문의 식별 정보 불일치·누락 또는 외부 주문 중복"
                    self.s.update_order(oid, state="HALT", note=RECOVERY_CONFLICT + reason)
                    return HALT, reason
                if cand and self.cfg["risk"].get("unknown_order_link", "sole_candidate") == "halt":
                    reason = ("응답 불명 주문 후보 1건(주문번호 %s): 자동 연결 꺼짐(risk.unknown_order_link=halt), "
                              "수동 확인" % next(iter(cand.values())))
                    self.s.update_order(oid, state="HALT", note=RECOVERY_CONFLICT + reason)
                    return HALT, reason
                if len(cand) != 1:
                    fills = self.c.fills()
                    holding, _ = self.c.holdings().get(o["code"], (0, None))
                    unmatched = sum(f["code"] == o["code"] and _no(f["ord_no"]) not in mine for f in fills)
                    return unresolved("응답 불명 주문 후보 %d건, 미연결 체결 %d건, 보유 %d/DB %d주"
                                      % (len(cand), unmatched, holding, own_qty),
                                      force_halt=holding != own_qty or unmatched > 0 or not o["submitted_at"])
                ord_no = next(iter(cand.values()))
                self.s.update_order(oid, state="ACCEPTED", ord_no=ord_no,
                                    note="응답 불명 -> 조회로 주문번호 확인")
                self.log("warning", "[ORDER-FOUND] #%s 주문번호 %s" % (oid, ord_no))
                o = self.s.order(oid)

            if o["state"] == "ACCEPTED":
                # Persist intent before the non-idempotent cancel request.
                self.s.update_order(oid, state="CANCELING", cancel_at=self._ts())
                self.log("info", "[CANCEL-SEND] #%s %s 주문번호 %s 시각=%s 제출=%s" % (
                    oid, o["code"], o["ord_no"], self._ts(), o["submitted_at"]))
                try:
                    self.c.cancel(o["code"], o["ord_no"])
                except (OrderRejected, OrderUnknown) as e:
                    self.s.update_order(oid, note=_join(o["note"], str(e)))

            no = _no(o["ord_no"])
            opens = self.c.open_orders()
            if any(_no(r["ord_no"]) == no for r in opens):
                return unresolved("취소 확인 대기 (주문번호 %s)" % o["ord_no"])
            fills = [f for f in self.c.fills() if _no(f["ord_no"]) == no]
            if any(f["code"] != o["code"] or not f["qty"] or not isfinite(f["price"]) or f["price"] <= 0
                   for f in fills):
                return unresolved("유효하지 않은 체결 내역", force_halt=True)
            qty = sum(f["qty"] for f in fills)
            amt = sum(f["qty"] * f["price"] for f in fills)
            hist = [h for h in self.c.order_history(ymd) if _no(h["ord_no"]) == no]
            if not hist:
                return unresolved("주문이력(kt00007)에 일치하는 주문 없음")
            if any(h["code"] != o["code"] or h["side"] != o["side"] or h["qty"] != o["qty"]
                   or h["remain"] != 0 or h["filled"] != qty for h in hist):
                return unresolved("주문이력 잔량·체결수량 대조 대기 (ka10076 %s주)" % qty)
            if qty > o["qty"]:
                return unresolved("주문 수량을 초과한 체결 내역", force_halt=True)
            holding, _ = self.c.holdings().get(o["code"], (0, None))
            expected = own_qty + (qty if o["side"] == "B" else -qty)
            if holding != expected:
                return unresolved("체결 반영 후 예상 보유 %d주 / 키움 보유 %d주" % (expected, holding))
        except KiwoomError as e:
            return unresolved("주문 대조 조회 실패: %s" % e)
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
        linked = self.s.order(linked_oid) if linked_oid is not None else None
        recovering = linked and linked["submitted_at"] and not linked["ord_no"]
        if foreign and not recovering:
            return "CONFLICT:이 프로그램 것이 아닌 미체결 %d건" % len(foreign)
        if linked_oid is None:
            rq, _ = self.c.holdings().get(code, (0, 0))
            if rq != own_qty:
                return "CONFLICT:계좌 보유 %s주 != DB %s주" % (rq, own_qty)
        return ""


def kst_now_factory(tz):
    return lambda: datetime.now(tz)
