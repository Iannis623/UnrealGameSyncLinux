import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog

from unrealgamesynclinux.discovery import PerforceBrowser


APP = QApplication.instance() or QApplication([])


class PerforceBrowserTests(unittest.TestCase):
    def test_streams_load_on_open_and_support_search_and_keyboard_selection(self):
        picker = PerforceBrowser("ssl:example.test:1666", "tester", mode="streams", current="//Game/Main", fixed_connection=True)
        self.addCleanup(picker.close)
        with patch.object(picker.backend, "request") as request:
            picker.show()
            APP.processEvents()
            request.assert_called_once()
            self.assertEqual(request.call_args.args, ("discover",))
            self.assertEqual(request.call_args.kwargs["kind"], "streams")
            request.call_args.kwargs["on_result"]({"items": [
                {"name": "//Game/Dev", "description": "Development Branch", "type": "Development"},
                {"name": "//Game/Main", "description": "Main Branch", "type": "Mainline"},
            ]})
        self.assertTrue(picker.server.isReadOnly())
        self.assertEqual(picker.selected_item().text(), "//Game/Main")
        picker.filter.setText("BRANCH dev")
        self.assertEqual(picker.selected_item().text(), "//Game/Dev")
        picker.filter.setText("no match")
        self.assertFalse(picker.open_button.isEnabled())
        picker.choose()
        self.assertIsNone(picker.chosen)
        picker.filter.setText("dev")
        picker.filter.returnPressed.emit()
        self.assertEqual(picker.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(picker.chosen["name"], "//Game/Dev")

    def test_workspace_selection_can_browse_or_return_the_workspace(self):
        workspace = {"name": "fixture", "root": "/work/fixture", "stream": "//Game/Main"}
        picker = PerforceBrowser()
        self.addCleanup(picker.close)
        picker.loaded({"items": [workspace]})
        with patch.object(picker.backend, "request") as request:
            picker.choose()
            self.assertEqual(request.call_args.kwargs["kind"], "projects")
            self.assertEqual(request.call_args.kwargs["client"], "fixture")
            request.call_args.kwargs["on_result"]({"items": [{"name": "//fixture/Game/Game.uproject"}]})
        picker.choose()
        self.assertEqual(picker.chosen["name"], "//fixture/Game/Game.uproject")
        self.assertEqual(picker.chosen["root"], "/work/fixture")

        workspace_picker = PerforceBrowser(select_client=True)
        self.addCleanup(workspace_picker.close)
        workspace_picker.loaded({"items": [workspace]})
        workspace_picker.choose()
        self.assertEqual(workspace_picker.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(workspace_picker.chosen["client"], "fixture")

    def test_connection_edits_invalidate_old_results(self):
        picker = PerforceBrowser(mode="streams")
        self.addCleanup(picker.close)
        picker.loaded({"items": [{"name": "//Game/Main"}]})
        self.assertTrue(picker.open_button.isEnabled())
        picker.server.textEdited.emit("another.example.test")
        self.assertFalse(picker.open_button.isEnabled())
        self.assertEqual(picker.table.rowCount(), 0)

    def test_stream_discovery_retries_after_sign_in(self):
        picker = PerforceBrowser(mode="streams")
        self.addCleanup(picker.close)
        auth = {"type": "PerforceLoginRequiredException", "message": "Sign in to Perforce to continue.",
                "server": "ssl:example.test:1666", "user": "fixture"}
        with (
            patch.object(picker.backend, "request") as request,
            patch("unrealgamesynclinux.discovery.perforce_password", return_value="dummy-password") as password,
        ):
            picker.show()
            APP.processEvents()
            request.call_args.kwargs["on_error"](auth)
            APP.processEvents()
            password.assert_called_once_with(picker, auth["server"], auth["user"])
            self.assertEqual(request.call_args.args, ("p4Login",))
            self.assertEqual(request.call_args.kwargs["server"], auth["server"])
            request.call_args.kwargs["on_result"]({})
            self.assertEqual(request.call_args.args, ("discover",))
            self.assertEqual(request.call_args.kwargs["kind"], "streams")
            request.call_args.kwargs["on_result"]({"items": [{"name": "//Game/Main"}]})
            self.assertEqual(picker.selected_item().text(), "//Game/Main")
