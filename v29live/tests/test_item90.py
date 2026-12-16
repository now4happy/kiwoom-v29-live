"""Exercise the manual control panel with an isolated dryrun ledger."""
import unittest
from unittest.mock import patch

from . import helpers as H


class ManualPauseTests(unittest.TestCase):
    def test_dryrun_panel_pause_resume(self):
        with H.tmpdir() as directory:
            runner, _, _ = H.make(directory, {}, mode="dryrun")
            try:
                runner.start()
                self.assertIsNone(runner.broker)
                with patch.object(runner.tg, "send"):
                    self.assertIsNone(runner.block_reason("475050", True))
                    runner.tg.on_button("off", "test", 1, 1)
                    self.assertTrue(runner.store.get("paused"))
                    self.assertIn("멈춤", runner.block_reason("475050", True))
                    runner.tg.on_button("on", "test", 1, 2)
                    self.assertIsNone(runner.store.get("paused"))
                    self.assertIsNone(runner.block_reason("475050", True))
            finally:
                runner.stop()
                runner.store.close()
