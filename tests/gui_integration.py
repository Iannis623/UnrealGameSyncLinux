"""Run explicitly with QT_QPA_PLATFORM=offscreen. Fixtures never touch production workspaces."""
import os
from pathlib import Path
import shlex
import sys
import tempfile
import time
import unittest

from PySide6.QtWidgets import QApplication
from unrealgamesynclinux.app import Window, apply_theme
from unrealgamesynclinux.core import Profile, save_profiles


APP = QApplication.instance() or QApplication([])


class GuiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ugs gui ")
        self.folder = Path(self.temp.name)
        self.store = self.folder / "profiles.json"
        fixture = Path(__file__).with_name("fake_cli.py").resolve()
        launcher = shlex.join([sys.executable, str(fixture)])
        self.profile = Profile(name="Example · Main", directory=str(self.folder), ugs=launcher, p4=launcher, scope="//example/Main/...", client="test-linux")
        save_profiles(self.store, [self.profile], self.profile.id)
        self.window = Window(self.store)
        self.window.show()
        APP.processEvents()

    def tearDown(self):
        if self.window.job:
            self.window.cancel_job()
            self.wait_job()
        self.window.close()
        APP.processEvents()
        self.temp.cleanup()

    def wait_job(self):
        end = time.monotonic() + 8
        while self.window.job and time.monotonic() < end:
            APP.processEvents()
            time.sleep(.01)
        self.assertIsNone(self.window.job)

    def test_refresh_filter_selection_and_real_subprocess_args(self):
        self.window.refresh_changes()
        self.assertFalse(self.window.profile_list.isEnabled())
        self.wait_job()
        self.assertEqual(self.window.table.rowCount(), 3)
        self.window.table.selectRow(0)
        self.assertEqual(self.window.selected_change(), "18429")
        self.assertTrue(self.window.sync_selected_button.isEnabled())
        self.window.search.setText("alex")
        self.assertTrue(self.window.table.isRowHidden(0))
        self.assertFalse(self.window.sync_selected_button.isEnabled())
        self.window.search.clear()
        self.window.table.selectRow(1)
        self.window.run_ugs("sync {change}", "test sync", confirm=False)
        self.wait_job()
        self.assertIn('"argv": ["sync", "18421"]', self.window.log.toPlainText())
        self.assertIn('"client": "test-linux"', self.window.log.toPlainText())
        self.assertIn("Completed", self.window.state.text())

    def test_failed_refresh_retires_previous_snapshot(self):
        self.window.refresh_changes()
        self.wait_job()
        os.environ["UGS_FAKE_FAIL"] = "1"
        try:
            self.window.refresh_changes()
            self.wait_job()
        finally:
            del os.environ["UGS_FAKE_FAIL"]
        self.assertEqual(self.window.table.rowCount(), 0)
        self.assertFalse(self.window.sync_selected_button.isEnabled())
        self.assertIn("Failed", self.window.state.text())

    def test_cancel_job_restores_controls(self):
        self.window.run_ugs("slow", "test cancellation")
        self.assertFalse(self.window.run_button.isEnabled())
        self.window.cancel_job()
        self.wait_job()
        self.assertTrue(self.window.run_button.isEnabled())
        self.assertIn("Cancelled", self.window.state.text())

    def test_empty_window_and_profile_editor(self):
        from unrealgamesynclinux.app import ProfileDialog
        dialog = ProfileDialog(self.profile, self.window)
        self.assertEqual(dialog.value().id, self.profile.id)
        self.assertEqual(dialog.value().scope, self.profile.scope)
        dialog.close()
        empty = Window(self.folder / "new.json")
        self.assertFalse(empty.refresh_button.isEnabled())
        self.assertTrue(empty.add_button.isEnabled())
        empty.close()


if __name__ == "__main__":
    apply_theme(APP)
    unittest.main()
