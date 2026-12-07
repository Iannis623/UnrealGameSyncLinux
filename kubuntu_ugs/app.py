"""Qt desktop application. Sync/build/filter semantics belong to the installed UGS CLI."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
import os
from pathlib import Path
import shlex
import subprocess
import sys

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPalette, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QMainWindow,
    QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QTabWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .core import Profile, changes_command, config_path, load_profiles, parse_changes, save_profiles, tokens, ugs_command
from .process import Job


GUIDE = """GETTING STARTED

1. Install Epic's Linux UGS CLI and Perforce's p4 CLI on the Kubuntu PC.
2. In Konsole, authenticate with p4 login and verify your server fingerprint with
   your administrator if p4 trust is needed. Initialize UGS for your project
   using your installed version's help. This application does not create clients.
3. Add a workspace profile. Set its folder to the directory in which UGS works.
   Set a Perforce depot/client scope for the changelist browser.
4. Click UGS help. Inspect your version's commands, then use e.g. sync -help
   in the command bar to verify sync arguments. Adjust action templates in
   Workspace settings if your version differs.
5. Refresh changes, select a changelist and sync. You review the exact command
   before a sync/build starts. All syncing is done by UGS, with its own config.

The initial templates are sync {change}, sync, build, and status. They are
editable conveniences, not a claim that every UGS version supports that syntax.
The command bar accepts UGS arguments, not a full command or shell script.
For example: -help. Quoted arguments support spaces; pipes/&& are not executed.

The table shows submitted changes for your configured p4 scope. It does not
claim a change is synced, verified, good, starred or backed by Linux binaries.
UGS status is shown as original text in the Activity pane.

Interactive authentication/setup must be completed in Konsole first. This GUI
closes command stdin; it will not accept passwords or interactive prompts.
Cancelling stops the job's process group on Linux. It does not roll back files
already synced or build outputs already written. Re-run UGS to recover.
"""


class ProfileDialog(QDialog):
    def __init__(self, profile: Profile, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Workspace settings")
        self.resize(700, 560)
        self.original = profile
        self.fields: dict[str, QLineEdit] = {}
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)
        sections = [
            ("Workspace", [
                ("name", "Profile name", "My game · Main"),
                ("directory", "UGS working directory", "/home/you/work/MyGame"),
                ("ugs", "UGS launcher", 'ugs or dotnet "/path/to/ugs.dll"'),
                ("p4", "Perforce launcher", "p4"),
                ("scope", "Changelist scope", "//depot/Main/... or //my-client/..."),
            ]),
            ("Perforce", [
                ("port", "P4PORT", "Blank inherits existing environment / P4CONFIG"),
                ("user", "P4USER", "Blank inherits existing environment / P4CONFIG"),
                ("client", "P4CLIENT", "Blank inherits existing environment / P4CONFIG"),
            ]),
            ("Actions", [
                ("sync_selected", "Sync selected arguments", "sync {change}"),
                ("sync_latest", "Sync latest arguments", "sync"),
                ("build", "Build arguments", "build"),
                ("status", "Status arguments", "status"),
                ("editor", "Editor executable path", "/path/to/Engine/Binaries/Linux/UnrealEditor"),
                ("project", "Project file (optional)", "/path/to/MyGame.uproject"),
            ]),
        ]
        for title, fields in sections:
            tab = QWidget()
            form = QFormLayout(tab)
            form.setVerticalSpacing(14)
            for key, label, placeholder in fields:
                edit = QLineEdit(getattr(profile, key))
                edit.setPlaceholderText(placeholder)
                edit.setClearButtonEnabled(True)
                self.fields[key] = edit
                if key in ("directory", "editor", "project"):
                    row = QWidget()
                    horizontal = QHBoxLayout(row)
                    horizontal.setContentsMargins(0, 0, 0, 0)
                    horizontal.addWidget(edit)
                    browse = QPushButton("Browse…")
                    browse.clicked.connect(lambda checked=False, k=key: self.browse(k))
                    horizontal.addWidget(browse)
                    form.addRow(label, row)
                else:
                    form.addRow(label, edit)
            note = QLabel({
                "Workspace": "The UGS folder must already be initialized for this project.\nChangelist scope controls browsing only; UGS controls sync scope.",
                "Perforce": "Overrides are passed to both UGS and p4. No passwords are stored.\nUGS may also have its own saved connection settings; ensure they agree.",
                "Actions": "Check these templates against your installed UGS help.\nOnly {change} is substituted. Leave an action blank to disable it.\nEditor launches independently and remains open when this app closes.",
            }[title])
            note.setWordWrap(True)
            note.setObjectName("muted")
            form.addRow(note)
            tabs.addTab(tab, title)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.validate)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def browse(self, key: str):
        if key == "directory":
            value = QFileDialog.getExistingDirectory(self, "UGS working directory", self.fields[key].text())
        else:
            value, _ = QFileDialog.getOpenFileName(self, "Choose file", self.fields[key].text())
        if value:
            self.fields[key].setText(value)

    def value(self) -> Profile:
        data = asdict(self.original)
        data.update({key: field.text().strip() for key, field in self.fields.items()})
        return Profile(**data)

    def validate(self):
        try:
            profile = self.value()
            if not profile.name:
                raise ValueError("Give this workspace a name.")
            profile.cwd()
            tokens(profile.ugs)
            tokens(profile.p4)
            if profile.scope:
                changes_command(profile)
            for action in (profile.sync_selected, profile.sync_latest, profile.build, profile.status):
                if action:
                    ugs_command(profile, action, "1")
        except ValueError as exc:
            QMessageBox.warning(self, "Check workspace", str(exc))
            return
        self.accept()


class Window(QMainWindow):
    def __init__(self, store: Path | None = None):
        super().__init__()
        self.store = store or config_path()
        self.profiles: list[Profile] = []
        self.store_error = ""
        self.job: Job | None = None
        self.job_kind = ""
        self.closing = False
        self.changes = []
        self.setWindowTitle("UGS for Kubuntu · Independent frontend")
        self.resize(1260, 880)
        self.setMinimumSize(930, 650)
        try:
            self.profiles, active = load_profiles(self.store)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.store_error = f"Could not load {self.store}:\n{exc}\n\nThe file is preserved. Fix or move it, then restart the app. Saving is disabled."
            active = ""
        self.build_ui()
        for profile in self.profiles:
            self.profile_list.addItem(profile.name)
        index = next((i for i, p in enumerate(self.profiles) if p.id == active), 0)
        self.profile_list.setCurrentRow(index if self.profiles else -1)
        self.select_profile()
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.poll_job)
        self.timer.start()
        if self.store_error:
            QTimer.singleShot(0, lambda: self.error(self.store_error))

    def build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(20)
        sidebar = QWidget()
        sidebar.setFixedWidth(220)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(0, 0, 0, 0)
        brand = QLabel("UGS  /  KUBUNTU")
        brand.setObjectName("brand")
        side.addWidget(brand)
        side.addWidget(QLabel("WORKSPACES"))
        self.profile_list = QListWidget()
        self.profile_list.currentRowChanged.connect(self.select_profile)
        side.addWidget(self.profile_list, 1)
        self.add_button = QPushButton("+  Add workspace")
        self.add_button.clicked.connect(self.add_profile)
        side.addWidget(self.add_button)
        self.settings_button = QPushButton("Workspace settings")
        self.settings_button.clicked.connect(self.edit_profile)
        side.addWidget(self.settings_button)
        self.remove_button = QPushButton("Remove profile")
        self.remove_button.clicked.connect(self.remove_profile)
        side.addWidget(self.remove_button)
        guide = QPushButton("Getting started")
        guide.clicked.connect(self.show_guide)
        side.addWidget(guide)
        label = QLabel("Independent Qt frontend\nPowered by your UGS CLI")
        label.setObjectName("muted")
        side.addWidget(label)
        layout.addWidget(sidebar)
        content = QVBoxLayout()
        content.setSpacing(12)
        layout.addLayout(content, 1)
        self.title = QLabel("Connect a workspace")
        self.title.setObjectName("title")
        content.addWidget(self.title)
        self.subtitle = QLabel()
        self.subtitle.setTextFormat(Qt.TextFormat.PlainText)
        self.subtitle.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.subtitle.setWordWrap(True)
        self.subtitle.setObjectName("muted")
        content.addWidget(self.subtitle)
        bar = QHBoxLayout()
        self.refresh_button = QPushButton("Refresh changes")
        self.refresh_button.clicked.connect(self.refresh_changes)
        self.help_button = QPushButton("UGS help")
        self.help_button.clicked.connect(lambda: self.run_ugs("-help", "help"))
        self.status_button = QPushButton("UGS status")
        self.status_button.clicked.connect(lambda: self.action("status"))
        self.folder_button = QPushButton("Open folder")
        self.folder_button.clicked.connect(self.open_folder)
        for button in (self.refresh_button, self.help_button, self.status_button, self.folder_button):
            bar.addWidget(button)
        bar.addStretch()
        content.addLayout(bar)
        self.scope_label = QLabel("Add a workspace to get started.")
        self.scope_label.setObjectName("muted")
        self.scope_label.setWordWrap(True)
        content.addWidget(self.scope_label)
        split = QSplitter(Qt.Orientation.Vertical)
        upper = QWidget()
        upper_layout = QVBoxLayout(upper)
        upper_layout.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter by changelist, author or description…")
        self.search.textChanged.connect(self.filter_changes)
        upper_layout.addWidget(self.search)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Changelist", "Submitted (local)", "Author", "Description"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 95)
        self.table.setColumnWidth(1, 155)
        self.table.setColumnWidth(2, 110)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        upper_layout.addWidget(self.table, 1)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMaximumHeight(95)
        self.detail.setPlaceholderText("Select a changelist to read its full description.")
        upper_layout.addWidget(self.detail)
        actions = QHBoxLayout()
        self.sync_selected_button = QPushButton("Sync selected")
        self.sync_selected_button.setObjectName("primary")
        self.sync_selected_button.clicked.connect(lambda: self.action("sync_selected"))
        self.sync_latest_button = QPushButton("Sync latest")
        self.sync_latest_button.clicked.connect(lambda: self.action("sync_latest"))
        self.build_button = QPushButton("Build")
        self.build_button.clicked.connect(lambda: self.action("build"))
        self.launch_button = QPushButton("Launch editor ↗")
        self.launch_button.clicked.connect(self.launch_editor)
        for button in (self.sync_selected_button, self.sync_latest_button, self.build_button, self.launch_button):
            actions.addWidget(button)
        actions.addStretch()
        upper_layout.addLayout(actions)
        split.addWidget(upper)
        lower = QWidget()
        lower_layout = QVBoxLayout(lower)
        lower_layout.setContentsMargins(0, 0, 0, 0)
        activity_bar = QHBoxLayout()
        activity_bar.addWidget(QLabel("ACTIVITY"))
        activity_bar.addStretch()
        save = QPushButton("Save visible log…")
        save.clicked.connect(self.save_log)
        activity_bar.addWidget(save)
        clear = QPushButton("Clear")
        clear.clicked.connect(lambda: self.log.clear())
        activity_bar.addWidget(clear)
        lower_layout.addLayout(activity_bar)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(3000)
        self.log.setFont(QFont("monospace", 10))
        self.log.setPlaceholderText("UGS and Perforce output will appear here. No commands run automatically.")
        lower_layout.addWidget(self.log, 1)
        command_bar = QHBoxLayout()
        self.arguments = QLineEdit()
        self.arguments.setPlaceholderText("UGS arguments, e.g. -help or sync -help")
        self.arguments.returnPressed.connect(self.custom_command)
        command_bar.addWidget(self.arguments, 1)
        self.run_button = QPushButton("Run UGS…")
        self.run_button.clicked.connect(self.custom_command)
        command_bar.addWidget(self.run_button)
        lower_layout.addLayout(command_bar)
        split.addWidget(lower)
        split.setSizes([430, 240])
        content.addWidget(split, 1)
        footer = QHBoxLayout()
        self.state = QLabel("Ready · no task running")
        footer.addWidget(self.state, 1)
        self.cancel_button = QPushButton("Cancel task")
        self.cancel_button.clicked.connect(self.cancel_job)
        footer.addWidget(self.cancel_button)
        content.addLayout(footer)

    @property
    def profile(self) -> Profile | None:
        index = self.profile_list.currentRow()
        return self.profiles[index] if 0 <= index < len(self.profiles) else None

    def error(self, text):
        QMessageBox.warning(self, "UGS for Kubuntu", str(text))

    def persist(self, profiles: list[Profile], active: str) -> bool:
        if self.store_error:
            self.error(self.store_error)
            return False
        try:
            save_profiles(self.store, profiles, active)
        except OSError as exc:
            self.error(f"Could not save profiles: {exc}")
            return False
        return True

    def add_profile(self):
        dialog = ProfileDialog(Profile(), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            profile = dialog.value()
            if self.persist(self.profiles + [profile], profile.id):
                self.profiles.append(profile)
                self.profile_list.addItem(profile.name)
                self.profile_list.setCurrentRow(len(self.profiles) - 1)

    def edit_profile(self):
        if not self.profile:
            return
        dialog = ProfileDialog(self.profile, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            index = self.profile_list.currentRow()
            profile = dialog.value()
            updated = list(self.profiles)
            updated[index] = profile
            if self.persist(updated, profile.id):
                self.profiles = updated
                self.profile_list.item(index).setText(profile.name)
                self.select_profile()

    def remove_profile(self):
        profile = self.profile
        if not profile:
            return
        if QMessageBox.question(self, "Remove profile", "Remove this saved profile? Workspace files are unaffected.") != QMessageBox.StandardButton.Yes:
            return
        index = self.profile_list.currentRow()
        updated = [p for p in self.profiles if p.id != profile.id]
        if self.persist(updated, updated[0].id if updated else ""):
            self.profile_list.blockSignals(True)
            self.profiles = updated
            self.profile_list.takeItem(index)
            self.profile_list.setCurrentRow(0 if updated else -1)
            self.profile_list.blockSignals(False)
            self.select_profile()

    def select_profile(self, *_):
        profile = self.profile
        self.title.setText(profile.name if profile else "Connect a workspace")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.subtitle.setText(profile.directory if profile else "Add a profile for an initialized UnrealGameSync workspace.")
        self.scope_label.setText(f"Submitted changes · {profile.scope or 'set a scope in Workspace settings'} · newest 100" if profile else "Your workspaces and commands stay on this computer.")
        self.changes = []
        self.table.setRowCount(0)
        self.detail.clear()
        self.search.clear()
        self.update_controls()

    def update_controls(self):
        idle = self.job is None
        profile = self.profile
        available = idle and profile is not None
        self.profile_list.setEnabled(idle)
        self.add_button.setEnabled(idle and not self.store_error)
        self.settings_button.setEnabled(available and not self.store_error)
        self.remove_button.setEnabled(available and not self.store_error)
        for button in (self.refresh_button, self.help_button, self.folder_button, self.run_button, self.arguments):
            button.setEnabled(available)
        for button, action in ((self.status_button, "status"), (self.sync_latest_button, "sync_latest"), (self.build_button, "build")):
            button.setEnabled(bool(available and getattr(profile, action, "")))
        self.sync_selected_button.setEnabled(bool(available and profile.sync_selected and self.selected_change()))
        self.launch_button.setEnabled(bool(available and profile.editor))
        self.cancel_button.setEnabled(not idle and not self.job.cancelled)

    def selected_change(self) -> str:
        row = self.table.currentRow()
        if row < 0 or self.table.isRowHidden(row):
            return ""
        item = self.table.item(row, 0)
        return item.text() if item else ""

    def selection_changed(self):
        number = self.selected_change()
        change = next((c for c in self.changes if str(c.number) == number), None)
        self.detail.setPlainText(change.description if change else "")
        self.update_controls()

    def filter_changes(self, text: str):
        for row, change in enumerate(self.changes):
            self.table.setRowHidden(row, text.casefold() not in f"{change.number} {change.user} {change.description}".casefold())
        self.selection_changed()

    def write_log(self, text: str):
        self.log.moveCursor(QTextCursor.MoveOperation.End)
        self.log.insertPlainText(text)
        # Also cap pathological single-line output; block count alone is insufficient.
        if self.log.document().characterCount() > 500_000:
            cursor = QTextCursor(self.log.document())
            cursor.setPosition(0)
            cursor.setPosition(self.log.document().characterCount() - 400_000, QTextCursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()
        self.log.moveCursor(QTextCursor.MoveOperation.End)

    def start_job(self, argv: list[str], kind: str, confirm: bool = False):
        profile = self.profile
        if self.job or profile is None:
            return
        try:
            cwd = profile.cwd()
            if confirm:
                dialog = QMessageBox(self)
                dialog.setWindowTitle("Run UGS command")
                dialog.setIcon(QMessageBox.Icon.Question)
                dialog.setText(f"Run this command in {profile.name}?")
                dialog.setInformativeText(f"Folder: {cwd}\n\n{shlex.join(argv)}\n\nUGS may modify workspace files or build outputs. Check action syntax with UGS help for your version.")
                dialog.setStandardButtons(QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel)
                dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
                if dialog.exec() != QMessageBox.StandardButton.Ok:
                    return
            self.write_log(f"\n[{datetime.now():%H:%M:%S}] {shlex.join(argv)}\nFolder: {cwd}\n")
            self.job = Job(argv, cwd, profile.environment())
        except (OSError, ValueError) as exc:
            self.write_log(f"Could not start: {exc}\n")
            self.error(f"Could not start command: {exc}\nCheck the launcher path and executable permissions.")
            return
        self.job_kind = kind
        self.state.setText(f"Running · {kind}")
        self.update_controls()

    def run_ugs(self, arguments: str, kind: str, confirm: bool = False):
        if self.profile:
            try:
                argv = ugs_command(self.profile, arguments, self.selected_change())
                self.start_job(argv, kind, confirm)
            except ValueError as exc:
                self.error(exc)

    def action(self, name: str):
        if self.profile:
            self.run_ugs(getattr(self.profile, name), name.replace("_", " "), name != "status")

    def custom_command(self):
        self.run_ugs(self.arguments.text(), "custom command", True)

    def refresh_changes(self):
        if self.profile:
            try:
                argv = changes_command(self.profile)
                # Retire stale data before querying another snapshot, including on error.
                self.changes = []
                self.table.setRowCount(0)
                self.detail.clear()
                self.start_job(argv, "refresh changes")
            except ValueError as exc:
                self.error(exc)

    def poll_job(self):
        if not self.job:
            return
        output, code = self.job.poll()
        if output:
            self.write_log(output.replace("\r\n", "\n").replace("\r", "\n"))
        if code is None:
            return
        job, kind = self.job, self.job_kind
        self.job = None
        result = "Cancelled · workspace may be partially updated" if job.cancelled else f"{'Completed' if code == 0 else 'Failed'} · exit {code}"
        self.write_log(f"\n[{result}]\n")
        self.state.setText(result)
        if kind == "refresh changes" and not job.cancelled and code == 0:
            try:
                if job.truncated:
                    raise ValueError("Perforce response exceeded 8 MiB. Narrow the changelist scope.")
                self.changes = parse_changes(job.capture)
                self.render_changes()
                self.state.setText(f"Ready · {len(self.changes)} submitted changes loaded")
            except ValueError as exc:
                self.write_log(f"{exc}\n")
                self.state.setText("Failed · changelist response could not be read")
        self.update_controls()
        if self.closing:
            self.close()

    def render_changes(self):
        self.table.setRowCount(len(self.changes))
        for row, change in enumerate(self.changes):
            try:
                submitted = datetime.fromtimestamp(change.timestamp).strftime("%Y-%m-%d %H:%M") if change.timestamp else "—"
            except (ValueError, OSError, OverflowError):
                submitted = "Unknown"
            for column, value in enumerate((str(change.number), submitted, change.user, " ".join(change.description.split()))):
                item = QTableWidgetItem(value)
                item.setToolTip(change.description if column == 3 else value)
                self.table.setItem(row, column, item)
        self.filter_changes(self.search.text())

    def cancel_job(self):
        if self.job:
            self.job.cancel()
            self.state.setText("Cancelling · waiting for process shutdown")
            self.update_controls()

    def open_folder(self):
        if self.profile:
            try:
                QDesktopServices.openUrl(QUrl.fromLocalFile(self.profile.cwd()))
            except ValueError as exc:
                self.error(exc)

    def launch_editor(self):
        profile = self.profile
        if not profile:
            return
        try:
            editor = Path(profile.editor).expanduser().resolve()
            if not editor.is_file():
                raise ValueError("Configure an existing Linux editor executable in Workspace settings → Actions.")
            argv = [str(editor)]
            if profile.project:
                project = Path(profile.project).expanduser().resolve()
                if not project.is_file():
                    raise ValueError("The configured project file does not exist.")
                argv.append(str(project))
            subprocess.Popen(argv, cwd=profile.cwd(), env=profile.environment(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=(os.name == "posix"), creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            self.write_log(f"\nLaunched independently: {shlex.join(argv)}\n")
        except (OSError, ValueError) as exc:
            self.error(exc)

    def save_log(self):
        filename, _ = QFileDialog.getSaveFileName(self, "Save visible activity log", "ugs-activity.txt", "Text files (*.txt)")
        if filename:
            try:
                Path(filename).write_text(self.log.toPlainText(), encoding="utf-8")
            except OSError as exc:
                self.error(exc)

    def show_guide(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Getting started")
        dialog.resize(800, 650)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit(GUIDE)
        text.setReadOnly(True)
        layout.addWidget(text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def closeEvent(self, event):
        if self.job:
            if not self.closing and QMessageBox.question(self, "Task is running", "Cancel the active task and close? Files already changed will remain changed.") != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.closing = True
            self.cancel_job()
            event.ignore()
            return
        profile = self.profile
        if not self.store_error:
            self.persist(self.profiles, profile.id if profile else "")
        event.accept()


def apply_theme(app: QApplication):
    # Optional: --system-theme leaves Breeze/desktop theme and palette in charge.
    app.setStyle("Fusion")
    palette = QPalette()
    for role, color in (
        (QPalette.ColorRole.Window, "#161c27"), (QPalette.ColorRole.WindowText, "#e4ebf5"),
        (QPalette.ColorRole.Base, "#101620"), (QPalette.ColorRole.AlternateBase, "#192230"),
        (QPalette.ColorRole.Text, "#e4ebf5"), (QPalette.ColorRole.Button, "#253143"),
        (QPalette.ColorRole.ButtonText, "#e4ebf5"), (QPalette.ColorRole.Highlight, "#215e61"),
        (QPalette.ColorRole.HighlightedText, "#ffffff"), (QPalette.ColorRole.ToolTipBase, "#253143"),
        (QPalette.ColorRole.ToolTipText, "#ffffff"),
        (QPalette.ColorRole.PlaceholderText, "#8796aa"),
    ):
        palette.setColor(role, QColor(color))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor("#738094"))
    app.setPalette(palette)
    app.setStyleSheet("""
        QWidget { font-size: 13px; }
        QLabel#title { font-size: 27px; font-weight: 600; }
        QLabel#brand { color: #72d6c4; font-size: 17px; font-weight: 700; padding: 10px 0 22px; }
        QLabel#muted { color: #9baabd; }
        QPushButton { padding: 8px 12px; border: 1px solid #354257; border-radius: 5px; }
        QPushButton:hover { border-color: #70c9ba; }
        QPushButton#primary { background: #287c71; color: white; font-weight: 600; }
        QPushButton:disabled { border-color: #253143; }
        QLineEdit { padding: 8px; border: 1px solid #354257; border-radius: 4px; }
        QPlainTextEdit, QTableWidget, QListWidget { border: 1px solid #2a3749; border-radius: 4px; }
        QListWidget::item { padding: 12px 8px; }
        QHeaderView::section { background: #202b3a; padding: 8px; border: none; }
        QSplitter::handle { background: #253143; }
        QSplitter::handle:hover { background: #4a6379; }
    """)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("UGS for Kubuntu")
    app.setOrganizationName("IndependentTools")
    if "--system-theme" not in sys.argv:
        apply_theme(app)
    window = Window()
    window.show()
    return app.exec()
