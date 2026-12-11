import os
import json
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from html import escape
from pathlib import Path
import re
import tempfile
import unittest
from datetime import datetime
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QEventLoop, QPoint, QProcess, QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFontMetrics, QIcon, QPalette, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QMessageBox
from unrealgamesynclinux import APP_ICON, APP_NAME, __version__
from unrealgamesynclinux.badges import BADGES_ROLE, COLORS, DIM_BADGES_ROLE
from unrealgamesynclinux.desktop import HISTORY_PAGE_SIZE, INITIAL_HISTORY_LIMIT, DesktopWindow, change_visible, expanded_command
from unrealgamesynclinux.desktop_store import DesktopProfile, DesktopStore, schedule_due
from unrealgamesynclinux.native_dialogs import PreferencesDialog, WorkspaceDialog
from unrealgamesynclinux.solutions import generated_solutions
from unrealgamesynclinux.themes import ThemeManager

APP = QApplication.instance() or QApplication([])


class DesktopTests(unittest.TestCase):
    def test_theme_preview_cancel_and_custom_save(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DesktopStore(Path(folder) / "desktop.json")
            native_palette = QPalette(APP.palette())
            original_stylesheet = APP.styleSheet()
            original_theme = getattr(APP, "_ugs_theme", None)
            manager = ThemeManager(APP)

            def restore_theme():
                APP.paletteChanged.disconnect(manager._system_palette_changed)
                APP.setStyleSheet(original_stylesheet)
                APP.setPalette(native_palette)
                APP._ugs_theme = original_theme
                manager.deleteLater()

            self.addCleanup(restore_theme)
            manager.apply({})
            window = DesktopWindow(store, theme_manager=manager)
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            pane.apply_snapshot({
                "workspace": {}, "state": {"CurrentChangeNumber": 123}, "changes": [{"number": 123}],
                "message": "[Project docs](https://example.com/docs)", "statusPanelDarkColor": "#123456",
            })
            window.show()
            self.assertEqual(APP.palette().color(QPalette.ColorRole.Window).name(), "#161c27")
            pane.table.selectRow(0)
            pane.status_toggle.click()
            pane.content_splitter.setSizes([280, 95, 160])
            APP.processEvents()
            pane_sizes = pane.content_splitter.sizes(), pane.drawer_splitter.sizes()
            control_size = pane.sync.sizeHint()

            def preview_then_cancel(dialog):
                picker = dialog.appearance.preset
                self.assertEqual(picker.itemText(picker.findData("system")), "System")
                for key, color in (("light", "#f0f3f8"), ("dark", "#202026"), ("high-contrast", "#08090b"),
                                   ("system", native_palette.window().color().name())):
                    picker.setCurrentIndex(picker.findData(key))
                    self.assertEqual(APP.palette().color(QPalette.ColorRole.Window).name(), color)
                    APP.processEvents()
                    self.assertEqual((pane.content_splitter.sizes(), pane.drawer_splitter.sizes()), pane_sizes)
                    self.assertEqual(pane.sync.sizeHint(), control_size)
                self.assertEqual(APP.palette(), native_palette)
                picker.setCurrentIndex(picker.findData("high-contrast"))
                self.assertIn("#a2e8ff", pane.message.toHtml())
                self.assertEqual(pane.header.dark_tint.name(), "#123456")
                self.assertEqual(pane.selected_change(), 123)
                self.assertTrue(pane.table.item(0, 1).font().bold())
                return QDialog.DialogCode.Rejected

            with patch.object(PreferencesDialog, "exec", preview_then_cancel):
                window.preferences()
            self.assertEqual(APP.palette().color(QPalette.ColorRole.Window).name(), "#161c27")
            self.assertNotIn("theme", store.options)

            def preview_then_save(dialog):
                editor = dialog.appearance
                editor.preset.setCurrentIndex(editor.preset.findData("custom"))
                editor.copy_from.setCurrentIndex(editor.copy_from.findData("dark"))
                editor.copy_preset()
                self.assertEqual(APP.palette().color(QPalette.ColorRole.Window).name(), "#202026")
                editor.set_color("current", "#29495a")
                editor.set_color("badge_code", "#d4ab48")
                editor.style_fields["radius"].setValue(10)
                self.assertIn("border-radius: 10px", APP.styleSheet())
                self.assertEqual(pane.table.item(0, 1).background().color().name(), "#29495a")
                return QDialog.DialogCode.Accepted

            with patch.object(PreferencesDialog, "exec", preview_then_save), patch.object(window, "configure_autostart"):
                window.preferences()
            saved = DesktopStore(store.path).options
            self.assertEqual(saved["theme"], "custom")
            self.assertEqual(saved["custom_theme"]["colors"]["badge_code"], "#d4ab48")
            self.assertEqual(saved["custom_theme"]["radius"], 10)
            manager.apply({})
            manager.apply(saved)
            self.assertEqual(pane.table.item(0, 1).background().color().name(), "#29495a")

    def test_check_for_updates_uses_github_when_no_team_feed_is_configured(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.assertEqual(window.windowTitle(), APP_NAME)
            loop = QEventLoop()
            release = {"version": "1.1.4", "source": True}
            menu_bar = window.menuBar()
            self.assertEqual(menu_bar.cornerWidget(Qt.Corner.TopRightCorner).text(), f"v{__version__}")
            project = menu_bar.actions()[0]
            menu = project.menu()
            action = next(action for action in menu.actions() if action.text() == "Check for updates…")
            with (
                patch("unrealgamesynclinux.updater.read_github_release", return_value=release) as github,
                patch.object(QMessageBox, "information", side_effect=lambda *args: loop.quit()) as info,
            ):
                action.trigger()
                timer = QTimer()
                timer.setSingleShot(True)
                timer.timeout.connect(loop.quit)
                timer.start(2000)
                loop.exec()
                github.assert_called_once_with()
                info.assert_called_once_with(window, "Up to date", f"You're running v{__version__}.")
            window.close()

    def test_source_update_uses_remembered_checkout_and_install_prefix(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            engine = root / "Unreal checkout" / "Engine"
            (engine / "Source").mkdir(parents=True)
            staged = root / "verified source"
            prefix = root / "installed releases"
            manifest = {"version": "1.1.10", "source": True, "archive_url": "https://example.com/source.zip"}
            window = DesktopWindow(DesktopStore(root / "desktop.json"))
            loop = QEventLoop()
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)

            def choose_install(dialog):
                button = next(button for button in dialog.buttons() if button.text() == "Install update")
                button.click()

            with (
                patch.dict(os.environ, {"UGS_INSTALL_ENGINE": str(engine), "UGS_INSTALL_PREFIX": str(prefix),
                                        "UGS_INSTALL_DOTNET": "", "UGS_INSTALL_PIP_BOOTSTRAP": "",
                                        "XDG_CACHE_HOME": str(root)}),
                patch("unrealgamesynclinux.desktop.__version__", "1.1.9"),
                patch("unrealgamesynclinux.updater.read_github_release", return_value=manifest),
                patch("unrealgamesynclinux.updater.stage_update", return_value=staged) as download,
                patch.object(QMessageBox, "exec", choose_install),
                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
                patch("unrealgamesynclinux.desktop.launch_detached") as launch,
                patch.object(window, "quit_app", side_effect=loop.quit),
            ):
                window.check_updates()
                timer.start(2000)
                loop.exec()
                download.assert_called_once_with(manifest, root / "kubuntu-ugs", None)
                launch.assert_called_once_with(
                    ["konsole", "--hold", "-e", "bash", str(staged / "install.sh"),
                     "--engine", str(engine), "--prefix", str(prefix)],
                    str(staged),
                )
            window.close()

    def test_invalid_settings_are_preserved_and_cannot_be_silently_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "desktop.json"
            original = json.dumps({"version": 2, "profiles": [{"schedule_days": "Wednesday"}]})
            path.write_text(original, encoding="utf-8")
            store = DesktopStore(path)
            self.assertTrue(store.load_error)
            with self.assertRaises(ValueError): store.save()
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_session_state_distinguishes_closed_tabs_from_recent_projects(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "desktop.json"
            store = DesktopStore(path)
            store.profiles = [DesktopProfile(name="Closed", is_open=False, recent=True), DesktopProfile(name="Open", is_open=True, recent=False)]
            store.save(); restored = DesktopStore(path)
            self.assertFalse(restored.load_error)
            self.assertEqual([(p.is_open, p.recent) for p in restored.profiles], [(False, True), (True, False)])

    def test_workspace_layout_is_saved_separately_and_restored_on_first_show(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "desktop.json"
            path.write_text(json.dumps({"version": 2, "profiles": [{"name": "First"}, {"name": "Second"}]}), encoding="utf-8")
            store = DesktopStore(path)
            self.assertFalse(store.load_error)
            self.assertEqual([profile.pane_sizes for profile in store.profiles], [[], []])
            self.assertTrue(all(profile.log_visible and not profile.status_details_open for profile in store.profiles))

            window = DesktopWindow(store)
            window.resize(1150, 850)
            first = window.open_profile(store.profiles[0], connect=False)
            window.show()
            APP.processEvents()
            first.status_toggle.click()
            first.drawer_splitter.moveSplitter(first.drawer_splitter.sizes()[0] - 25, 1)
            first.content_splitter.moveSplitter(first.content_splitter.sizes()[0] - 35, 1)
            first_open_log = first.content_splitter.sizes()[2]
            first.log_toggle.click()
            APP.processEvents()
            first_sizes = first.content_splitter.sizes()
            first_drawer_height = first.status_details.height()

            loop = QEventLoop()
            first.pane_layout_timer.timeout.connect(loop.quit)
            QTimer.singleShot(1500, loop, loop.quit)
            loop.exec()
            saved_while_open = DesktopStore(path).profiles[0]
            self.assertEqual(saved_while_open.pane_sizes, first_sizes)
            self.assertFalse(saved_while_open.log_visible)
            self.assertTrue(saved_while_open.status_details_open)

            second = window.open_profile(store.profiles[1], connect=False)
            APP.processEvents()
            second.status_toggle.click()
            second.drawer_splitter.moveSplitter(second.drawer_splitter.sizes()[0] + 30, 1)
            second_drawer_height = second.status_details.height()
            second.status_toggle.click()
            APP.processEvents()
            second.content_splitter.moveSplitter(second.content_splitter.sizes()[0] + 50, 1)
            APP.processEvents()
            second_sizes = second.content_splitter.sizes()
            window.close_tab(window.tabs.indexOf(second))
            window.close()

            restored_store = DesktopStore(path)
            restarted = DesktopWindow(restored_store)
            self.addCleanup(restarted.close)
            restarted.resize(1150, 850)
            restored_first = restarted.open_profile(restored_store.profiles[0], connect=False)
            self.assertFalse(restored_store.profiles[1].is_open)
            restored_second = restarted.open_profile(restored_store.profiles[1], connect=False)
            restarted.show()
            APP.processEvents()
            self.assertTrue(restored_second.log.isVisible())
            self.assertTrue(restored_second.status_details.isHidden())
            self.assertEqual(restored_second.content_splitter.sizes(), second_sizes)
            restored_second.status_toggle.click()
            APP.processEvents()
            self.assertEqual(restored_second.status_details.height(), second_drawer_height)

            restarted.tabs.setCurrentWidget(restored_first)
            APP.processEvents()
            self.assertTrue(restored_first.log.isHidden())
            self.assertEqual(restored_first.log_toggle.text(), "Show Log")
            self.assertTrue(restored_first.status_details.isVisible())
            self.assertTrue(restored_first.status_toggle.isChecked())
            self.assertEqual(restored_first.status_details.height(), first_drawer_height)
            self.assertEqual(restored_first.content_splitter.sizes(), first_sizes)
            restored_first.log_toggle.click()
            APP.processEvents()
            self.assertEqual(restored_first.content_splitter.sizes()[2], first_open_log)

    def test_workspace_editor_preserves_identity_and_nonvisible_settings(self):
        profile = DesktopProfile(directory="/tmp/project", scheduled=True, binaries=True, archive_channels=["Linux"], server="127.0.0.1:1666", user="tester", client="linux")
        dialog = WorkspaceDialog(profile)
        dialog.name.setText("Renamed")
        edited = dialog.value()
        self.assertEqual(edited.id, profile.id)
        self.assertTrue(edited.scheduled and edited.binaries)
        self.assertEqual(edited.archive_channels, ["Linux"])
        self.assertEqual((edited.server, edited.user, edited.client), (profile.server, profile.user, profile.client))

    def test_filters_use_domain_facts_and_robomerge_client(self):
        profile = DesktopProfile(type_filter="Code")
        row = {"number": 123, "user": "maya", "client": "ROBOMERGE_Main", "description": "regular change", "details": {"ContainsCode": True}, "summary": {"Badges": []}}
        self.assertTrue(change_visible(row, profile))
        profile.robomerge = "badged"
        self.assertFalse(change_visible(row, profile))
        row["summary"]["Badges"] = [{"BuildType": "Editor:Linux", "BadgeName": "Editor"}]
        self.assertTrue(change_visible(row, profile))
        profile.author = "alex, may"
        self.assertTrue(change_visible(row, profile))
        profile.author = "alex"
        self.assertFalse(change_visible(row, profile))

    def test_schedule_runs_once_in_its_minute_not_on_a_late_launch(self):
        profile = DesktopProfile(scheduled=True, schedule_days=[2], schedule_time="06:30")
        now = datetime(2026, 11, 4, 6, 30, 20)
        self.assertTrue(schedule_due(profile, now))
        profile.schedule_last = "2026-11-04"
        self.assertFalse(schedule_due(profile, now))
        profile.schedule_last = ""
        self.assertFalse(schedule_due(profile, now.replace(hour=8)))

    def test_ide_arguments_are_not_shell_code(self):
        self.assertEqual(expanded_command('code "{root}" --goto "{project}"', {"rootDirectory": "/path with space", "projectFile": "/p/Game.uproject"}), ["code", "/path with space", "--goto", "/p/Game.uproject"])
        self.assertEqual(expanded_command('tool {arguments}', {}, extra_arguments='--name "a b" --literal "$(not-a-shell)"'), ["tool", "--name", "a b", "--literal", "$(not-a-shell)"])

    def test_solution_discovery_uses_generated_metadata_and_project_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / "Project Folder" / "Game.Editor.uproject"
            project.parent.mkdir()
            intermediate = root / "Engine/Intermediate/ProjectFiles"
            intermediate.mkdir(parents=True)
            marker = intermediate / "PrimaryProjectPath.txt"
            primary = intermediate / "Generated.Editor.sln"
            fallback = project.with_suffix(".slnx")
            workspace = root / "UE5.code-workspace"
            for path in (primary, fallback, workspace):
                path.touch()
            snapshot = {"rootDirectory": str(root), "projectFile": str(project)}
            marker.write_text(str(primary.with_suffix("")), encoding="utf-8-sig")
            self.assertEqual(generated_solutions(snapshot), [primary, fallback, workspace])
            marker.write_text("C:/Old Workspace/Game", encoding="utf-8")
            self.assertEqual(generated_solutions(snapshot), [fallback, workspace, primary])

    def test_solution_picker_launches_chosen_file_and_auto_open_uses_primary(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = DesktopStore(root / "desktop.json")
            store.options["ide"] = "rider {solution}"
            window = DesktopWindow(store)
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            pane.apply_snapshot({"workspace": {}, "rootDirectory": str(root)})
            primary = root / "UE5.sln"
            chosen = root / "Game with spaces.slnx"
            primary.touch()
            chosen.touch()
            with patch.object(QInputDialog, "getItem", return_value=(chosen.name, True)) as picker, \
                    patch("unrealgamesynclinux.desktop.launch_detached") as launch:
                pane.open_solution()
                self.assertEqual(picker.call_args.args[3], [primary.name, chosen.name])
                launch.assert_called_once_with(["rider", str(chosen)], str(root))
                picker.reset_mock()
                launch.reset_mock()
                pane.open_ide(automatic=True)
                picker.assert_not_called()
                launch.assert_called_once_with(["rider", str(primary)], str(root))
                launch.reset_mock()
                picker.return_value = (chosen.name, False)
                pane.open_solution()
                launch.assert_not_called()
                store.options["ide"] = "code {root}"
                pane.open_ide()
                launch.assert_called_once_with(["code", str(root)], str(root))
                picker.return_value = (chosen.name, True)
                with patch.object(QDesktopServices, "openUrl", return_value=True) as open_url:
                    pane.open_solution()
                    self.assertEqual(open_url.call_args.args[0].toLocalFile(), str(chosen))

            primary.unlink()
            chosen.unlink()
            with patch.object(QMessageBox, "information") as info:
                pane.open_solution()
                self.assertIn("Generate project files", info.call_args.args[2])

    def test_changelist_badges_render_result_colors_on_selected_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DesktopStore(Path(folder) / "desktop.json")
            window = DesktopWindow(store)
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            window.resize(1440, 800)
            window.show()
            pane.apply_snapshot({
                "workspace": {},
                "changes": [{
                    "number": 123,
                    "details": {"ContainsCode": True, "ContainsContent": True, "ContainsUEFN": True},
                    "summary": {"Badges": [
                        {"BuildType": "Editor:Win", "BadgeName": "Editor", "BadgeLabel": "Win", "Result": "Success"},
                        {"BuildType": "Cook", "Result": "Failure"},
                        {"BuildType": "Test", "Result": "Warning"},
                    ]},
                }],
            })
            pane.table.selectRow(0)
            APP.processEvents()
            kind, cis = (pane.table.item(0, column) for column in (0, 5))
            self.assertEqual(list(kind.data(BADGES_ROLE)), [("Code", "code", None), ("Content", "content", None), ("UEFN", "uefn", None)])
            self.assertEqual(list(cis.data(BADGES_ROLE)), [("Win", "success", None), ("Cook", "failure", None), ("Test", "warning", None)])
            self.assertEqual(cis.toolTip(), "Editor:Win: Success\nCook: Failure\nTest: Warning")
            self.assertEqual(pane.selected_change(), 123)
            viewport = pane.table.viewport().grab()
            palette_index = int(pane.table.palette().color(QPalette.ColorRole.Base).lightnessF() >= 0.5)
            for item in (kind, cis):
                pixels = viewport.copy(pane.table.visualItemRect(item)).toImage()
                colors = {pixels.pixelColor(x, y).name() for x in range(pixels.width()) for y in range(pixels.height())}
                for _, category, _ in item.data(BADGES_ROLE):
                    self.assertIn(COLORS[category][palette_index], colors)

    def test_build_badge_click_opens_its_report_without_syncing(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            window.resize(1440, 800)
            window.show()
            pane.apply_snapshot({
                "workspace": {},
                "changes": [{
                    "number": 123,
                    "details": {"ContainsCode": True},
                    "summary": {"Badges": [
                        {"BuildType": "Win", "Result": "Success", "Url": "https://ci.example.com/win/123"},
                        {"BuildType": "Linux", "Result": "Failure", "Url": "https://ci.example.com/linux/123"},
                        {"BuildType": "Cook", "Result": "Skipped", "Url": "file:///tmp/report.html"},
                    ]},
                }],
            })
            APP.processEvents()
            viewport = pane.table.viewport()
            build_cell = pane.table.visualItemRect(pane.table.item(0, 5))
            type_cell = pane.table.visualItemRect(pane.table.item(0, 0))
            metrics = QFontMetrics(pane.table.font())
            first = QPoint(build_cell.left() + 10, build_cell.center().y())
            second = first + QPoint(metrics.horizontalAdvance("Win") + 16, 0)
            third = second + QPoint(metrics.horizontalAdvance("Linux") + 16, 0)
            type_badge = QPoint(type_cell.left() + 10, type_cell.center().y())
            left = Qt.MouseButton.LeftButton

            with patch.object(QDesktopServices, "openUrl") as open_url, patch.object(pane, "update") as sync:
                QTest.mouseMove(viewport, second)
                self.assertEqual(viewport.cursor().shape(), Qt.CursorShape.PointingHandCursor)
                QTest.mouseClick(viewport, left, pos=second)
                open_url.assert_called_once_with(QUrl("https://ci.example.com/linux/123"))
                self.assertEqual(pane.selected_change(), 123)
                QTest.mouseDClick(viewport, left, pos=second)
                sync.assert_not_called()
                open_url.reset_mock()
                QTest.mouseClick(viewport, left, pos=third)
                QTest.mousePress(viewport, left, pos=first)
                QTest.mouseMove(viewport, second)
                QTest.mouseRelease(viewport, left, pos=second)
                QTest.mouseMove(viewport, type_badge)
                self.assertEqual(viewport.cursor().shape(), Qt.CursorShape.ArrowCursor)
                QTest.mouseClick(viewport, left, pos=type_badge)
                open_url.assert_not_called()

    def test_window_tabs_and_authoritative_state_rendering(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DesktopStore(Path(folder) / "desktop.json")
            window = DesktopWindow(store)
            profile = DesktopProfile(name="Fixture")
            pane = window.open_profile(profile, connect=False)
            snapshot = {
                "workspace": {"ClientName": "fixture"},
                "state": {"CurrentChangeNumber": 123, "LastBuiltChangeNumber": 120, "LastSyncResult": "Success"},
                "changes": [
                    {"number": 123, "user": "maya", "time": "2026-11-04T06:30:00Z", "description": "test", "details": {"ContainsCode": True}, "summary": {"Verdict": "Good", "CurrentUsers": ["maya"], "Badges": []}},
                    {"number": 122, "description": "An earlier change"},
                ],
                "latestChangeTypes": [{"Name": "LatestChange", "Description": "Latest Change"}],
                "apiUrl": "http://localhost",
            }
            pane.apply_snapshot(snapshot)
            self.assertIn("Current CL 123", pane.overview.text())
            self.assertEqual(pane.visible_change_numbers(), [123, 122])
            self.assertIn("CURRENT", pane.table.item(0, 6).text())
            self.assertIn("Good", pane.table.item(0, 6).text())
            for column in range(pane.table.columnCount()):
                self.assertTrue(pane.table.item(0, column).font().bold())
                self.assertFalse(pane.table.item(1, column).font().bold())
            pane.table.selectRow(0)
            self.assertEqual(pane.selected_change(), 123)
            pane.apply_snapshot({**snapshot, "state": {**snapshot["state"], "CurrentChangeNumber": 122}})
            self.assertFalse(pane.table.item(0, 1).font().bold())
            self.assertTrue(pane.table.item(1, 1).font().bold())
            self.assertEqual(pane.selected_change(), 123)
            window.close()

    def test_changelist_drag_keeps_selection_and_modifier_clicks_extend_it(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            window.resize(1440, 800)
            window.show()
            pane.apply_snapshot({"workspace": {}, "changes": [{"number": number} for number in (103, 102, 101)]})
            APP.processEvents()
            viewport = pane.table.viewport()
            first = pane.table.visualItemRect(pane.table.item(0, 1)).center()
            last = pane.table.visualItemRect(pane.table.item(2, 1)).center()
            left = Qt.MouseButton.LeftButton

            QTest.mousePress(viewport, left, pos=first)
            QTest.mouseMove(viewport, last)
            QTest.mouseRelease(viewport, left, pos=last)
            self.assertEqual(pane.selected_changes(), [103])

            QTest.mouseClick(viewport, left, Qt.KeyboardModifier.ControlModifier, last)
            self.assertEqual(set(pane.selected_changes()), {103, 101})
            QTest.mouseClick(viewport, left, pos=first)
            QTest.mouseClick(viewport, left, Qt.KeyboardModifier.ShiftModifier, last)
            self.assertEqual(set(pane.selected_changes()), {103, 102, 101})
            QTest.mouseClick(viewport, left, pos=first)
            self.assertEqual(pane.selected_changes(), [103])

    def test_project_header_prefers_project_logo_and_falls_back_to_app_icon(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            window = DesktopWindow(DesktopStore(root / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            fallback = QIcon(str(APP_ICON)).pixmap(64, 64).toImage()
            self.assertFalse(fallback.isNull())
            snapshot = {"workspace": {}, "projectDirectory": str(root)}
            pane.apply_snapshot(snapshot)
            self.assertFalse(pane.logo.isHidden())
            self.assertEqual(pane.logo.pixmap().toImage(), fallback)

            project_file = root / "Build" / "UnrealGameSync.png"
            project_file.parent.mkdir()
            project_logo = QPixmap(180, 90)
            project_logo.fill(QColor("#a15e28"))
            self.assertTrue(project_logo.save(str(project_file)))
            pane.apply_snapshot(snapshot)
            self.assertEqual(pane.logo.pixmap().width(), 150)
            self.assertEqual(pane.logo.pixmap().toImage().pixelColor(20, 20), QColor("#a15e28"))

            project_file.write_bytes(b"invalid image")
            pane.apply_snapshot(snapshot)
            self.assertEqual(pane.logo.pixmap().toImage(), fallback)

    def test_workspace_auto_refresh_tracks_the_visible_tab_and_preserves_history(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            first = window.open_profile(DesktopProfile(name="First"), connect=False)
            second = window.open_profile(DesktopProfile(name="Second"), connect=False)
            window.show()
            first.apply_snapshot({"workspace": {}})
            second.apply_snapshot({"workspace": {}})
            first.count = 350
            with (
                patch.object(first.client.process, "state", return_value=QProcess.ProcessState.Running),
                patch.object(second.client.process, "state", return_value=QProcess.ProcessState.Running),
                patch.object(first.client, "request") as first_request,
                patch.object(second.client, "request") as second_request,
                patch.object(window, "isActiveWindow", return_value=True),
                patch("unrealgamesynclinux.desktop.monotonic", return_value=100) as clock,
            ):
                window.workspace_refresh_timer.timeout.emit()
                second_request.assert_called_once_with("refresh", monitorOnly=True, count=INITIAL_HISTORY_LIMIT)
                first_request.assert_not_called()
                window.tabs.setCurrentWidget(first)
                first_request.assert_called_once_with("refresh", monitorOnly=True, count=350)

                QApplication.sendEvent(window, QEvent(QEvent.Type.ActivationChange))
                self.assertEqual(first_request.call_count, 1)
                clock.return_value = 120
                QApplication.sendEvent(window, QEvent(QEvent.Type.ActivationChange))
                self.assertEqual(first_request.call_count, 2)

                clock.return_value = 140
                first.client.pending["sync"] = (None, None)
                window.workspace_refresh_timer.timeout.emit()
                first.client.pending.clear()
                window.hide()
                window.workspace_refresh_timer.timeout.emit()
                self.assertEqual(first_request.call_count, 2)
                self.assertEqual(first.count, 350)

    def test_workspace_prompts_on_auth_failure_and_reopens_the_pending_project(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(directory=folder), connect=False)
            window.show()
            opened = Mock()
            failed = Mock()
            auth = {"type": "PerforceLoginRequiredException", "server": "ssl:example.test:1666",
                    "user": "fixture", "message": "Sign in to Perforce to continue."}
            with (
                patch.object(pane.client, "request") as request,
                patch.object(window, "isActiveWindow", return_value=True),
                patch("unrealgamesynclinux.desktop.perforce_password", side_effect=["", "dummy-password"]) as password,
            ):
                pane.connect_backend(on_open=opened, on_error=failed)
                request.call_args.kwargs["on_error"](auth)
                self.assertFalse(pane.sign_in.isHidden())
                self.assertFalse(pane.sync.isEnabled())
                APP.processEvents()
                password.assert_called_once_with(pane, auth["server"], auth["user"])
                failed.assert_called_once()
                self.assertEqual(request.call_count, 1)

                pane.connect_backend(on_open=opened, on_error=failed)
                request.call_args.kwargs["on_error"](auth)
                APP.processEvents()
                self.assertEqual(request.call_args.args, ("p4Login",))
                self.assertEqual(request.call_args.kwargs["password"], "dummy-password")
                self.assertEqual(request.call_args.kwargs["user"], "fixture")
                request.call_args.kwargs["on_result"]({})
                self.assertEqual(request.call_args.args, ("open",))
                self.assertNotIn("password", request.call_args.kwargs)
                request.call_args.kwargs["on_result"]({"workspace": {}})
                opened.assert_called_once()
                self.assertTrue(pane.sign_in.isHidden())
                self.assertNotIn("dummy-password", pane.log.toPlainText())

    def test_expired_ticket_prompts_only_once_and_network_error_has_no_prompt(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(directory=folder), connect=False)
            window.show()
            auth = {"message": "Sign in to Perforce to continue.", "server": "example.test", "user": "fixture"}
            with (
                patch.object(pane.client, "request") as request,
                patch.object(window, "isActiveWindow", return_value=True),
                patch("unrealgamesynclinux.desktop.perforce_password", return_value="") as password,
            ):
                pane.connect_backend()
                request.call_args.kwargs["on_error"]({"type": "PerforceException", "message": "Connection refused"})
                APP.processEvents()
                password.assert_not_called()
                self.assertTrue(pane.sign_in.isHidden())

                pane.backend_event("loginExpired", auth)
                APP.processEvents()
                pane.backend_event("loginExpired", auth)
                APP.processEvents()
                password.assert_called_once()
                self.assertFalse(pane.sign_in.isHidden())
                self.assertTrue(pane.needs_reopen)

    def test_project_header_uses_theme_tints_and_clears_on_refresh(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            window.resize(1150, 850)
            window.show()
            snapshot = {"workspace": {}, "statusPanelColor": "#ABCDEF", "statusPanelDarkColor": "#123456"}
            pane.apply_snapshot(snapshot)

            for background, tint in (("#F0F0F0", "#ABCDEF"), ("#202020", "#123456")):
                with self.subTest(background=background):
                    palette = pane.palette()
                    palette.setColor(QPalette.ColorRole.Window, QColor(background))
                    pane.setAutoFillBackground(True)
                    pane.setPalette(palette)
                    header = pane.header.grab().toImage()
                    self.assertEqual(header.pixelColor(0, 0), QColor(background))
                    sampled = header.pixelColor(header.width() - 1, 0)
                    self.assertLessEqual(max(abs(actual - expected) for actual, expected in zip(sampled.getRgb(), QColor(tint).getRgb())), 1)

            pane.apply_snapshot({"workspace": {}})
            header = pane.header.grab().toImage()
            self.assertEqual(header.pixelColor(header.width() - 1, 0), QColor("#202020"))

    def test_project_header_displays_and_clears_the_branch_message(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            window.show()
            self.assertTrue(pane.message.isHidden())
            pane.apply_snapshot({"workspace": {}, "message": "**Build available.** [Details](https://example.com/build)"})
            self.assertTrue(pane.message.isVisible())
            self.assertIs(pane.message.parentWidget(), pane.header)
            self.assertEqual(pane.message.toPlainText(), "Build available. Details")
            self.assertIn('href="https://example.com/build"', pane.message.toHtml())
            pane.apply_snapshot({"workspace": {}, "message": "Build completed."})
            self.assertEqual(pane.message.toPlainText(), "Build completed.")
            pane.apply_snapshot({"workspace": {}})
            self.assertTrue(pane.message.isHidden())
            self.assertEqual(pane.message.toPlainText(), "")

    def test_workspace_header_links_use_existing_actions_and_configured_groups(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            window.show()
            snapshot = {
                "workspace": {"ClientName": "test-client"}, "stream": "//Example/Main",
                "projectFile": "/project/A & B.uproject", "projectDirectory": "/project",
                "state": {"CurrentChangeNumber": 123, "LastBuiltChangeNumber": 122},
                "changes": [{"number": 123, "description": "Current version"}],
                "headerActions": {
                    "sdkInfo": True, "buildHealth": True, "hordeUrl": "https://example.com/horde",
                    "badges": [{"name": "CI", "result": "Success", "url": "https://example.com/ci"}],
                    "steps": [{"id": "step-id", "label": "Tools|Maps|Validate"}],
                },
            }
            def activate(label):
                match = re.search(r'href="(\d+)">' + re.escape(escape(label)) + r"</a>", pane.overview.text())
                self.assertIsNotNone(match, label)
                pane.overview.linkActivated.emit(match.group(1))

            with patch.object(pane, "update") as update, patch.object(pane, "show_header_step_menu") as steps:
                pane.apply_snapshot(snapshot)
                for label in ("/project/A & B.uproject", "Settings…", "Connect to Horde…", "//Example/Main", "Sync To…", "Unreal Editor", "Editor Arguments…", "SDK Info", "Perforce", "Open IDE", "Open Solution…", "File Manager", "Build Health", "CI (Success)", "More…"):
                    self.assertIn(f'>{escape(label)}</a>', pane.overview.text())
                self.assertIn('>CL Actions ▾</a>', pane.overview.text())
                activate("Current CL 123")
                self.assertEqual(pane.selected_change(), 123)
                activate("Sync Now")
                update.assert_called_once_with("sync", latest=True)
                activate("Tools ▾")
                steps.assert_called_once_with([(["Maps", "Validate"], "step-id")])

            build_steps = [
                {"UniqueId": "step-id", "Requires": ["dependency"], "LocalCompileRequires": ["compile"]},
                {"UniqueId": "dependency", "Requires": ["transitive"]},
            ]
            with patch.object(pane, "update") as update:
                pane.apply_snapshot({**snapshot, "buildSteps": build_steps})
                pane.run_build_step("step-id")
                self.assertEqual(update.call_args.kwargs["steps"], ["compile", "dependency", "step-id", "transitive"])

            with patch.object(pane, "call") as call:
                pane.apply_snapshot({**snapshot, "changes": []})
                activate("Current CL 123")
                self.assertEqual(call.call_args.args[0], "headerChange")
                self.assertEqual(call.call_args.kwargs, {"change": 123})
                with patch("unrealgamesynclinux.desktop.QInputDialog.getInt", return_value=(321, True)):
                    pane.sync_entered_change()
                self.assertEqual(call.call_args.args[0], "update")
                self.assertEqual(call.call_args.kwargs["change"], 321)

            with patch.object(pane.client, "cancel") as cancel:
                pane.client.pending["test"] = (None, None)
                try:
                    pane.update_controls()
                    pane.backend_event("progress", {"change": 321, "fraction": 0.3})
                    self.assertIn("Syncing CL 321", pane.overview.text())
                    self.assertNotIn("Sync Now", pane.overview.text())
                    activate("Hide Log")
                    self.assertTrue(pane.log.isHidden())
                    self.assertEqual(pane.log_toggle.text(), "Show Log")
                    activate("Show Log")
                    self.assertFalse(pane.log.isHidden())
                    self.assertEqual(pane.log_toggle.text(), "Hide Log")
                    activate("Cancel")
                    cancel.assert_called_once()
                finally:
                    pane.client.pending.clear()
                    pane.update_controls()

    def test_log_button_toggles_the_log_while_idle(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            window.resize(1150, 850)
            window.show()
            pane.apply_snapshot({"workspace": {}, "state": {"LastSyncResult": "Success"}})
            pane.log.setPlainText("Sync completed.")
            APP.processEvents()
            original_height = pane.log.height()
            self.assertFalse(pane.client.busy)
            self.assertTrue(pane.log_toggle.isVisible())
            self.assertTrue(pane.log_toggle.isEnabled())
            pane.log_toggle.click()
            self.assertTrue(pane.log.isHidden())
            self.assertEqual(pane.log_toggle.text(), "Show Log")
            pane.log_toggle.click()
            APP.processEvents()
            self.assertTrue(pane.log.isVisible())
            self.assertEqual(pane.log_toggle.text(), "Hide Log")
            self.assertEqual(pane.log.toPlainText(), "Sync completed.")
            self.assertAlmostEqual(pane.log.height(), original_height, delta=5)

    def test_update_progress_shows_the_result_after_the_last_progress_message(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            snapshot = {"workspace": {}}
            pane.apply_snapshot(snapshot)

            with patch.object(pane.client, "request") as request:
                for result, label in (("Success", "Succeeded"), ("Canceled", "Cancelled"),
                                      ("FailedToCompile", "Failed")):
                    with self.subTest(result=result):
                        pane.update("projectFiles")
                        self.assertEqual(pane.progress.text(), "Starting…")
                        self.assertEqual(request.call_args.args, ("update",))
                        completed = request.call_args.kwargs["on_result"]
                        pane.backend_event("progress", {"change": 0, "fraction": 0.8, "text": "Writing Query Target Info"})
                        self.assertEqual(pane.progress.text(), "Writing Query Target Info")
                        completed({"result": result})
                        self.assertEqual(request.call_args.args, ("snapshot",))
                        request.call_args.kwargs["on_result"](snapshot)
                        self.assertEqual(pane.progress.text(), label)
                        if result == "Success":
                            self.assertEqual(pane.progress.value(), pane.progress.maximum())

                pane.update("projectFiles")
                pane.backend_event("progress", {"change": 0, "fraction": 0.8, "text": "Writing Query Target Info"})
                request.call_args.kwargs["on_error"]({"message": "Workspace backend exited."})
                self.assertEqual(pane.progress.text(), "Failed")
                self.assertIn("Workspace backend exited.", pane.log.toPlainText())

    def test_sync_progress_names_the_resolved_target_and_preserves_other_results(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            pane.apply_snapshot({
                "workspace": {},
                "state": {"CurrentChangeNumber": 120},
                "latestChangeTypes": [{"Name": "LatestChange"}],
            })

            with patch.object(pane.client, "request") as request:
                pane.update("sync", latest=True)
                request.call_args.kwargs["on_result"]({"result": "Success", "change": 123})
                self.assertEqual(pane.progress.text(), "Sync complete · CL 123")

                pane.update("sync", change=124)
                request.call_args.kwargs["on_error"]({"message": "Workspace backend exited."})
                self.assertEqual(pane.progress.text(), "Sync failed · CL 124")

                pane.update("sync", latest=True)
                pane.backend_event("progress", {"change": 125, "text": "Preparing sync…"})
                request.call_args.kwargs["on_error"]({"message": "Archive became unavailable."})
                self.assertEqual(pane.progress.text(), "Sync failed · CL 125")

                pane.update("sync", latest=True)
                request.call_args.kwargs["on_error"]({"message": "Could not resolve a changelist."})
                self.assertEqual(pane.progress.text(), "Sync failed")

                pane.update("sync", change=126)
                request.call_args.kwargs["on_result"]({"result": "FailedToCompile", "change": 126})
                self.assertEqual(pane.progress.text(), "Build failed · CL 126")

    def test_archive_availability_preserves_preference_and_marks_missing_builds(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture", binaries=True), connect=False)
            snapshot = {
                "workspace": {},
                "changes": [{"number": 124, "missingArchive": "Editor"}, {"number": 123}],
                "archives": [{"Name": "Editor", "Type": "Editor", "revisions": [{"change": 123}]}],
            }
            with patch.object(pane, "run_update") as run, patch.object(QMessageBox, "information") as info:
                pane.apply_snapshot({**snapshot, "archives": [{"Name": "Editor", "revisions": []}]})
                self.assertFalse(pane.binary.isEnabled())
                self.assertFalse(pane.binary.isChecked())
                self.assertTrue(pane.profile.binaries)
                pane.update("sync", change=124)
                self.assertFalse(run.call_args.kwargs["binaries"])
                self.assertTrue(run.call_args.kwargs["binariesEnabled"])
                run.reset_mock()
                pane.apply_snapshot(snapshot)
                self.assertTrue(pane.binary.isEnabled())
                self.assertTrue(pane.binary.isChecked())
                self.assertEqual(pane.table.item(0, 0).data(DIM_BADGES_ROLE), "row")
                self.assertIsNone(pane.table.item(1, 0).data(DIM_BADGES_ROLE))
                pane.table.selectRow(0)
                self.assertEqual(pane.selected_change(), 124)
                pane.update("sync", change=124)
                info.assert_called_once()
                self.assertIn("No compatible Editor binaries", info.call_args.args[2])
                run.assert_not_called()
                pane.update("sync", change=123)
                self.assertTrue(run.call_args.kwargs["binaries"])

    def test_sync_now_reviews_an_older_target_before_submitting_it(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            pane.apply_snapshot({"workspace": {}, "latestChangeTypes": [{"Name": "LatestChange"}]})
            preflight = {"result": "ConfirmEarlierSync", "change": 123, "lastSubmitted": 125}
            with patch.object(pane, "call") as call, patch.object(QMessageBox, "warning") as warn:
                pane.update("sync", latest=True)
                review = call.call_args.args[1]
                warn.return_value = QMessageBox.StandardButton.No
                review(preflight)
                call.assert_called_once()
                self.assertEqual(pane.progress.text(), "Cancelled")
                self.assertEqual(warn.call_args.args[-1], QMessageBox.StandardButton.No)
                self.assertIn("125", warn.call_args.args[2])
                warn.return_value = QMessageBox.StandardButton.Yes
                review(preflight)
                self.assertEqual(call.call_args.kwargs["approvedTarget"], 123)
                self.assertEqual(call.call_args.kwargs["approvedLastSubmitted"], 125)
                self.assertEqual(call.call_args.kwargs["latestType"], "LatestChange")
                warn.reset_mock()
                pane.update("sync", latest=True, scheduled=True)
                call.call_args.args[1](preflight)
                warn.assert_not_called()
                self.assertEqual(pane.progress.text(), "Skipped")

    def test_stream_picker_routes_the_choice_and_reviews_opened_files_before_switch(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            pane.apply_snapshot({"workspace": {}, "stream": "//Example/Main"})
            browser = Mock(chosen={"name": "//Example/Dev"})
            browser.exec.return_value = QDialog.DialogCode.Accepted
            files = ["//Example/Main/Game/Example.txt"]
            with patch.object(pane, "perforce_picker", return_value=browser) as picker, \
                    patch.object(pane, "call") as call, \
                    patch.object(pane, "reopen_workspace") as reopen, \
                    patch.object(pane, "confirm_opened_files", side_effect=[False, True]) as review, \
                    patch("unrealgamesynclinux.desktop.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
                pane.show_header_streams()
                picker.assert_called_once_with("streams", "//Example/Main")
                call.assert_called_once()
                self.assertEqual(call.call_args.args[0], "switchStream")
                self.assertEqual(call.call_args.kwargs, {"stream": "//Example/Dev"})
                on_result = call.call_args.args[1]
                on_result({"switched": False, "openedFiles": files})
                review.assert_called_once_with("//Example/Dev", files)
                call.assert_called_once()
                reopen.assert_not_called()
                on_result({"switched": False, "openedFiles": files})
                self.assertEqual(call.call_args.kwargs, {"stream": "//Example/Dev", "reviewedFiles": files})
                on_result({"switched": True})
                reopen.assert_called_once_with(on_error=pane.stream_reopen_failed)

    def test_history_footer_loads_one_page_and_preserves_the_changelist_position(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            window.resize(1150, 850)
            window.show()
            changes = [{"number": number, "user": "maya", "description": "change"} for number in range(500, 399, -1)]
            current = {"workspace": {"ClientName": "fixture"}}
            pane.apply_snapshot({**current, "changes": changes[:INITIAL_HISTORY_LIMIT]})
            APP.processEvents()
            self.assertIs(pane.table.cellWidget(INITIAL_HISTORY_LIMIT, 0), pane.history_load_button.parentWidget())
            self.assertEqual(pane.visible_change_numbers(), [row["number"] for row in changes[:INITIAL_HISTORY_LIMIT]])
            scrollbar = pane.table.verticalScrollBar()
            scrollbar.setValue(scrollbar.maximum())
            position = scrollbar.value()

            with patch.object(pane, "call") as call:
                pane.history_load_button.click()
                pane.history_load_button.click()
                call.assert_called_once_with("refresh", count=INITIAL_HISTORY_LIMIT + HISTORY_PAGE_SIZE, on_error=pane.history_request_failed)
                self.assertFalse(pane.history_load_button.isEnabled())
                # The acknowledgement carries the previous list while the monitor fetches.
                pane.apply_snapshot({**current, "changes": changes[:INITIAL_HISTORY_LIMIT]})
                self.assertFalse(pane.history_load_button.isEnabled())
            pane.apply_snapshot({**current, "changes": changes})
            APP.processEvents()
            self.assertEqual(pane.visible_change_numbers()[-1], 400)
            self.assertIsNone(pane.history_load_button)
            self.assertFalse(pane.history_timer.isActive())
            self.assertEqual(scrollbar.value(), position)

    def test_status_drawer_keeps_large_errors_out_of_the_changelist_layout(self):
        with tempfile.TemporaryDirectory() as folder:
            window = DesktopWindow(DesktopStore(Path(folder) / "desktop.json"))
            self.addCleanup(window.close)
            pane = window.open_profile(DesktopProfile(name="Fixture"), connect=False)
            window.resize(1150, 850)
            window.show()
            APP.processEvents()
            original_height = pane.table.height()
            status = "Metadata: Connection failed\n" + "\n".join(f"Trace line {index}" for index in range(120))
            pane.set_status(status)
            APP.processEvents()
            self.assertTrue(pane.status_details.isHidden())
            self.assertEqual(pane.table.height(), original_height)
            self.assertEqual(pane.status.text(), "Metadata: Connection failed")
            self.assertEqual(pane.content_splitter.count(), 3)
            sizes = pane.content_splitter.sizes()
            pane.content_splitter.setSizes([sizes[0] - 30, sizes[1] + 30, sizes[2]])
            APP.processEvents()
            self.assertLess(pane.table.height(), original_height)
            pane.status_toggle.click()
            APP.processEvents()
            self.assertTrue(pane.status_details.isVisible())
            self.assertEqual(pane.status_details.toPlainText(), status)
            height = pane.status_details.height()
            pane.status_toggle.click()
            APP.processEvents()
            self.assertTrue(pane.status_details.isHidden())
            pane.status_toggle.click()
            APP.processEvents()
            self.assertAlmostEqual(pane.status_details.height(), height, delta=5)


if __name__ == "__main__": unittest.main()
