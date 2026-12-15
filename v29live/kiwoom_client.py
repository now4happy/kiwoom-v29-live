"""키움 REST 클라이언트 (v29 실전용). 패턴은 저장소 kiwoom.py / bot_office/kiwoom_minute_probe.py 를 따른다:
브라우저 User-Agent(토큰 발급 au10001 포함 모든 호출), 리다이렉트 미추종, 연속조회 cont-yn/next-key,
주문 응답 불명은 OrderUnknown 으로 올리고 재전송하지 않는다.

이 프로그램은 토큰 폐기(au10002)를 부르지 않는다. 같은 앱키를 쓰는 매직스플릿의 토큰을 지우지 않기 위해서다.
필드 이름은 키움 REST 문서 기준이며 실제 서버로는 확인하지 않았다(REPORT 의 '미확인' 참고).
"""
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from contextlib import suppress
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))

BASES = {"mock": "https://mockapi.kiwoom.com", "real": "https://api.kiwoom.com"}
TOKEN_PATH = "/oauth2/token"
APIS = {
    "ka10001": "/api/dostk/stkinfo",   # 주식기본정보
    "ka10100": "/api/dostk/stkinfo",   # 종목정보 조회
    "ka10080": "/api/dostk/chart",     # 분봉
    "kt00001": "/api/dostk/acnt",      # 예수금
    "kt00018": "/api/dostk/acnt",      # 잔고
    "ka10075": "/api/dostk/acnt",      # 미체결
    "ka10076": "/api/dostk/acnt",      # 체결
    "kt00007": "/api/dostk/acnt",      # 주문체결내역 상세
    "kt10000": "/api/dostk/ordr",      # 매수
    "kt10001": "/api/dostk/ordr",      # 매도
    "kt10003": "/api/dostk/ordr",      # 취소
}
ORDER_IDS = ("kt10000", "kt10001", "kt10003")
CASH_FIELD = "100stk_ord_alow_amt"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/120.0 Safari/537.36")
MAX_PAGES = 50
TOKEN_ERRORS = ("8005", "8001", "8003")      # 토큰 무효/만료로 알려진 코드(미확인), 메시지에 '토큰'도 확인


# Kiwoom's published routing, input validation and authorization errors.
PRE_SUBMIT_CODES = frozenset({
    1501, 1504, 1505, 1511, 1512, 1513, 1514, 1515, 1516, 1517,
    1901, 1902, 1903, 8001, 8002, 8005, 8010, 8030, 8031, 8040, 8050, 8103, 8104, 8200,
})
PRE_SUBMIT_HTTP = frozenset({400, 401, 403, 404, 422})


def order_return_code(data):
    value = str(data.get("return_code", "")).strip()
    return int(value) if re.fullmatch(r"[0-9]{1,8}", value) else None


def pre_submit_code(data):
    if not isinstance(data, dict) or str(data.get("ord_no") or "").strip():
        return None
    code = order_return_code(data)
    if code in PRE_SUBMIT_CODES:
        return code
    if code in (1, 2, 3):
        message = str(data.get("return_msg") or "")
        specific = re.search(r"\[([0-9]{4}):", message)
        if specific and int(specific.group(1)) in PRE_SUBMIT_CODES:
            return int(specific.group(1))
    return None


def order_identity(row):
    exchanges = []
    for field in ("stex_tp", "stex_tp_txt", "dmst_stex_tp"):
        raw = row.get(field)
        value = "" if raw is None else str(raw).strip().upper()
        if value:
            exchanges.append({"1": "KRX", "2": "NXT", "0": "SOR", "통합": "SOR"}.get(value, value))
    if str(row.get("sor_yn") or "").strip().upper() == "Y":
        exchanges.append("SOR")
    return dict(order_time=str(row.get("ord_tm") or row.get("tm") or "").strip(),
                account=str(row.get("acnt_no") or "").strip().replace("-", ""),
                exchanges=tuple(exchanges),
                channel=str(row.get("comm_ord_tp") or "").strip().upper())


class KiwoomError(Exception):
    pass


class OrderRejected(KiwoomError):
    """키움이 명확히 거부(return_code != 0). 접수되지 않음."""


class OrderUnknown(KiwoomError):
    """접수 여부 불명. 다시 보내지 말고 미체결·주문내역으로 확인."""


def never_sent(error):
    """True only for failures that happen before any request byte can reach Kiwoom.

    Connection refused and name resolution failures occur before the TCP/TLS session exists. Every other
    transport failure (timeouts, resets, TLS errors, read failures) may happen after Kiwoom accepted the order.
    """
    reason = getattr(error, "reason", error)
    return isinstance(reason, (ConnectionRefusedError, socket.gaierror))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def num(raw):
    try:
        return abs(float(str(raw).replace(",", "").strip() or "0"))
    except ValueError:
        raise KiwoomError("숫자를 읽을 수 없음: %r" % (raw,)) from None


def share_count(raw):
    value = str(raw).strip()
    if re.fullmatch(r"\+?[0-9]{1,20}", value):
        return int(value)
    return None


def code6(raw):
    c = str(raw or "").strip()
    if len(c) == 7 and c[0] in "AJQ":
        c = c[1:]
    return c.split("_")[0]


_ETF_BRANDS = (
    "KODEX", "TIGER", "KBSTAR", "RISE", "ACE", "ARIRANG", "PLUS", "HANARO",
    "SOL", "KOSEF", "KIWOOM", "TIMEFOLIO", "WOORI", "TREX", "SMART", "FOCUS",
    "BNK", "1Q", "KOACT", "UNICORN", "KTOP", "MIGHTY", "POWER",
)
_ETF_NAME_RE = re.compile(r"^(?:%s)(?:\s|$)" % "|".join(_ETF_BRANDS))


def _infer_etf(name, info=None):
    if info:
        if isinstance(info.get("etf"), bool):
            return info["etf"]
        mcode = str(info.get("marketCode") or info.get("mrkt_tp") or "").strip()
        if mcode == "8":
            return True
        for k in ("marketName", "upName", "listName"):
            v = str(info.get(k) or "").upper()
            if "ETF" in v or "ETN" in v:
                return True
    u = str(name or "").strip().upper()
    return "ETF" in u or "ETN" in u or bool(_ETF_NAME_RE.match(u))


def _infer_market(info):
    if not info:
        return None
    m = str(info.get("market") or "").strip().upper()
    if m in ("KOSPI", "KOSDAQ"):
        return m
    mcode = str(info.get("marketCode") or info.get("mrkt_tp") or "").strip()
    if mcode == "10":
        return "KOSDAQ"
    if mcode in ("0", "8"):
        return "KOSPI"
    mname = str(info.get("marketName") or "").strip().upper()
    if "코스닥" in mname or "KOSDAQ" in mname:
        return "KOSDAQ"
    if "거래소" in mname or "코스피" in mname or "KOSPI" in mname:
        return "KOSPI"
    return None


def side_of(row):
    for k in ("io_tp_nm", "trde_tp", "sell_tp", "ord_tp_nm"):
        t = str(row.get(k) or "")
        if "매수" in t:
            return "B"
        if "매도" in t:
            return "S"
    return "?"


class Client:
    def __init__(self, env, appkey_loader, transport=None, sleep=time.sleep, clock=time.time, timeout=10,
                 retries=3, call_gap=0.4, refresh_before=600, allow_real=False, log=None):
        if env not in BASES:
            raise KiwoomError("env 는 mock/real")
        if env == "real" and not allow_real:
            raise KiwoomError("실전 서버 접속은 설정 mode/quote_env 로 명시해야 합니다")
        self.env, self.base = env, BASES[env]
        self._keys = appkey_loader            # () -> (appkey, secretkey). 발급 때만 부른다
        self._transport = transport or self._http
        self._sleep, self._clock = sleep, clock
        self.timeout, self.retries, self.call_gap, self.refresh_before = timeout, retries, call_gap, refresh_before
        self.token, self.token_exp = None, 0.0
        self.token_issues = 0
        self._last_call = 0.0
        self._rate_lock = threading.Lock()
        self._token_lock = threading.Lock()
        self.log = log or (lambda *a: None)

    # ---- 전송 ----
    def _http(self, url, body, headers, timeout):
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json;charset=UTF-8",
                                              "User-Agent": USER_AGENT, **headers})
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8")), {k.lower(): v for k, v in r.headers.items()}

    def _send(self, path, body, headers):
        wait = 0.0
        with self._rate_lock:
            now = self._clock()
            gap = now - self._last_call
            if self.call_gap > 0 and gap < self.call_gap:
                wait = self.call_gap - gap
                self._last_call = now + wait
            else:
                self._last_call = now
        if wait > 0:
            self._sleep(wait)
        stop = getattr(self, "stop_orders", None)
        if headers.get("api-id") in ("kt10000", "kt10001") and stop is not None and stop.is_set():
            raise OrderRejected("종료 중 신규 주문 차단")
        try:
            return self._transport(self.base + path, body, dict(headers, **{"User-Agent": USER_AGENT}), self.timeout)
        finally:
            with self._rate_lock:
                self._last_call = max(self._last_call, self._clock())

    # ---- 토큰 ----
    def ensure_token(self, force=False, failed_token=None):
        if not force and self.token and self._clock() < self.token_exp - self.refresh_before:
            return self.token
        with self._token_lock:
            if not force and self.token and self._clock() < self.token_exp - self.refresh_before:
                return self.token
            if force and failed_token is not None and self.token and self.token != failed_token:
                return self.token
            appkey, secret = self._keys()
            try:
                data, _ = self._send(TOKEN_PATH, {"grant_type": "client_credentials", "appkey": appkey,
                                                  "secretkey": secret}, {"api-id": "au10001"})
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError) as e:
                raise KiwoomError("토큰 발급 오류: %s: %s" % (type(e).__name__, getattr(e, "reason", e))) from None
            if not isinstance(data, dict):
                raise KiwoomError("토큰 발급 응답 형식 오류")
            tok = data.get("token")
            if not tok:
                raise KiwoomError("토큰 발급 실패: return_code=%s %s" % (data.get("return_code"), data.get("return_msg")))
            self.token = tok
            self.token_issues += 1
            exp = str(data.get("expires_dt") or "")
            try:
                self.token_exp = datetime.strptime(exp, "%Y%m%d%H%M%S").replace(tzinfo=KST).timestamp()
            except ValueError:
                self.token_exp = self._clock() + 3600       # 만료시각을 못 읽으면 1시간 뒤 재발급
            self.log("토큰 발급 (%s, 만료 %s)" % (self.env, exp or "미상"))
            return self.token

    @staticmethod
    def _token_error(data):
        rc = str(data.get("return_code"))
        return rc in TOKEN_ERRORS or "토큰" in str(data.get("return_msg") or "")

    # ---- 조회(재시도 가능) ----
    def query(self, api_id, body, extra=None):
        if api_id in ORDER_IDS:
            raise KiwoomError("주문은 query 로 보낼 수 없음")
        last = None
        renewed = False
        i = 0
        while i < self.retries:
            tok = self.ensure_token()
            headers = {"authorization": "Bearer " + tok, "api-id": api_id, **(extra or {})}
            try:
                data, h = self._send(APIS[api_id], body, headers)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError) as e:
                last = "%s: %s" % (type(e).__name__, getattr(e, "reason", e))
                i += 1
                self._sleep(1.0 * i)
                continue
            if not isinstance(data, dict):
                raise KiwoomError("%s 응답 형식 오류: %s" % (api_id, type(data).__name__))
            if str(data.get("return_code")) == "0":
                return data, h or {}
            if self._token_error(data) and not renewed:
                renewed = True
                self.ensure_token(force=True, failed_token=tok)
                continue
            raise KiwoomError("%s 실패: %s %s" % (api_id, data.get("return_code"), data.get("return_msg")))
        raise KiwoomError("%s 조회 %d회 실패: %s" % (api_id, self.retries, last))

    def query_all(self, api_id, body, list_key):
        rows, extra, seen = [], {}, set()
        for _ in range(MAX_PAGES):
            data, h = self.query(api_id, body, extra)
            page = data.get(list_key)
            if not isinstance(page, list):
                raise KiwoomError("%s: 응답에 %s 목록이 없음" % (api_id, list_key))
            rows.extend(page)
            if h.get("cont-yn") != "Y":
                return rows
            key = h.get("next-key")
            if not key or key in seen:
                raise KiwoomError("%s: 연속조회 키 이상" % api_id)
            seen.add(key)
            extra = {"cont-yn": "Y", "next-key": key}
        raise KiwoomError("%s: 연속조회 %d쪽 초과" % (api_id, MAX_PAGES))

    # ---- 시세 ----
    def stock_info(self, code):
        """종목명·현재가·시장·ETF 여부 조회 (ka10001 기본, ka10100/ka10080 보조)."""
        code = code6(code)
        name = ""
        price = None
        market = None
        etf = None
        ka10001_missing = False
        try:
            data, _ = self.query("ka10001", {"stk_cd": code})
            name = str(data.get("stk_nm") or data.get("name") or "").strip()
            raw_px = data.get("cur_prc")
            if raw_px not in (None, ""):
                px = num(raw_px)
                if px > 0:
                    price = px
            market = _infer_market(data)
            if isinstance(data.get("etf"), bool):
                etf = data["etf"]
        except AttributeError:
            ka10001_missing = True
        if ka10001_missing:
            bars = self.minute_bars(code)
            if bars:
                price = bars[-1][4]
        if not name and price is None:
            raise KiwoomError("종목 정보 없음: %s" % code)
        if not ka10001_missing and (market is None or etf is None):
            try:
                info2, _ = self.query("ka10100", {"stk_cd": code})
                if not name:
                    name = str(info2.get("name") or info2.get("stk_nm") or "").strip()
                if market is None:
                    market = _infer_market(info2)
                if etf is None:
                    etf = _infer_etf(name, info2)
            except (KiwoomError, AttributeError):
                pass
        if etf is None:
            etf = _infer_etf(name)
        return {
            "code": code,
            "name": name or code,
            "price": price,
            "market": market or "KOSPI",
            "etf": bool(etf),
        }

    def minute_bars(self, code):
        """-> [(YYYYMMDDHHMMSS, o, h, l, c, v)] 오래된 것부터. 첫 쪽(최근 약 900봉)만 읽는다."""
        data, _ = self.query("ka10080", {"stk_cd": code, "tic_scope": "1", "upd_stkpc_tp": "1"})
        out = []
        for it in data.get("stk_min_pole_chart_qry") or []:
            t = str(it.get("cntr_tm", "")).strip()
            if len(t) != 14 or not t.isdigit():
                continue
            o, h, l, c = (num(it.get(k)) for k in ("open_pric", "high_pric", "low_pric", "cur_prc"))
            v = num(it.get("trde_qty"))
            if min(o, h, l, c) <= 0 or h < max(o, c) or l > min(o, c):
                continue
            out.append((t, o, h, l, c, v))
        out.sort()
        return out

    # ---- 계좌 ----
    def orderable_cash(self):
        data, _ = self.query("kt00001", {"qry_tp": "3"})
        return num(data.get(CASH_FIELD))

    def holdings(self):
        """{code: (보유수량 rmnd_qty, 매매가능수량 trde_able_qty)}"""
        res = {}
        for r in self.query_all("kt00018", {"qry_tp": "1", "dmst_stex_tp": "KRX"}, "acnt_evlt_remn_indv_tot"):
            c = code6(r.get("stk_cd"))
            q = share_count(r.get("rmnd_qty"))
            if q is None:
                raise KiwoomError("kt00018: 보유수량(rmnd_qty) 누락 또는 형식 오류")
            a = share_count(r.get("trde_able_qty"))
            pq, pa = res.get(c, (0, 0))
            res[c] = (pq + q, pa + a if pa is not None and a is not None else None)
        return res

    def open_orders(self):
        rows = self.query_all("ka10075", {"all_stk_tp": "0", "trde_tp": "0", "stk_cd": "", "stex_tp": "0"}, "oso")
        return [dict(ord_no=str(r.get("ord_no", "")).strip(), code=code6(r.get("stk_cd")), side=side_of(r),
                     qty=int(num(r.get("ord_qty"))), remain=int(num(r.get("oso_qty"))),
                     price=num(r.get("ord_pric")), orig=str(r.get("orig_ord_no") or "").strip(), raw=r, **order_identity(r)) for r in rows]

    def order_history(self, ymd):
        rows = self.query_all("kt00007", {"ord_dt": ymd, "qry_tp": "1", "stk_bond_tp": "0", "sell_tp": "0",
                                          "stk_cd": "", "fr_ord_no": "", "dmst_stex_tp": "%"},
                              "acnt_ord_cntr_prps_dtl")
        return [dict(ord_no=str(r.get("ord_no", "")).strip(), code=code6(r.get("stk_cd")), side=side_of(r),
                     qty=int(num(r.get("ord_qty"))), filled=share_count(r.get("cntr_qty")),
                     avg_px=num(r.get("cntr_uv")), remain=share_count(r.get("ord_remnq")),
                     price=num(r.get("ord_uv")), orig=str(r.get("ori_ord") or "").strip(), raw=r, **order_identity(r)) for r in rows]

    def fills(self):
        rows = self.query_all("ka10076", {"stk_cd": "", "qry_tp": "0", "sell_tp": "0", "ord_no": "",
                                          "stex_tp": "0"}, "cntr")
        return [dict(ord_no=str(r.get("ord_no", "")).strip(), code=code6(r.get("stk_cd")),
                     qty=share_count(r.get("cntr_qty")), price=num(r.get("cntr_pric"))) for r in rows]

    # ---- 주문(재시도 없음) ----
    def _order(self, api_id, body):
        try:
            tok = self.ensure_token()
        except KiwoomError as e:
            raise OrderRejected("%s 토큰 발급 실패(접수 안 됨): %s" % (api_id, e)) from None
        headers = {"authorization": "Bearer " + tok, "api-id": api_id}
        try:
            data, _ = self._send(APIS[api_id], body, headers)
        except OrderRejected:
            raise
        except urllib.error.HTTPError as e:
            code = None
            try:
                if e.code in PRE_SUBMIT_HTTP:
                    code = pre_submit_code(json.loads(e.read(65536)))
            except Exception:
                pass  # An unreadable error body cannot establish rejection.
            finally:
                with suppress(Exception):
                    e.close()
            if code is not None:
                raise OrderRejected("%s HTTP %s Kiwoom %s" % (api_id, e.code, code)) from None
            raise OrderUnknown("%s 응답 불명: HTTP %s" % (api_id, e.code)) from None
        except Exception as e:
            if never_sent(e):
                raise OrderRejected("%s 전송 전 연결 실패(접수 안 됨): %s" % (
                    api_id, type(getattr(e, "reason", e)).__name__)) from None
            raise OrderUnknown("%s 응답 불명: %s" % (api_id, type(e).__name__)) from None
        rc = order_return_code(data) if isinstance(data, dict) else None
        order_no = str(data.get("ord_no") or "").strip() if isinstance(data, dict) else ""
        if rc == 0 and re.fullmatch(r"[0-9]{1,20}", order_no) and int(order_no):
            return order_no
        code = pre_submit_code(data)
        if code is not None:
            raise OrderRejected("%s 거부: Kiwoom %s" % (api_id, code))
        raise OrderUnknown("%s 응답 불명: 주문 접수 여부를 확인할 수 없음" % api_id)

    def limit_order(self, side, code, qty, price):
        if side not in ("B", "S") or type(qty) is not int or qty < 1 or price <= 0 or price != int(price):
            raise OrderRejected("잘못된 주문 %s %s %s" % (side, qty, price))
        return self._order("kt10000" if side == "B" else "kt10001",
                           {"dmst_stex_tp": "KRX", "stk_cd": code, "ord_qty": str(qty),
                            "ord_uv": str(int(price)), "trde_tp": "0", "cond_uv": ""})

    def cancel(self, code, ord_no):
        """잔량 전부 취소(cncl_qty=0)."""
        return self._order("kt10003", {"dmst_stex_tp": "KRX", "orig_ord_no": ord_no, "stk_cd": code,
                                       "cncl_qty": "0"})
