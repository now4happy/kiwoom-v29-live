"""item 86 회귀 시험: 읽기 전용 config 환경에서 <db_path>.runtime.json 폴백·재시작 유지·--check 호환성.

모든 시험은 임시 디렉터리·가짜 전송(FakeTG/FakeKiwoom)만 사용하며 실전·모의 API 호출이나 주문을 실행하지 않는다.
"""
import contextlib
import errno
import hashlib
import io
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

from v29live import __main__ as cli_main
from v29live import config as C
from v29live.kiwoom_client import Client
from v29live.runner import KST, Runner

from . import helpers as H
from .fake_kiwoom import FAKE_ACCOUNT, FakeKiwoom
from .test_telegram import CHAT, USER, FakeTG


def _sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _write_split_cfg(etc_dir, var_dir, mode="dryrun", seed=1_000_000, core_ratio=0.19,
                     code="475050", extra=None):
    raw = {
        "mode": mode,
        "quote_env": "mock",
        "account_no": "" if mode == "dryrun" else FAKE_ACCOUNT,
        "account_label": "test-separate",
        "db_path": os.path.join(var_dir, "v29live.db"),
        "db_synchronous": "NORMAL",
        "lock_path": os.path.join(var_dir, "v29live.lock"),
        "log_path": os.path.join(var_dir, "v29live.log"),
        "kiwoom": {"appkey_file": "", "secretkey_file": "", "call_gap_s": 0},
        "risk": {"daily_loss_limit_pct": 100.0},
        "telegram": {"token": "TEST-TOKEN", "chat_id": str(CHAT), "allowed_user_ids": [USER]},
        "symbols": [{
            "code": code,
            "name": "ACE KPOP포커스",
            "seed": seed,
            "core_ratio": core_ratio,
            "market": "KOSPI",
            "etf": True,
        }],
    }
    if extra:
        raw.update(extra)
    os.makedirs(etc_dir, exist_ok=True)
    os.makedirs(var_dir, exist_ok=True)
    cfg_path = os.path.join(etc_dir, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False, indent=2)
    return cfg_path


class RuntimeConfigBase(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(prefix="v29-item86-")
        self.etc_dir = os.path.join(self.td.name, "etc")
        self.var_dir = os.path.join(self.td.name, "var")
        self.cfg_path = _write_split_cfg(self.etc_dir, self.var_dir, mode="dryrun")
        self.rt_path = os.path.join(self.var_dir, "v29live.db.runtime.json")
        self._runners = []
        self._uid = 100

    def tearDown(self):
        for r in self._runners:
            try:
                r.store.close()
            except Exception:
                pass
        self._restore_writable(self.etc_dir, self.cfg_path)
        self._restore_writable(self.var_dir, self.rt_path)
        self.td.cleanup()

    @staticmethod
    def _restore_writable(d, f):
        if os.path.exists(d):
            os.chmod(d, 0o755)
        if os.path.exists(f):
            os.chmod(f, 0o644)

    def make_readonly_etc(self):
        os.chmod(self.cfg_path, 0o440)
        os.chmod(self.etc_dir, 0o555)

    def start_runner(self, mode="dryrun", tg=None):
        cfg = C.load(self.cfg_path)
        clock = H.Clock(datetime(2026, 12, 14, 9, 5, 0, tzinfo=KST))
        tg = tg or FakeTG()
        client = None
        if mode == "mock":
            fake = FakeKiwoom({"475050": [], "069500": []}, clock)
            client = Client("mock", lambda: ("APPKEY-FAKE", "SECRET-FAKE"), transport=fake,
                            sleep=lambda s: None, clock=lambda: clock().timestamp(), call_gap=0)
        r = Runner(cfg, client=client, tg_transport=tg, now=clock, sleep=lambda s: None)
        self._runners.append(r)
        r.start()
        return r, tg, clock

    def tg_msg(self, r, tg, text):
        self._uid += 1
        tg.updates.append({
            "update_id": self._uid,
            "message": {"from": {"id": USER}, "chat": {"id": CHAT}, "text": text},
        })
        r.tg.poll()

    def tg_press(self, r, tg, data):
        self._uid += 1
        tg.updates.append({
            "update_id": self._uid,
            "callback_query": {"id": "cb%d" % self._uid, "from": {"id": USER},
                               "message": {"chat": {"id": CHAT}}, "data": data},
        })
        r.tg.poll()

    @staticmethod
    def confirm_cb(tg):
        btns = [b for row in tg.last().get("reply_markup", {}).get("inline_keyboard", []) for b in row]
        return [b for b in btns if b["text"] == "✅ 적용"][0]["callback_data"]


class ReadOnlyFallbackTests(RuntimeConfigBase):
    @unittest.skipIf(os.geteuid() == 0, "chmod 0555/0440은 root(euid=0) 쓰기를 막지 않음")
    def test_telegram_seed_and_ratio_and_add_symbol_persist_atomically_in_readonly_etc(self):
        orig_sha = _sha256(self.cfg_path)
        self.make_readonly_etc()

        r, tg, _ = self.start_runner(mode="dryrun")

        # 1) 시드 변경 (1,000,000 -> 1,500,000)
        self.tg_press(r, tg, "ask:seed")
        self.tg_msg(r, tg, "1,500,000")
        self.tg_press(r, tg, self.confirm_cb(tg))
        self.assertIn("설정 완료", tg.last()["text"])
        self.assertEqual(r.traders["475050"].e.c.seed, 1_500_000)

        # 2) 코어비율 변경 (19% -> 25%)
        self.tg_press(r, tg, "ask:core_ratio")
        self.tg_msg(r, tg, "25")
        self.tg_press(r, tg, self.confirm_cb(tg))
        self.assertIn("설정 완료", tg.last()["text"])
        self.assertAlmostEqual(r.traders["475050"].e.c.ratio, 0.25)

        # 3) 종목 추가 (069500)
        self.tg_press(r, tg, "add")
        self.tg_msg(r, tg, "069500 1000000 ETF KOSPI")
        self.tg_press(r, tg, self.confirm_cb(tg))
        self.assertIn("종목 추가 저장", tg.last()["text"])

        # config.json 원본은 불변, runtime.json에 원자적으로 기록, 임시 파일 잔류 없음
        self.assertEqual(_sha256(self.cfg_path), orig_sha)
        self.assertTrue(os.path.exists(self.rt_path))
        self.assertEqual(stat.S_IMODE(os.stat(self.rt_path).st_mode), 0o600)
        leftovers = [n for n in os.listdir(self.var_dir) if n.startswith(".cfg-")]
        self.assertEqual(leftovers, [])

        with open(self.rt_path, encoding="utf-8") as f:
            rt = json.load(f)
        self.assertEqual(rt["symbols"]["475050"]["seed"], {"value": 1_500_000, "base": 1_000_000})
        self.assertEqual(rt["symbols"]["475050"]["core_ratio"], {"value": 0.25, "base": 0.19})
        self.assertEqual([s["code"] for s in rt["added_symbols"]], ["069500"])

        # settings_log에 FILE_ERROR가 없고 QUEUED/APPLIED/SAVED만 기록됨
        rows = r.store.con.execute("SELECT code, field, state FROM settings_log ORDER BY id").fetchall()
        self.assertFalse(any(st == "FILE_ERROR" for _, _, st in rows))
        self.assertIn(("475050", "seed", "QUEUED"), rows)
        self.assertIn(("069500", "add", "SAVED"), rows)

    def test_mocked_eacces_and_erofs_and_permission_error_fallback(self):
        orig_write = C._atomic_write
        orig_sha = _sha256(self.cfg_path)

        for err_factory in (
            lambda: PermissionError(errno.EACCES, "Permission denied"),
            lambda: OSError(errno.EACCES, "EACCES"),
            lambda: OSError(errno.EPERM, "EPERM"),
            lambda: OSError(errno.EROFS, "Read-only file system"),
        ):
            with self.subTest(err=repr(err_factory())):
                if os.path.exists(self.rt_path):
                    os.unlink(self.rt_path)

                def guarded_write(path, raw):
                    if os.path.abspath(path) == os.path.abspath(self.cfg_path):
                        raise err_factory()
                    return orig_write(path, raw)

                with patch.object(C, "_atomic_write", side_effect=guarded_write):
                    old = C.write_symbol_value(self.cfg_path, "475050", "seed", 1_700_000,
                                               runtime_path=self.rt_path)
                    self.assertEqual(old, 1_000_000)
                    C.add_symbol(self.cfg_path, {
                        "code": "069500", "seed": 1_000_000, "core_ratio": 0.19,
                        "market": "KOSPI", "etf": True, "enabled": True,
                    }, runtime_path=self.rt_path)

                self.assertEqual(_sha256(self.cfg_path), orig_sha)
                cfg = C.load(self.cfg_path)
                by_code = {s["code"]: s for s in cfg["symbols"]}
                self.assertEqual(by_code["475050"]["seed"], 1_700_000)
                self.assertEqual(by_code["069500"]["seed"], 1_000_000)

    def test_non_readonly_oserror_is_not_swallowed(self):
        orig_write = C._atomic_write

        def fail_enospc(path, raw):
            if os.path.abspath(path) == os.path.abspath(self.cfg_path):
                raise OSError(errno.ENOSPC, "No space left on device")
            return orig_write(path, raw)

        with patch.object(C, "_atomic_write", side_effect=fail_enospc):
            with self.assertRaises(OSError) as ctx:
                C.write_symbol_value(self.cfg_path, "475050", "seed", 1_500_000,
                                     runtime_path=self.rt_path)
            self.assertEqual(ctx.exception.errno, errno.ENOSPC)
        self.assertFalse(os.path.exists(self.rt_path))

    @unittest.skipIf(os.geteuid() == 0, "chmod 0555/0440은 root(euid=0) 쓰기를 막지 않음")
    def test_both_config_and_runtime_dir_readonly_logs_file_error(self):
        self.make_readonly_etc()
        r, tg, _ = self.start_runner(mode="dryrun")
        # var_dir를 읽기 전용으로 막아 runtime.json 쓰기까지 실패시킴 (DB 로그는 이전 테스트용 제외하고 메시지/상태 확인)
        with patch.object(C, "_atomic_write", side_effect=PermissionError(errno.EACCES, "denied")):
            msg = r.request("475050", "seed", 1_500_000, "telegram:%d" % USER, "test")
        self.assertIn("설정 파일에 쓰지 못해 바꾸지 않았습니다", msg)
        self.assertEqual(r.traders["475050"].e.c.seed, 1_000_000)
        self.assertEqual(r.specs["475050"]["seed"], 1_000_000)
        self.assertFalse(os.path.exists(self.rt_path))
        rows = r.store.con.execute("SELECT state FROM settings_log ORDER BY id").fetchall()
        self.assertEqual(rows, [("FILE_ERROR",)])


class RestartAndPrecedenceTests(RuntimeConfigBase):
    @unittest.skipIf(os.geteuid() == 0, "chmod 0555/0440은 root(euid=0) 쓰기를 막지 않음")
    def test_restart_preserves_runtime_overrides_and_added_symbol_and_edits(self):
        self.make_readonly_etc()
        r1, tg1, _ = self.start_runner(mode="dryrun")
        self.tg_press(r1, tg1, "ask:seed")
        self.tg_msg(r1, tg1, "1,500,000")
        self.tg_press(r1, tg1, self.confirm_cb(tg1))
        self.tg_press(r1, tg1, "ask:core_ratio")
        self.tg_msg(r1, tg1, "25")
        self.tg_press(r1, tg1, self.confirm_cb(tg1))
        self.tg_press(r1, tg1, "add")
        self.tg_msg(r1, tg1, "069500 1000000 ETF KOSPI")
        self.tg_press(r1, tg1, self.confirm_cb(tg1))
        r1.store.close()

        # 새 프로세스/새 Config 로드 시뮬레이션 (재시작 1회차)
        r2, tg2, _ = self.start_runner(mode="dryrun")
        self.assertEqual(r2.traders["475050"].e.c.seed, 1_500_000)
        self.assertAlmostEqual(r2.traders["475050"].e.c.ratio, 0.25)
        self.assertIn("069500", r2.traders)
        self.assertEqual(r2.traders["069500"].e.c.seed, 1_000_000)

        # 추가된 종목(069500)의 시드 변경도 읽기 전용 etc 환경에서 runtime.json에 반영되고 재시작 후 유지됨
        res = r2.request("069500", "seed", 2_000_000, "telegram:%d" % USER, "added-seed")
        self.assertIn("설정 완료", res)
        self.assertEqual(r2.traders["069500"].e.c.seed, 2_000_000)
        r2.store.close()

        # 재시작 2회차
        r3, _, _ = self.start_runner(mode="dryrun")
        self.assertEqual(r3.traders["475050"].e.c.seed, 1_500_000)
        self.assertAlmostEqual(r3.traders["475050"].e.c.ratio, 0.25)
        self.assertEqual(r3.traders["069500"].e.c.seed, 2_000_000)

    @unittest.skipIf(os.geteuid() == 0, "chmod 0555/0440은 root(euid=0) 쓰기를 막지 않음")
    def test_pending_order_defers_apply_then_persists_across_restart(self):
        self.make_readonly_etc()
        r1, tg1, _ = self.start_runner(mode="dryrun")
        t1 = r1.traders["475050"]
        t1.e.pending = ("B", 8000, 13, "ENTRY", 0.0)
        r1.save("475050")

        self.tg_press(r1, tg1, "ask:seed")
        self.tg_msg(r1, tg1, "1,800,000")
        self.tg_press(r1, tg1, self.confirm_cb(tg1))
        self.assertIn("미체결 주문이 있어", tg1.last()["text"])
        self.assertEqual(t1.e.c.seed, 1_000_000)  # 미체결 중에는 미반영
        r1.store.close()

        # 재시작 시 미체결 정리 후 runtime.json 값이 적용되는지 확인
        r2, _, _ = self.start_runner(mode="dryrun")
        t2 = r2.traders["475050"]
        self.assertEqual(t2.e.c.seed, 1_000_000)  # pending이 남아있으면 여전히 대기
        t2.e.pending = None
        self.assertTrue(r2.apply_queued("475050"))
        self.assertEqual(t2.e.c.seed, 1_800_000)

    def test_admin_manual_config_edit_takes_precedence_over_stale_runtime_override(self):
        # 1) 읽기 전용 상황에서 runtime.json에 seed=1,500,000 (base=1,000,000) 기록
        orig_write = C._atomic_write

        def ro_cfg_write(path, raw):
            if os.path.abspath(path) == os.path.abspath(self.cfg_path):
                raise PermissionError(errno.EACCES, "denied")
            return orig_write(path, raw)

        with patch.object(C, "_atomic_write", side_effect=ro_cfg_write):
            C.write_symbol_value(self.cfg_path, "475050", "seed", 1_500_000, runtime_path=self.rt_path)

        # config.json 변경 전에는 runtime.json(1,500,000) 우선
        self.assertEqual(C.load(self.cfg_path)["symbols"][0]["seed"], 1_500_000)

        # 2) 관리자가 config.json을 수동으로 2,000,000으로 편집한 경우 관리자 값 우선
        with open(self.cfg_path, encoding="utf-8") as f:
            raw = json.load(f)
        raw["symbols"][0]["seed"] = 2_000_000
        orig_write(self.cfg_path, raw)

        cfg = C.load(self.cfg_path)
        self.assertEqual(cfg["symbols"][0]["seed"], 2_000_000)

    def test_runtime_dir_created_when_missing_on_fallback(self):
        nested_var = os.path.join(self.td.name, "missing_parent", "sub")
        nested_cfg = _write_split_cfg(
            os.path.join(self.td.name, "ro_etc"), nested_var, mode="dryrun",
        )
        # nested_var를 일부러 삭제해 _ensure_parent가 생성하는지 확인
        os.rmdir(nested_var)
        orig_write = C._atomic_write

        def ro_cfg(path, raw):
            if os.path.abspath(path) == os.path.abspath(nested_cfg):
                raise PermissionError(errno.EACCES, "denied")
            return orig_write(path, raw)

        nested_rt = os.path.join(nested_var, "v29live.db.runtime.json")
        with patch.object(C, "_atomic_write", side_effect=ro_cfg):
            C.write_symbol_value(nested_cfg, "475050", "seed", 1_600_000, runtime_path=nested_rt)
        self.assertTrue(os.path.exists(nested_rt))
        self.assertEqual(C.load(nested_cfg)["symbols"][0]["seed"], 1_600_000)


class WritableConfigCompatibilityTests(RuntimeConfigBase):
    def test_writable_config_writes_directly_and_creates_no_runtime_file(self):
        r, tg, _ = self.start_runner(mode="dryrun")
        self.tg_press(r, tg, "ask:seed")
        self.tg_msg(r, tg, "2,000,000")
        self.tg_press(r, tg, self.confirm_cb(tg))
        self.tg_press(r, tg, "add")
        self.tg_msg(r, tg, "069500 1000000 ETF KOSPI")
        self.tg_press(r, tg, self.confirm_cb(tg))

        self.assertFalse(os.path.exists(self.rt_path))
        with open(self.cfg_path, encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(raw["symbols"][0]["seed"], 2_000_000)
        self.assertEqual([s["code"] for s in raw["symbols"]], ["475050", "069500"])

    def test_writable_write_prunes_and_unlinks_stale_runtime_file(self):
        # 시드 + 코어비율 2개 오버라이드가 runtime.json에 있을 때
        with open(self.rt_path, "w", encoding="utf-8") as f:
            json.dump({
                "symbols": {
                    "475050": {
                        "seed": {"value": 1_500_000, "base": 1_000_000},
                        "core_ratio": {"value": 0.25, "base": 0.19},
                    }
                },
                "added_symbols": [],
            }, f)

        # seed만 쓰기 가능한 config.json에 쓰면 seed 오버라이드만 제거되고 core_ratio는 유지
        old_seed = C.write_symbol_value(self.cfg_path, "475050", "seed", 2_000_000)
        self.assertEqual(old_seed, 1_500_000)
        self.assertTrue(os.path.exists(self.rt_path))
        with open(self.rt_path, encoding="utf-8") as f:
            rt = json.load(f)
        self.assertNotIn("seed", rt["symbols"]["475050"])
        self.assertIn("core_ratio", rt["symbols"]["475050"])

        # 마지막 남은 core_ratio도 쓰기 가능한 config.json에 쓰면 runtime.json이 삭제됨
        old_ratio = C.write_symbol_value(self.cfg_path, "475050", "core_ratio", 0.30)
        self.assertAlmostEqual(old_ratio, 0.25)
        self.assertFalse(os.path.exists(self.rt_path))

        cfg = C.load(self.cfg_path)
        self.assertEqual(cfg["symbols"][0]["seed"], 2_000_000)
        self.assertAlmostEqual(cfg["symbols"][0]["core_ratio"], 0.30)


class DefensiveLoadAndCheckTests(RuntimeConfigBase):
    def _run_check(self):
        buf = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            rc = cli_main.main(["--config", self.cfg_path, "--check"])
        return rc, buf.getvalue(), err.getvalue()

    def test_missing_runtime_json_and_check_readonly_creates_nothing(self):
        if os.geteuid() != 0:
            self.make_readonly_etc()
        rc, out, err = self._run_check()
        self.assertEqual(rc, 0, err)
        self.assertIn("475050 seed=1,000,000 core_ratio=19.00%", out)
        self.assertFalse(os.path.exists(self.rt_path))
        self.assertFalse(os.path.exists(os.path.join(self.var_dir, "v29live.db")))

    @unittest.skipIf(os.geteuid() == 0, "chmod 0555/0440은 root(euid=0) 쓰기를 막지 않음")
    def test_check_reflects_runtime_overrides_and_added_symbols_readonly(self):
        self.make_readonly_etc()
        r, tg, _ = self.start_runner(mode="dryrun")
        self.tg_press(r, tg, "ask:seed")
        self.tg_msg(r, tg, "1,500,000")
        self.tg_press(r, tg, self.confirm_cb(tg))
        self.tg_press(r, tg, "add")
        self.tg_msg(r, tg, "069500 1000000 ETF KOSPI")
        self.tg_press(r, tg, self.confirm_cb(tg))
        r.store.close()

        rt_sha_before = _sha256(self.rt_path)
        cfg_sha_before = _sha256(self.cfg_path)
        rc, out, err = self._run_check()
        self.assertEqual(rc, 0, err)
        self.assertIn("475050 seed=1,500,000", out)
        self.assertIn("069500 seed=1,000,000", out)
        self.assertEqual(_sha256(self.rt_path), rt_sha_before)
        self.assertEqual(_sha256(self.cfg_path), cfg_sha_before)

    def test_corrupted_or_malformed_runtime_json_raises_config_error_and_check_exits_2(self):
        bad_payloads = [
            "",
            "{corrupt json",
            "[]",
            "123",
            json.dumps({"symbols": ["475050"]}),
            json.dumps({"added_symbols": {"069500": {}}}),
            json.dumps({"added_symbols": ["069500"]}),
            json.dumps({"symbols": {"475050": {"seed": {"value": 100, "base": 1_000_000}}}}),
            json.dumps({"symbols": {"475050": {"seed": {"value": "abc", "base": 1_000_000}}}}),
            json.dumps({"symbols": {"475050": {"core_ratio": {"value": 0.99, "base": 0.19}}}}),
        ]
        for idx, body in enumerate(bad_payloads):
            with self.subTest(case=idx, body=body):
                with open(self.rt_path, "w", encoding="utf-8") as f:
                    f.write(body)
                with self.assertRaises(C.ConfigError):
                    C.load(self.cfg_path)
                rc, _, err = self._run_check()
                self.assertEqual(rc, 2)
                self.assertIn("설정 오류", err)

    def test_empty_wrong_type_runtime_containers_do_not_crash_load(self):
        # 현재 _load_runtime은 falsy 빈 컨테이너([] / {})를 `or {}` / `or []`로 빈 기본값 처리한다.
        for obj in ({"symbols": []}, {"added_symbols": {}}):
            with self.subTest(obj=obj):
                with open(self.rt_path, "w", encoding="utf-8") as f:
                    json.dump(obj, f)
                cfg = C.load(self.cfg_path)
                self.assertEqual(cfg["symbols"][0]["seed"], 1_000_000)

    def test_duplicate_added_symbol_in_runtime_is_rejected(self):
        if os.geteuid() != 0:
            self.make_readonly_etc()
        r, tg, _ = self.start_runner(mode="dryrun")
        self.tg_press(r, tg, "add")
        self.tg_msg(r, tg, "069500 1000000 ETF KOSPI")
        self.tg_press(r, tg, self.confirm_cb(tg))
        self.assertIn("종목 추가 저장", tg.last()["text"])

        # 같은 종목 재추가 시 Runner 및 C.add_symbol 모두 거부
        self.tg_press(r, tg, "add")
        self.tg_msg(r, tg, "069500 1000000 ETF KOSPI")
        self.assertIn("이미 설정에 있음", tg.last()["text"])

        with self.assertRaises(C.ConfigError):
            C.add_symbol(self.cfg_path, {
                "code": "069500", "seed": 1_000_000, "core_ratio": 0.19,
                "market": "KOSPI", "etf": True, "enabled": True,
            }, runtime_path=self.rt_path)

    def test_corrupted_runtime_json_during_runner_request_logs_file_error_without_crash(self):
        r, _, _ = self.start_runner(mode="dryrun")
        with open(self.rt_path, "w", encoding="utf-8") as f:
            f.write("{corrupt")
        msg = r.request("475050", "seed", 1_500_000, "telegram:%d" % USER, "corrupt")
        self.assertIn("설정 파일에 쓰지 못해 바꾸지 않았습니다", msg)
        self.assertEqual(r.traders["475050"].e.c.seed, 1_000_000)

    def test_partial_keys_and_defensive_runtime_formats(self):
        # 1) 빈 객체 / null 키
        for obj in ({}, {"symbols": None, "added_symbols": None}, {"symbols": {}}):
            with open(self.rt_path, "w", encoding="utf-8") as f:
                json.dump(obj, f)
            cfg = C.load(self.cfg_path)
            self.assertEqual(cfg["symbols"][0]["seed"], 1_000_000)

        # 2) added_symbols 키 없이 symbols만, base 없이 value만, 알 수 없는 필드/종목, 스칼라 형식, value 누락
        with open(self.rt_path, "w", encoding="utf-8") as f:
            json.dump({
                "symbols": {
                    "475050": {
                        "seed": {"value": 1_400_000},
                        "core_ratio": 0.22,
                        "unknown_field": 123,
                    },
                    "999999": {"seed": {"value": 2_000_000}},
                    "475050_bad_type": "ignore",
                }
            }, f)
        cfg = C.load(self.cfg_path)
        self.assertEqual(cfg["symbols"][0]["seed"], 1_400_000)
        self.assertAlmostEqual(cfg["symbols"][0]["core_ratio"], 0.22)

        # 3) value 키가 빠진 dict 엔트리는 무시됨
        with open(self.rt_path, "w", encoding="utf-8") as f:
            json.dump({"symbols": {"475050": {"seed": {"base": 1_000_000}}}}, f)
        cfg = C.load(self.cfg_path)
        self.assertEqual(cfg["symbols"][0]["seed"], 1_000_000)

        # 4) symbols 키 없이 added_symbols만 있는 경우 + exclude_symbols에 포함된 항목은 무시됨
        with open(self.cfg_path, encoding="utf-8") as f:
            raw = json.load(f)
        raw["exclude_symbols"] = ["114800"]
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False, indent=2)
        with open(self.rt_path, "w", encoding="utf-8") as f:
            json.dump({
                "added_symbols": [
                    {"code": "069500", "seed": 1_200_000, "core_ratio": 0.19,
                     "market": "KOSPI", "etf": True, "enabled": True},
                    {"code": "114800", "seed": 1_200_000, "core_ratio": 0.19,
                     "market": "KOSPI", "etf": True, "enabled": True},
                ]
            }, f)
        cfg = C.load(self.cfg_path)
        self.assertEqual([s["code"] for s in cfg["symbols"]], ["475050", "069500"])

    def test_validation_failure_does_not_write_runtime_or_config(self):
        orig_sha = _sha256(self.cfg_path)
        if os.geteuid() != 0:
            self.make_readonly_etc()
        with self.assertRaises(C.ConfigError):
            C.write_symbol_value(self.cfg_path, "475050", "seed", 100, runtime_path=self.rt_path)
        with self.assertRaises(C.ConfigError):
            C.write_symbol_value(self.cfg_path, "475050", "core_ratio", 0.99, runtime_path=self.rt_path)
        self.assertEqual(_sha256(self.cfg_path), orig_sha)
        self.assertFalse(os.path.exists(self.rt_path))


if __name__ == "__main__":
    unittest.main()
