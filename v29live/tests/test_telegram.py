"""텔레그램 메뉴·숫자 입력 설정 시험. 가짜 텔레그램(전송 함수)만 쓰고 실제 전송은 하지 않는다."""
import json
import os
import tempfile
import unittest
import urllib.error
from datetime import timedelta

from v29live import telegram_bot as T

from . import helpers as H

USER, CHAT, OTHER = 111, -100222, 999


class FakeTG:
    def __init__(self):
        self.sent, self.updates, self.calls = [], [], []
        self.conflict = False

    def __call__(self, method, payload, timeout):
        self.calls.append(method)
        if method == "getUpdates":
            if self.conflict:
                raise urllib.error.HTTPError("https://api.telegram.org/botXXX/getUpdates", 409, "Conflict", {}, None)
            off = payload.get("offset", 0)
            return {"ok": True, "result": [u for u in self.updates if u["update_id"] >= off]}
        if method == "sendMessage":
            self.sent.append(payload)
        return {"ok": True, "result": {}}

    def texts(self):
        return [p["text"] for p in self.sent]

    def last(self):
        return self.sent[-1]


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.tg = FakeTG()
        self.r, self.fake, self.clock = H.make(
            self.td.name, {"475050": []}, mode="mock", seed=1_000_000, tg=self.tg,
            telegram={"token": "TEST-TOKEN", "chat_id": str(CHAT), "allowed_user_ids": [USER]})
        self.r.start()
        self.uid = 100

    def tearDown(self):
        self.r.store.close()
        self.td.cleanup()

    def msg(self, text, user=USER, chat=CHAT):
        self.uid += 1
        self.tg.updates.append({"update_id": self.uid, "message": {"from": {"id": user}, "chat": {"id": chat},
                                                                    "text": text}})
        self.r.tg.poll()

    def press(self, data, user=USER, chat=CHAT):
        self.uid += 1
        self.tg.updates.append({"update_id": self.uid, "callback_query": {
            "id": "cb%d" % self.uid, "from": {"id": user}, "message": {"chat": {"id": chat}}, "data": data}})
        self.r.tg.poll()

    def buttons(self, payload=None):
        p = payload or self.tg.last()
        return [b for row in p.get("reply_markup", {}).get("inline_keyboard", []) for b in row]

    def cfg_file(self):
        with open(self.r.cfg["_path"], encoding="utf-8") as f:
            return json.load(f)


class Menu(Base):
    def test_start_shows_fixed_2x2_keyboard(self):
        kb = self.tg.sent[0]["reply_markup"]["keyboard"]
        rows = [[b["text"] for b in row] for row in kb]
        self.assertEqual(rows, [["🔫 스나이퍼 레이더", "🔄 잔고 동기화"], ["⚙️ 전술 제어반", "➕ 종목 추가"]])
        flat = [text for row in rows for text in row]
        self.assertNotIn("🚀 시스템 업데이트", flat)
        self.assertTrue(self.tg.sent[0]["reply_markup"]["is_persistent"])

    def test_panel_buttons_show_state(self):
        self.msg("⚙️ 전술 제어반")
        labels = [b["text"] for b in self.buttons()]
        self.assertEqual(labels, ["🔴 매매 OFF 전환", "💵 기준 시드머니(원) 설정", "📊 코어 비율 설정", "➕ 종목 추가",
                                  "📋 종목 목록"])
        self.press("off")
        self.assertTrue(self.r.store.get("paused"))
        self.assertEqual(self.buttons()[0]["text"], "🟢 매매 ON 전환")
        self.press("on")
        self.assertFalse(self.r.store.get("paused"))

    def test_no_barbell_or_mode_buttons(self):
        self.msg("⚙️ 전술 제어반")
        allt = json.dumps(self.tg.sent, ensure_ascii=False)
        for w in ("바벨", "복리", "단리", "F 완성"):
            self.assertNotIn(w, allt)

    def test_radar_balance_update_list(self):
        self.msg("🔫 스나이퍼 레이더")
        t = self.tg.last()["text"]
        for w in ("현재가", "VWAP", "□□□□□□□", "게이트", "오늘 수익", "평가액", "수익률"):
            self.assertIn(w, t)
        self.msg("🔄 잔고 동기화")
        t = self.tg.last()["text"]
        for w in ("보유", "평균단가", "코어 현금", "40% 현금", "예수금", "키움 보유 0주 / DB 0주 일치"):
            self.assertIn(w, t)
        n = len(self.fake.calls)
        for cmd in ("/system", "/info", "🚀 시스템 업데이트"):
            self.msg(cmd)
            self.assertIn("코드 실행·업데이트·배포를 하지 않습니다", self.tg.last()["text"])
        self.assertEqual(len(self.fake.calls), n)            # 시스템 조회 명령은 아무 API 호출도 하지 않음
        self.msg("➕ 종목 추가")
        self.assertIn("6자리 종목번호를 입력하세요", self.tg.last()["text"])
        self.msg("/cancel")
        self.assertIn("취소", self.tg.last()["text"])
        self.press("list")
        self.assertIn("475050", self.tg.last()["text"])


class NumberInput(Base):
    def test_seed_flow_persists_and_applies(self):
        self.press("ask:seed")
        self.assertIn("5분 이내에 숫자를 입력하세요", self.tg.last()["text"])
        self.msg("2,000,000")
        ok = [b for b in self.buttons() if b["text"] == "✅ 적용"][0]["callback_data"]
        self.assertIn("이전 1,000,000원 → 바꿀 값 2,000,000원", self.tg.last()["text"])
        self.assertEqual(self.r.traders["475050"].e.c.seed, 1_000_000)   # 확인 전에는 안 바뀜
        self.press(ok)
        t = self.tg.last()["text"]
        self.assertIn("설정 완료", t)
        self.assertIn("이전 값 1,000,000원 → 바뀐 값 2,000,000원", t)
        e = self.r.traders["475050"].e
        self.assertEqual((e.c.seed, round(e.budget)), (2_000_000, 228_000))
        self.assertEqual(self.cfg_file()["symbols"][0]["seed"], 2_000_000)       # 파일에 영속
        log = self.r.store.con.execute("select field, old, new, source, state from settings_log").fetchall()
        self.assertIn(("seed", "1000000.0", "2000000", "telegram:%d" % USER, "QUEUED"), log)
        # 같은 확인 버튼을 다시 눌러도 다시 적용하지 않음
        self.press(ok)
        self.assertIn("이미 처리했거나", self.tg.last()["text"])

    def test_ratio_flow(self):
        self.press("ask:core_ratio")
        self.msg("25")
        self.press([b for b in self.buttons() if b["text"] == "✅ 적용"][0]["callback_data"])
        self.assertAlmostEqual(self.r.traders["475050"].e.c.ratio, 0.25)
        self.assertEqual(self.cfg_file()["symbols"][0]["core_ratio"], 0.25)

    def test_number_without_context_is_ignored(self):
        self.msg("3000000")
        self.assertIn("버튼을 먼저 누르지 않은 숫자는 받지 않습니다", self.tg.last()["text"])
        self.assertEqual(self.r.traders["475050"].e.c.seed, 1_000_000)

    def test_range_check(self):
        self.press("ask:seed")
        self.msg("499999")
        self.assertIn("범위 밖", self.tg.last()["text"])
        self.press("ask:core_ratio")
        self.msg("80")
        self.assertIn("범위 밖", self.tg.last()["text"])
        self.assertEqual(self.r.traders["475050"].e.c.seed, 1_000_000)

    def test_input_expires(self):
        self.press("ask:seed")
        self.clock.set(self.clock() + timedelta(seconds=301))
        self.msg("2000000")
        self.assertIn("5분이 지나", self.tg.last()["text"])
        self.assertEqual(self.buttons(), [])

    def test_confirm_expires(self):
        self.press("ask:seed")
        self.msg("2000000")
        ok = [b for b in self.buttons() if b["text"] == "✅ 적용"][0]["callback_data"]
        self.clock.set(self.clock() + timedelta(seconds=121))
        self.press(ok)
        self.assertIn("확인 시간이 지나", self.tg.last()["text"])
        self.assertEqual(self.r.traders["475050"].e.c.seed, 1_000_000)

    def test_cancel_button(self):
        self.press("ask:seed")
        self.msg("2000000")
        self.press([b for b in self.buttons() if b["text"] == "❌ 취소"][0]["callback_data"])
        self.assertEqual(self.r.traders["475050"].e.c.seed, 1_000_000)

    def test_pending_order_defers_application(self):
        t = self.r.traders["475050"]
        t.e.pending = ("B", 8000, 13, "ENTRY", 0.0)
        self.press("ask:seed")
        self.msg("2000000")
        self.press([b for b in self.buttons() if b["text"] == "✅ 적용"][0]["callback_data"])
        self.assertIn("미체결 주문이 있어", self.tg.last()["text"])
        self.assertEqual(t.e.c.seed, 1_000_000)
        t.e.pending = None
        self.assertTrue(self.r.apply_queued("475050"))
        self.assertEqual(t.e.c.seed, 2_000_000)


class Security(Base):
    def test_wrong_user_or_chat_ignored(self):
        n = len(self.tg.sent)
        self.press("ask:seed", user=OTHER)
        self.press("off", chat=-1)
        self.msg("⚙️ 전술 제어반", user=OTHER)
        self.assertEqual(len(self.tg.sent), n)
        self.assertFalse(self.r.store.get("paused"))

    def test_other_user_cannot_use_my_confirm(self):
        self.press("ask:seed")
        self.msg("2000000")
        ok = [b for b in self.buttons() if b["text"] == "✅ 적용"][0]["callback_data"]
        self.r.tg.users.add(OTHER)
        self.press(ok, user=OTHER)
        self.assertEqual(self.r.traders["475050"].e.c.seed, 1_000_000)

    def test_duplicate_update_not_reapplied(self):
        self.press("ask:seed")
        self.msg("2000000")
        ok = [b for b in self.buttons() if b["text"] == "✅ 적용"][0]["callback_data"]
        self.press(ok)
        self.assertEqual(self.r.traders["475050"].e.c.seed, 2_000_000)
        # 텔레그램이 같은 업데이트들을 다시 보내도(offset 저장) 다시 처리하지 않는다
        n = len(self.tg.sent)
        self.r.store.put("tg_offset", self.uid)
        self.tg.updates = [dict(u) for u in self.tg.updates]
        self.r.tg.poll()
        self.assertEqual(len(self.tg.sent), n)
        rows = self.r.store.con.execute("select count(*) from settings_log where source like 'telegram%'").fetchone()
        self.assertEqual(rows[0], 1)

    def test_offset_survives_restart(self):
        self.press("off")
        off = self.r.store.get("tg_offset")
        self.r.store.close()
        r2, _, _ = H.make(self.td.name, {"475050": []}, mode="mock", seed=1_000_000, tg=self.tg, fake=self.fake,
                          telegram={"token": "TEST-TOKEN", "chat_id": str(CHAT), "allowed_user_ids": [USER]})
        self.r = r2
        self.assertEqual(r2.store.get("tg_offset"), off)

    def test_409_conflict_disables_polling(self):
        self.tg.conflict = True
        self.r.tg.poll()
        self.assertFalse(self.r.tg.poll_ok)
        self.assertTrue(any("전용 토큰" in t for t in self.tg.texts()))

    def test_add_symbol_saved_for_restart(self):
        self.press("add")
        self.msg("069500 1000000 ETF KOSPI")
        self.press([b for b in self.buttons() if b["text"] == "✅ 적용"][0]["callback_data"])
        self.assertIn("다음 재시작", self.tg.last()["text"])
        codes = [s["code"] for s in self.cfg_file()["symbols"]]
        self.assertEqual(codes, ["475050", "069500"])
        self.assertNotIn("069500", self.r.traders)               # 실행 중에는 시작하지 않음
        self.press("add")
        self.msg("475050 1000000 ETF KOSPI")
        self.assertIn("이미 설정에 있음", self.tg.last()["text"])

    def test_disabled_without_token(self):
        tgc = T.Telegram({"token": "", "chat_id": "", "allowed_user_ids": []}, self.r.store, lambda *a: None,
                         transport=self.tg)
        self.assertFalse(tgc.enabled)
        n = len(self.tg.calls)
        tgc.send("x")
        self.assertEqual(len(self.tg.calls), n)


if __name__ == "__main__":
    unittest.main()
