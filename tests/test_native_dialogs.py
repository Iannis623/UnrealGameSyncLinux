from __future__ import annotations

import os
import unittest
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from kubuntu_ugs.desktop_store import DesktopProfile
from kubuntu_ugs.native_dialogs import ArchiveDialog, BuildStepsDialog, FilterDialog, JSONDialog, ScheduleDialog


APP = QApplication.instance() or QApplication([])


def test_filter_preserves_inherit_and_pascal_case_payload():
    dialog = FilterDialog({"globalFilter": {"IncludeCategories": ["a"], "AllProjects": True}, "workspaceFilter": {"ExcludeCategories": ["a"], "LocalProjects": False}, "categories": {"a": {"UniqueId": "a", "Name": "Art", "Paths": ["/Art/..."]}}, "presets": {"Fast": {"Name": "Fast"}}, "combinedFilter": ["/Engine/..."]})
    payload = dialog.payload()
    assert payload["globalFilter"]["IncludeCategories"] == ["a"]
    assert payload["workspaceFilter"]["ExcludeCategories"] == ["a"]
    assert payload["globalFilter"]["LocalProjects"] is None
    assert payload["workspaceFilter"]["AllProjects"] is None


def test_build_step_payload_uses_epic_config_object_escaping():
    dialog = BuildStepsDialog({"buildSteps": [{"UniqueId": "09ab387b-d8f8-4a77-a623-d8665e699c67", "OrderIndex": 3, "Description": 'Build "editor"', "StatusText": "status", "EstimatedDuration": 2, "Type": "Other", "FileName": "./build.sh", "WorkingDir": "$(RootDir)/Scripts", "Arguments": '--message "hello"', "UseLogWindow": True, "NormalSync": False, "ScheduledSync": True, "Requires": "", "LocalCompileRequires": "", "ToolId": ""}]})
    item = dialog.payload()["buildSteps"][0]
    assert 'Description="Build \\"editor\\""' in item
    assert 'bUseLogWindow="true"' in item and 'bNormalSync="false"' in item and 'bScheduledSync="true"' in item
    assert 'UniqueId="09ab387b-d8f8-4a77-a623-d8665e699c67"' in item


def test_archive_selection_keeps_one_channel_per_type():
    dialog = ArchiveDialog({"archives": [{"Name": "Editor A", "Type": "Editor"}, {"Name": "Editor B", "Type": "Editor"}, {"Name": "Symbols", "Type": "Symbols"}], "archiveSettings": []})
    dialog.list.item(0).setCheckState(Qt.CheckState.Checked)
    dialog.list.item(1).setCheckState(Qt.CheckState.Checked)
    assert dialog.selected_channels() == ["Editor B"]
    payload = dialog.payload()
    assert payload["archives"] == [{"Enabled": True, "Type": "Editor", "Order": ["Editor B"]}]


def test_schedule_and_json_round_trip():
    profile = DesktopProfile(scheduled=True, schedule_time="07:30", schedule_days=[1, 3], schedule_type="LatestChange", build_after=True)
    dialog = ScheduleDialog(profile); dialog.apply(profile)
    assert profile.schedule_time == "07:30" and profile.schedule_days == [1, 3] and profile.build_after
    assert JSONDialog("State", {"a": [1]}, editable=True).value() == {"a": [1]}


class NativeDialogsTests(unittest.TestCase):
    def test_build_dependencies_and_custom_scheduled_selector_survive_editing(self):
        dependency = "6e9f0661-2a5f-46da-b937-e43714e656e4"
        step = {"UniqueId": "09ab387b-d8f8-4a77-a623-d8665e699c67", "Type": "Other", "Description": "Test", "FileName": "/bin/true", "Requires": [dependency], "LocalCompileRequires": []}
        self.assertIn(f'Requires="{dependency}"', BuildStepsDialog({"buildSteps": [step]}).payload()["buildSteps"][0])
        profile = DesktopProfile(schedule_type="TeamApproved")
        dialog = ScheduleDialog(profile, latest_types=[{"Name": "TeamApproved"}]); dialog.apply(profile)
        self.assertEqual(profile.schedule_type, "TeamApproved")

    def test_archive_fallback_preference_is_preserved_without_changes(self):
        preferences = [{"Enabled": True, "Type": "Editor", "Order": ["Linux preferred", "Linux fallback"]}]
        dialog = ArchiveDialog({"archives": [{"Name": "Linux fallback", "Type": "Editor", "revisions": []}], "archiveSettings": preferences})
        self.assertEqual(dialog.selected_channels(), ["Linux fallback"])
        self.assertEqual(dialog.payload()["archives"], preferences)

    def test_filter_payload(self):
        test_filter_preserves_inherit_and_pascal_case_payload()

    def test_filter_checkboxes_follow_inherited_values_and_preserve_preset_locks(self):
        dialog = FilterDialog({
            "categories": {"art": {"Name": "Art", "Enable": True}, "hidden": {"Name": "Hidden", "Hidden": True}},
            "workspaceFilter": {"IncludeCategories": ["hidden", "unknown"]},
            "presets": {"Review": {"Categories": {"art": {"Enabled": False}}}},
        })
        global_check, workspace_check = dialog._category_controls["art"]
        self.assertTrue(global_check.isChecked() and workspace_check.isChecked())
        global_check.click()
        self.assertFalse(workspace_check.isChecked())
        workspace_check.click()
        self.assertEqual(dialog.payload()["globalFilter"]["ExcludeCategories"], ["art"])
        self.assertCountEqual(
            dialog.payload()["workspaceFilter"]["IncludeCategories"], ["hidden", "unknown", "art"],
        )
        dialog.preset.setCurrentIndex(dialog.preset.findData("Review"))
        self.assertFalse(workspace_check.isEnabled())
        self.assertFalse(workspace_check.isChecked())
        self.assertIn("art", dialog.payload()["workspaceFilter"]["IncludeCategories"])
        dialog.preset.setCurrentIndex(dialog.preset.findData(""))
        self.assertTrue(workspace_check.isEnabled() and workspace_check.isChecked())
        workspace_check.click()
        self.assertNotIn("art", dialog.payload()["workspaceFilter"]["IncludeCategories"])

    def test_build_step_payload(self):
        test_build_step_payload_uses_epic_config_object_escaping()

    def test_archive_selection(self):
        test_archive_selection_keeps_one_channel_per_type()

    def test_schedule_json(self):
        test_schedule_and_json_round_trip()
