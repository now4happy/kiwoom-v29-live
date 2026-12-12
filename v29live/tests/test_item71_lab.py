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
                patch.object(self.lab.tempfile, "gettempdir", return_value=os.path.join(tmp, "none")), \
                patch.object(self.lab, "CRASH_DIR", os.path.join(tmp, "nocrash")):
            rep = self.lab.cleanup(quiet=True)
        self.assertTrue(os.path.exists(keep))
        self.assertFalse(os.path.exists(drop))
        self.assertTrue(rep["clean"])
        self.assertTrue(calls)

    def test_alert_slice_is_the_only_extra_unit_allowed(self):
        self.assertEqual(self.lab.ALERT_SLICE, "app-v29\\x2ditem71\\x2dtest\\x2dalert.slice")
        self.lab.assert_test_unit(self.lab.ALERT_SLICE)
        with patch.object(self.lab.subprocess, "run") as run:
            for name in ("app.slice", "user.slice", "app-claude\\x2drc.slice", "kiwoom.slice"):
                with self.assertRaises(SystemExit):
                    self.lab.sctl("stop", name)
            run.assert_not_called()

    def test_crash_report_cleanup_only_matches_lab_processes(self):
        tmp = self.make()["lab"]
        crash = os.path.join(tmp, "crash")
        os.makedirs(crash)
        mine = os.path.join(crash, "_usr_bin_python3.10.1.crash")
        other = os.path.join(crash, "_usr_bin_python3.10.2.crash")
        with open(mine, "w") as f:
            f.write("ProblemType: Crash\nProcCmdline: /usr/bin/python3 -m v29live.watchdog --config "
                    "/tmp/v29-item71-test-lab-abc/config.json\nSignal: 6\n")
        with open(other, "w") as f:
            f.write("ProblemType: Crash\nProcCmdline: /usr/bin/python3 -m v29live.watchdog --config "
                    "/etc/kiwoom-v29-live/config.json\nSignal: 6\n")
        with patch.object(self.lab, "CRASH_DIR", crash):
            self.assertEqual(self.lab.lab_crash_reports(), [mine])
        with patch.object(self.lab, "CRASH_DIR", crash), patch.object(self.lab.os, "getuid", return_value=-5):
            self.assertEqual(self.lab.lab_crash_reports(), [])  # 남의 uid 소유는 건드리지 않음

    def test_lab_watchdog_unit_alerts_on_abnormal_stop(self):
        units = self.lab.render_units(self.make())
        wd = units["v29-item71-test-watchdog.service"]
        self.assertRegex(wd, r"(?m)^ExecStopPost=-\S+ -X utf8 -m v29live.watchdog --config \S+ --notify-unit-stop %n$")


SYSTEMD_DIR = os.path.join(HERE, "systemd")


class TestUnitStopAlert(unittest.TestCase):
    """item 71 실측 결과: Restart= 자동 재시작에서는 OnFailure 가 안 불린다 → ExecStopPost 로 감시견 중단을 알린다."""

    def test_unit_stop_event_decision(self):
        from v29live.watchdog import unit_stop_event
        self.assertIsNone(unit_stop_event("u.service", {"SERVICE_RESULT": "success", "EXIT_CODE": "exited"}))
        for res in ("watchdog", "signal", "exit-code", "core-dump", "timeout"):
            msg = unit_stop_event("u.service", {"SERVICE_RESULT": res, "EXIT_CODE": "killed", "EXIT_STATUS": "9"})
            self.assertIn("result=%s" % res, msg)
            self.assertIn("u.service", msg)
        self.assertIn("result=unknown", unit_stop_event("u.service", {}))  # systemd 밖: 판정 불가 → 알림

    def test_production_watchdog_unit_has_stoppost_alert(self):
        with open(os.path.join(SYSTEMD_DIR, "kiwoom-v29-live-watchdog.service"), encoding="utf-8") as f:
            lines = [ln.strip() for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
        post = [ln for ln in lines if ln.startswith("ExecStopPost=")]
        self.assertEqual(len(post), 1)
        self.assertTrue(post[0].startswith("ExecStopPost=-"), "알림 실패가 유닛 결과를 바꾸지 않게 '-'")
        self.assertIn("-m v29live.watchdog --config /etc/kiwoom-v29-live/config.json --notify-unit-stop %n", post[0])
        self.assertIn("Restart=always", lines)

    def test_notify_unit_stop_cli(self):
        from v29live.tests import helpers as H
        from v29live.tests import test_independent_monitoring as M
        from v29live.watchdog import main as wd_main
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        wh = M.LoopbackWebhook()
        self.addCleanup(wh.close)
        p = H.write_cfg(tmp.name, mode="mock", risk={"daily_loss_limit_pct": 100.0, "alert_fallback_webhook": wh.url})
        unit = "kiwoom-v29-live-watchdog.service"
        with patch.dict(os.environ, {"SERVICE_RESULT": "success", "EXIT_CODE": "exited", "EXIT_STATUS": "0"}):
            self.assertEqual(wd_main(["--config", p, "--notify-unit-stop", unit]), 0)
        self.assertEqual(wh.snapshot(), [], "정상 stop 은 알리지 않음")
        with patch.dict(os.environ, {"SERVICE_RESULT": "watchdog", "EXIT_CODE": "dumped", "EXIT_STATUS": "ABRT"}):
            self.assertEqual(wd_main(["--config", p, "--notify-unit-stop", unit]), 0)
        msgs = [pl["msg"] for _, pl in wh.snapshot()]
        self.assertEqual(len(msgs), 1)
        self.assertIn("UNIT_STOPPED_ABNORMAL", msgs[0])
        self.assertIn("result=watchdog", msgs[0])


if __name__ == "__main__":
    unittest.main()
