"""Item 71 할 일 1: 격리 실측 도구(v29live/systemd_lab/lab.py)의 안전장치 시험. systemd 를 호출하지 않는다."""
import importlib.util
import json
import os
import re
import shutil
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAB_PY = os.path.join(HERE, "systemd_lab", "lab.py")


def load_lab():
    spec = importlib.util.spec_from_file_location("v29_item71_lab", LAB_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestLabSafety(unittest.TestCase):
    def setUp(self):
        self.lab = load_lab()

    def make(self):
        meta = self.lab.make_lab()
        self.addCleanup(shutil.rmtree, meta["lab"], True)
        return meta

    def test_lab_is_isolated_and_units_render(self):
        meta = self.make()
        self.assertTrue(os.path.basename(meta["lab"]).startswith("v29-item71-test-lab-"))
        units = self.lab.render_units(meta)
        self.assertEqual(sorted(units), sorted([
            "v29-item71-test-alert@.service", "v29-item71-test-failer.service",
            "v29-item71-test-trader.service", "v29-item71-test-watchdog.service",
            "v29-item71-test-webhook.service"]))
        for name, full in units.items():
            self.assertTrue(name.startswith("v29-item71-test-"))
            text = "\n".join(ln for ln in full.splitlines() if not ln.lstrip().startswith("#"))
            self.assertIsNone(re.search(r"@[A-Z]+@", text), name)
            # 실전 유닛·설정·키를 가리키지 않는다
            for bad in ("/etc/kiwoom-v29-live", "/var/lib/kiwoom-v29-live", "KIWOOM_APPKEY", "kiwoom-v29-live.service",
                        "kiwoom-v29-live-watchdog.service", "kiwoom-v29-live-alert@"):
                self.assertNotIn(bad, text, name)
            for m in re.findall(r"(?:OnFailure|Requires|Wants|BindsTo|After)=(\S+)", text):
                self.assertTrue(m.startswith("v29-item71-test-"), (name, m))
        wd = units["v29-item71-test-watchdog.service"]
        for k in ("Type=notify", "WatchdogSec=", "OnFailure=v29-item71-test-alert@%n.service", "Restart=always"):
            self.assertIn(k, wd)
        self.assertNotIn("v29live --config", units["v29-item71-test-trader.service"])  # 실제 매매 진입점 아님
        with open(meta["config"], encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertNotEqual(cfg["mode"], "real")
        self.assertTrue(cfg["risk"]["alert_fallback_webhook"].startswith("http://127.0.0.1:"))
        self.assertEqual(cfg["telegram"]["token"], "")

    def test_validate_rejects_production_like_or_external_settings(self):
        meta = self.make()
        with open(meta["config"], encoding="utf-8") as f:
            cfg = json.load(f)
        for mutate in (
            lambda c: c.update(db_path="/var/lib/kiwoom-v29-live/v29live.db"),
            lambda c: c["risk"].update(alert_fallback_webhook="https://example.invalid/hook"),
            lambda c: c["telegram"].update(token="X", chat_id="1"),
            lambda c: c["kiwoom"].update(appkey_file="/etc/kiwoom-v29-live/appkey.txt"),
        ):
            bad = json.loads(json.dumps(cfg))
            mutate(bad)
            with open(meta["config"], "w", encoding="utf-8") as f:
                json.dump(bad, f)
            with self.assertRaises(SystemExit):
                self.lab.validate_lab(meta)

    def test_systemctl_wrapper_refuses_non_test_units(self):
        with patch.object(self.lab.subprocess, "run") as run:
            for name in ("kiwoom-v29-live.service", "kiwoom-v29-live-watchdog.service", "claude-rc.service"):
                with self.assertRaises(SystemExit):
                    self.lab.sctl("stop", name)
            run.assert_not_called()

    def test_run_requires_explicit_confirm(self):
        with patch.object(self.lab, "cmd_check") as chk:
            with self.assertRaises(SystemExit):
                self.lab.main(["run"])
            chk.assert_not_called()

    def test_cleanup_only_touches_prefixed_files(self):
        tmp = self.make()["lab"]
        unit_dir = os.path.join(tmp, "units")
        os.makedirs(unit_dir)
        keep = os.path.join(unit_dir, "claude-rc.service")
        drop = os.path.join(unit_dir, "v29-item71-test-trader.service")
        for p in (keep, drop):
            open(p, "w").close()
        calls = []

        def fake_sctl(*args, **kw):
            calls.append(args)
            for a in args:
                if a.endswith(".service"):
                    self.lab.assert_test_unit(a)

            class R:
                returncode = 0
                stdout = ""
                stderr = ""
            return R()

        with patch.object(self.lab, "user_unit_dir", return_value=unit_dir), \
                patch.object(self.lab, "sctl", side_effect=fake_sctl), \
                patch.object(self.lab, "daemon_reload"), \
                patch.object(self.lab.tempfile, "gettempdir", return_value=os.path.join(tmp, "none")):
            rep = self.lab.cleanup(quiet=True)
        self.assertTrue(os.path.exists(keep))
        self.assertFalse(os.path.exists(drop))
        self.assertTrue(rep["clean"])
        self.assertTrue(calls)


if __name__ == "__main__":
    unittest.main()
