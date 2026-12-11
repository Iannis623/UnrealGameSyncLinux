"""Native Qt editors for the source-backed Kubuntu UGS bridge.

These dialogs intentionally deal in the same JSON field names as the Epic
settings classes.  Keeping the conversion here makes the rest of the shell
unable to accidentally invent a second settings format.
"""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import re
import uuid
from typing import Any

from PySide6.QtCore import QSignalBlocker, Qt, QTime
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
    QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox,
    QTableWidget, QTableWidgetItem, QTabWidget, QTimeEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .desktop_store import DesktopProfile
from .theme_editor import ThemeEditor


def perforce_password(parent, server, user):
    dialog = QInputDialog(parent)
    dialog.setWindowTitle("Sign in to Perforce")
    dialog.setLabelText(f"Enter the Perforce password for {user or 'the default user'} at {server or 'the default server'}.")
    dialog.setTextEchoMode(QLineEdit.EchoMode.Password)
    dialog.setOkButtonText("Sign in")
    try:
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return dialog.textValue()
        return ""
    finally:
        dialog.setTextValue("")
        dialog.deleteLater()


FILTER_BOOLEAN_FIELDS = ("AllProjects", "LocalProjects", "AllProjectsInSln", "UprojectSpecificSln")
BUILD_STEP_FIELDS = ("UniqueId", "OrderIndex", "Description", "StatusText", "EstimatedDuration", "Type", "Target", "Platform", "Configuration", "FileName", "WorkingDir", "Arguments", "UseLogWindow", "NormalSync", "ScheduledSync", "StatusPanelLink", "Requires", "LocalCompileRequires", "ToolId")


def _line_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [line.strip() for line in value.splitlines() if line.strip()]
    return [str(item) for item in value if str(item).strip()]


def _setting(snapshot: dict[str, Any], name: str) -> dict[str, Any]:
    for key in (name, name[0].upper() + name[1:]):
        value = snapshot.get(key)
        if isinstance(value, dict):
            return deepcopy(value)
    return {}


def _filter_setting(snapshot: dict[str, Any], scope: str) -> dict[str, Any]:
    direct = _setting(snapshot, f"{scope}Filter")
    if direct:
        return direct
    container = _setting(snapshot, "global" if scope == "global" else "workspace")
    for key in ("Filter", "filter"):
        if isinstance(container.get(key), dict):
            return deepcopy(container[key])
    return {}


def _config_quote(value: Any) -> str:
    """Quote a ConfigObject scalar using Epic's backslash/quote convention."""
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _config_object(step: dict[str, Any]) -> str:
    pairs: list[tuple[str, Any]] = []
    for name in BUILD_STEP_FIELDS:
        if name not in step:
            continue
        value = step[name]
        if name in ("Requires", "LocalCompileRequires") and isinstance(value, list):
            value = ";".join(str(item) for item in value)
        if name in ("UseLogWindow", "NormalSync", "ScheduledSync"):
            pairs.append((f"b{name}", "true" if value else "false"))
        elif name == "StatusPanelLink":
            if value:
                pairs.append(("Link", value))
        elif name == "ToolId":
            if value and str(value) != str(uuid.UUID(int=0)):
                pairs.append(("Tool", value))
        elif value not in (None, ""):
            pairs.append((name, value))
    return "(" + ",".join(f"{name}={_config_quote(value)}" for name, value in pairs) + ")"


def _build_step_dict(value: Any, order: int) -> dict[str, Any]:
    if isinstance(value, dict):
        row = dict(value)
    else:
        row = {}
    # System.Text.Json serializes BuildStep's booleans without the leading b.
    row["UseLogWindow"] = row.get("UseLogWindow", row.get("bUseLogWindow", True))
    row["NormalSync"] = row.get("NormalSync", row.get("bNormalSync", True))
    row["ScheduledSync"] = row.get("ScheduledSync", row.get("bScheduledSync", row["NormalSync"]))
    row["StatusPanelLink"] = row.get("StatusPanelLink", row.get("Link", ""))
    row["ToolId"] = row.get("ToolId", row.get("Tool", ""))
    row.setdefault("UniqueId", str(uuid.uuid4()))
    row.setdefault("OrderIndex", order)
    row.setdefault("Description", "Untitled Step")
    row.setdefault("StatusText", "Running Untitled Step...")
    row.setdefault("EstimatedDuration", 1)
    row.setdefault("Type", "Other")
    for name in ("Requires", "LocalCompileRequires"):
        if isinstance(row.get(name), list): row[name] = ";".join(str(value) for value in row[name])
    for field in BUILD_STEP_FIELDS:
        row.setdefault(field, "" if field not in ("UseLogWindow", "NormalSync", "ScheduledSync") else True)
    return row


class _Dialog(QDialog):
    def _buttons(self) -> QDialogButtonBox:
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        return buttons


class WorkspaceDialog(_Dialog):
    def __init__(self, profile: DesktopProfile, parent: QWidget | None = None, launcher: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Workspace")
        self._profile = deepcopy(profile)
        self.launcher = launcher; self.client_project = profile.client_project
        self.name = QLineEdit(profile.name)
        self.directory = QLineEdit(profile.directory)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        directory_row = QWidget(); row = QHBoxLayout(directory_row); row.setContentsMargins(0, 0, 0, 0); row.addWidget(self.directory); row.addWidget(browse)
        self.api_url = QLineEdit(profile.api_url)
        self.server = QLineEdit(profile.server)
        self.user = QLineEdit(profile.user)
        self.client = QLineEdit(profile.client)
        self.horde_url = QLineEdit(profile.horde_url)
        self.configuration = QComboBox(); self.configuration.addItems(["Debug", "DebugGame", "Development"]); self.configuration.setCurrentText(profile.configuration if profile.configuration in ("Debug", "DebugGame", "Development") else "DebugGame")
        self.editor_arguments = QPlainTextEdit("\n".join(profile.editor_arguments)); self.editor_arguments.setPlaceholderText("One editor argument per line")
        form = QFormLayout(); form.addRow("Name", self.name); form.addRow("Project / workspace directory", directory_row); form.addRow("UGS API URL", self.api_url); form.addRow("Horde URL", self.horde_url); form.addRow("Build configuration", self.configuration); form.addRow("Editor arguments", self.editor_arguments)
        form.addRow("Perforce server (blank inherits)", self.server)
        form.addRow("Perforce user (blank inherits)", self.user)
        form.addRow("Perforce client (optional)", self.client)
        self.client_project_label = QLabel(self.client_project); form.addRow("Selected server project", self.client_project_label)
        server_browse = QPushButton("Browse Perforce workspaces and projects…"); server_browse.clicked.connect(self._browse_server); form.addRow(server_browse)
        layout = QVBoxLayout(self); layout.addLayout(form); layout.addWidget(self._buttons())

    def _browse(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(self, "Choose Unreal project", self.directory.text() or str(Path.home()), "Unreal projects (*.uproject *.uprojectdirs *.uefnproject)")
        if selected:
            self.client_project = ""; self.client_project_label.clear()
            self.directory.setText(selected)
            return
        directory = QFileDialog.getExistingDirectory(self, "Choose initialized UGS folder", self.directory.text() or str(Path.home()))
        if directory:
            self.client_project = ""; self.client_project_label.clear()
            self.directory.setText(directory)

    def _browse_server(self):
        from .discovery import PerforceBrowser
        selected = Path(self.directory.text()).expanduser()
        directory = str(selected.parent if selected.is_file() else selected) if self.directory.text() else ""
        browser = PerforceBrowser(self.server.text(), self.user.text(), current=self.client.text(),
                                  directory=directory, launcher=self.launcher, parent=self)
        if browser.exec() != QDialog.DialogCode.Accepted or not browser.chosen: return
        chosen = browser.chosen
        self.server.setText(chosen["server"]); self.user.setText(chosen["user"]); self.client.setText(chosen["client"]); self.directory.setText(chosen["root"])
        self.client_project = chosen["name"]; self.client_project_label.setText(self.client_project)
        if self.name.text() == "My project": self.name.setText(Path(chosen["name"]).stem)

    def value(self) -> DesktopProfile:
        profile = deepcopy(self._profile)
        profile.name = self.name.text().strip() or "My project"
        profile.directory = self.directory.text().strip()
        profile.api_url = self.api_url.text().strip()
        profile.server = self.server.text().strip()
        profile.user = self.user.text().strip()
        profile.client = self.client.text().strip()
        profile.client_project = self.client_project if self.directory.text().strip() == self._profile.directory or self.client_project != self._profile.client_project else ""
        profile.horde_url = self.horde_url.text().strip()
        profile.configuration = self.configuration.currentText()
        profile.editor_arguments = _line_list(self.editor_arguments.toPlainText())
        return profile


class PreferencesDialog(_Dialog):
    def __init__(self, options: dict[str, Any], parent: QWidget | None = None, *, system_palette=QApplication.palette):
        super().__init__(parent); self.setWindowTitle("Preferences"); self._options = deepcopy(options)
        self.resize(650, 625)
        self.bridge = QLineEdit(str(options.get("bridge", "")))
        self.ide = QLineEdit(str(options.get("ide", "")))
        self.ide.setPlaceholderText("rider {solution}")
        self.ide.setToolTip("Use {solution} for the generated solution or workspace, {project} for the .uproject file, or {root} for the workspace folder.")
        self.p4v = QLineEdit(str(options.get("p4v", "p4v"))); self.p4 = QLineEdit(str(options.get("p4", "p4"))); self.terminal = QLineEdit(str(options.get("terminal", "konsole")))
        self.tab_label = QComboBox(); self.tab_label.addItems(["Stream", "Workspace", "Root", "Project"]); self.tab_label.setCurrentText(str(options.get("tab_label", "Project")))
        self.startup = QCheckBox("Start on login"); self.startup.setChecked(bool(options.get("startup", False)))
        self.minimize_to_tray = QCheckBox("Minimize to system tray"); self.minimize_to_tray.setChecked(bool(options.get("minimize_to_tray", False)))
        self.notifications = QCheckBox("Desktop notifications"); self.notifications.setChecked(bool(options.get("notifications", True)))
        self.update_stable = QLineEdit(str(options.get("update_stable", "")))
        self.update_preview = QLineEdit(str(options.get("update_preview", "")))
        for field in (self.update_stable, self.update_preview):
            field.setPlaceholderText("GitHub stable releases")
        self.preview_builds = QCheckBox("Use preview update channel"); self.preview_builds.setChecked(bool(options.get("preview_builds", False)))
        self.automation_port = QSpinBox(); self.automation_port.setRange(0, 65535); self.automation_port.setSpecialValueText("Disabled"); self.automation_port.setValue(options.get("automation_port", 0))
        form = QFormLayout(); form.addRow("Bridge launcher", self.bridge); form.addRow("Linux IDE command", self.ide); form.addRow("P4V command", self.p4v); form.addRow("p4 command", self.p4); form.addRow("Terminal command", self.terminal); form.addRow("Workspace tab label", self.tab_label); form.addRow(self.startup); form.addRow(self.minimize_to_tray); form.addRow(self.notifications)
        form.addRow("Stable package manifest URL", self.update_stable)
        form.addRow("Preview package manifest URL", self.update_preview)
        form.addRow(self.preview_builds)
        form.addRow("Loopback UGS automation port (Windows default 30422)", self.automation_port)
        contents = QWidget(); contents.setLayout(form); scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setWidget(contents)
        self.appearance = ThemeEditor(options, system_palette, self)
        tabs = QTabWidget()
        tabs.addTab(scroll, "General")
        tabs.addTab(self.appearance, "Appearance")
        layout = QVBoxLayout(self); layout.addWidget(tabs); layout.addWidget(self._buttons())

    def value(self) -> dict[str, Any]:
        result = deepcopy(self._options); result.update({"bridge": self.bridge.text().strip(), "ide": self.ide.text().strip(), "p4v": self.p4v.text().strip(), "p4": self.p4.text().strip(), "terminal": self.terminal.text().strip(), "tab_label": self.tab_label.currentText(), "startup": self.startup.isChecked(), "minimize_to_tray": self.minimize_to_tray.isChecked(), "notifications": self.notifications.isChecked(), "update_stable": self.update_stable.text().strip(), "update_preview": self.update_preview.text().strip(), "preview_builds": self.preview_builds.isChecked(), "automation_port": self.automation_port.value()})
        result.update(self.appearance.value())
        return result


class _FilterCheckBox(QCheckBox):
    """Display the effective choice while preserving an optional saved override."""

    def __init__(self, label: str, inherited: bool, override: bool | None, paths: str):
        super().__init__()
        self.setAccessibleName(label)
        self.inherited = inherited
        self.override = override
        self.paths = paths
        self.preset_value: bool | None = None
        self.toggled.connect(self._toggled)
        self._refresh()

    def _toggled(self, checked: bool):
        self.override = None if checked == self.inherited else checked
        self._refresh()

    def set_inherited(self, enabled: bool):
        self.inherited = enabled
        self._refresh()

    def set_preset(self, enabled: bool | None):
        self.preset_value = enabled
        self.setEnabled(enabled is None)
        self._refresh()

    def _refresh(self):
        effective = next(value for value in (self.preset_value, self.override, self.inherited) if value is not None)
        self.blockSignals(True)
        self.setChecked(effective)
        self.blockSignals(False)
        state = "Set by the selected preset" if self.preset_value is not None else "Inherited" if self.override is None else "Overridden at this scope"
        self.setToolTip("\n".join(part for part in (state, self.paths) if part))


def _category_settings(settings: dict[str, Any]) -> dict[str, tuple[str, bool]]:
    entries = {}
    for key, enabled in (("IncludeCategories", True), ("ExcludeCategories", False)):
        for value in settings.get(key, settings.get(key[0].lower() + key[1:], [])) or []:
            identifier = str(value)
            entries[identifier.casefold()] = (identifier, enabled)
    return entries


class FilterDialog(_Dialog):
    def __init__(self, snapshot: dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Sync Filters")
        self.resize(690, 580)
        self._global = _filter_setting(snapshot, "global")
        self._workspace = _filter_setting(snapshot, "workspace")
        self._category_controls: dict[str, tuple[_FilterCheckBox, _FilterCheckBox]] = {}
        self._bool_controls: dict[str, tuple[_FilterCheckBox, _FilterCheckBox]] = {}

        preset_data = snapshot.get("presets") or {}
        self._presets = preset_data if isinstance(preset_data, dict) else {
            entry["Name"]: entry for entry in preset_data if isinstance(entry, dict) and entry.get("Name")
        }
        self._original_preset = _setting(snapshot, "project").get("Preset") or snapshot.get("preset") or ""
        self.preset = QComboBox()
        self.preset.addItem("(none)", "")
        for name in sorted(self._presets, key=str.casefold):
            self.preset.addItem(name, name)
        if self._original_preset and self.preset.findData(self._original_preset) < 0:
            self.preset.addItem(self._original_preset, self._original_preset)
        self.preset.setCurrentIndex(self.preset.findData(self._original_preset))
        preset_row = QFormLayout()
        preset_row.addRow("Project preset", self.preset)

        content = QWidget()
        layout = QVBoxLayout(content)
        categories = snapshot.get("categories") or {}
        category_rows = categories.items() if isinstance(categories, dict) else (("", row) for row in categories)
        category_group, grid = self._checkbox_group("Categories")
        global_settings = _category_settings(self._global)
        workspace_settings = _category_settings(self._workspace)
        visible = [(key, category) for key, category in category_rows if isinstance(category, dict) and not category.get("Hidden")]
        visible.sort(key=lambda item: str(item[1].get("Name", item[0])).casefold())
        for index, (key, category) in enumerate(visible, 1):
            identifier = str(category.get("UniqueId") or category.get("Id") or category.get("id") or key)
            if not identifier:
                continue
            label = str(category.get("Name") or category.get("name") or identifier)
            paths = "\n".join(_line_list(category.get("Paths", category.get("paths"))))
            default = category.get("Enable", True)
            global_override = global_settings.get(identifier.casefold(), ("", None))[1]
            workspace_override = workspace_settings.get(identifier.casefold(), ("", None))[1]
            self._category_controls[identifier] = self._add_checkboxes(
                grid, index, label, default, global_override, workspace_override, paths,
            )
        if not self._category_controls:
            grid.addWidget(QLabel("This workspace defines no visible sync categories."), 1, 0, 1, 3)
        layout.addWidget(category_group)

        project_group, project_grid = self._checkbox_group("Project file rules")
        names = ("Sync all projects", "Sync local projects", "Include all projects in generated solution", "Generate a project-specific solution")
        for row, (field, label) in enumerate(zip(FILTER_BOOLEAN_FIELDS, names), 1):
            self._bool_controls[field] = self._add_checkboxes(
                project_grid, row, label, False, self._global.get(field), self._workspace.get(field),
            )
        layout.addWidget(project_group)
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)

        self.global_view = QPlainTextEdit("\n".join(_line_list(self._global.get("View", self._global.get("view", [])))))
        self.workspace_view = QPlainTextEdit("\n".join(_line_list(self._workspace.get("View", self._workspace.get("view", [])))))
        views = QWidget()
        views_layout = QFormLayout(views)
        views_layout.addRow("Global paths", self.global_view)
        views_layout.addRow("Workspace paths", self.workspace_view)
        self.combined = QPlainTextEdit("\n".join(_line_list(snapshot.get("combinedFilter", []))))
        self.combined.setReadOnly(True)
        self.combined.setPlaceholderText("Current combined filter supplied by UGS")
        tabs = QTabWidget()
        tabs.addTab(scroll, "Categories and rules")
        tabs.addTab(views, "Custom paths")
        tabs.addTab(self.combined, "Saved effective filter")
        outer = QVBoxLayout(self)
        outer.addLayout(preset_row)
        explanation = QLabel("Checked categories are included. Workspace choices follow Global until you override them.")
        explanation.setWordWrap(True)
        outer.addWidget(explanation)
        outer.addWidget(tabs)
        outer.addWidget(self._buttons())
        self.preset.currentIndexChanged.connect(self._apply_preset)
        self._apply_preset()

    @staticmethod
    def _checkbox_group(title: str) -> tuple[QGroupBox, QGridLayout]:
        group = QGroupBox(title)
        grid = QGridLayout(group)
        grid.setColumnStretch(0, 1)
        for col, header in enumerate(("Include", "Global", "Workspace")):
            grid.addWidget(QLabel(header), 0, col)
        return group, grid

    @staticmethod
    def _add_checkboxes(grid, row, label, default, global_override, workspace_override, paths=""):
        name = QLabel(label)
        name.setToolTip(paths)
        grid.addWidget(name, row, 0)
        global_check = _FilterCheckBox(f"Global: {label}", default, global_override, paths)
        workspace_check = _FilterCheckBox(f"Workspace: {label}", global_check.isChecked(), workspace_override, paths)
        global_check.toggled.connect(workspace_check.set_inherited)
        grid.addWidget(global_check, row, 1, Qt.AlignmentFlag.AlignCenter)
        grid.addWidget(workspace_check, row, 2, Qt.AlignmentFlag.AlignCenter)
        return global_check, workspace_check

    def _apply_preset(self):
        preset = self._presets.get(self.preset.currentData()) or {}
        categories = {key.casefold(): value for key, value in (preset.get("Categories") or {}).items()}
        for identifier, (_, workspace_check) in self._category_controls.items():
            override = categories.get(identifier.casefold()) or {}
            workspace_check.set_preset(override.get("Enabled"))

    def _result_filter(self, scope: str, original: dict[str, Any], view: QPlainTextEdit) -> dict[str, Any]:
        result = deepcopy(original)
        entries = _category_settings(original)
        index = 0 if scope == "global" else 1
        for identifier, controls in self._category_controls.items():
            override = controls[index].override
            if override is None:
                entries.pop(identifier.casefold(), None)
            else:
                entries[identifier.casefold()] = (identifier, override)
        result["IncludeCategories"] = [identifier for identifier, enabled in entries.values() if enabled]
        result["ExcludeCategories"] = [identifier for identifier, enabled in entries.values() if not enabled]
        result["View"] = _line_list(view.toPlainText())
        for field, controls in self._bool_controls.items():
            result[field] = controls[index].override
        return result

    def payload(self) -> dict[str, Any]:
        payload = {
            "globalFilter": self._result_filter("global", self._global, self.global_view),
            "workspaceFilter": self._result_filter("workspace", self._workspace, self.workspace_view),
        }
        preset = self.preset.currentData() or ""
        if preset != self._original_preset:
            payload["preset"] = preset
        return payload


class _BuildStepEditor(_Dialog):
    def __init__(self, step: dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent); self.setWindowTitle("Build step"); self._step = deepcopy(step); self._fields: dict[str, QWidget] = {}
        form = QFormLayout()
        for field in ("UniqueId", "OrderIndex", "Description", "StatusText", "EstimatedDuration", "Type", "Target", "Platform", "Configuration", "FileName", "WorkingDir", "Arguments", "StatusPanelLink", "Requires", "LocalCompileRequires", "ToolId"):
            value = step.get(field, "")
            if field in ("OrderIndex", "EstimatedDuration"):
                widget = QSpinBox(); widget.setRange(-1 if field == "OrderIndex" else 1, 999999); widget.setValue(int(value or (0 if field == "OrderIndex" else 1)))
            elif field == "Type":
                widget = QComboBox(); widget.addItems(["Compile", "Cook", "Other"]); widget.setCurrentText(str(value or "Other"))
            else:
                widget = QLineEdit(";".join(value) if isinstance(value, list) else str(value or ""))
                if field == "UniqueId": widget.setReadOnly(True)
            self._fields[field] = widget; form.addRow(field, widget)
        for field in ("UseLogWindow", "NormalSync", "ScheduledSync"):
            widget = QCheckBox(); widget.setChecked(bool(step.get(field, True))); self._fields[field] = widget; form.addRow(field, widget)
        scroll = QScrollArea(); content = QWidget(); content.setLayout(form); scroll.setWidget(content); scroll.setWidgetResizable(True); layout = QVBoxLayout(self); layout.addWidget(scroll); layout.addWidget(self._buttons())

    def value(self) -> dict[str, Any]:
        result = deepcopy(self._step)
        for field, widget in self._fields.items():
            if isinstance(widget, QCheckBox): result[field] = widget.isChecked()
            elif isinstance(widget, QSpinBox): result[field] = widget.value()
            elif isinstance(widget, QComboBox): result[field] = widget.currentText()
            else: result[field] = widget.text().strip()
        return result


class BuildStepsDialog(_Dialog):
    def __init__(self, snapshot: dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent); self.setWindowTitle("Build Steps"); values = snapshot.get("buildSteps", snapshot.get("BuildSteps", [])); self.steps = [_build_step_dict(value, index) for index, value in enumerate(values if isinstance(values, list) else [])]; self._project_ids = set(snapshot.get("projectStepIds") or [])
        self.table = QTableWidget(0, 6); self.table.setHorizontalHeaderLabels(["Order", "Description", "Type", "Target / file", "Platform", "Configuration"]); self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows); self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        buttons = QHBoxLayout();
        for text, action in (("Add", self._add), ("Edit", self._edit), ("Delete", self._delete), ("Move up", lambda: self._move(-1)), ("Move down", lambda: self._move(1))): button = QPushButton(text); button.clicked.connect(action); buttons.addWidget(button)
        layout = QVBoxLayout(self); layout.addWidget(QLabel("Custom tools must use Linux commands and paths; .bat/.cmd and drive-letter paths are rejected.")); layout.addWidget(self.table); layout.addLayout(buttons); layout.addWidget(self._buttons()); self._refresh()

    def _refresh(self) -> None:
        self.table.setRowCount(len(self.steps))
        for row, step in enumerate(self.steps):
            values = [step["OrderIndex"], step["Description"], step["Type"], step["Target"] if step["Type"] == "Compile" else step["FileName"], step["Platform"], step["Configuration"]]
            for column, value in enumerate(values): self.table.setItem(row, column, QTableWidgetItem(str(value or "")))
        self.table.resizeColumnsToContents()

    def _selected(self) -> int:
        return self.table.currentRow()

    def _add(self) -> None:
        editor = _BuildStepEditor(_build_step_dict({}, len(self.steps)), self)
        if editor.exec(): self.steps.append(editor.value()); self._renumber(); self._refresh()

    def _edit(self) -> None:
        row = self._selected()
        if row < 0: return
        editor = _BuildStepEditor(self.steps[row], self)
        if editor.exec(): self.steps[row] = editor.value(); self._refresh()

    def _delete(self) -> None:
        row = self._selected()
        if row >= 0 and self.steps[row]["UniqueId"] in self._project_ids:
            QMessageBox.information(self, "Project-defined step", "Disable its normal/scheduled flags instead of deleting a project-defined step."); return
        if row >= 0: self.steps.pop(row); self._renumber(); self._refresh()

    def _move(self, delta: int) -> None:
        row = self._selected(); target = row + delta
        if row < 0 or target < 0 or target >= len(self.steps): return
        self.steps[row], self.steps[target] = self.steps[target], self.steps[row]; self._renumber(); self._refresh(); self.table.selectRow(target)

    def _renumber(self) -> None:
        for index, step in enumerate(self.steps): step["OrderIndex"] = index

    def _validate(self, step: dict[str, Any]) -> None:
        try: uuid.UUID(str(step["UniqueId"]))
        except (ValueError, TypeError, AttributeError) as error: raise ValueError(f"Invalid build step UniqueId: {step.get('UniqueId')}") from error
        for field in ("Requires", "LocalCompileRequires"):
            for identifier in _line_list(str(step.get(field, "")).replace(";", "\n")):
                try: uuid.UUID(identifier)
                except ValueError as error: raise ValueError(f"{field} must contain semicolon-separated GUIDs.") from error
        kind = str(step.get("Type", "Other")); required = ("Target", "Platform", "Configuration") if kind == "Compile" else ("FileName",)
        if kind not in ("Compile", "Cook", "Other") or any(not str(step.get(field, "")).strip() for field in required): raise ValueError(f"{kind} build step is incomplete.")
        for field in ("FileName", "WorkingDir"):
            value = str(step.get(field, ""));
            if value and (re.search(r"^[A-Za-z]:[\\/]", value) or "\\" in value or value.lower().endswith((".bat", ".cmd"))): raise ValueError(f"{field} must be a Linux command/path, not a Windows path or batch file.")

    def payload(self) -> dict[str, Any]:
        self._renumber()
        for step in self.steps: self._validate(step)
        return {"buildSteps": [_config_object(step) for step in self.steps]}

    def accept(self) -> None:
        try: self.payload()
        except ValueError as error: QMessageBox.warning(self, "Invalid build step", str(error)); return
        super().accept()


class ArchiveDialog(_Dialog):
    def __init__(self, snapshot: dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent); self.setWindowTitle("Archive channels"); self._settings = deepcopy(snapshot.get("archiveSettings", (snapshot.get("project") or {}).get("Archives", [])))
        self._channels = snapshot.get("archives", []) if isinstance(snapshot.get("archives", []), list) else []
        self.list = QListWidget(); self._dirty_types: set[str] = set()
        settings = {str(item.get("Type", "")): item for item in self._settings if isinstance(item, dict)}
        chosen = {}
        for channel_type, setting in settings.items():
            available = [str(channel.get("Name", "")) for channel in self._channels if channel.get("Type") == channel_type]
            if setting.get("Enabled") and available:
                preferences = setting.get("Order") or []
                chosen[channel_type] = min(available, key=lambda name: preferences.index(name) if name in preferences else len(preferences))
        for channel in self._channels:
            if not isinstance(channel, dict): continue
            name, channel_type = str(channel.get("Name", channel.get("name", ""))), str(channel.get("Type", channel.get("type", "")))
            item = QListWidgetItem(f"{name} ({channel_type})"); item.setData(Qt.ItemDataRole.UserRole, (name, channel_type)); item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable); enabled = chosen.get(channel_type) == name; item.setCheckState(Qt.CheckState.Checked if enabled else Qt.CheckState.Unchecked); self.list.addItem(item)
        self.list.itemChanged.connect(self._changed)
        layout = QVBoxLayout(self); layout.addWidget(QLabel("Select at most one channel of each archive type.")); layout.addWidget(self.list); layout.addWidget(self._buttons())

    def _changed(self, item: QListWidgetItem) -> None:
        _, channel_type = item.data(Qt.ItemDataRole.UserRole)
        self._dirty_types.add(channel_type)
        if item.checkState() != Qt.CheckState.Checked: return
        for row in range(self.list.count()):
            other = self.list.item(row)
            if other is not item and other.checkState() == Qt.CheckState.Checked and other.data(Qt.ItemDataRole.UserRole)[1] == channel_type: other.setCheckState(Qt.CheckState.Unchecked)

    def selected_channels(self) -> list[str]:
        return [item.data(Qt.ItemDataRole.UserRole)[0] for row in range(self.list.count()) if (item := self.list.item(row)).checkState() == Qt.CheckState.Checked]

    def payload(self) -> dict[str, Any]:
        selected: dict[str, list[str]] = {}
        for row in range(self.list.count()):
            item = self.list.item(row)
            if item.checkState() == Qt.CheckState.Checked:
                name, channel_type = item.data(Qt.ItemDataRole.UserRole); selected.setdefault(channel_type, []).append(name)
        if any(len(names) > 1 for names in selected.values()): raise ValueError("Only one archive channel may be selected per type.")
        ordered_types = [str(item.get("Type", "")) for item in self._settings if isinstance(item, dict)]
        ordered_types.extend(kind for kind in selected if kind not in ordered_types)
        existing = {str(item.get("Type")): item for item in self._settings if isinstance(item, dict)}
        return {"archives": [deepcopy(existing[kind]) if kind in existing and kind not in self._dirty_types else {"Enabled": bool(selected.get(kind)), "Type": kind, "Order": selected.get(kind, []) + [name for name in existing.get(kind, {}).get("Order", []) if name not in selected.get(kind, [])]} for kind in ordered_types if kind]}


class ChoicesDialog(_Dialog):
    def __init__(self, title: str, items: list[dict[str, Any]], parent: QWidget | None = None):
        super().__init__(parent); self.setWindowTitle(title); self.table = QTableWidget(0, 4); self.table.setHorizontalHeaderLabels(["Select", "Path", "Action", "Identifier"])
        for row, entry in enumerate(items):
            self.table.insertRow(row); check = QTableWidgetItem(); check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled); check.setCheckState(Qt.CheckState.Checked if entry.get("selected", False) else Qt.CheckState.Unchecked); check.setData(Qt.ItemDataRole.UserRole, str(entry.get("id", entry.get("path", "")))); self.table.setItem(row, 0, check); self.table.setItem(row, 1, QTableWidgetItem(str(entry.get("path", "")))); self.table.setItem(row, 2, QTableWidgetItem(str(entry.get("action", "")))); self.table.setItem(row, 3, QTableWidgetItem(str(entry.get("id", ""))))
        self.table.resizeColumnsToContents(); layout = QVBoxLayout(self); layout.addWidget(QLabel("Review every delete or clobber action before confirming.")); layout.addWidget(self.table); layout.addWidget(self._buttons())

    def selected_ids(self) -> list[str]:
        return [str(self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)) for row in range(self.table.rowCount()) if self.table.item(row, 0).checkState() == Qt.CheckState.Checked]


class WorkspaceCleanupDialog(_Dialog):
    def __init__(self, preview: dict[str, Any], request, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Clean Workspace")
        self.resize(820, 560)
        self.request = request
        self.token = preview["token"]
        self.root_id = preview["root"]
        self.total, self.selected = preview["total"], preview["selected"]
        self.items = {}
        self.loaded = set()
        self.busy = False
        self.closed = False
        self.finished.connect(lambda _: setattr(self, "closed", True))
        self.tree = QTreeWidget()
        self.tree.setAccessibleName("Workspace cleanup tree")
        self.tree.setHeaderLabels(["Workspace path", "Action"])
        self.tree.setUniformRowHeights(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Review the checked files and folders before cleaning."))
        self.presets = QWidget()
        presets = QHBoxLayout(self.presets)
        presets.setContentsMargins(0, 0, 0, 0)
        for label, selection in (("Use Defaults", "defaults"), ("Missing Files", "missing"), ("Empty Folders", "empty"), ("Select All", "all"), ("Clear Selection", "none")):
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, selection=selection: self.apply_selection(selection))
            presets.addWidget(button)
        presets.addStretch()
        layout.addWidget(self.presets)
        layout.addWidget(self.tree, 1)
        self.summary = QLabel()
        layout.addWidget(self.summary)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.clean = buttons.addButton("Clean Selected", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.add_page(self.root_id, 0, preview["page"])
        self.tree.itemExpanded.connect(self.expand_folder)
        self.tree.itemClicked.connect(self.load_more)
        self.tree.itemActivated.connect(self.load_more)
        self.tree.itemChanged.connect(self.change_item)
        self.update_summary()

    def add_page(self, identifier, offset, page):
        parent = self.items.get(identifier, self.tree.invisibleRootItem())
        with QSignalBlocker(self.tree):
            if offset and parent.childCount():
                parent.removeChild(parent.child(parent.childCount() - 1))
            for entry in page["entries"]:
                label = {"delete": "Remove local file", "emptyDirectory": "Remove empty folder", "pruneDirectory": "Remove when empty"}.get(entry["action"], "")
                if entry["action"] == "sync":
                    label = "Restore synced version" if entry["existing"] else "Restore missing file"
                item = QTreeWidgetItem(parent, [entry["name"], label])
                self.items[entry["id"]] = item
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setData(0, Qt.ItemDataRole.UserRole, entry)
                self.set_check_count(item, entry["selected"])
                if entry["expandable"]:
                    item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
            if page["next"] is not None:
                more = QTreeWidgetItem(parent, ["Load more…"])
                more.setData(0, Qt.ItemDataRole.UserRole, {"parent": identifier, "offset": page["next"]})
        self.loaded.add(identifier)

    @staticmethod
    def set_check_count(item, count):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        data["selected"] = count
        item.setData(0, Qt.ItemDataRole.UserRole, data)
        state = Qt.CheckState.Unchecked if count == 0 else Qt.CheckState.Checked if count == data["total"] else Qt.CheckState.PartiallyChecked
        item.setCheckState(0, state)

    def expand_folder(self, item):
        if not (entry := item.data(0, Qt.ItemDataRole.UserRole)) or "id" not in entry:
            return
        if entry["id"] not in self.loaded:
            self.fetch_page(entry["id"], 0)

    def load_more(self, item, *_):
        entry = item.data(0, Qt.ItemDataRole.UserRole)
        if entry and "offset" in entry:
            self.fetch_page(entry["parent"], entry["offset"])

    def fetch_page(self, identifier, offset):
        self.send("cleanPage", lambda page: self.add_page(identifier, offset, page), node=identifier, offset=offset)

    def change_item(self, item, column):
        entry = item.data(0, Qt.ItemDataRole.UserRole)
        if self.busy or column != 0 or not entry or "id" not in entry:
            return
        checked = item.checkState(0) == Qt.CheckState.Checked

        def updated(value):
            self.selected = value["selected"]
            with QSignalBlocker(self.tree):
                pending = [item]
                while pending:
                    child = pending.pop()
                    data = child.data(0, Qt.ItemDataRole.UserRole)
                    if data and "total" in data:
                        self.set_check_count(child, data["total"] if checked else 0)
                        pending.extend(child.child(index) for index in range(child.childCount()))
                for update in value["updates"]:
                    if ancestor := self.items.get(update["id"]):
                        self.set_check_count(ancestor, update["selected"])

        self.send("cleanSelect", updated, revert=lambda: self.set_check_count(item, entry["selected"]),
                  node=entry["id"], checked=checked)

    def apply_selection(self, selection):
        def updated(value):
            self.selected = value["selected"]
            with QSignalBlocker(self.tree):
                self.tree.clear()
                self.items.clear()
                self.loaded.clear()
            self.add_page(self.root_id, 0, value["page"])

        self.send("cleanSelect", updated, preset=selection)

    def send(self, operation, done, *, revert=None, **payload):
        if self.busy or self.closed:
            return
        self.busy = True
        self.update_summary()

        def completed(value):
            if self.closed:
                return
            done(value)
            self.busy = False
            self.update_summary()

        def failed(value):
            if self.closed:
                return
            if revert:
                with QSignalBlocker(self.tree):
                    revert()
            self.busy = False
            self.update_summary()
            self.summary.setText(value.get("message", "Cleanup preview could not be updated."))

        self.request(operation, completed, on_error=failed, token=self.token, **payload)

    def update_summary(self):
        self.tree.setEnabled(not self.busy)
        self.presets.setEnabled(not self.busy and self.total > 0)
        self.clean.setEnabled(not self.busy and self.selected > 0)
        self.summary.setText(f"{self.selected:,} of {self.total:,} items selected" if self.total else "No cleanup candidates found.")

    def accept(self):
        if not self.busy and self.selected > 0:
            super().accept()


class ScheduleDialog(_Dialog):
    def __init__(self, profile: DesktopProfile, parent: QWidget | None = None, latest_types: list[dict] | None = None):
        super().__init__(parent); self.setWindowTitle("Schedule sync"); self.enabled = QCheckBox("Enable scheduled sync"); self.enabled.setChecked(profile.scheduled); self.time = QTimeEdit(); self.time.setDisplayFormat("HH:mm"); parsed = QTime.fromString(profile.schedule_time, "HH:mm"); self.time.setTime(parsed if parsed.isValid() else QTime(6, 0)); self.days: list[QCheckBox] = []; day_row = QWidget(); days_layout = QHBoxLayout(day_row); days_layout.setContentsMargins(0, 0, 0, 0)
        for index, label in enumerate(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")):
            check = QCheckBox(label); check.setChecked(index in profile.schedule_days); self.days.append(check); days_layout.addWidget(check)
        self.kind = QComboBox(); self.kind.addItems(list(dict.fromkeys(["LatestGoodChange", "LatestStarredChange", "LatestChange", *[item["Name"] for item in latest_types or []], profile.schedule_type or "LatestGoodChange"]))); self.kind.setCurrentText(profile.schedule_type if profile.schedule_type else "LatestGoodChange"); self.last_run = QLabel(profile.schedule_last or "Never"); self.build = QCheckBox("Build after sync"); self.build.setChecked(profile.build_after); self.run = QCheckBox("Run editor after sync"); self.run.setChecked(profile.run_after)
        form = QFormLayout(); form.addRow(self.enabled); form.addRow("Time", self.time); form.addRow("Days", day_row); form.addRow("Change type", self.kind); form.addRow("Last scheduled run", self.last_run); form.addRow(self.build); form.addRow(self.run); layout = QVBoxLayout(self); layout.addLayout(form); layout.addWidget(self._buttons())

    def apply(self, profile: DesktopProfile) -> None:
        profile.scheduled = self.enabled.isChecked(); profile.schedule_time = self.time.time().toString("HH:mm"); profile.schedule_days = [index for index, check in enumerate(self.days) if check.isChecked()]; profile.schedule_type = self.kind.currentText(); profile.build_after = self.build.isChecked(); profile.run_after = self.run.isChecked()


class JSONDialog(_Dialog):
    def __init__(self, title: str, value: Any, parent: QWidget | None = None, editable: bool = False):
        super().__init__(parent); self.setWindowTitle(title); self.editable = editable; self.text = QPlainTextEdit(json.dumps(value, indent=2, sort_keys=True)); self.text.setReadOnly(not editable); layout = QVBoxLayout(self); layout.addWidget(self.text); layout.addWidget(self._buttons())

    def value(self) -> Any:
        try: return json.loads(self.text.toPlainText())
        except json.JSONDecodeError as error: raise ValueError(f"Invalid JSON: {error.msg} at line {error.lineno}, column {error.colno}.") from error

    def accept(self) -> None:
        if self.editable:
            try: self.value()
            except ValueError as error: QMessageBox.warning(self, "Invalid JSON", str(error)); return
        super().accept()
