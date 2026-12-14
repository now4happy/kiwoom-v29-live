"""item 87 + 정정 사항 오프라인 회귀 시험.

검증 범위:
- 하단 2x2 고정 키보드에서 "🚀 시스템 업데이트" 제거 및 "➕ 종목 추가" 표시
- "➕ 종목 추가" 클릭(하단/인라인) -> 6자리 종목번호 안내, 오입력 안내, /cancel 및 버튼 취소, 만료
- ka10001/ka10100 모의 조회로 종목명·현재가·시장·ETF 확인 및 시세 조회 실패/분봉 폴백 방어
- 이미 등록된 종목(실행 중/재시작 대기) 중복 차단
- [정정] exclude_symbols(매직스플릿 종목) 입력 시 차단 대신 경고·확인 후 추가(allow_excluded=True) 및 재시작 유지,
  거절/취소 시 미추가 및 미확인 exclude_symbols 거부 규칙 유지
- 읽기 전용 /etc 환경(<db_path>.runtime.json)에서 추가된 종목·매직스플릿 허용 종목·종목별 시드 조절의 재시작 유지

모든 시험은 임시 디렉터리·모의 객체(FakeTG/QuoteFakeKiwoom)만 사용하며 실전·모의 API 호출이나 주문을 실행하지 않는다.
"""
import copy
import hashlib
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timedelta

from v29live import config as C
from v29live.kiwoom_client import Client
from v29live.runner import KST, Runner
from v29live.telegram_bot import KB_ADD, KB_PANEL, KB_RADAR, KB_SYNC, KB_UPDATE, REPLY_KEYBOARD

from . import helpers as H
from .fake_kiwoom import FAKE_ACCOUNT, FakeKiwoom
from .test_telegram import CHAT, USER, FakeTG


class QuoteFakeKiwoom(FakeKiwoom):
    """ka10001/ka10100 모의 응답 및 조회 장애 시나리오를 지원하는 가짜 키움 서버."""

    def __init__(self, bars_by_code, now, quotes=None, **kw):
        super().__init__(bars_by_code, now, **kw)
        self.quotes = dict(quotes or {})

    def api_ka10001(self, body):
        code = str(body.get("stk_cd") or "")
        q = self.quotes.get(code) or {}
        if q.get("ka10001_missing"):
            raise AttributeError("ka10001 not supported")
        if q.get("ka10001_err"):
            rc, msg = q["ka10001_err"]
            return {"return_code": rc, "return_msg": msg}, {}
        if "ka10001" in q:
            return self.ok(**q["ka10001"])
        return {"return_code": 2000, "return_msg": "조회 데이터 없음"}, {}

    def api_ka10100(self, body):
        code = str(body.get("stk_cd") or "")
        q = self.quotes.get(code) or {}
        if q.get("ka10100_missing"):
            raise AttributeError("ka10100 not supported")
        if q.get("ka10100_err"):
            rc, msg = q["ka10100_err"]
            return {"return_code": rc, "return_msg": msg}, {}
        if "ka10100" in q:
            return self.ok(**q["ka10100"])
        return {"return_code": 2000, "return_msg": "상세 정보 없음"}, {}


def _sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _make_quotes():
    return {
        "069500": {
            "ka10001": {"stk_nm": "KODEX 200", "cur_prc": "+38500"},
            "ka10100": {"name": "KODEX 200", "marketCode": "8", "marketName": "ETF"},
        },
        "247540": {
            "ka10001": {"stk_nm": "에코프로비엠", "cur_prc": "-125000"},
            "ka10100": {"name": "에코프로비엠", "marketCode": "10", "marketName": "코스닥"},
        },
        "005930": {
            "ka10001": {"stk_nm": "삼성전자", "cur_prc": "+58900"},
            "ka10100": {"name": "삼성전자", "marketCode": "0", "marketName": "거래소"},
        },
        "999001": {
            "ka10001_err": (1501, "시세 서버 일시 오류"),
        },
        "999002": {
            "ka10001": {"stk_nm": "테스트종목", "cur_prc": ""},
            "ka10100": {"name": "테스트종목", "marketCode": "0", "marketName": "거래소"},
        },
        "114800": {
            "ka10001_missing": True,
        },
    }


class Item87Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(prefix="v29-item87-")
        self.etc_dir = os.path.join(self.td.name, "etc")
        self.var_dir = os.path.join(self.td.name, "var")
        self.rt_path = os.path.join(self.var_dir, "v29live.db.runtime.json")
        self._runners = []
        self._uid = 100
        self.clock = H.Clock(datetime(2026, 12, 14, 9, 5, 0, tzinfo=KST))
        self.bars = {
            "475050": [],
            "069500": [],
            "247540": [],
            "005930": [],
            "114800": [("2026-12-14", 545, 4200, 4250, 4180, 4210, 1200)],
        }
        self.fake = QuoteFakeKiwoom(self.bars, self.clock, quotes=_make_quotes())
        self.cfg_path = self._write_cfg()

    def tearDown(self):
        for r in self._runners:
            try:
                r.store.close()
            except Exception:
                pass
        for path, mode in ((self.etc_dir, 0o755), (self.cfg_path, 0o644),
                           (self.var_dir, 0o755), (self.rt_path, 0o644)):
            if os.path.exists(path):
                os.chmod(path, mode)
        self.td.cleanup()

    def _write_cfg(self, mode="mock", exclude_symbols=None):
        os.makedirs(self.etc_dir, exist_ok=True)
        os.makedirs(self.var_dir, exist_ok=True)
        raw = {
            "mode": mode,
            "quote_env": "mock",
            "account_no": "" if mode == "dryrun" else FAKE_ACCOUNT,
            "account_label": "item87-test",
            "db_path": os.path.join(self.var_dir, "v29live.db"),
            "db_synchronous": "NORMAL",
            "lock_path": os.path.join(self.var_dir, "v29live.lock"),
            "log_path": os.path.join(self.var_dir, "v29live.log"),
            "kiwoom": {"appkey_file": "", "secretkey_file": "", "call_gap_s": 0},
            "risk": {"daily_loss_limit_pct": 100.0},
            "exclude_symbols": list(exclude_symbols or []),
            "telegram": {"token": "TEST-TOKEN", "chat_id": str(CHAT), "allowed_user_ids": [USER]},
            "symbols": [{
                "code": "475050",
                "name": "ACE KPOP포커스",
                "seed": 1_000_000,
                "core_ratio": 0.19,
                "market": "KOSPI",
                "etf": True,
            }],
        }
        p = os.path.join(self.etc_dir, "config.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False, indent=2)
        return p

    def make_readonly_etc(self):
        os.chmod(self.cfg_path, 0o440)
        os.chmod(self.etc_dir, 0o555)

    def start_runner(self, mode="mock", tg=None, with_client=True):
        cfg = C.load(self.cfg_path)
        tg = tg or FakeTG()
        client = None
        if with_client and mode != "dryrun":
            client = Client(
                "mock", lambda: ("APPKEY-FAKE", "SECRET-FAKE"), transport=self.fake,
                sleep=lambda s: None, clock=lambda: self.clock().timestamp(), call_gap=0,
            )
        r = Runner(cfg, client=client, tg_transport=tg, now=self.clock, sleep=lambda s: None)
        self._runners.append(r)
        r.start()
        return r, tg

    def msg(self, r, tg, text, user=USER, chat=CHAT):
        self._uid += 1
        tg.updates.append({
            "update_id": self._uid,
            "message": {"from": {"id": user}, "chat": {"id": chat}, "text": text},
        })
        r.tg.poll()

    def press(self, r, tg, data, user=USER, chat=CHAT):
        self._uid += 1
        tg.updates.append({
            "update_id": self._uid,
            "callback_query": {
                "id": "cb%d" % self._uid,
                "from": {"id": user},
                "message": {"chat": {"id": chat}},
                "data": data,
            },
        })
        r.tg.poll()

    @staticmethod
    def buttons(tg):
        return [b for row in tg.last().get("reply_markup", {}).get("inline_keyboard", []) for b in row]

    def btn_data(self, tg, label_prefix):
        for b in self.buttons(tg):
            if b["text"].startswith(label_prefix):
                return b["callback_data"]
        raise AssertionError("버튼을 찾지 못함: %r in %r" % (label_prefix, self.buttons(tg)))

    def read_cfg_raw(self):
        with open(self.cfg_path, encoding="utf-8") as f:
            return json.load(f)


class TestMenuLayoutAndAddPrompt(Item87Base):
    def test_bottom_keyboard_has_add_symbol_and_no_system_update(self):
        expected = [[KB_RADAR, KB_SYNC], [KB_PANEL, KB_ADD]]
        self.assertEqual([[b["text"] for b in row] for row in REPLY_KEYBOARD["keyboard"]], expected)
        self.assertEqual(KB_ADD, "➕ 종목 추가")
        self.assertEqual(KB_UPDATE, "🚀 시스템 업데이트")

        r, tg = self.start_runner()
        kb = tg.sent[0]["reply_markup"]["keyboard"]
        rows = [[b["text"] for b in row] for row in kb]
        self.assertEqual(rows, expected)
        self.assertNotIn("🚀 시스템 업데이트", [t for row in rows for t in row])
        self.assertTrue(tg.sent[0]["reply_markup"]["is_persistent"])

        self.msg(r, tg, KB_PANEL)
        panel_btns = [(b["text"], b["callback_data"]) for b in self.buttons(tg)]
        self.assertIn(("➕ 종목 추가", "add"), panel_btns)
        self.assertIn(("📋 종목 목록", "list"), panel_btns)

    def test_add_prompt_invalid_input_and_cancel_flows(self):
        r, tg = self.start_runner()

        # 1) 하단 "➕ 종목 추가" 클릭 -> 6자리 입력 안내
        self.msg(r, tg, KB_ADD)
        prompt = tg.last()["text"]
        self.assertIn("6자리 종목번호를 입력하세요", prompt)
        self.assertIn("069500", prompt)
        self.assertIn("/cancel", prompt)

        # 2) 잘못된 입력 안내 후 대기 유지
        for bad in ("12345", "ABCDEFG", "069500 extra", "069500 1000000 ETF"):
            self.msg(r, tg, bad)
            txt = tg.last()["text"]
            self.assertIn("형식이 다릅니다", txt)
            self.assertIn("6자리 종목번호", txt)
            self.assertIn("아직 대기 중", txt)
            self.assertIn("/cancel", txt)

        # 3) 기존 4토큰 상세 입력의 시드 범위 오류도 대기 유지
        self.msg(r, tg, "069500 100000 ETF KOSPI")
        self.assertIn("범위 밖", tg.last()["text"])

        # 4) /cancel 로 대기 취소 후 이후 메시지는 일반 숫자/텍스트로 무시됨
        self.msg(r, tg, "/cancel")
        self.assertIn("입력을 취소했습니다", tg.last()["text"])
        self.msg(r, tg, "069500")
        self.assertIn("버튼을 먼저 누르지 않은 숫자는 받지 않습니다", tg.last()["text"])

        # 5) 인라인 "➕ 종목 추가" 클릭 -> 6자리 입력 -> "❌ 취소" 버튼 취소 시 미추가
        self.press(r, tg, "add")
        self.assertIn("6자리 종목번호를 입력하세요", tg.last()["text"])
        self.msg(r, tg, "069500")
        self.assertIn("069500 KODEX 200", tg.last()["text"])
        self.press(r, tg, self.btn_data(tg, "❌ 취소"))
        self.assertIn("취소했습니다", tg.last()["text"])
        self.assertEqual([s["code"] for s in self.read_cfg_raw()["symbols"]], ["475050"])
        self.assertEqual(r.symbols(), ["475050"])

    def test_add_input_and_confirm_timeouts(self):
        r, tg = self.start_runner()

        # 입력 대기 5분 초과
        self.msg(r, tg, KB_ADD)
        self.clock.set(self.clock() + timedelta(seconds=301))
        self.msg(r, tg, "069500")
        self.assertIn("5분이 지나", tg.last()["text"])
        self.assertEqual(self.buttons(tg), [])

        # 확인 버튼 2분 초과
        self.msg(r, tg, KB_ADD)
        self.msg(r, tg, "069500")
        ok_cb = self.btn_data(tg, "✅ 적용")
        self.clock.set(self.clock() + timedelta(seconds=121))
        self.press(r, tg, ok_cb)
        self.assertIn("확인 시간이 지나", tg.last()["text"])
        self.assertEqual([s["code"] for s in self.read_cfg_raw()["symbols"]], ["475050"])


class TestSymbolQuoteLookupAndAdd(Item87Base):
    def test_six_digit_code_lookup_etf_and_kosdaq_stock_via_ka10001_ka10100(self):
        r, tg = self.start_runner()

        # 1) ETF (069500): ka10001 + ka10100 조회 -> 확인 -> 저장 + 시드 조절 버튼
        self.msg(r, tg, KB_ADD)
        self.msg(r, tg, "069500")
        confirm_msg = tg.last()["text"]
        self.assertIn("확인: 아래 종목을 매매 목록에 추가할까요?", confirm_msg)
        self.assertIn("069500 KODEX 200 · 현재가 38,500원", confirm_msg)
        self.assertIn("시드 1,000,000원 · ETF · KOSPI · 코어 비율 19%", confirm_msg)
        # 확인 전까지는 설정에 추가되지 않음
        self.assertEqual([s["code"] for s in self.read_cfg_raw()["symbols"]], ["475050"])

        self.press(r, tg, self.btn_data(tg, "✅ 적용"))
        saved_msg = tg.last()["text"]
        self.assertIn("종목 추가 저장: 069500 (KODEX 200)", saved_msg)
        self.assertIn("1,000,000원", saved_msg)
        seed_btn_cb = self.btn_data(tg, "💵 069500 시드 조절")
        self.assertEqual(seed_btn_cb, "set:069500:seed")

        # 2) KOSDAQ 일반 주식 (247540): 음수 부호 현재가(-125000) 절댓값 및 KOSDAQ/주식 추정 확인
        self.press(r, tg, "add")
        self.msg(r, tg, "247540")
        confirm_msg2 = tg.last()["text"]
        self.assertIn("247540 에코프로비엠 · 현재가 125,000원", confirm_msg2)
        self.assertIn("시드 1,000,000원 · 주식 · KOSDAQ · 코어 비율 19%", confirm_msg2)
        self.press(r, tg, self.btn_data(tg, "✅ 적용"))

        by_code = {s["code"]: s for s in self.read_cfg_raw()["symbols"]}
        self.assertEqual(by_code["069500"]["name"], "KODEX 200")
        self.assertTrue(by_code["069500"]["etf"])
        self.assertEqual(by_code["069500"]["market"], "KOSPI")
        self.assertEqual(by_code["069500"]["seed"], 1_000_000)

        self.assertEqual(by_code["247540"]["name"], "에코프로비엠")
        self.assertFalse(by_code["247540"]["etf"])
        self.assertEqual(by_code["247540"]["market"], "KOSDAQ")

        called_apis = [api for api, _ in self.fake.calls]
        self.assertIn("ka10001", called_apis)
        self.assertIn("ka10100", called_apis)
        self.assertEqual(self.fake.sent_orders(), [])
        self.assertLessEqual(self.fake.hosts, {"mockapi.kiwoom.com"})

    def test_quote_lookup_failure_and_minute_bar_fallback_are_safe(self):
        # 1) ka10001 오류(KiwoomError) 시에도 예외 없이 실패 안내 포함 확인창 제공 및 안전 추가
        r, tg = self.start_runner()
        self.msg(r, tg, KB_ADD)
        self.msg(r, tg, "999001")
        txt = tg.last()["text"]
        self.assertIn("999001 · ⚠️ 시세 조회 실패", txt)
        self.assertIn("시세 서버 일시 오류", txt)
        self.assertIn("시드 1,000,000원 · 주식 · KOSPI · 코어 비율 19%", txt)
        self.press(r, tg, self.btn_data(tg, "✅ 적용"))
        self.assertIn("종목 추가 저장: 999001", tg.last()["text"])

        # 2-1) 종목명은 있으나 현재가가 비어 있는 경우 "현재가 조회 불가" 표시
        self.msg(r, tg, KB_ADD)
        self.msg(r, tg, "999002")
        self.assertIn("종목: 999002 테스트종목 · 현재가 조회 불가", tg.last()["text"])
        self.press(r, tg, self.btn_data(tg, "❌ 취소"))

        # 2) ka10001 미구현(AttributeError) 시 분봉(ka10080) 현재가 폴백
        self.msg(r, tg, KB_ADD)
        self.msg(r, tg, "114800")
        txt2 = tg.last()["text"]
        self.assertIn("종목: 114800 · 현재가 4,210원", txt2)
        self.press(r, tg, self.btn_data(tg, "❌ 취소"))
        self.assertIn("취소했습니다", tg.last()["text"])
        r.store.close()
        self._runners.remove(r)

        # 3) dryrun(client=None) 에서도 크래시 없이 시세 조회 실패 안내 후 추가 가능
        self.cfg_path = self._write_cfg(mode="dryrun")
        r_dry, tg_dry = self.start_runner(mode="dryrun", with_client=False)
        self.msg(r_dry, tg_dry, KB_ADD)
        self.msg(r_dry, tg_dry, "069500")
        self.assertIn("⚠️ 시세 조회 실패 (시세 클라이언트 없음)", tg_dry.last()["text"])
        self.press(r_dry, tg_dry, self.btn_data(tg_dry, "✅ 적용"))
        self.assertIn("종목 추가 저장: 069500", tg_dry.last()["text"])

    def test_duplicate_active_and_pending_symbol_rejected_without_duplication(self):
        r, tg = self.start_runner()

        # 이미 실행 중인 종목 475050
        self.msg(r, tg, KB_ADD)
        self.msg(r, tg, "475050")
        self.assertIn("추가할 수 없습니다: 475050 는 이미 설정에 있음 (중복 종목)", tg.last()["text"])
        self.assertEqual(self.buttons(tg), [])
        # 중복 거부 시 대기 상태 해제 확인
        self.msg(r, tg, "069500")
        self.assertIn("버튼을 먼저 누르지 않은 숫자는 받지 않습니다", tg.last()["text"])

        # 신규 추가 후 재시작 대기 중인 종목 069500 재입력
        self.msg(r, tg, KB_ADD)
        self.msg(r, tg, "069500")
        self.press(r, tg, self.btn_data(tg, "✅ 적용"))
        self.msg(r, tg, KB_ADD)
        self.msg(r, tg, "069500")
        self.assertIn("추가할 수 없습니다: 069500 는 이미 설정에 있음 (중복 종목)", tg.last()["text"])
        self.assertEqual([s["code"] for s in self.read_cfg_raw()["symbols"]], ["475050", "069500"])


class TestExcludedSymbolConfirmAllow(Item87Base):
    def setUp(self):
        super().setUp()
        self.cfg_path = self._write_cfg(exclude_symbols=["005930"])

    def test_excluded_symbol_shows_warning_confirm_and_cancel_does_not_add(self):
        r, tg = self.start_runner()
        self.msg(r, tg, KB_ADD)
        self.msg(r, tg, "005930")

        confirm = tg.last()["text"]
        self.assertIn("⚠️ 매직스플릿 종목입니다. 그래도 추가할까요?", confirm)
        self.assertIn("005930 삼성전자 · 현재가 58,900원", confirm)
        self.assertEqual(self.btn_data(tg, "❌ 취소")[:3], "no:")

        # 거절/취소 시 설정 파일·메모리·대기목록 어디에도 추가되지 않음
        self.press(r, tg, self.btn_data(tg, "❌ 취소"))
        self.assertIn("취소했습니다", tg.last()["text"])
        self.assertEqual([s["code"] for s in self.read_cfg_raw()["symbols"]], ["475050"])
        self.assertEqual(r.symbols(), ["475050"])
        saved_rows = r.store.con.execute(
            "SELECT code, field, state FROM settings_log WHERE code='005930'"
        ).fetchall()
        self.assertEqual(saved_rows, [])

    def test_excluded_symbol_confirmed_saves_allow_excluded_and_survives_restart(self):
        r1, tg1 = self.start_runner()
        self.msg(r1, tg1, KB_ADD)
        self.msg(r1, tg1, "005930")
        self.assertIn("⚠️ 매직스플릿 종목입니다. 그래도 추가할까요?", tg1.last()["text"])

        self.press(r1, tg1, self.btn_data(tg1, "✅ 적용"))
        msg = tg1.last()["text"]
        self.assertIn("종목 추가 저장: 005930 (삼성전자)", msg)
        self.assertIn("매직스플릿 제외 목록 포함 확인", msg)
        self.assertEqual(self.btn_data(tg1, "💵 005930 시드 조절"), "set:005930:seed")

        raw = self.read_cfg_raw()
        self.assertEqual(raw["exclude_symbols"], ["005930"])
        added = [s for s in raw["symbols"] if s["code"] == "005930"][0]
        self.assertTrue(added.get("allow_excluded"))

        # 재시작 대기 상태에서 시드 조절 시에도 allow_excluded=True가 보존됨
        self.press(r1, tg1, "set:005930:seed")
        self.msg(r1, tg1, "1,500,000")
        self.press(r1, tg1, self.btn_data(tg1, "✅ 적용"))
        self.assertIn("재시작 대기 중인 종목입니다", tg1.last()["text"])
        raw2 = self.read_cfg_raw()
        added2 = [s for s in raw2["symbols"] if s["code"] == "005930"][0]
        self.assertTrue(added2.get("allow_excluded"))
        self.assertEqual(added2["seed"], 1_500_000)

        self.press(r1, tg1, "list")
        self.assertIn("005930 삼성전자", tg1.last()["text"])
        self.assertIn("재시작 대기 · 매직스플릿", tg1.last()["text"])
        self.msg(r1, tg1, KB_RADAR)
        self.assertIn("⏳ 재시작 대기 종목: 005930", tg1.last()["text"])
        r1.store.close()
        self._runners.remove(r1)

        # 재시작(Config 재로드) 후에도 exclude_symbols 에 의해 걸러지지 않고 정상 매매 대상에 포함됨
        reloaded = C.load(self.cfg_path)
        self.assertEqual([s["code"] for s in reloaded["symbols"]], ["475050", "005930"])
        self.assertTrue(reloaded["symbols"][1].get("allow_excluded"))

        r2, tg2 = self.start_runner()
        self.assertIn("005930", r2.specs)
        self.assertIn("005930", r2.traders)
        self.assertEqual(r2.traders["005930"].e.c.seed, 1_500_000)
        self.press(r2, tg2, "list")
        self.assertIn("005930 삼성전자", tg2.last()["text"])
        self.assertNotIn("재시작 대기", tg2.last()["text"])
        self.assertEqual(self.fake.sent_orders(), [])

    def test_unconfirmed_excluded_symbol_without_allow_excluded_still_refused(self):
        raw = self.read_cfg_raw()
        bad = copy.deepcopy(raw)
        bad["symbols"].append({
            "code": "005930", "seed": 1_000_000, "core_ratio": 0.19, "market": "KOSPI", "etf": False,
        })
        with self.assertRaises(C.ConfigError):
            C.validate(C._merge(C.DEFAULTS, bad))

        with open(self.rt_path, "w", encoding="utf-8") as f:
            json.dump({
                "added_symbols": [{
                    "code": "005930", "seed": 1_000_000, "core_ratio": 0.19,
                    "market": "KOSPI", "etf": False, "enabled": True,
                }]
            }, f)
        cfg = C.load(self.cfg_path)
        self.assertEqual([s["code"] for s in cfg["symbols"]], ["475050"])


class TestReadOnlyRuntimeAddedAndPerSymbolSeed(Item87Base):
    def setUp(self):
        super().setUp()
        self.cfg_path = self._write_cfg(exclude_symbols=["005930"])

    @unittest.skipIf(os.geteuid() == 0, "chmod 0555/0440은 root(euid=0) 쓰기를 막지 않음")
    def test_readonly_etc_add_and_excluded_and_per_symbol_seed_survive_restarts(self):
        orig_sha = _sha256(self.cfg_path)
        self.make_readonly_etc()

        r1, tg1 = self.start_runner()

        # 1) 일반 종목 069500 추가 (6자리 입력) -> runtime.json 기록
        self.msg(r1, tg1, KB_ADD)
        self.msg(r1, tg1, "069500")
        self.assertIn("069500 KODEX 200 · 현재가 38,500원", tg1.last()["text"])
        self.press(r1, tg1, self.btn_data(tg1, "✅ 적용"))
        self.assertEqual(_sha256(self.cfg_path), orig_sha)
        self.assertTrue(os.path.exists(self.rt_path))
        self.assertEqual(stat.S_IMODE(os.stat(self.rt_path).st_mode), 0o600)

        # 2) 추가 직후 "💵 069500 시드 조절" 인라인 버튼으로 재시작 대기 종목 시드 변경 (1,000,000 -> 2,500,000)
        self.press(r1, tg1, self.btn_data(tg1, "💵 069500 시드 조절"))
        self.assertIn("현재 값: 1,000,000원", tg1.last()["text"])
        self.msg(r1, tg1, "2,500,000")
        self.press(r1, tg1, self.btn_data(tg1, "✅ 적용"))
        self.assertIn("재시작 대기 중인 종목입니다", tg1.last()["text"])
        self.assertIn("2,500,000원", tg1.last()["text"])

        # 3) 매직스플릿 제외 종목 005930 추가 확인 -> runtime.json 에 allow_excluded=True 저장
        self.msg(r1, tg1, KB_ADD)
        self.msg(r1, tg1, "005930")
        self.assertIn("⚠️ 매직스플릿 종목입니다. 그래도 추가할까요?", tg1.last()["text"])
        self.press(r1, tg1, self.btn_data(tg1, "✅ 적용"))

        # 4) 전술 제어반에서 종목별 시드 선택 버튼 목록 확인 및 005930 시드만 별도 변경 (1,800,000)
        self.press(r1, tg1, "ask:seed")
        btns = self.buttons(tg1)
        labels = [b["text"] for b in btns]
        self.assertTrue(any("475050" in lb and "1,000,000원" in lb for lb in labels))
        self.assertTrue(any("069500" in lb and "2,500,000원" in lb for lb in labels))
        self.assertTrue(any("005930" in lb and "1,000,000원" in lb for lb in labels))
        self.press(r1, tg1, self.btn_data(tg1, "💵 005930"))
        self.msg(r1, tg1, "1,800,000")
        self.press(r1, tg1, self.btn_data(tg1, "✅ 적용"))

        with open(self.rt_path, encoding="utf-8") as f:
            rt = json.load(f)
        added_by_code = {s["code"]: s for s in rt["added_symbols"]}
        self.assertEqual(added_by_code["069500"]["seed"], 2_500_000)
        self.assertEqual(added_by_code["005930"]["seed"], 1_800_000)
        self.assertTrue(added_by_code["005930"].get("allow_excluded"))
        self.assertEqual(_sha256(self.cfg_path), orig_sha)
        r1.store.close()
        self._runners.remove(r1)

        # 5) 재시작 1회차: 475050(1,000,000), 069500(2,500,000), 005930(1,800,000) 모두 활성 트레이더로 복원
        r2, tg2 = self.start_runner()
        self.assertEqual(r2.traders["475050"].e.c.seed, 1_000_000)
        self.assertEqual(r2.traders["069500"].e.c.seed, 2_500_000)
        self.assertEqual(r2.traders["005930"].e.c.seed, 1_800_000)

        # 재시작 후에도 종목별 시드 조절이 독립적으로 동작 (069500 -> 3,000,000)
        self.press(r2, tg2, "set:069500:seed")
        self.msg(r2, tg2, "3,000,000")
        self.press(r2, tg2, self.btn_data(tg2, "✅ 적용"))
        self.assertIn("설정 완료", tg2.last()["text"])
        self.assertEqual(r2.traders["069500"].e.c.seed, 3_000_000)
        self.assertEqual(r2.traders["475050"].e.c.seed, 1_000_000)
        self.assertEqual(r2.traders["005930"].e.c.seed, 1_800_000)
        r2.store.close()
        self._runners.remove(r2)

        # 6) 재시작 2회차: 변경된 시드까지 그대로 유지되고 원본 config.json 불변
        r3, _ = self.start_runner()
        self.assertEqual(r3.traders["475050"].e.c.seed, 1_000_000)
        self.assertEqual(r3.traders["069500"].e.c.seed, 3_000_000)
        self.assertEqual(r3.traders["005930"].e.c.seed, 1_800_000)
        self.assertEqual(_sha256(self.cfg_path), orig_sha)
        self.assertEqual(self.fake.sent_orders(), [])
        self.assertLessEqual(self.fake.hosts, {"mockapi.kiwoom.com"})


if __name__ == "__main__":
    unittest.main()
