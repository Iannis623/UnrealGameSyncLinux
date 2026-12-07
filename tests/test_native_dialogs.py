from __future__ import annotations

import os
import unittest
from unittest.mock import Mock
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from unrealgamesynclinux.desktop_store import DesktopProfile
from unrealgamesynclinux.native_dialogs import ArchiveDialog, BuildStepsDialog, FilterDialog, JSONDialog, ScheduleDialog, WorkspaceCleanupDialog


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
    def test_workspace_cleanup_presets_and_folder_checkboxes(self):
        def entry(identifier, name, action, selected, total=1, expandable=False, existing=True):
            return dict(id=identifier, name=name, action=action, selected=selected, total=total,
                        expandable=expandable, existing=existing)

        request = Mock()
        game = entry("game", "Game", "folder", 2, total=4, expandable=True)
        modified = entry("modified", "Edit.cpp", "sync", 0)
        preview = {"root": "root", "token": "preview", "selected": 2, "total": 4, "page": {"entries": [game], "next": None}}
        dialog = WorkspaceCleanupDialog(preview, request)
        self.addCleanup(dialog.close)
        group = dialog.tree.topLevelItem(0)
        self.assertEqual(group.checkState(0), Qt.CheckState.PartiallyChecked)
        dialog.expand_folder(group)
        self.assertEqual(request.call_args.args[0], "cleanPage")
        self.assertEqual(request.call_args.kwargs["node"], "game")
        request.call_args.args[1]({"entries": [modified], "next": 1})
        self.assertEqual(group.child(0).checkState(0), Qt.CheckState.Unchecked)
        dialog.load_more(group.child(1))
        self.assertEqual(request.call_args.kwargs["offset"], 1)
        request.call_args.args[1]({"entries": [entry("generated", "Generated.o", "delete", 1)], "next": None})
        group.setCheckState(0, Qt.CheckState.Checked)
        self.assertEqual(request.call_args.args[0], "cleanSelect")
        self.assertTrue(request.call_args.kwargs["checked"])
        request.call_args.args[1]({"selected": 4, "updates": [{"id": "root", "selected": 4}]})
        self.assertEqual(group.child(0).checkState(0), Qt.CheckState.Checked)
        self.assertEqual(dialog.selected, 4)
        dialog.apply_selection("none")
        request.call_args.args[1]({"selected": 0, "page": {"entries": [dict(game, selected=0)], "next": None}})
        self.assertFalse(dialog.clean.isEnabled())
        dialog.apply_selection("defaults")
        request.call_args.args[1]({"selected": 2, "page": preview["page"]})
        self.assertEqual(dialog.tree.topLevelItem(0).checkState(0), Qt.CheckState.PartiallyChecked)
        self.assertTrue(dialog.clean.isEnabled())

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
