"""텔레그램 알림 + 메뉴(원작자 tg_ui_plugin.py 구조를 따른 승인 시안) + 숫자 입력 설정.

메뉴 (원작자 파일은 로컬에서 찾지 못해 지시문 시안대로 만듦 — REPORT '미확인')
- 하단 고정 2x2 키보드: 🔫 스나이퍼 레이더 | 🔄 잔고 동기화 / ⚙️ 전술 제어반 | ➕ 종목 추가
- ⚙️ 전술 제어반 인라인 버튼: 🔴 매매 OFF 전환 또는 🟢 매매 ON 전환(현재 상태에 따라 하나),
  💵 기준 시드머니(원) 설정, 📊 코어 비율 설정, ➕ 종목 추가, 📋 종목 목록
- 바벨모드·모드 전환(복리/단리/바벨)·바벨 관제보드 없음. F 알림 없음.

보안 규칙
- 발신자 from.id 가 allowed_user_ids 에 있고 채팅 id 가 chat_id 와 같을 때만 처리. 아니면 무시(로그만).
- 숫자는 버튼을 먼저 눌러 '어느 종목의 어느 값'이 정해진 뒤 5분(input_timeout_s) 안에만 받는다.
  맥락 없는 숫자는 받아들이지 않는다(오입력 방지).
- 범위 검증(시드 최소 500,000원, 코어비율 5~40%) -> ✅ 적용 확인 버튼(1회용, 만료) -> 설정 완료 메시지(이전 값/바뀐 값).
- update_id 는 DB 에 저장한 offset 이후 것만 처리(재시작해도 재적용 없음). 변경은 settings_log 에 남긴다.
- getUpdates 409(같은 토큰을 다른 봇이 사용)면 메뉴 수신을 끈다. 전용 봇 토큰이 필요하다.
- /system · /info (및 구 키보드 텍스트)는 코드 실행·배포를 하지 않고 버전·상태만 보여 준다.
"""
import json
import re
import secrets
import time
import urllib.request

from . import config as C

API = "https://api.telegram.org/bot%s/%s"
FIELDS = {"seed": "기준 시드머니", "core_ratio": "코어 비율"}
KB_RADAR, KB_SYNC, KB_PANEL, KB_ADD = "🔫 스나이퍼 레이더", "🔄 잔고 동기화", "⚙️ 전술 제어반", "➕ 종목 추가"
KB_UPDATE = "🚀 시스템 업데이트"  # 구 키보드 호환 텍스트 커맨드용
REPLY_KEYBOARD = {"keyboard": [[{"text": KB_RADAR}, {"text": KB_SYNC}], [{"text": KB_PANEL}, {"text": KB_ADD}]],
                  "resize_keyboard": True, "is_persistent": True}


def fmt_won(x):
    return format(int(round(float(x))), ",") + "원"


def fmt_value(field, v):
    return fmt_won(v) if field == "seed" else "%.2f%%" % (float(v) * 100)


def parse_number(text, field):
    """'1,000,000' / '1000000' / '19' / '19.5%' -> 값. 숫자 하나가 아니면 None. 코어 비율은 퍼센트로 입력."""
    t = text.strip().replace(",", "").replace(" ", "")
    if field == "seed":
        t = t[:-1] if t.endswith("원") else t
        return int(t) if re.fullmatch(r"\d{1,13}", t) else None
    t = t[:-1] if t.endswith("%") else t
    if not re.fullmatch(r"\d{1,2}(\.\d{1,2})?", t):
        return None
    return round(float(t) / 100.0, 4)


def parse_new_symbol(text):
    """'069500 1000000 ETF KOSPI' -> dict. 형식이 다르면 None"""
    p = text.strip().upper().replace(",", "").split()
    if len(p) != 4 or not C.CODE_RE.match(p[0]) or not p[1].isdigit() or p[2] not in ("ETF", "주식", "STOCK") \
            or p[3] not in ("KOSPI", "KOSDAQ"):
        return None
    return {"code": p[0], "seed": int(p[1]), "etf": p[2] == "ETF", "market": p[3]}


def parse_add_input(text):
    """'069500'(6자리 종목번호) 또는 '069500 1000000 ETF KOSPI' -> dict. 형식이 다르면 None"""
    t = text.strip().upper()
    if C.CODE_RE.fullmatch(t):
        return {"mode": "code", "code": t}
    spec = parse_new_symbol(text)
    if spec is not None:
        return {"mode": "full", "spec": spec}
    return None


def verify_tg_response(res):
    """Telegram sendMessage 응답 검증: ok=True 와 result.message_id 존재 여부를 모두 확인한다."""
    if not isinstance(res, dict):
        return False, None, "empty or non-JSON Telegram response"
    if res.get("ok") is not True:
        code = res.get("error_code")
        desc = res.get("description") or "ok=false"
        return False, None, "Telegram API ok=false (%s %s)" % (code or "", desc)
    result = res.get("result")
    if not isinstance(result, dict):
        return False, None, "missing Telegram result object"
    msg_id = result.get("message_id")
    if msg_id is None or msg_id == "" or isinstance(msg_id, bool):
        return False, None, "missing Telegram result.message_id"
    return True, str(msg_id), None


class Telegram:
    def __init__(self, tcfg, store, log, transport=None, clock=time.time, prefix=""):
        self.cfg, self.s, self.log, self.clock = tcfg, store, log, clock
        token = tcfg.get("token") or ""
        if not token and tcfg.get("token_file"):
            try:
                token = C.read_secret_file(tcfg["token_file"], "텔레그램 토큰")
            except C.ConfigError as e:
                log("error", str(e))
        self._token = token
        self.chat = str(tcfg.get("chat_id") or "")
        self.users = set(int(x) for x in tcfg.get("allowed_user_ids") or [])
        self.enabled = bool(self._token and self.chat)
        self.poll_ok = self.enabled and bool(self.users) and tcfg.get("poll", True)
        self._transport = transport or self._http
        self.prefix = prefix
        self.handlers = None            # runner 연결
        self.last_error = None

    def _http(self, method, payload, timeout):
        req = urllib.request.Request(API % (self._token, method), data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8")
            if not raw.strip():
                raise ValueError("empty Telegram HTTP response")
            return json.loads(raw)

    def _call_with_error(self, method, payload, timeout=10):
        if not self.enabled:
            err = "telegram disabled"
            self.last_error = err
            return None, err
        try:
            res = self._transport(method, payload, timeout)
            self.last_error = None
            return res, None
        except Exception as e:           # 알림 실패가 매매를 멈추지 않게. 토큰이 든 URL 은 남기지 않는다
            code = getattr(e, "code", None)
            err = "%s %s" % (type(e).__name__, code or e)
            self.last_error = err
            if method == "getUpdates" and code == 409:
                self.poll_ok = False
                self.log("error", "텔레그램 getUpdates 409 충돌: 같은 봇 토큰을 다른 프로그램이 쓰는 중. "
                                  "전용 토큰이 필요해 메뉴 수신을 끕니다(알림 전송은 계속)")
            else:
                self.log("warning", "텔레그램 %s 실패: %s %s" % (method, type(e).__name__, code or ""))
            return None, err

    def _call(self, method, payload, timeout=10):
        res, _ = self._call_with_error(method, payload, timeout=timeout)
        return res

    # ---------- 보내기 ----------
    def _send_payload(self, text, inline=None, keyboard=False):
        p = {"chat_id": self.chat, "text": (self.prefix + text)[:4000]}
        if inline:
            p["reply_markup"] = {"inline_keyboard": inline}
        elif keyboard:
            p["reply_markup"] = REPLY_KEYBOARD
        self.log("info", "[TG] " + text.replace("\n", " | ")[:300])
        return p

    def send(self, text, inline=None, keyboard=False):
        return self._call("sendMessage", self._send_payload(text, inline=inline, keyboard=keyboard))

    def send_verified(self, text, inline=None, keyboard=False):
        """전송 결과까지 검증한다. -> (ok, message_id, error)"""
        if not self.enabled:
            return False, None, "telegram disabled"
        res, err = self._call_with_error("sendMessage", self._send_payload(text, inline=inline, keyboard=keyboard))
        if res is None:
            return False, None, err or "telegram transport failed"
        return verify_tg_response(res)

    def panel_buttons(self):
        on = self.handlers.trading_on()
        return [[{"text": "🔴 매매 OFF 전환" if on else "🟢 매매 ON 전환", "callback_data": "off" if on else "on"}],
                [{"text": "💵 기준 시드머니(원) 설정", "callback_data": "ask:seed"}],
                [{"text": "📊 코어 비율 설정", "callback_data": "ask:core_ratio"}],
                [{"text": "➕ 종목 추가", "callback_data": "add"}, {"text": "📋 종목 목록", "callback_data": "list"}]]

    def send_panel(self):
        on = self.handlers.trading_on()
        self.send("⚙️ 전술 제어반\n현재: %s\n버튼을 누르면 바로 그 일을 합니다. 숫자는 버튼을 누른 뒤 채팅에 입력하세요." % (
            "🟢 매매 ON (새 주문 허용)" if on else "🔴 매매 OFF (새 주문 멈춤)"), inline=self.panel_buttons())

    # ---------- 받기 ----------
    def poll(self, timeout=0):
        if not self.poll_ok:
            return 0
        offset = int(self.s.get("tg_offset", 0))
        r = self._call("getUpdates", {"offset": offset + 1 if offset else 0, "timeout": timeout,
                                      "allowed_updates": ["message", "callback_query"]}, timeout=timeout + 10)
        if not r or not r.get("ok"):
            return 0
        n = 0
        for u in r.get("result", []):
            uid = int(u.get("update_id", 0))
            if uid <= offset:
                continue                       # 이미 처리한 업데이트는 다시 적용하지 않는다
            self.s.put("tg_offset", uid)       # 먼저 올린다: 처리 중 죽어도 같은 업데이트를 두 번 적용하지 않음
            offset = uid
            try:
                self.handle(u)
            except Exception as e:
                self.log("error", "텔레그램 처리 오류 update %s: %s" % (uid, e))
            n += 1
        return n

    def _authorized(self, user, chat):
        ok = user in self.users and str(chat) == self.chat
        if not ok:
            self.log("warning", "텔레그램 미인증 무시: user=%s chat=%s" % (user, chat))
        return ok

    def handle(self, u):
        if "callback_query" in u:
            q = u["callback_query"]
            user = int(q.get("from", {}).get("id", 0))
            chat = (q.get("message") or {}).get("chat", {}).get("id")
            if not self._authorized(user, chat):
                return
            self._call("answerCallbackQuery", {"callback_query_id": q.get("id")})
            self.on_button(str(q.get("data") or ""), str(chat), user, u["update_id"])
        elif "message" in u:
            msg = u["message"]
            user = int(msg.get("from", {}).get("id", 0))
            chat = msg.get("chat", {}).get("id")
            if not self._authorized(user, chat):
                return
            self.on_text(str(msg.get("text") or ""), str(chat), user, u["update_id"])

    def _wait(self, chat, user, code, field):
        with self.s._lock:
            self.s.con.execute("insert or replace into tg_wait(chat,user,code,field,expires) values(?,?,?,?,?)",
                               (chat, str(user), code, field, self.clock() + self.cfg["input_timeout_s"]))

    def on_button(self, data, chat, user, uid):
        h = self.handlers
        if data in ("on", "off"):
            if data == "off":
                h.pause("텔레그램 user %s" % user)
                self.send("🔴 매매 OFF: 새 주문을 멈췄습니다. 이미 낸 주문의 취소·체결 확인은 계속합니다.")
            else:
                self.send(h.resume("텔레그램 user %s" % user))
            self.send_panel()
        elif data.startswith("ask:"):
            field = data[4:]
            if field not in FIELDS:
                return self.send("알 수 없는 버튼입니다.")
            codes = h.symbols()
            if len(codes) == 1:
                self.ask(chat, user, codes[0], field)
            else:
                label_fn = getattr(h, "symbol_label", lambda c: c)
                self.send("어느 종목의 %s 를 바꿀까요?" % FIELDS[field],
                          inline=[[{"text": "%s %s (%s)" % (
                              "💵" if field == "seed" else "📊",
                              label_fn(c),
                              fmt_value(field, h.current(c, field)),
                          ), "callback_data": "set:%s:%s" % (c, field)}] for c in codes])
        elif data.startswith("set:"):
            _, code, field = (data.split(":") + ["", ""])[:3]
            if code not in h.symbols() or field not in FIELDS:
                return self.send("알 수 없는 버튼입니다.")
            self.ask(chat, user, code, field)
        elif data == "add":
            self._prompt_add_symbol(chat, user)
        elif data == "list":
            self.send(h.symbol_list())
        elif data.startswith("ok:") or data.startswith("no:"):
            self.on_confirm(data[:2], data[3:], chat, user, uid)
        else:
            self.send("알 수 없는 버튼입니다.")

    def _prompt_add_symbol(self, chat, user):
        self._wait(chat, user, "*", "add")
        self.send("➕ 종목 추가: 5분 이내에 6자리 종목번호를 입력하세요.\n"
                  "예: 069500\n"
                  "(상세 입력도 가능: 종목코드 시드 ETF|주식 KOSPI|KOSDAQ)\n"
                  "취소: /cancel")

    @staticmethod
    def _format_add_confirm(code, spec, lookup, is_excluded):
        lines = []
        if is_excluded:
            lines.append("⚠️ 매직스플릿 종목입니다. 그래도 추가할까요?")
        else:
            lines.append("확인: 아래 종목을 매매 목록에 추가할까요?")
        if lookup.get("ok"):
            name = lookup.get("name") or code
            name_part = (" " + name) if name != code else ""
            px = lookup.get("price")
            px_txt = fmt_won(px) if px is not None else "조회 불가"
            lines.append("종목: %s%s · 현재가 %s" % (code, name_part, px_txt))
        else:
            err_txt = lookup.get("error") or "시세 조회 실패"
            lines.append("종목: %s · ⚠️ 시세 조회 실패 (%s)" % (code, err_txt))
        lines.append("설정: 시드 %s · %s · %s · 코어 비율 19%%" % (
            fmt_won(spec["seed"]), "ETF" if spec["etf"] else "주식", spec["market"]))
        lines.append("확인 후 설정에 저장되며 다음 재시작 때 매매를 시작합니다. 시드는 종목별로 바꿀 수 있습니다.")
        return "\n".join(lines)

    def ask(self, chat, user, code, field):
        self._wait(chat, user, code, field)
        cur = self.handlers.current(code, field)
        rng = "최소 500,000원 (숫자만, 예: 1000000)" if field == "seed" else "5~40 (퍼센트 숫자만, 예: 19)"
        self.send("%s %s: 5분 이내에 숫자를 입력하세요.\n현재 값: %s\n범위: %s\n취소: /cancel" % (
            code, FIELDS[field], fmt_value(field, cur), rng))

    def on_text(self, text, chat, user, uid):
        h = self.handlers
        t = text.strip()
        if t in ("/start", "/menu", "메뉴"):
            return self.send("메뉴를 아래 고정 키보드에 띄웠습니다.", keyboard=True)
        if t == KB_RADAR:
            return self.send(h.radar())
        if t == KB_SYNC:
            return self.send(h.balance())
        if t == KB_PANEL:
            return self.send_panel()
        if t == KB_ADD:
            return self._prompt_add_symbol(chat, user)
        if t in (KB_UPDATE, "/system", "/info"):
            return self.send(h.system_info())
        if t == "/cancel":
            with self.s._lock:
                self.s.con.execute("delete from tg_wait where chat=? and user=?", (chat, str(user)))
            return self.send("입력을 취소했습니다.")
        with self.s._lock:
            row = self.s.con.execute("select code, field, expires from tg_wait where chat=? and user=?",
                                     (chat, str(user))).fetchone()
        if not row:
            if re.fullmatch(r"[\d,.%원 ]+", t):
                self.send("버튼을 먼저 누르지 않은 숫자는 받지 않습니다(오입력 방지). ⚙️ 전술 제어반에서 바꿀 값을 고르세요.")
            return
        code, field, expires = row
        if self.clock() > expires:
            with self.s._lock:
                self.s.con.execute("delete from tg_wait where chat=? and user=?", (chat, str(user)))
            return self.send("5분이 지나 입력을 받지 않았습니다. 버튼을 다시 누르세요.")
        if field == "add":
            parsed = parse_add_input(t)
            if parsed is None:
                return self.send("형식이 다릅니다. 6자리 종목번호를 입력하세요 (예: 069500).\n"
                                 "아직 대기 중입니다. 취소: /cancel")
            if parsed["mode"] == "full":
                spec = dict(parsed["spec"])
                try:
                    C.validate_seed(spec["seed"])
                except C.ConfigError as e:
                    return self.send("범위 밖: %s. 다시 입력하세요." % e)
            else:
                spec = {
                    "code": parsed["code"],
                    "seed": C.DEFAULT_ADD_SEED,
                    "etf": False,
                    "market": "KOSPI",
                }
            code = spec["code"]
            err = h.check_new_symbol(spec)
            if err:
                with self.s._lock:
                    self.s.con.execute("delete from tg_wait where chat=? and user=?", (chat, str(user)))
                return self.send("추가할 수 없습니다: %s" % err)
            lookup = h.lookup_symbol(code) if hasattr(h, "lookup_symbol") else {
                "ok": False, "code": code, "name": None, "price": None,
                "market": "KOSPI", "etf": False, "error": "조회 미지원",
            }
            if lookup.get("name"):
                spec["name"] = lookup["name"]
            if parsed["mode"] == "code" and lookup.get("ok"):
                spec["etf"] = bool(lookup.get("etf"))
                spec["market"] = lookup.get("market") or "KOSPI"
            is_excluded = bool(getattr(h, "is_excluded_symbol", lambda _c: False)(code))
            if is_excluded:
                spec["allow_excluded"] = True
            return self._confirm(
                chat, user, code, "add", None, spec,
                self._format_add_confirm(code, spec, lookup, is_excluded),
            )
        v = parse_number(t, field)
        if v is None:
            return self.send("%s 는 숫자 하나만 입력하세요 (예: %s). 아직 대기 중입니다." % (
                FIELDS[field], "1000000" if field == "seed" else "19"))
        try:
            v = C.validate_seed(v) if field == "seed" else C.validate_ratio(v)
        except C.ConfigError as e:
            return self.send("범위 밖이라 받지 않았습니다: %s. 다시 입력하세요." % e)
        cur = h.current(code, field)
        seed = v if field == "seed" else h.current(code, "seed")
        ratio = v if field == "core_ratio" else h.current(code, "core_ratio")
        self._confirm(chat, user, code, field, cur, v,
                      "확인: %s %s\n이전 %s → 바꿀 값 %s\n새 1층 크기 %s (시드×60%%×코어비율)\n"
                      "적용 시점: 그 종목에 미체결 주문이 없으면 바로, 있으면 정리 뒤 다음 1분봉 판정부터. 보유 층은 그대로." % (
                          code, FIELDS[field], fmt_value(field, cur), fmt_value(field, v), fmt_won(seed * 0.6 * ratio)))

    def _confirm(self, chat, user, code, field, old, new, text):
        nonce = secrets.token_hex(6)
        with self.s.tx() as con:
            con.execute("delete from tg_wait where chat=? and user=?", (chat, str(user)))
            con.execute("insert into tg_confirm(nonce,chat,user,code,field,old,new,expires,state)"
                        " values(?,?,?,?,?,?,?,?,'WAIT')",
                        (nonce, chat, str(user), code, field, json.dumps(old), json.dumps(new),
                         self.clock() + self.cfg["confirm_timeout_s"]))
        self.send(text + "\n%d초 안에 눌러 주세요." % self.cfg["confirm_timeout_s"],
                  inline=[[{"text": "✅ 적용", "callback_data": "ok:" + nonce},
                           {"text": "❌ 취소", "callback_data": "no:" + nonce}]])

    def on_confirm(self, kind, nonce, chat, user, uid):
        with self.s.tx() as con:
            row = con.execute("select code, field, old, new, expires, state, user, chat from tg_confirm where nonce=?",
                              (nonce,)).fetchone()
            if not row or row[5] != "WAIT" or row[6] != str(user) or row[7] != chat:
                result = "gone"
            elif self.clock() > row[4]:
                con.execute("update tg_confirm set state='EXPIRED' where nonce=?", (nonce,))
                result = "expired"
            else:
                con.execute("update tg_confirm set state=? where nonce=?",
                            ("APPLIED" if kind == "ok" else "CANCELLED", nonce))
                result = kind
        if result == "gone":
            return self.send("이미 처리했거나 없는 확인 버튼입니다. 아무것도 바꾸지 않았습니다.")
        if result == "expired":
            return self.send("확인 시간이 지나 적용하지 않았습니다.")
        code, field, old, new = row[0], row[1], json.loads(row[2]), json.loads(row[3])
        if result == "no":
            return self.send("취소했습니다. 바꾸지 않았습니다.")
        src, ref = "telegram:%s" % user, "update:%s" % uid
        if field == "add":
            msg = self.handlers.add_symbol(new, source=src, ref=ref)
            inline = None
            if code in self.handlers.symbols():
                inline = [[{"text": "💵 %s 시드 조절" % code, "callback_data": "set:%s:seed" % code}]]
            return self.send(msg, inline=inline)
        self.send(self.handlers.request(code, field, new, source=src, ref=ref))
