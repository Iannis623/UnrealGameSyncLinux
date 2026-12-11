"""Native Linux desktop shell for the source-built Epic UGS domain host."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import html
import json
from math import ceil
import os
from pathlib import Path
import re
import shlex
from string import Formatter
import sys
from time import monotonic

from PySide6.QtCore import QEvent, QProcess, QProcessEnvironment, QSignalBlocker, QTimer, Qt, QUrl, Slot
from PySide6.QtGui import QAction, QColor, QCursor, QIcon, QLinearGradient, QPainter, QPalette, QPixmap, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QSizePolicy, QSplitter, QSystemTrayIcon,
    QStyleOptionViewItem, QTableWidget, QTableWidgetItem, QTabWidget, QTextBrowser, QToolButton, QVBoxLayout, QWidget,
)
from PySide6.QtGui import QDesktopServices

from . import APP_COMMAND, APP_ICON, APP_NAME, __version__, desktop_quote
from .badges import BADGES_ROLE, DIM_BADGES_ROLE, TYPE_BADGES, BadgeDelegate, build_report_url
from .bridge_client import BridgeClient, default_bridge
from .core import tokens
from .desktop_store import DesktopProfile, DesktopStore, schedule_due
from .native_dialogs import ArchiveDialog, BuildStepsDialog, ChoicesDialog, FilterDialog, JSONDialog, PreferencesDialog, ScheduleDialog, WorkspaceCleanupDialog, WorkspaceDialog, perforce_password
from .solutions import generated_solutions
from .themes import ThemeManager, active_theme, theme_color


INITIAL_HISTORY_LIMIT = 100
HISTORY_PAGE_SIZE = 250
WORKSPACE_REFRESH_INTERVAL_MS = 60_000
WORKSPACE_REFRESH_DEBOUNCE_SECONDS = 15
SYNC_MODES = ("sync", "single", "content")
DEFAULT_PANE_SIZES = (450, 110, 150)


def sync_progress_label(label, change):
    return f"{label} · CL {change}" if change > 0 else label


def launch_detached(argv: list[str], directory: str = ""):
    process = QProcess()
    process.setProgram(argv[0]); process.setArguments(argv[1:])
    if directory:
        process.setWorkingDirectory(directory)
    process.setStandardInputFile(QProcess.nullDevice())
    process.setStandardOutputFile(QProcess.nullDevice())
    process.setStandardErrorFile(QProcess.nullDevice())
    result = process.startDetached()
    success = result[0] if isinstance(result, tuple) else result
    if not success:
        raise OSError(f"Could not launch {argv[0]}. Check its path and permissions.")


def expanded_command(template: str, snapshot: dict, change: int = 0, extra_arguments: str = "", *, solution: Path | None = None) -> list[str]:
    values = {"root": snapshot.get("rootDirectory", ""), "project": snapshot.get("projectFile", ""), "change": str(change), "server": (snapshot.get("workspace") or {}).get("ServerAndPort", ""), "user": (snapshot.get("workspace") or {}).get("UserName", ""), "client": (snapshot.get("workspace") or {}).get("ClientName", ""), "arguments": extra_arguments}
    if solution is not None:
        values["solution"] = str(solution)
    result = []
    for argument in tokens(template):
        if argument == "{arguments}": result.extend(shlex.split(extra_arguments))
        else: result.append(argument.format_map(values))
    return result


def change_visible(change: dict, profile: DesktopProfile, search: str = "", exclude_patterns: list[str] | None = None) -> bool:
    details, summary = change.get("details") or {}, change.get("summary") or {}
    if profile.type_filter != "All" and not details.get({"Code": "ContainsCode", "Content": "ContainsContent", "UEFN": "ContainsUEFN"}.get(profile.type_filter, "")):
        return False
    author_filters = [part.strip().casefold() for part in profile.author.split(",") if part.strip()]
    if author_filters and not any(part in change.get("user", "").casefold() for part in author_filters):
        return False
    badges = summary.get("Badges") or []
    robomerge = "robomerge" in (change.get("client") or "").casefold()
    if robomerge and (profile.robomerge == "none" or profile.robomerge == "badged" and not badges):
        return False
    if profile.badge_filter and not any(profile.badge_filter.casefold() in str(badge.get("BadgeName", badge.get("BuildType", ""))).casefold() for badge in badges):
        return False
    description = change.get("description") or ""
    if not profile.show_automated:
        if change.get("user", "").casefold() == "buildmachine" and "lightmaps" not in description.casefold():
            return False
        for pattern in exclude_patterns or []:
            try:
                if re.search(pattern, description, re.IGNORECASE): return False
            except re.error:
                continue
    if not profile.show_unreviewed and not summary.get("Reviews"):
        return False
    return search.casefold() in f"{change.get('number')} {change.get('user')} {description}".casefold()


class ProjectHeader(QWidget):
    def __init__(self):
        super().__init__()
        self.light_tint = QColor()
        self.dark_tint = QColor()

    def set_tints(self, light: str, dark: str):
        light_tint, dark_tint = QColor(light), QColor(dark)
        if (self.light_tint, self.dark_tint) != (light_tint, dark_tint):
            self.light_tint, self.dark_tint = light_tint, dark_tint
            self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        background = self.palette().color(QPalette.ColorRole.Window)
        tint = self.dark_tint if background.lightnessF() < 0.5 and self.dark_tint.isValid() else self.light_tint
        if tint.isValid():
            theme = active_theme()
            if theme and theme.high_contrast:
                tint = QColor(tint)
                tint.setAlphaF(tint.alphaF() * 0.28)
            half_width = self.width() / 2
            gradient = QLinearGradient(self.width(), 0, half_width, half_width)
            gradient.setColorAt(0, tint)
            gradient.setColorAt(1, background)
            with QPainter(self) as painter:
                painter.fillRect(self.rect(), gradient)


class ChangelistTable(QTableWidget):
    selection_modifiers = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier

    def __init__(self, rows, columns):
        super().__init__(rows, columns)
        self._pressed_report = None
        self.setMouseTracking(True)

    def report_at(self, position):
        index = self.indexAt(position.toPoint())
        if index.column() != 5:
            return None
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        option.rect = self.visualRect(index)
        if url := self.itemDelegateForIndex(index).report_at(option, index, position):
            return index.data(Qt.ItemDataRole.UserRole), url
        return None

    def clicked_report(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not event.modifiers() & self.selection_modifiers:
            return self.report_at(event.position())
        return None

    def mousePressEvent(self, event):
        self._pressed_report = self.clicked_report(event)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        pressed_report = self._pressed_report
        self._pressed_report = None
        super().mouseReleaseEvent(event)
        if pressed_report is not None and pressed_report == self.clicked_report(event):
            QDesktopServices.openUrl(pressed_report[1])

    def mouseDoubleClickEvent(self, event):
        if self.clicked_report(event) is not None:
            self._pressed_report = None
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        if not event.buttons():
            if self.report_at(event.position()) is not None:
                self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.viewport().unsetCursor()
        if event.buttons() & Qt.MouseButton.LeftButton and not event.modifiers() & self.selection_modifiers:
            return
        super().mouseMoveEvent(event)


class WorkspacePane(QWidget):
    def __init__(self, owner: "DesktopWindow", profile: DesktopProfile):
        super().__init__()
        self.owner, self.profile = owner, profile
        self.snapshot: dict = {}
        self.branch_message = ""
        self.header_actions = {}
        self.update_change: int | None = None
        self.pane_layout_restored = False
        self.pane_layout_timer = QTimer(self)
        self.pane_layout_timer.setSingleShot(True)
        self.pane_layout_timer.setInterval(250)
        self.pane_layout_timer.timeout.connect(self.save_pane_layout)
        self.rows: list[dict] = []
        self.ready = False
        self.needs_reopen = False
        self.login_challenge = None
        self.login_prompt_pending = False
        self.login_dialog_open = False
        self.last_monitor_refresh = float("-inf")
        self.count = self.history_limit = INITIAL_HISTORY_LIMIT
        self.history_anchor: int | None = None
        self.history_load_button: QPushButton | None = None
        self.history_timer = QTimer(self)
        self.history_timer.setSingleShot(True)
        self.history_timer.setInterval(30_000)
        self.history_timer.timeout.connect(self.history_request_timed_out)
        self.notified_builds: dict[str, int] = {}
        self.client = BridgeClient(owner.store.options.get("bridge") or default_bridge(), self)
        self.client.output.connect(self.log_text)
        self.client.event.connect(self.backend_event)
        self.client.busy_changed.connect(self.update_controls)
        self.client.process.finished.connect(self.disconnected)
        self.create_ui()

    def create_ui(self):
        layout = QVBoxLayout(self)
        self.header = ProjectHeader()
        header_layout = QVBoxLayout(self.header)
        self.overview = QLabel("Project not connected")
        self.overview.setTextFormat(Qt.TextFormat.RichText)
        self.overview.setWordWrap(True)
        self.overview.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.overview.linkActivated.connect(self.activate_header_link)
        summary_row = QHBoxLayout(); self.logo = QLabel(); self.logo.setMaximumSize(150, 80); self.logo.hide(); summary_row.addWidget(self.logo); summary_row.addWidget(self.overview, 1); header_layout.addLayout(summary_row)
        self.message = QTextBrowser()
        self.message.setAccessibleName("Branch message")
        self.message.setOpenExternalLinks(True)
        self.message.setFixedHeight(36)
        self.message.setStyleSheet("QTextBrowser { background: transparent; border: 0; border-top: 1px dotted palette(mid); }")
        document = self.message.document()
        text_options = document.defaultTextOption()
        text_options.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        document.setDefaultTextOption(text_options)
        document.documentLayout().documentSizeChanged.connect(
            lambda size: self.message.setFixedHeight(max(36, min(75, ceil(size.height()) + 8)))
        )
        self.message.hide()
        header_layout.addWidget(self.message)
        layout.addWidget(self.header)
        toolbar = QHBoxLayout()
        self.reopen = QPushButton("Open / reconnect"); self.reopen.clicked.connect(self.connect_backend); toolbar.addWidget(self.reopen)
        self.refresh = QPushButton("Refresh"); self.refresh.clicked.connect(lambda: self.call("refresh", count=self.count)); toolbar.addWidget(self.refresh)
        self.latest = QComboBox(); self.latest.addItem("Latest Change", "LatestChange"); toolbar.addWidget(self.latest)
        self.sync = QPushButton("Sync now"); self.sync.setObjectName("primary"); self.sync.clicked.connect(lambda: self.update("sync", latest=True)); toolbar.addWidget(self.sync)
        self.run = QPushButton("Unreal Editor"); self.run.clicked.connect(self.launch_editor); toolbar.addWidget(self.run)
        self.options_button = QPushButton("Options ▾"); self.options_button.clicked.connect(lambda: self.show_options()); toolbar.addWidget(self.options_button)
        layout.addLayout(toolbar)
        filter_bar = QHBoxLayout()
        self.search = QLineEdit(); self.search.setPlaceholderText("Search changes…"); self.search.textChanged.connect(self.render_rows); filter_bar.addWidget(self.search, 2)
        self.kind = QComboBox(); self.kind.addItems(["All", "Code", "Content", "UEFN"]); self.kind.setCurrentText(self.profile.type_filter); self.kind.currentTextChanged.connect(self.set_type); filter_bar.addWidget(self.kind)
        self.author = QLineEdit(self.profile.author); self.author.setPlaceholderText("Authors, comma-separated"); self.author.editingFinished.connect(self.set_author); filter_bar.addWidget(self.author)
        self.badge = QLineEdit(self.profile.badge_filter); self.badge.setPlaceholderText("Badge filter"); self.badge.editingFinished.connect(self.set_badge); filter_bar.addWidget(self.badge)
        layout.addLayout(filter_bar)
        self.content_splitter = QSplitter(Qt.Orientation.Vertical)
        self.content_splitter.setChildrenCollapsible(False)
        self.content_splitter.setHandleWidth(8)
        self.table = ChangelistTable(0, 8); self.table.setHorizontalHeaderLabels(["Type", "Change", "Submitted", "Author", "Description", "CIS", "Status / users", "Bisect"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows); self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection); self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers); self.table.verticalHeader().hide(); self.table.setWordWrap(False); self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        for col, width in ((0, 164), (1, 85), (2, 150), (3, 105), (5, 232), (6, 150), (7, 85)): self.table.setColumnWidth(col, width)
        self.table.setItemDelegate(BadgeDelegate(self.table))
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu); self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.table.itemDoubleClicked.connect(self.sync_double_clicked_change)
        self.table.setMinimumHeight(72)
        self.content_splitter.addWidget(self.table)
        self.details = QTextBrowser()
        self.details.setMinimumHeight(46)
        self.details.setPlaceholderText("Select a changelist to see its details.")
        self.details.setOpenExternalLinks(False)
        self.details.anchorClicked.connect(self.description_link)
        self.content_splitter.addWidget(self.details)
        activity = QWidget()
        activity_layout = QVBoxLayout(activity)
        activity_layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.build_after = QCheckBox("Build after sync"); self.build_after.setChecked(self.profile.build_after); self.build_after.toggled.connect(lambda value: self.preference("build_after", value)); row.addWidget(self.build_after)
        self.run_after = QCheckBox("Run after sync"); self.run_after.setChecked(self.profile.run_after); self.run_after.toggled.connect(lambda value: self.preference("run_after", value)); row.addWidget(self.run_after)
        self.ide_after = QCheckBox("Open IDE"); self.ide_after.setChecked(self.profile.ide_after); self.ide_after.toggled.connect(lambda value: self.preference("ide_after", value)); row.addWidget(self.ide_after)
        self.binary = QCheckBox("Precompiled binaries"); self.binary.setChecked(self.profile.binaries); self.binary.toggled.connect(self.set_binaries); row.addWidget(self.binary)
        activity_layout.addLayout(row)
        self.log = QPlainTextEdit()
        self.log.setMinimumHeight(46)
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(4000)
        self.log.setPlaceholderText("UGS sync, build and monitor output appears here.")
        activity_layout.addWidget(self.log, 1)
        self.content_splitter.addWidget(activity)
        self.content_splitter.setSizes(DEFAULT_PANE_SIZES)
        self.log.setVisible(self.profile.log_visible)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.addWidget(self.content_splitter, 1)
        progress_row = QHBoxLayout(); self.progress = QProgressBar(); self.progress.setRange(0, 1000); self.progress.setValue(0); progress_row.addWidget(self.progress, 1)
        self.log_toggle = QPushButton("Hide Log" if self.profile.log_visible else "Show Log")
        self.log_toggle.clicked.connect(lambda: self.toggle_log())
        progress_row.addWidget(self.log_toggle)
        self.cancel = QPushButton("Cancel operation"); self.cancel.clicked.connect(self.client.cancel); progress_row.addWidget(self.cancel); body_layout.addLayout(progress_row)

        self.drawer_splitter = QSplitter(Qt.Orientation.Vertical)
        self.drawer_splitter.setChildrenCollapsible(False)
        self.drawer_splitter.setHandleWidth(8)
        self.drawer_splitter.addWidget(body)
        self.status_details = QPlainTextEdit()
        self.status_details.setReadOnly(True)
        self.status_details.setMinimumHeight(56)
        self.status_details.setAccessibleName("Status details")
        self.drawer_splitter.addWidget(self.status_details)
        self.status_details.setVisible(self.profile.status_details_open)
        layout.addWidget(self.drawer_splitter, 1)

        status_bar = QHBoxLayout()
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        status_bar.addWidget(self.status, 1)
        self.sign_in = QPushButton("Sign in to Perforce…")
        self.sign_in.clicked.connect(self.perforce_login)
        status_bar.addWidget(self.sign_in)
        self.status_toggle = QToolButton()
        self.status_toggle.setText("Status details")
        self.status_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.status_toggle.setArrowType(Qt.ArrowType.DownArrow if self.profile.status_details_open else Qt.ArrowType.UpArrow)
        self.status_toggle.setCheckable(True)
        self.status_toggle.setChecked(self.profile.status_details_open)
        self.status_toggle.setToolTip("Show or hide the full monitor and operation status")
        self.status_toggle.toggled.connect(self.toggle_status_drawer)
        status_bar.addWidget(self.status_toggle)
        layout.addLayout(status_bar)
        self.content_splitter.splitterMoved.connect(self.pane_layout_changed)
        self.drawer_splitter.splitterMoved.connect(self.pane_layout_changed)
        self.set_status("Open this project to start its monitors.")
        self.update_controls()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.pane_layout_restored:
            QTimer.singleShot(0, self, self.restore_pane_layout)

    def restore_pane_layout(self):
        if self.pane_layout_restored or not self.isVisible():
            return
        self.pane_layout_restored = True
        if self.profile.status_details_open:
            self.size_status_drawer()
        if self.profile.pane_sizes:
            self.content_splitter.setSizes(self.profile.pane_sizes)

    def remember_pane_layout(self):
        self.profile.log_visible = not self.log.isHidden()
        self.profile.status_details_open = not self.status_details.isHidden()
        if not self.pane_layout_restored:
            return
        sizes = self.content_splitter.sizes()
        if all(sizes):
            self.profile.pane_sizes = sizes
            if self.profile.log_visible:
                self.profile.log_height = sizes[2]
        if self.profile.status_details_open and self.status_details.height() > 0:
            self.profile.status_details_height = self.status_details.height()

    def pane_layout_changed(self, *_):
        if self.profile in self.owner.store.profiles and not self.owner.store.load_error:
            self.pane_layout_timer.start()

    def save_pane_layout(self):
        self.remember_pane_layout()
        self.owner.save()

    def set_status(self, text: str):
        headline = next((line.strip() for line in text.splitlines() if line.strip()), "")
        self.status.setText(headline)
        self.status.setToolTip(headline)
        if self.status_details.toPlainText() != text:
            self.status_details.setPlainText(text)

    def size_status_drawer(self):
        total = max(0, self.drawer_splitter.height() - self.drawer_splitter.handleWidth())
        height = min(self.profile.status_details_height or max(120, total // 4), total)
        self.drawer_splitter.setSizes([total - height, height])

    def toggle_status_drawer(self, expanded: bool):
        if expanded:
            self.status_details.show()
            self.size_status_drawer()
        else:
            self.profile.status_details_height = self.status_details.height()
            self.status_details.hide()
        self.status_toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.UpArrow)
        self.pane_layout_changed()

    def preference(self, field, value):
        setattr(self.profile, field, value); self.owner.save()

    def set_type(self, value): self.preference("type_filter", value); self.render_rows()
    def set_author(self): self.preference("author", self.author.text()); self.render_rows()
    def set_badge(self): self.preference("badge_filter", self.badge.text()); self.render_rows()

    def connect_backend(self, *, on_error=None, on_open=None, prompt_login=True):
        if self.client.busy or self.login_dialog_open or self.client.stopping: return
        self.login_challenge = None
        self.login_prompt_pending = False
        profile = self.profile
        env = QProcessEnvironment.systemEnvironment()
        selected = Path(profile.directory).absolute()
        working_directory = selected.parent if selected.is_file() else selected
        if working_directory.is_dir():
            resolved_directory = str(working_directory.resolve())
            self.client.process.setWorkingDirectory(resolved_directory)
            # Perforce uses PWD to choose among the client's alternate roots.
            if os.name == "posix":
                env.insert("PWD", resolved_directory)
        for field, key in (("server", "P4PORT"), ("user", "P4USER"), ("client", "P4CLIENT")):
            if getattr(profile, field): env.insert(key, getattr(profile, field))
        self.client.process.setProcessEnvironment(env)
        self.finish_history_request()
        self.count = self.history_limit = INITIAL_HISTORY_LIMIT
        self.last_monitor_refresh = monotonic()
        self.ready = False; self.needs_reopen = False; self.rows = []; self.render_rows()
        extra = {"globalDirectory": self.owner.store.options["global_directory"]} if self.owner.store.options.get("global_directory") else {}

        def opened(snapshot):
            self.apply_snapshot(snapshot)
            if on_open:
                on_open()

        def open_failed(error):
            if error.get("type") == "PerforceLoginRequiredException":
                self.require_perforce_login(error, on_open=on_open, on_error=on_error, prompt=prompt_login)
            else:
                (on_error or self.failed)(error)

        self.call("open", opened, on_error=open_failed, directory=profile.directory, server=profile.server, user=profile.user, client=profile.client, clientProject=profile.client_project, configuration=profile.configuration, binariesEnabled=profile.binaries, archiveChannels=profile.archive_channels, apiUrl=profile.api_url, hordeUrl=profile.horde_url, editorArguments=profile.editor_arguments, **extra)

    def refresh_monitor(self):
        if not self.ready or self.needs_reopen or self.client.busy or self.client.stopping:
            return
        if self.client.process.state() != QProcess.ProcessState.Running:
            return
        now = monotonic()
        if now - self.last_monitor_refresh < WORKSPACE_REFRESH_DEBOUNCE_SECONDS:
            return
        self.client.request("refresh", monitorOnly=True, count=self.count)
        self.last_monitor_refresh = now

    def call(self, operation: str, callback=None, *, on_error=None, **payload):
        error_handler = on_error or self.failed
        if self.needs_reopen and operation not in ("open", "snapshot", "diagnostics", "p4Login"):
            error_handler({"message": "Reconnect this project before another operation."}); return
        try:
            self.client.request(operation, on_result=callback or self.operation_result, on_error=error_handler, **payload)
            self.set_status("Signing in to Perforce…" if operation == "p4Login" else f"Running: {operation}")
        except (ValueError, OSError, RuntimeError) as error: error_handler({"message": str(error)})

    def failed(self, value):
        message = str((value or {}).get("message", value))
        self.set_status(message); self.log_text(message + "\n")
        self.owner.notify(self.profile.name, message)

    def disconnected(self, *_):
        self.ready = False
        self.finish_history_request()
        self.update_controls()

    def backend_event(self, kind, value):
        if kind == "snapshot": self.apply_snapshot(value)
        elif kind == "progress":
            self.progress.setValue(max(0, min(1000, int((value.get("fraction") or 0) * 1000))))
            self.progress.setFormat(value.get("text") or "%p%")
            if self.update_change != value.get("change", 0):
                self.update_change = value.get("change", 0)
                self.render_header_links()
        elif kind == "loginExpired":
            self.require_perforce_login(value)
        elif kind == "reopenRequired":
            self.finish_history_request()
            self.needs_reopen = True; self.failed(value); self.update_controls()
        elif kind in ("error", "fatal", "monitorError", "cancelled"): self.failed(value)

    def apply_snapshot(self, value):
        if not isinstance(value, dict) or "workspace" not in value: return
        self.snapshot = value; self.ready = True
        self.header.set_tints(value.get("statusPanelColor") or "", value.get("statusPanelDarkColor") or "")
        logo = QPixmap()
        if project_directory := value.get("projectDirectory"):
            logo.load(str(Path(project_directory) / "Build/UnrealGameSync.png"))
        if logo.isNull():
            logo = QIcon(str(APP_ICON)).pixmap(64, 64)
        else:
            logo = logo.scaled(150, 80, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self.logo.setPixmap(logo)
        self.logo.setVisible(not logo.isNull())
        message = value.get("message") or ""
        if self.branch_message != message:
            self.branch_message = message
            self.message.setMarkdown(message)
            self.color_branch_links()
            self.message.setVisible(bool(message))
        selected_type = self.latest.currentData()
        self.latest.blockSignals(True); self.latest.clear()
        for option in value.get("latestChangeTypes") or []: self.latest.addItem(option.get("Description", option.get("Name", "")), option.get("Name"))
        index = self.latest.findData(selected_type); self.latest.setCurrentIndex(max(0, index)); self.latest.blockSignals(False)
        self.rows = value.get("changes") or []
        if self.history_anchor is not None and any(change["number"] < self.history_anchor for change in self.rows):
            self.history_limit = self.count
            self.finish_history_request()
        self.render_rows()
        for notification in value.get("buildNotifications") or []:
            if self.notified_builds.get(notification["type"], -1) < notification["change"]:
                self.owner.notify(self.profile.name + " · " + notification["type"], notification["message"])
                self.notified_builds[notification["type"]] = notification["change"]
        self.owner.update_issue_alerts(self, value.get("issueAlerts") or [])
        if self.login_challenge is None:
            self.set_status(f"Perforce: {value.get('perforceStatus', '')}  |  Metadata: {value.get('metadataStatus', '')}")
        self.owner.update_tab_label(self); self.update_controls()

    def activate_header_link(self, key: str):
        action = self.header_actions.get(key)
        if action:
            action()

    def color_branch_links(self):
        document = self.message.document()
        link_format = QTextCharFormat()
        link_format.setForeground(QColor(theme_color(self.palette(), "link")))
        ranges = []
        block = document.begin()
        while block.isValid():
            index = block.begin()
            while not index.atEnd():
                fragment = index.fragment()
                if fragment.charFormat().isAnchor():
                    ranges.append((fragment.position(), fragment.length()))
                index += 1
            block = block.next()
        cursor = QTextCursor(document)
        for start, length in ranges:
            cursor.setPosition(start)
            cursor.setPosition(start + length, QTextCursor.MoveMode.KeepAnchor)
            cursor.mergeCharFormat(link_format)

    def render_header_links(self):
        self.header_actions.clear()
        if not self.snapshot:
            self.overview.setText("Project not connected")
            return

        state = self.snapshot.get("state") or {}
        workspace = self.snapshot.get("workspace") or {}
        options = self.snapshot.get("headerActions") or {}
        busy = self.client.busy
        ready = self.ready and not self.needs_reopen
        idle = ready and not busy
        foreground = theme_color(self.palette(), "link")

        def link(label, action=None):
            label = html.escape(str(label))
            if action is None:
                return label
            key = str(len(self.header_actions))
            self.header_actions[key] = action
            return f'<a style="color:{foreground}" href="{key}">{label}</a>'

        def change_link(label, number):
            return link(label, lambda: self.show_header_change(number)) if number > 0 else link(label)

        separator = " &nbsp;·&nbsp; "
        project = self.snapshot.get("projectFile") or self.profile.name
        project_links = [link(project, self.show_header_projects if idle else None)]
        if idle:
            project_links.append(link("Settings…", lambda: self.owner.edit_profile(self)))
        if horde := options.get("hordeUrl"):
            if options.get("hordeConnected"):
                project_links.append(link("Connected to Horde", lambda: QDesktopServices.openUrl(QUrl(horde))))
            elif idle:
                project_links.append(link("Connect to Horde…", lambda: self.call("login", lambda _: self.call("snapshot", self.apply_snapshot))))

        current = state.get("CurrentChangeNumber", -1)
        stream = self.snapshot.get("stream")
        summary = [link(stream or workspace.get("BranchPath") or "Branch", self.show_header_streams if idle else None)]
        if self.update_change is not None and busy:
            number = self.update_change
            summary.append(change_link(f"Syncing CL {number}", number) if number > 0 else "Working…")
        else:
            summary.append(change_link(f"Current CL {current}", current) if current > 0 else "Not synced")
            if idle and current > 0:
                summary.append(link("CL Actions ▾", lambda: self.show_header_change_menu(current)))
        if client := workspace.get("ClientName"):
            summary.append(link(client))
        if busy:
            summary.extend((link("Show Log" if self.log.isHidden() else "Hide Log", self.toggle_log), link("Cancel", self.client.cancel)))
        elif idle and state.get("BisectChanges"):
            passing, failing, candidates = self.bisect_range()
            summary.extend(change_link(f"{label} CL {number}", number) for label, number in (("Pass", passing), ("Fail", failing)) if number is not None)
            if candidates:
                summary.append(link("Sync Next", self.sync_bisect))
            summary.append(link("Cancel Bisect", lambda: self.call("bisect", self.apply_snapshot, state="Clear", changes=[])))
        elif idle:
            summary.extend((link("Sync Now", lambda: self.update("sync", latest=True)), link("Sync To…", self.show_header_sync_menu)))

        programs = []
        if idle and current > 0:
            programs.extend((link("Unreal Editor", self.launch_editor), link("Editor Arguments…", self.edit_editor_arguments)))
        if idle and options.get("sdkInfo"):
            programs.append(link("SDK Info", self.sdk_dialog))
        programs.append(link("Perforce", self.open_p4v))
        if not options.get("editorArchive"):
            programs.append(link("Open IDE", self.open_ide))
            programs.append(link("Open Solution…", self.open_solution))
        if idle:
            programs.extend(link(tool["label"], lambda tool=tool: self.launch_tool_link(tool["name"], tool["label"])) for tool in options.get("tools") or [])
            groups = {}
            for step in options.get("steps") or []:
                parts = self.header_step_path(step)
                if len(parts) == 1:
                    programs.append(link(parts[0], lambda step=step: self.run_build_step(step["id"])))
                elif len(parts) > 1 and parts[0].rstrip(". …").casefold() != "more":
                    groups.setdefault(parts[0], []).append((parts[1:], step["id"]))
            for group, items in groups.items():
                programs.append(link(f"{group} ▾", lambda items=items: self.show_header_step_menu(items)))
        elif busy:
            for tool in options.get("tools") or []:
                if tool.get("safeWhenBusy") and (plan := tool.get("plan")):
                    programs.append(link(tool["label"], lambda plan=plan: self.launch_tool_plan(plan)))
        if self.snapshot.get("projectDirectory"):
            programs.append(link("File Manager", self.open_project_folder))
        if idle and options.get("buildHealth"):
            programs.append(link("Build Health", self.build_issues))
        for badge in options.get("badges") or []:
            url = QUrl(badge.get("url") or "")
            label = f"{badge['name']} ({badge['result']})"
            programs.append(link(label, lambda url=url: QDesktopServices.openUrl(url)) if url.isValid() and url.scheme() in ("http", "https") else link(label))
        if idle:
            programs.append(link("More…", lambda: self.show_options(self.overview)))

        lines = [project_links, summary, programs]
        last_build = state.get("LastBuiltChangeNumber", 0)
        last_result = state.get("LastSyncResult", "Unknown")
        history = [change_link(f"Last build CL {last_build}", last_build)] if last_build > 0 else []
        if last_result not in ("Unknown", "Success") and state.get("LastSyncChangeNumber", -1) > 0:
            history.extend((link(f"Last sync: {last_result}", self.show_last_sync), link("Show Log", lambda: self.toggle_log(True))))
        elif last_result != "Unknown":
            history.append(link(f"Last result {last_result}"))
        if history:
            lines.append(history)
        if idle and state.get("StreamSwitched"):
            lines.append(["Workspace needs review after switching streams", link("Clean Workspace…", self.clean_workspace), link("Ignore", lambda: self.call("dismissStreamWarning", self.apply_snapshot))])
        markup = "<br>".join(separator.join(line) for line in lines if line)
        if self.overview.text() != markup:
            self.overview.setText(markup)

    def header_menu_position(self):
        cursor = QCursor.pos()
        if self.overview.rect().contains(self.overview.mapFromGlobal(cursor)):
            return cursor
        return self.overview.mapToGlobal(self.overview.rect().bottomLeft())

    def show_header_projects(self):
        menu = QMenu(self)
        for profile in self.owner.store.profiles:
            if profile.recent:
                action = menu.addAction(profile.name.replace("&", "&&"))
                action.triggered.connect(lambda checked=False, profile=profile: self.owner.open_profile(profile))
        if not menu.isEmpty():
            menu.addSeparator()
        menu.addAction("Open project / workspace…", self.owner.add_project)
        menu.exec(self.header_menu_position())

    def show_header_streams(self):
        streams = (self.snapshot.get("headerActions") or {}).get("streams") or []
        if not streams:
            self.browse_streams()
            return
        menu = QMenu(self)
        for stream in streams:
            action = menu.addAction(stream.replace("&", "&&"))
            action.setEnabled(stream != self.snapshot.get("stream"))
            action.triggered.connect(lambda checked=False, stream=stream: self.switch_stream(stream))
        menu.addAction("Browse All Streams…", self.browse_streams)
        menu.addAction("Switch Project…", self.browse_workspace_projects)
        menu.exec(self.header_menu_position())

    def show_header_change(self, number):
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 1)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == number:
                self.table.selectRow(row)
                self.table.scrollToItem(item)
                return
        if cached := next((row for row in self.rows if row["number"] == number), None):
            self.display_header_change(cached)
        elif not self.client.busy and self.ready and not self.needs_reopen:
            self.call("headerChange", self.display_header_change, change=number)
        else:
            self.set_status(f"CL {number} is outside the visible history. Details are available after reconnecting or finishing the current operation.")

    def display_header_change(self, row):
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Changelist {row['number']}")
        dialog.resize(640, 320)
        layout = QVBoxLayout(dialog)
        author = QLabel(row.get("user") or "")
        author.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(author)
        description = QPlainTextEdit(row.get("description") or "")
        description.setReadOnly(True)
        layout.addWidget(description)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def show_header_change_menu(self, number):
        menu = QMenu(self)
        menu.addAction("View Changelist", lambda: self.show_header_change(number))
        menu.addAction("Open in P4V", lambda: self.open_p4v(change_number=number))
        menu.addAction("Copy Changelist Number", lambda: QApplication.clipboard().setText(str(number)))
        menu.addSeparator()
        menu.addAction("Sync to This Change", lambda: self.update("sync", change=number))
        menu.addAction("Sync Content Only", lambda: self.update("content", change=number))
        menu.addAction("Sync Just This Change", lambda: self.update("single", change=number))
        menu.exec(self.header_menu_position())

    def show_header_sync_menu(self):
        menu = QMenu(self)
        for index in range(self.latest.count()):
            action = menu.addAction(self.latest.itemText(index))
            action.setCheckable(True)
            action.setChecked(index == self.latest.currentIndex())
            action.triggered.connect(lambda checked=False, index=index: self.latest.setCurrentIndex(index))
        if self.latest.count():
            menu.addSeparator()
        menu.addAction("Enter Changelist…", self.sync_entered_change)
        menu.exec(self.header_menu_position())

    def sync_entered_change(self):
        current = (self.snapshot.get("state") or {}).get("CurrentChangeNumber", 1)
        number, accepted = QInputDialog.getInt(self, "Sync to Changelist", "Changelist number", max(1, current), 1, 2**31 - 1)
        if accepted:
            self.update("sync", change=number)

    def open_project_folder(self):
        if folder := self.snapshot.get("projectDirectory"):
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def launch_tool_plan(self, plan):
        self.linux_action(plan["name"], plan["program"], plan["arguments"], directory=plan["directory"])

    def launch_tool_link(self, name, label):
        self.call("toolLink", self.launch_tool_plan, name=name, label=label)

    def run_build_step(self, identifier):
        configured = {step["UniqueId"]: step for step in self.snapshot.get("buildSteps") or []}
        using_archive = (self.snapshot.get("headerActions") or {}).get("editorArchive")
        pending = [identifier]
        selected = set()
        while pending:
            step_id = pending.pop()
            if step_id in selected:
                continue
            selected.add(step_id)
            step = configured.get(step_id, {})
            pending.extend(step.get("Requires") or [])
            if not using_archive:
                pending.extend(step.get("LocalCompileRequires") or [])
        self.update("build", steps=sorted(selected), runAfter=False, openIdeAfter=False)

    @staticmethod
    def header_step_path(step):
        path = []
        for part in step["label"].split("|"):
            if part := part.strip():
                path.append(part)
        return path

    def add_header_step_actions(self, menu, items):
        submenus = {(): menu}
        for parts, identifier in items:
            for length in range(1, len(parts)):
                path = tuple(parts[:length])
                if path not in submenus:
                    submenus[path] = submenus[path[:-1]].addMenu(path[-1].replace("&", "&&"))
            action = submenus[tuple(parts[:-1])].addAction(parts[-1].replace("&", "&&"))
            action.triggered.connect(lambda checked=False, identifier=identifier: self.run_build_step(identifier))

    def show_header_step_menu(self, items):
        menu = QMenu(self)
        self.add_header_step_actions(menu, items)
        menu.exec(self.header_menu_position())

    def toggle_log(self, visible=None):
        visible = self.log.isHidden() if visible is None else visible
        if visible == self.log.isHidden():
            sizes = self.content_splitter.sizes()
            if not visible:
                self.profile.log_height = sizes[2]
            self.log.setVisible(visible)
            height = (self.profile.log_height or DEFAULT_PANE_SIZES[2]) if visible else self.log.parentWidget().minimumSizeHint().height()
            sizes[0] += sizes[2] - height
            sizes[2] = height
            self.content_splitter.setSizes(sizes)
            self.pane_layout_changed()
        self.log_toggle.setText("Hide Log" if visible else "Show Log")
        self.render_header_links()
        if visible:
            self.log.setFocus()

    def show_last_sync(self):
        state = self.snapshot.get("state") or {}
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Last Sync Result")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(f"CL {state.get('LastSyncChangeNumber')}: {state.get('LastSyncResult')}")
        dialog.setDetailedText(state.get("LastSyncResultMessage") or self.log.toPlainText())
        dialog.exec()

    def selected_changes(self):
        return [int(self.table.item(index.row(), 1).data(Qt.ItemDataRole.UserRole)) for index in self.table.selectionModel().selectedRows() if self.table.item(index.row(), 1)]

    def selected_change(self):
        numbers = self.selected_changes(); return numbers[0] if len(numbers) == 1 else 0

    def sync_double_clicked_change(self, item):
        if item.data(Qt.ItemDataRole.UserRole) is not None:
            self.update("sync")

    def visible_change_numbers(self):
        return [
            int(item.data(Qt.ItemDataRole.UserRole))
            for row in range(self.table.rowCount())
            if (item := self.table.item(row, 1)) is not None
        ]

    def render_rows(self, *_):
        selected = set(self.selected_changes())
        scrollbar = self.table.verticalScrollBar()
        scroll_position = scrollbar.value()
        self.table.blockSignals(True)
        visible = [change for change in self.rows if change_visible(change, self.profile, self.search.text(), self.snapshot.get("excludeChanges"))]
        show_history_prompt = self.ready and len(self.rows) >= self.history_limit
        show_footer = self.ready and bool(self.rows)
        self.history_load_button = None
        self.table.clearSpans()
        self.table.setRowCount(0)
        self.table.setRowCount(len(visible) + int(show_footer))
        current_font = self.table.font()
        current_font.setBold(True)
        archive_mode = self.profile.binaries and not self.archives_unavailable()
        palette = self.table.palette()
        current_background = QColor(theme_color(palette, "current"))
        good_text = QColor(theme_color(palette, "good"))
        bad_text = QColor(theme_color(palette, "bad"))
        for row, change in enumerate(visible):
            number = int(change["number"]); details = change.get("details") or {}; summary = change.get("summary") or {}
            types = [(label, label.casefold(), None) for field, label in TYPE_BADGES if details.get(field)] or [("Unknown", "unknown", None)]
            kind = " / ".join(label for label, _, _ in types)
            try:
                submitted = datetime.fromisoformat(change.get("time", "").replace("Z", "+00:00"))
                if submitted.tzinfo is None: submitted = submitted.replace(tzinfo=timezone.utc)
                submitted = submitted.astimezone(timezone(timedelta(seconds=self.snapshot.get("serverTimeZoneSeconds") or 0))) if self.profile.time_zone == "server" else submitted.astimezone()
                time_text = submitted.strftime("%Y-%m-%d %H:%M")
            except (ValueError, TypeError): time_text = str(change.get("time", ""))
            builds = []
            build_results = []
            for badge in summary.get("Badges") or []:
                name = badge.get("BuildType") or badge.get("BadgeName") or "Build"
                label = badge.get("BadgeLabel") or name.rsplit(":", 1)[-1]
                result = badge.get("Result") or "Unknown"
                builds.append((label, result.casefold(), build_report_url(badge.get("Url"))))
                build_results.append(f"{name}: {result}")
            cis = ", ".join(build_results)
            star = summary.get("LastStarReview") or {}; starred = star.get("Type") == "Starred" or number in (self.snapshot.get("promotedChanges") or [])
            current = (self.snapshot.get("state") or {}).get("CurrentChangeNumber") == number
            missing_archive = change.get("missingArchive") if archive_mode else None
            verdict = summary.get("Verdict", "Unknown")
            status = ("CURRENT · " if current else "") + ("★ · " if starred else "") + verdict + " " + ", ".join(summary.get("CurrentUsers") or [])
            investigation = change.get("investigating") or []
            if investigation: status += " · Investigating: " + ", ".join(investigation)
            bisect = (change.get("bisect") or {}).get("State", "")
            author = change.get("user", "") + (" (robo)" if self.profile.annotate_robomerge and "robomerge" in (change.get("client") or "").casefold() else "")
            values = [kind, str(number), time_text, author, " ".join((change.get("description") or "").split()), cis, status, bisect]
            for column, text in enumerate(values):
                item = QTableWidgetItem(str(text)); item.setData(Qt.ItemDataRole.UserRole, number); item.setToolTip(change.get("description") or "")
                if column == 0:
                    item.setData(BADGES_ROLE, types)
                    item.setToolTip(kind)
                elif column == 5 and builds:
                    item.setData(BADGES_ROLE, builds)
                    item.setToolTip("\n".join(build_results))
                if missing_archive:
                    item.setData(DIM_BADGES_ROLE, "badges" if current else "row")
                    item.setToolTip("\n".join(filter(None, (item.toolTip(), f"No compatible {missing_archive} binaries for CL {number}."))))
                if current:
                    item.setFont(current_font)
                    item.setBackground(current_background)
                elif missing_archive:
                    item.setForeground(self.table.palette().color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text))
                elif verdict == "Bad": item.setForeground(bad_text)
                elif verdict == "Good": item.setForeground(good_text)
                self.table.setItem(row, column, item)
            if number in selected:
                for col in range(self.table.columnCount()): self.table.item(row, col).setSelected(True)
        if show_footer:
            self.add_history_footer(len(visible), show_history_prompt)
        self.table.blockSignals(False)
        scrollbar.setValue(scroll_position)
        self.selection_changed()

    def add_history_footer(self, row: int, can_load_more: bool):
        footer = QWidget()
        bar = QHBoxLayout(footer)
        bar.setContentsMargins(8, 2, 8, 2)
        bar.addStretch()
        bar.addWidget(QLabel(f"Showing {row} of {len(self.rows)} loaded changelists"))
        if can_load_more:
            self.history_load_button = QPushButton()
            self.history_load_button.clicked.connect(self.load_more)
            bar.addWidget(self.history_load_button)
            self.update_history_button()
        bar.addStretch()
        self.table.setSpan(row, 0, 1, self.table.columnCount())
        self.table.setRowHeight(row, max(self.table.verticalHeader().defaultSectionSize(), footer.sizeHint().height()))
        self.table.setCellWidget(row, 0, footer)

    def update_history_button(self):
        if self.history_load_button is not None:
            loading = self.history_timer.isActive()
            self.history_load_button.setText("Loading older changelists…" if loading else "Show more…")
            self.history_load_button.setAccessibleName("Load more changelists")
            self.history_load_button.setEnabled(self.ready and not self.needs_reopen and not self.client.busy and not loading)

    def finish_history_request(self):
        self.history_timer.stop()
        self.history_anchor = None
        self.update_history_button()

    def history_request_timed_out(self):
        self.update_history_button()
        self.set_status("No older changelists received yet. Use Show more to retry.")

    def history_request_failed(self, error):
        self.finish_history_request()
        self.failed(error)

    def selection_changed(self):
        change = next((change for change in self.rows if change["number"] == self.selected_change()), None)
        if change is None: self.details.clear(); return
        summary = change.get("summary") or {}
        lines = [change.get("description") or "", ""]
        for comment in summary.get("Comments") or []: lines.append(f"{comment.get('UserName')}: {comment.get('Text')}")
        link_color = theme_color(self.palette(), "link")
        links = [f'<a style="color:{link_color}" href="ugs-link:{index}">{html.escape(link.get("name") or "Link")}</a>' for index, link in enumerate(change.get("links") or [])]
        self.details.setHtml('<pre style="white-space:pre-wrap">' + html.escape("\n".join(lines)) + '</pre>' + " · ".join(links))

    def description_link(self, url):
        if url.scheme() != "ugs-link": return
        try:
            row = next(row for row in self.rows if row["number"] == self.selected_change())
            link = row["links"][int(url.path())]
            self.linux_action(link.get("name", "Link"), link.get("url", ""), link.get("arguments", ""))
        except (StopIteration, IndexError, KeyError, ValueError) as error: self.failed({"message": str(error)})

    def linux_action(self, name, program, arguments="", browse=False, directory=""):
        try:
            replacement = next((tool for tool in self.owner.store.options.get("linux_tools", []) if tool.get("name") == name), None)
            if replacement:
                launch_detached(expanded_command(replacement["command"], self.snapshot, self.selected_change(), arguments), self.snapshot.get("rootDirectory", "")); return True
            if program.startswith(("https://", "http://", "file://", "ugs://", "p4://", "mailto:")):
                return QDesktopServices.openUrl(QUrl(program))
            if browse:
                return QDesktopServices.openUrl(QUrl.fromLocalFile(program))
            if Path(program).suffix.casefold() in (".exe", ".msi", ".bat", ".cmd") and sys.platform.startswith("linux"):
                raise ValueError(f"{name} points to a Windows tool. Configure a Linux custom tool named '{name}' or provide a Linux action in the project configuration.")
            if not program: raise ValueError("No program is configured for this action.")
            argv = [program] + (shlex.split(arguments) if arguments else [])
            launch_detached(argv, directory or self.snapshot.get("rootDirectory", ""))
            return True
        except (OSError, ValueError, KeyError) as error: self.failed({"message": str(error)}); return False

    def archives_unavailable(self):
        if (self.snapshot.get("project") or {}).get("ArchivesDeactivated"):
            return "Archives are disabled in project settings."
        return self.snapshot.get("archivesUnavailable") or ("" if any(channel.get("revisions") for channel in self.snapshot.get("archives") or ()) else "No precompiled archives are available for this project.")

    def archive_update_options(self):
        return {"binaries": self.profile.binaries and not self.archives_unavailable(),
                "binariesEnabled": self.profile.binaries, "archiveChannels": self.profile.archive_channels}

    def update_controls(self, *_):
        idle = not self.client.busy; enabled = self.ready and not self.needs_reopen and idle
        if idle:
            self.update_change = None
            if self.login_prompt_pending:
                QTimer.singleShot(0, self.maybe_prompt_perforce_login)
        self.reopen.setEnabled(idle)
        self.sign_in.setVisible(self.login_challenge is not None)
        self.sign_in.setEnabled(idle)
        for widget in (self.sync, self.refresh, self.run, self.options_button, self.build_after, self.run_after, self.ide_after): widget.setEnabled(enabled)
        unavailable = self.archives_unavailable() if self.ready else "Connect this workspace to check for precompiled archives."
        self.binary.setEnabled(enabled and not unavailable)
        self.binary.setToolTip(unavailable or "Use the channels selected in Precompiled archive channels.")
        if idle or unavailable:
            with QSignalBlocker(self.binary):
                self.binary.setChecked(self.profile.binaries and not unavailable)
        self.cancel.setEnabled(not idle)
        self.update_history_button()
        self.render_header_links()

    def load_more(self):
        if not self.ready or self.needs_reopen or self.client.busy or self.history_timer.isActive():
            return
        if len(self.rows) < self.history_limit:
            return
        self.history_anchor = min(change["number"] for change in self.rows)
        self.count = max(self.count, len(self.rows) + HISTORY_PAGE_SIZE)
        self.history_timer.start()
        self.update_history_button()
        self.call("refresh", on_error=self.history_request_failed, count=self.count)

    def update(self, mode, latest=False, scheduled=False, *, change=None, **extra):
        if not self.ready or self.needs_reopen or self.client.busy: return
        selected = self.selected_change() if change is None else change
        number = selected or (self.snapshot.get("state") or {}).get("CurrentChangeNumber", -1)
        if not latest and mode in SYNC_MODES and selected <= 0:
            self.failed({"message": "Select one changelist."}); return
        payload = {"mode": mode, "change": number, "configuration": self.profile.configuration, "build": self.profile.build_after and mode in ("sync", "single"), "runAfter": self.profile.run_after, "openIdeAfter": self.profile.ide_after, "generateProjectFiles": self.profile.generate_project_files and mode == "sync", **self.archive_update_options(), "scheduled": scheduled, **extra}
        if latest:
            payload["latestType"] = self.profile.schedule_type if scheduled else self.latest.currentData()
            payload["visibleChanges"] = self.visible_change_numbers()
        elif mode in SYNC_MODES and payload["binaries"]:
            row = next((row for row in self.rows if row["number"] == number), {})
            if archive := row.get("missingArchive"):
                message = f"No compatible {archive} binaries are available for CL {number}. To sync this changelist from source, turn off Precompiled binaries."
                self.progress.setValue(self.progress.minimum())
                self.progress.setFormat(sync_progress_label("Sync failed", number))
                QMessageBox.information(self, "Precompiled Binaries Unavailable", message)
                return
        if not scheduled and mode in ("rebuild", "single", "content"):
            if QMessageBox.question(self, "Update workspace", f"Run {mode} for CL {number} in this workspace?") != QMessageBox.StandardButton.Yes: return
        self.run_update(**payload)

    def run_update(self, **payload):
        syncing = payload.get("mode") in SYNC_MODES
        requested_change = payload.get("change", 0) if syncing and "latestType" not in payload else 0
        self.update_change = None
        self.progress.setValue(self.progress.minimum())
        self.progress.setFormat("Starting…")

        def result(value):
            if value.get("result") != "ConfirmEarlierSync":
                self.update_result(value, syncing=syncing, change=value.get("change") or self.update_change or requested_change)
                return
            target, last_submitted = value["change"], value["lastSubmitted"]
            if payload.get("scheduled"):
                self.progress.setFormat("Skipped")
                self.failed({"message": f"Scheduled sync skipped. CL {target} is older than your submitted CL {last_submitted}."})
            elif self.confirm_earlier_sync(target, last_submitted):
                self.run_update(**{**payload, "approvedTarget": target, "approvedLastSubmitted": last_submitted})
            else:
                self.progress.setFormat("Cancelled")

        def failed(error):
            self.update_failed(error, syncing=syncing, change=self.update_change or requested_change,
                               interactive=not payload.get("scheduled"))

        self.call("update", result, on_error=failed, **payload)

    def confirm_earlier_sync(self, target, last_submitted):
        message = (f"Sync Now selected CL {target}, which is older than your latest submitted CL {last_submitted}.\n\n"
                   f"Changes you submitted after CL {target} will be removed from this workspace until you sync past them again. "
                   "Your submitted changes will remain in Perforce.\n\nContinue syncing?")
        return QMessageBox.warning(self, "Sync Before Your Last Submission", message,
                                   QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                   QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def update_failed(self, error, *, syncing=False, change=0, interactive=False):
        self.update_change = None
        self.progress.setFormat(sync_progress_label("Sync failed", change) if syncing else "Failed")
        self.failed(error)
        if interactive and error.get("type") == "ArchiveUnavailableException":
            QMessageBox.information(self, "Precompiled Binaries Unavailable", error["message"])

    def update_result(self, value, *, syncing=False, change=0):
        self.update_change = None
        result = value.get("result")
        if result == "Success":
            self.progress.setValue(self.progress.maximum())
        label = {
            "Success": "Succeeded",
            "Canceled": "Cancelled",
            "FilesToDelete": "Review required",
            "FilesToClobber": "Review required",
            "FailedToSyncLoginExpired": "Sign in required",
        }.get(result, "Failed")
        if syncing and result == "Success":
            label = sync_progress_label("Sync complete", change)
        elif syncing and result in ("FailedToCompile", "FailedToCompileWithCleanWorkspace"):
            label = sync_progress_label("Build failed", change)
        elif syncing and label == "Failed":
            label = sync_progress_label("Sync failed", change)
        self.progress.setFormat(label)
        self.set_status(value.get("message") or str(result))
        if result == "FailedToSyncLoginExpired":
            if self.login_challenge is None:
                self.connect_backend()
            return
        if result in ("FilesToDelete", "FilesToClobber"):
            key = "deleteFiles" if result == "FilesToDelete" else "clobberFiles"
            entries = [{"id": path, "path": path, "action": "Delete" if key == "deleteFiles" else "Overwrite", "selected": bool(selected)} for path, selected in (value.get(key) or {}).items()]
            dialog = ChoicesDialog("Review changed files", entries, self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.run_update(mode="sync", change=change, retry=True, conflictToken=value["conflictToken"], **{key: dialog.selected_ids()})
            else:
                self.progress.setFormat("Cancelled")
            return
        if value.get("launch"): self.start_launch_plan(value["launch"])
        if value.get("openIde"): self.open_ide(automatic=True)
        self.owner.notify(self.profile.name, value.get("message", str(result)))
        self.call("snapshot", self.apply_snapshot)

    def operation_result(self, value):
        if isinstance(value, dict) and "workspace" in value: self.apply_snapshot(value)
        else: self.set_status(json.dumps(value, ensure_ascii=False))

    def launch_editor(self): self.call("launch", self.start_launch_plan)

    def start_launch_plan(self, value, reviewed=False):
        if value.get("prompt") and not reviewed:
            self.edit_editor_arguments(after=lambda: self.call("launch", lambda plan: self.start_launch_plan(plan, reviewed=True))); return
        try: launch_detached([value["executable"], *(value.get("arguments") or [])], value.get("directory", ""))
        except (OSError, KeyError) as error: self.failed({"message": str(error)})

    def open_ide(self, *, automatic=False):
        try:
            template = self.owner.store.options.get("ide", "")
            if not template or any(field == "solution" for _, field, _, _ in Formatter().parse(template)):
                self.open_solution(automatic=automatic)
            else:
                launch_detached(expanded_command(template, self.snapshot, self.selected_change()), self.snapshot.get("rootDirectory", ""))
        except (ValueError, KeyError, OSError) as error: self.failed({"message": str(error)})

    def open_solution(self, *, automatic=False):
        try:
            solutions = generated_solutions(self.snapshot)
            if not solutions:
                message = "No generated solution or VS Code workspace was found. Generate project files for your IDE and try again."
                if automatic:
                    self.failed({"message": message})
                else:
                    QMessageBox.information(self, "Open Solution", message)
                return

            root = self.snapshot.get("rootDirectory") or self.snapshot.get("projectDirectory")
            solution = solutions[0]
            if not automatic:
                # Show workspace-relative paths where possible so duplicate names can be distinguished.
                folder = Path(root).resolve() if root else None
                entries = {str(path.relative_to(folder)) if folder and path.is_relative_to(folder) else str(path): path for path in solutions}
                label, accepted = QInputDialog.getItem(self, "Open Solution", "Generated solution or workspace", list(entries), 0, False)
                if not accepted:
                    return
                solution = entries[label]

            template = self.owner.store.options.get("ide", "")
            if any(field == "solution" for _, field, _, _ in Formatter().parse(template)):
                argv = expanded_command(template, self.snapshot, self.selected_change(), solution=solution)
                launch_detached(argv, root or str(solution.parent))
            elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(solution))):
                raise OSError("Could not open the selected file. Set a Linux IDE command with {solution} in Application settings.")
        except (ValueError, KeyError, OSError, RuntimeError) as error:
            self.failed({"message": str(error)})

    def open_p4v(self, change=False, *, change_number=0):
        workspace = self.snapshot.get("workspace") or {}
        try:
            argv = tokens(self.owner.store.options.get("p4v", "p4v"))
            for flag, key in (("-p", "ServerAndPort"), ("-u", "UserName"), ("-c", "ClientName")):
                if workspace.get(key): argv += [flag, workspace[key]]
            if number := change_number or (self.selected_change() if change else 0):
                argv += ["-cmd", f"change {number}"]
            launch_detached(argv, self.snapshot.get("rootDirectory", ""))
        except (ValueError, OSError) as error: self.failed({"message": str(error)})

    def terminal(self, operation="login"):
        try:
            workspace = self.snapshot.get("workspace") or {}
            argv = tokens(self.owner.store.options["terminal"])
            p4 = tokens(self.owner.store.options["p4"])
            for flag, key, fallback in (("-p", "ServerAndPort", self.profile.server), ("-u", "UserName", self.profile.user), ("-c", "ClientName", self.profile.client)):
                if workspace.get(key) or fallback: p4 += [flag, workspace.get(key) or fallback]
            folder = self.snapshot.get("rootDirectory") or str(Path(self.profile.directory).parent if Path(self.profile.directory).is_file() else Path(self.profile.directory))
            launch_detached(argv + ["--workdir", folder, "--hold", "-e", *p4, operation], folder)
        except (ValueError, OSError) as error: self.failed({"message": str(error)})

    def show_options(self, anchor=None):
        menu = QMenu(self)
        def action(label, callback, checked=None):
            item = menu.addAction(label)
            if checked is not None: item.setCheckable(True); item.setChecked(checked)
            item.triggered.connect(callback); return item
        action("Sync filters…", self.edit_filters)
        action("Build steps…", self.edit_steps)
        steps = menu.addMenu("Run a build step")
        for step in self.snapshot.get("buildSteps") or []:
            item = steps.addAction(step.get("Description") or str(step.get("UniqueId")))
            item.triggered.connect(lambda checked=False, identifier=step["UniqueId"]: self.run_build_step(identifier))
        overflow_steps = []
        for step in (self.snapshot.get("headerActions") or {}).get("steps") or []:
            parts = self.header_step_path(step)
            if len(parts) > 1 and parts[0].rstrip(". …").casefold() == "more":
                overflow_steps.append((parts[1:], step["id"]))
        if overflow_steps:
            self.add_header_step_actions(menu, overflow_steps)
            menu.addSeparator()
        action("Editor command line arguments…", self.edit_editor_arguments)
        action("Precompiled archive channels…", self.edit_archives)
        action("Disable archives for this project", lambda checked: self.call("configure", self.apply_snapshot, archivesDeactivated=checked), bool((self.snapshot.get("project") or {}).get("ArchivesDeactivated")))
        action("Project settings…", lambda: self.owner.edit_profile(self))
        action("Scheduled sync…", self.edit_schedule)
        builds = menu.addMenu("Editor build configuration")
        for name in ("Debug", "DebugGame", "Development"):
            item = builds.addAction(name); item.setCheckable(True); item.setChecked(name == self.profile.configuration); item.triggered.connect(lambda checked=False, value=name: self.set_configuration(value))
        action("Generate project files after sync", lambda checked: self.preference("generate_project_files", checked), self.profile.generate_project_files)
        global_settings = self.snapshot.get("global") or {}
        for title, key, payload in (("Auto-resolve conflicts", "AutoResolveConflicts", "autoResolve"), ("Always overwrite modified files", "AlwaysClobberFiles", "alwaysClobber"), ("Always delete removed files", "AlwaysDeleteFiles", "alwaysDelete")):
            action(title, lambda checked, k=payload: self.call("configure", self.apply_snapshot, **{k: checked}), bool(global_settings.get(key)))
        action("Advanced sync settings…", self.advanced_settings)
        action("Import snapshot settings…", self.snapshot_settings)
        action("Select snapshot platforms…", self.snapshot_platforms)
        action("Sync UEFN base content", lambda checked: self.call("configure", self.apply_snapshot, syncBaseContent=checked), bool((self.snapshot.get("workspace") or {}).get("SyncBaseContent")))
        action("Show automated changes", lambda checked: (self.preference("show_automated", checked), self.render_rows()), self.profile.show_automated)
        action("Show unreviewed changes", lambda checked: (self.preference("show_unreviewed", checked), self.render_rows()), self.profile.show_unreviewed)
        robo = menu.addMenu("Robomerge changes")
        for value in ("all", "badged", "none"):
            item = robo.addAction(value.title()); item.setCheckable(True); item.setChecked(self.profile.robomerge == value); item.triggered.connect(lambda checked=False, v=value: (self.preference("robomerge", v), self.render_rows()))
        annotate = robo.addAction("Annotate authors"); annotate.setCheckable(True); annotate.setChecked(self.profile.annotate_robomerge); annotate.triggered.connect(lambda checked: (self.preference("annotate_robomerge", checked), self.render_rows()))
        action("Use server times", lambda checked: (self.preference("time_zone", "server" if checked else "local"), self.render_rows()), self.profile.time_zone == "server")
        menu.addSeparator()
        action("Build", lambda: self.update("build")); action("Rebuild", lambda: self.update("rebuild")); action("Generate project files", lambda: self.update("projectFiles")); action("Clean workspace…", self.clean_workspace)
        action("Switch Stream…", self.browse_streams)
        action("Switch Project…", self.browse_workspace_projects)
        action("Enter stream or project manually…", self.switch_project_manually)
        action("SDK information…", self.sdk_dialog)
        action("Tools…", self.tools_dialog)
        action("Build issues / health…", self.build_issues)
        action("Build issue notification settings…", self.issue_notification_settings)
        action("Open in IDE", self.open_ide); action("Open Solution…", self.open_solution); action("Open in P4V", self.open_p4v); action("Open project folder", self.open_project_folder)
        action("Perforce login…", self.perforce_login); action("Perforce SSO / terminal login…", lambda: self.terminal("login")); action("Perforce trust…", lambda: self.terminal("trust"))
        action("Sign in to Horde…", lambda: self.call("login"))
        action("Diagnostics…", lambda: self.call("diagnostics", lambda value: JSONDialog("UGS diagnostics", value, self).exec()))
        action("Save visible log…", self.save_log)
        menu.exec(self.header_menu_position() if anchor is self.overview else self.options_button.mapToGlobal(self.options_button.rect().bottomLeft()))

    def set_configuration(self, value):
        def saved(snapshot): self.preference("configuration", value); self.apply_snapshot(snapshot)
        self.call("configure", saved, configuration=value)

    def set_binaries(self, value):
        def saved(snapshot): self.preference("binaries", value); self.apply_snapshot(snapshot)
        def failed(error):
            self.binary.blockSignals(True); self.binary.setChecked(self.profile.binaries); self.binary.blockSignals(False); self.failed(error)
        if not self.ready or self.needs_reopen or self.client.busy:
            failed({"message": "Reconnect this project and finish active work before changing archives."}); return
        try: self.client.request("configure", on_result=saved, on_error=failed, binariesEnabled=value)
        except (ValueError, OSError, RuntimeError) as error: failed({"message": str(error)})

    def require_perforce_login(self, error, *, on_open=None, on_error=None, prompt=True):
        if self.login_challenge is not None or self.client.stopping:
            return
        self.login_challenge = (error, on_open, on_error)
        self.login_prompt_pending = prompt
        self.needs_reopen = True
        self.finish_history_request()
        self.failed(error)
        self.update_controls()

    def maybe_prompt_perforce_login(self):
        if (self.login_prompt_pending and not self.owner.closing and self.owner.isVisible() and self.owner.isActiveWindow()
                and self.owner.tabs.currentWidget() is self and QApplication.activeModalWidget() is None
                and QApplication.activePopupWidget() is None):
            self.perforce_login()

    def perforce_login(self):
        if self.client.busy or self.client.stopping or self.login_dialog_open:
            return
        self.login_prompt_pending = False
        error, on_open, on_error = self.login_challenge or ({}, None, None)
        workspace = (self.snapshot.get("workspace") or {}) if self.ready else {}
        server = error.get("server") or self.profile.server or workspace.get("ServerAndPort", "")
        user = error.get("user") or self.profile.user or workspace.get("UserName", "")
        self.login_dialog_open = True
        try:
            password = perforce_password(self, server, user)
        finally:
            self.login_dialog_open = False
        if password and not self.client.stopping:
            self.call("p4Login", lambda _: self.connect_backend(on_error=on_error, on_open=on_open, prompt_login=False),
                      server=server, user=user, password=password)
        elif on_error and not self.client.stopping:
            self.login_challenge = None
            on_error({"message": "Perforce sign-in cancelled. Reconnect to try again."})
            self.update_controls()

    def edit_filters(self):
        dialog = FilterDialog(self.snapshot, self)
        if dialog.exec() == QDialog.DialogCode.Accepted: self.call("configure", self.apply_snapshot, **dialog.payload())

    def edit_steps(self):
        dialog = BuildStepsDialog(self.snapshot, self)
        if dialog.exec() == QDialog.DialogCode.Accepted: self.call("configure", self.apply_snapshot, **dialog.payload())

    def edit_editor_arguments(self, after=None):
        dialog = QDialog(self); dialog.setWindowTitle("Editor command line arguments"); dialog.resize(750, 500)
        layout = QVBoxLayout(dialog); table = QTableWidget(0, 3); table.setHorizontalHeaderLabels(["Enabled", "Argument", "Locked by project"]); table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        def add(rule=None):
            rule = rule or {"Name": "", "Enabled": True, "Locked": False}
            row = table.rowCount(); table.insertRow(row)
            check = QCheckBox(); check.setChecked(bool(rule.get("Enabled"))); check.setEnabled(not rule.get("Locked")); table.setCellWidget(row, 0, check)
            text = QTableWidgetItem(rule.get("Name", ""))
            if rule.get("Locked"): text.setFlags(text.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(row, 1, text); locked = QTableWidgetItem("Yes" if rule.get("Locked") else "No"); locked.setFlags(locked.flags() & ~Qt.ItemFlag.ItemIsEditable); table.setItem(row, 2, locked)
        for rule in self.snapshot.get("editorArgumentRules") or []: add(rule)
        prompt = QCheckBox("Prompt for arguments before launching the editor"); prompt.setChecked(bool(self.snapshot.get("editorArgumentsPrompt"))); layout.addWidget(prompt)
        layout.addWidget(table); button_row = QHBoxLayout(); plus = QPushButton("Add argument"); plus.clicked.connect(lambda: add()); button_row.addWidget(plus)
        remove = QPushButton("Remove"); remove.clicked.connect(lambda: table.removeRow(table.currentRow()) if table.currentRow() >= 0 and table.item(table.currentRow(), 2).text() != "Yes" else None); button_row.addWidget(remove); layout.addLayout(button_row)
        def move(delta):
            row = table.currentRow(); target = row + delta
            if row < 0 or not 0 <= target < table.rowCount(): return
            values = [(table.item(index, 1).text(), table.cellWidget(index, 0).isChecked(), table.item(index, 2).text() == "Yes") for index in (row, target)]
            for index, (name, enabled, locked) in zip((target, row), values):
                table.item(index, 1).setText(name); table.item(index, 1).setFlags(table.item(index, 1).flags() & ~Qt.ItemFlag.ItemIsEditable if locked else table.item(index, 1).flags() | Qt.ItemFlag.ItemIsEditable)
                table.cellWidget(index, 0).setChecked(enabled); table.cellWidget(index, 0).setEnabled(not locked); table.item(index, 2).setText("Yes" if locked else "No")
            table.setCurrentCell(target, 1)
        up = QPushButton("Move up"); up.clicked.connect(lambda: move(-1)); button_row.addWidget(up)
        down = QPushButton("Move down"); down.clicked.connect(lambda: move(1)); button_row.addWidget(down)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel); buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject); layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            rules = [{"Name": table.item(row, 1).text(), "Enabled": table.cellWidget(row, 0).isChecked()} for row in range(table.rowCount())]
            def saved(snapshot):
                self.profile.editor_arguments = []; self.owner.save(); self.apply_snapshot(snapshot)
                if callable(after): after()
            self.call("configure", saved, editorArgumentOverrides=rules, editorArgumentsPrompt=prompt.isChecked())

    def sdk_dialog(self):
        def display(value):
            dialog = QDialog(self); dialog.setWindowTitle("Project SDK information"); dialog.resize(850, 550); layout = QVBoxLayout(dialog)
            table = QTableWidget(0, 3); table.setHorizontalHeaderLabels(["Category", "Description", "Actions"]); table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            for entry in value.get("items") or []:
                row = table.rowCount(); table.insertRow(row); table.setItem(row, 0, QTableWidgetItem(entry["category"])); table.setItem(row, 1, QTableWidgetItem(entry["description"]))
                panel = QWidget(); actions = QHBoxLayout(panel); actions.setContentsMargins(0, 0, 0, 0)
                for action in entry.get("actions") or []:
                    button = QPushButton(action["name"]); button.clicked.connect(lambda checked=False, item=action: self.linux_action(item["name"], item["program"], item["arguments"], item["browse"])); actions.addWidget(button)
                table.setCellWidget(row, 2, panel)
            layout.addWidget(table); buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close); buttons.rejected.connect(dialog.reject); layout.addWidget(buttons); dialog.exec()
        self.call("sdk", display)

    def edit_archives(self):
        scope, accepted = QInputDialog.getItem(self, "Archive settings scope", "Edit:", ["Project override", "Global defaults"], 0, False)
        if not accepted: return
        def choose(value):
            self.snapshot["archives"] = value
            data = dict(self.snapshot)
            data["archiveSettings"] = (self.snapshot.get("project") or {}).get("Archives", []) if scope == "Project override" else self.snapshot.get("globalArchives", [])
            dialog = ArchiveDialog(data, self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                payload = dialog.payload()
                if scope == "Global defaults": payload = {"globalArchives": payload["archives"]}
                payload["archiveChannels"] = []
                def saved(snapshot):
                    self.profile.archive_channels = []; self.owner.save(); self.apply_snapshot(snapshot)
                self.call("configure", saved, **payload)
        self.call("archives", choose)

    def edit_schedule(self):
        dialog = ScheduleDialog(self.profile, self, self.snapshot.get("latestChangeTypes"))
        if dialog.exec() == QDialog.DialogCode.Accepted: dialog.apply(self.profile); self.owner.save()

    def advanced_settings(self):
        value = {"perforceOptions": (self.snapshot.get("global") or {}).get("Perforce", {}), "autoResolve": (self.snapshot.get("global") or {}).get("AutoResolveConflicts", True)}
        dialog = JSONDialog("Advanced sync settings", value, self, editable=True)
        if dialog.exec() == QDialog.DialogCode.Accepted: self.call("configure", self.apply_snapshot, **dialog.value())

    def snapshot_settings(self):
        dialog = JSONDialog("Snapshot import settings", {"snapshots": self.snapshot.get("snapshots") or [], "snapshotHost": self.snapshot.get("snapshotHost", ""), "snapshotNamespace": self.snapshot.get("snapshotNamespace", "")}, self, editable=True)
        if dialog.exec() == QDialog.DialogCode.Accepted: self.call("configure", self.apply_snapshot, **dialog.value())

    def snapshot_platforms(self):
        def choose(value):
            platforms = value["platforms"]
            entries = [{"id": str(index), "path": f"{item['Platform']} {item['Runtime']}", "selected": item["selected"]} for index, item in enumerate(platforms)]
            dialog = ChoicesDialog("Import snapshots on subsequent syncs", entries, self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                selected = [{"Platform": platforms[int(index)]["Platform"], "Runtime": platforms[int(index)]["Runtime"]} for index in dialog.selected_ids()]
                self.call("configure", self.apply_snapshot, snapshots=selected, snapshotHost=value["host"], snapshotNamespace=value["ns"])
        self.call("snapshotPlatforms", choose, interactive=True)

    def tools_dialog(self):
        def choose(value):
            entries = [{"id": str(tool["Id"]), "path": tool["Name"], "action": tool.get("Description", ""), "selected": tool.get("enabled", False)} for tool in value.get("tools") or []]
            dialog = ChoicesDialog("Install / update configured tools", entries, self)
            links = QPushButton("Launch installed tool…")
            def show_links():
                menu = QMenu(dialog)
                for tool in value.get("tools") or []:
                    if not tool.get("path"): continue
                    for link in (tool.get("settings") or {}).get("StatusPanelLinks") or []:
                        item = menu.addAction(tool["Name"] + " · " + link["Label"])
                        item.triggered.connect(lambda checked=False, name=tool["Name"], label=link["Label"]: self.launch_tool_link(name, label))
                if menu.isEmpty(): QMessageBox.information(dialog, "Tool links", "No installed tools publish a status-panel launch link.")
                else: menu.exec(links.mapToGlobal(links.rect().bottomLeft()))
            links.clicked.connect(show_links); dialog.layout().insertWidget(1, links)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.call("tools", lambda _: self.call("snapshot", self.apply_snapshot), enabled=dialog.selected_ids(), update=True)
        self.call("tools", choose)

    def build_issues(self, issue=0):
        from .issues import IssuesDialog
        IssuesDialog(self, issue).exec()

    def issue_notification_settings(self):
        from .issues import IssueNotificationSettings
        dialog = IssueNotificationSettings(self.snapshot.get("notificationSettings") or {}, self)
        if dialog.exec() == QDialog.DialogCode.Accepted: self.call("configure", self.apply_snapshot, notificationSettings=dialog.value())

    def clean_workspace(self):
        def completed(value):
            summary = f"Cleanup complete · {value.get('synced', 0)} restored · {value.get('deleted', 0)} files removed · {value.get('removedFolders', 0)} folders removed"
            self.log_text(summary + "\n")
            self.call("snapshot", self.apply_snapshot)

        def choose(value):
            if "page" not in value:
                dialog = ChoicesDialog("Clean workspace — review files", value["candidates"], self)
                if dialog.exec() == QDialog.DialogCode.Accepted and (selected := dialog.selected_ids()):
                    self.call("cleanExecute", completed, token=value["token"], ids=selected)
                return
            dialog = WorkspaceCleanupDialog(value, self.call, self)
            if dialog.exec() == QDialog.DialogCode.Accepted and dialog.selected > 0:
                self.call("cleanExecute", completed, token=value["token"], useSelection=True)
            else:
                self.call("cleanDiscard", lambda _: None, token=value["token"])

        self.call("cleanScan", choose, paged=True)

    def perforce_picker(self, mode, current="", *, entire_workspace=False):
        from .discovery import PerforceBrowser
        workspace = self.snapshot.get("workspace") or {}
        return PerforceBrowser(
            workspace.get("ServerAndPort") or self.profile.server,
            workspace.get("UserName") or self.profile.user,
            mode=mode, current=current, client=workspace.get("ClientName") or self.profile.client,
            branch="" if entire_workspace else workspace.get("BranchPath") or "",
            directory=self.snapshot.get("rootDirectory") or "",
            fixed_connection=True, launcher=self.owner.store.options.get("bridge", ""), parent=self,
        )

    def browse_streams(self):
        browser = self.perforce_picker("streams", self.snapshot.get("stream") or "")
        if browser.exec() == QDialog.DialogCode.Accepted and browser.chosen:
            self.switch_stream(browser.chosen["name"])

    def browse_workspace_projects(self, *, entire_workspace=False):
        workspace = self.snapshot.get("workspace") or {}
        current = workspace.get("ClientProjectPath") or self.profile.client_project
        browser = self.perforce_picker("projects", current, entire_workspace=entire_workspace)
        if browser.exec() != QDialog.DialogCode.Accepted or not browser.chosen:
            return
        project = browser.chosen["name"]
        if project != current or not self.ready:
            self.reopen_workspace(project)

    def reopen_workspace(self, project="", *, on_error=None):
        previous = self.profile.directory, self.profile.client_project
        self.profile.directory = self.snapshot.get("rootDirectory") or self.profile.directory
        self.profile.client_project = project
        if project:
            def project_open_failed(error):
                self.profile.directory, self.profile.client_project = previous
                (on_error or self.failed)(error)

            self.connect_backend(on_error=project_open_failed, on_open=self.owner.save)
        else:
            self.owner.save()
            self.connect_backend(on_error=on_error)

    def stream_reopen_failed(self, error):
        self.failed(error)
        if QMessageBox.question(self, "Project After Stream Switch", "The previous project could not reopen. Browse projects in the updated workspace?") == QMessageBox.StandardButton.Yes:
            self.browse_workspace_projects(entire_workspace=True)

    def switch_project_manually(self):
        value, accepted = QInputDialog.getText(self, "Switch project or stream", "Project name/path or //depot/stream:")
        if not accepted or not (value := value.strip()):
            return
        if value.startswith("//"):
            self.switch_stream(value)
        elif QMessageBox.question(self, "Switch Project", f"Open {value} in this workspace?") == QMessageBox.StandardButton.Yes:
            self.call("cli", lambda _: self.reopen_workspace(), arguments=["switch", value])

    def switch_stream(self, stream):
        if self.client.busy or not self.ready or self.needs_reopen or stream == self.snapshot.get("stream"):
            return
        if QMessageBox.question(self, "Switch Stream", f"Switch this workspace to {stream}?") != QMessageBox.StandardButton.Yes:
            return

        def result(value):
            if value.get("switched"):
                self.reopen_workspace(on_error=self.stream_reopen_failed)
                return
            files = value.get("openedFiles") or []
            if self.confirm_opened_files(stream, files):
                self.call("switchStream", result, stream=stream, reviewedFiles=files)

        self.call("switchStream", result, stream=stream)

    def confirm_opened_files(self, stream, files):
        dialog = QMessageBox(QMessageBox.Icon.Warning, "Opened Perforce Files", f"{len(files)} files are open in Perforce. Switch to {stream} anyway?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, self)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setDetailedText("\n".join(files))
        dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
        return dialog.exec() == QMessageBox.StandardButton.Yes

    def metadata(self, action):
        number = self.selected_change()
        if not number: return
        payload = {"action": action, "change": number}
        if action == "comment":
            row = next((row for row in self.rows if row["number"] == number), {})
            comments = (row.get("summary") or {}).get("Comments") or []
            user = (self.snapshot.get("workspace") or {}).get("UserName", "")
            previous = next((comment.get("Text", "") for comment in comments if comment.get("UserName", "").casefold() == user.casefold()), "")
            text, accepted = QInputDialog.getMultiLineText(self, "Comment on changelist", f"Shared comment on CL {number}:", previous)
            if not accepted: return
            payload["text"] = text
        self.call("metadata", lambda _: self.set_status("Update queued for the metadata service; see its connection status."), **payload)

    def context_menu(self, point):
        clicked_row = self.table.rowAt(point.y())
        if clicked_row >= 0 and self.table.item(clicked_row, 1) is None:
            return
        selected = self.selected_changes()
        if not selected: return
        menu = QMenu(self)
        def add(label, callback, enabled=True):
            item = menu.addAction(label); item.setEnabled(enabled and not self.client.busy); item.triggered.connect(callback)
        one = len(selected) == 1
        add("Sync", lambda: self.update("sync"), one); add("Sync content only", lambda: self.update("content"), one); add("Sync just this change", lambda: self.update("single"), one)
        current = one and selected[0] == (self.snapshot.get("state") or {}).get("CurrentChangeNumber")
        add("Launch editor", self.launch_editor, current); add("Build", lambda: self.update("build"), current); add("Rebuild", lambda: self.update("rebuild"), current); add("Generate project files", lambda: self.update("projectFiles"), current)
        menu.addSeparator()
        for label, action in (("Mark good", "Good"), ("Mark bad", "Bad"), ("Withdraw review", "Unknown"), ("Leave / edit comment…", "comment"), ("Start investigating", "investigate"), ("Finish investigating", "resolve"), ("Add star", "Starred"), ("Remove star", "Unstarred")):
            add(label, lambda checked=False, value=action: self.metadata(value), one and bool(self.snapshot.get("apiUrl")))
        bisect = menu.addMenu("Bisect")
        for state in ("Include", "Exclude", "Pass", "Fail", "Clear"):
            item = bisect.addAction(state); item.triggered.connect(lambda checked=False, value=state: self.call("bisect", self.apply_snapshot, changes=selected, state=value))
        item = bisect.addAction("Sync next candidate"); item.triggered.connect(self.sync_bisect)
        menu.addSeparator(); add("Copy changelist", lambda: QApplication.clipboard().setText(str(selected[0])), one); add("More info in P4V", lambda: self.open_p4v(True), one)
        badges = menu.addMenu("Build logs / badges")
        row = next((row for row in self.rows if row["number"] == selected[0]), {})
        for badge in (row.get("summary") or {}).get("Badges") or []:
            url = badge.get("Url") or ""
            item = badges.addAction(f"{badge.get('BuildType')} — {badge.get('Result')}"); item.setEnabled(bool(url)); item.triggered.connect(lambda checked=False, link=url: QDesktopServices.openUrl(QUrl(link)))
        for link in row.get("links") or []:
            item = menu.addAction(link.get("name") or "Project link"); item.triggered.connect(lambda checked=False, entry=link: self.linux_action(entry.get("name", "Link"), entry.get("url", ""), entry.get("arguments", "")))
        menu.exec(self.table.viewport().mapToGlobal(point))

    def bisect_range(self):
        entries = (self.snapshot.get("state") or {}).get("BisectChanges") or []
        passing = max((item["Change"] for item in entries if item["State"] == "Pass"), default=None)
        failing = min((item["Change"] for item in entries if item["State"] == "Fail" and item["Change"] > (passing or -1)), default=None)
        candidates = sorted(item["Change"] for item in entries if item["State"] == "Include" and (passing or -1) < item["Change"] < (failing or 2**31))
        return passing, failing, candidates

    def sync_bisect(self):
        _, _, candidates = self.bisect_range()
        if not candidates: self.failed({"message": "No included bisect candidates remain between the pass/fail bounds."}); return
        self.run_update(mode="sync", change=candidates[len(candidates) // 2], generateProjectFiles=self.profile.generate_project_files, build=self.profile.build_after)

    def log_text(self, text):
        self.log.moveCursor(QTextCursor.MoveOperation.End); self.log.insertPlainText(text)
        if self.log.document().characterCount() > 1_000_000:
            cursor = QTextCursor(self.log.document()); cursor.setPosition(0); cursor.setPosition(200_000, QTextCursor.MoveMode.KeepAnchor); cursor.removeSelectedText()

    def save_log(self):
        filename, _ = QFileDialog.getSaveFileName(self, "Save visible log", "ugs-log.txt")
        if filename:
            try: Path(filename).write_text(self.log.toPlainText(), encoding="utf-8")
            except OSError as error: self.failed({"message": str(error)})


class DesktopWindow(QMainWindow):
    def __init__(self, store: DesktopStore | None = None, auto_open=False, *, theme_manager=None):
        super().__init__()
        self.store = store or DesktopStore(); self.closing = False; self.retired = []; self.update_worker = None
        self.update_callback = None
        self.issue_alerts = {}; self.issue_dismissed = {}
        self.setWindowTitle(APP_NAME); self.resize(1450, 950)
        self.setWindowIcon(QIcon(str(APP_ICON)))
        version = QLabel(f"v{__version__}", self.menuBar())
        version.setContentsMargins(8, 0, 8, 0)
        version.setToolTip("Installed version")
        self.menuBar().setCornerWidget(version, Qt.Corner.TopRightCorner)
        self.tabs = QTabWidget(); self.tabs.setTabsClosable(True); self.tabs.tabCloseRequested.connect(self.close_tab); self.setCentralWidget(self.tabs)
        self.theme_manager = theme_manager
        if self.theme_manager:
            self.theme_manager.changed.connect(self.refresh_theme)
        self.empty = QLabel("Open an Unreal project to begin.\nThe matching source-built UGS backend handles project discovery, sync and builds."); self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter); self.tabs.addTab(self.empty, "Getting started")
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip(APP_NAME)
        tray_menu = QMenu(); tray_menu.addAction("Show", self.showNormal); tray_menu.addAction("Quit", self.quit_app); self.tray.setContextMenu(tray_menu); self.tray.activated.connect(lambda *_: self.showNormal()); self.tray.show()
        self.menu_ui()
        self.scheduler = QTimer(self); self.scheduler.setInterval(20_000); self.scheduler.timeout.connect(self.tick_schedules); self.scheduler.start()
        self.workspace_refresh_timer = QTimer(self)
        self.workspace_refresh_timer.setInterval(WORKSPACE_REFRESH_INTERVAL_MS)
        self.workspace_refresh_timer.timeout.connect(self.refresh_active_workspace)
        self.workspace_refresh_timer.start()
        self.tabs.currentChanged.connect(self.refresh_active_workspace)
        from .automation import AutomationController
        self.automation = AutomationController(self); self.automation.configure()
        if self.store.load_error: QTimer.singleShot(0, lambda: QMessageBox.warning(self, "Settings could not be loaded", self.store.load_error))
        if auto_open:
            for profile in self.store.profiles:
                if profile.is_open: self.open_profile(profile)

    def menu_ui(self):
        self.menuBar().clear(); file = self.menuBar().addMenu("Project")
        file.addAction("Open project / workspace…", self.add_project); file.addAction("Create / initialize workspace…", self.initialize_workspace)
        file.addAction("Perforce login…", lambda: self.tabs.currentWidget().perforce_login() if isinstance(self.tabs.currentWidget(), WorkspacePane) else None)
        file.addAction("Perforce SSO / terminal login…", lambda: self.tabs.currentWidget().terminal("login") if isinstance(self.tabs.currentWidget(), WorkspacePane) else None)
        file.addAction("Perforce trust…", lambda: self.tabs.currentWidget().terminal("trust") if isinstance(self.tabs.currentWidget(), WorkspacePane) else None)
        recent = file.addMenu("Recent projects")
        for profile in self.store.profiles:
            if profile.recent: recent.addAction(profile.name, lambda checked=False, value=profile: self.open_profile(value))
        recent.addSeparator(); recent.addAction("Clear recent list", self.clear_recent)
        file.addSeparator(); file.addAction("Application settings…", self.preferences); file.addAction("Linux custom tools…", self.custom_tools); file.addAction("Check for updates…", self.check_updates); file.addAction("Quit", self.quit_app)
        help_menu = self.menuBar().addMenu("Help"); help_menu.addAction("About", lambda: QMessageBox.information(self, APP_NAME, f"{APP_NAME} v{__version__}\n\nNative Qt desktop with a source-built Epic UGS core.\nEpic source/binaries retain the Unreal Engine license.\nLinux desktop integrations replace Windows-specific tools."))

    def save(self):
        try: self.store.save()
        except (OSError, ValueError) as error: QMessageBox.warning(self, "Settings could not be saved", str(error))

    def add_project(self):
        dialog = WorkspaceDialog(DesktopProfile(), self, self.store.options.get("bridge", ""))
        if dialog.exec() == QDialog.DialogCode.Accepted:
            profile = dialog.value()
            if not Path(profile.directory).exists(): QMessageBox.warning(self, "Project", "Choose an existing project file or initialized UGS folder."); return
            self.store.profiles.append(profile); self.save(); self.menu_ui(); self.open_profile(profile)

    def open_profile(self, profile, connect=True):
        profile.is_open = True; profile.recent = True
        for index in range(self.tabs.count()):
            widget = self.tabs.widget(index)
            if isinstance(widget, WorkspacePane) and widget.profile.id == profile.id: self.tabs.setCurrentIndex(index); return widget
        if self.tabs.indexOf(self.empty) >= 0: self.tabs.removeTab(self.tabs.indexOf(self.empty))
        pane = WorkspacePane(self, profile); self.tabs.addTab(pane, profile.name); self.tabs.setCurrentWidget(pane)
        if profile in self.store.profiles and not self.store.load_error: self.save(); self.menu_ui()
        if connect: QTimer.singleShot(0, pane.connect_backend)
        return pane

    def clear_recent(self):
        for profile in self.store.profiles: profile.recent = False
        self.save(); self.menu_ui()

    def update_tab_label(self, pane):
        snapshot = pane.snapshot; kind = self.store.options.get("tab_label", "Project")
        name = {"Stream": snapshot.get("stream"), "Workspace": (snapshot.get("workspace") or {}).get("ClientName"), "Root": snapshot.get("rootDirectory"), "Project": pane.profile.name}.get(kind) or pane.profile.name
        index = self.tabs.indexOf(pane)
        if index >= 0: self.tabs.setTabText(index, name)

    def edit_profile(self, pane):
        dialog = WorkspaceDialog(pane.profile, self, self.store.options.get("bridge", ""))
        if dialog.exec() == QDialog.DialogCode.Accepted:
            updated = dialog.value(); index = self.store.profiles.index(pane.profile); self.store.profiles[index] = updated; pane.profile = updated
            self.save(); self.menu_ui(); pane.connect_backend()

    def preferences(self):
        if self.theme_manager is None:
            self.theme_manager = ThemeManager(QApplication.instance())
            self.theme_manager.changed.connect(self.refresh_theme)
            self.theme_manager.apply(self.store.options)
        original_options = self.store.options
        original_appearance = original_options | {"theme": self.theme_manager.key}
        dialog = PreferencesDialog(original_appearance, self, system_palette=lambda: self.theme_manager.system_palette)
        dialog.appearance.preview_changed.connect(self.theme_manager.apply)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.store.options = dialog.value()
            try:
                self.store.save()
            except (OSError, ValueError) as error:
                self.store.options = original_options
                self.theme_manager.apply(original_appearance)
                QMessageBox.warning(self, "Settings could not be saved", str(error))
                return
            self.theme_manager.apply(self.store.options)
            self.configure_autostart(); self.automation.configure()
            for index in range(self.tabs.count()):
                pane = self.tabs.widget(index)
                if isinstance(pane, WorkspacePane): self.update_tab_label(pane)
        else:
            self.theme_manager.apply(original_appearance)

    def refresh_theme(self):
        for index in range(self.tabs.count()):
            pane = self.tabs.widget(index)
            if isinstance(pane, WorkspacePane):
                pane.render_header_links()
                pane.color_branch_links()
                pane.render_rows()
                pane.header.update()

    def custom_tools(self):
        dialog = JSONDialog("Linux tool commands", self.store.options.get("linux_tools") or [], self, editable=True)
        if dialog.exec() != QDialog.DialogCode.Accepted: return
        tools = dialog.value()
        if not isinstance(tools, list) or any(not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or not isinstance(tool.get("command"), str) for tool in tools):
            QMessageBox.warning(self, "Tools", 'Use a list of objects with "name" and "command" fields. Commands support {project}, {root}, {change}.'); return
        self.store.options["linux_tools"] = tools; self.save()
        menu = QMenu(self)
        for tool in tools: menu.addAction(tool["name"], lambda value=tool: self.run_custom_tool(value))
        if tools: menu.exec(self.mapToGlobal(self.rect().center()))

    def check_updates(self):
        if self.update_worker:
            return
        key = "update_preview" if self.store.options.get("preview_builds") else "update_stable"
        url = self.store.options.get(key) or ""
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "kubuntu-ugs"
        p4_command = None
        if url.startswith("p4:"):
            p4_command = tokens(self.store.options.get("p4", "p4"))
            pane = self.tabs.currentWidget()
            if isinstance(pane, WorkspacePane):
                workspace = pane.snapshot.get("workspace") or {}
                for flag, key, default in (("-p", "ServerAndPort", pane.profile.server), ("-u", "UserName", pane.profile.user)):
                    if workspace.get(key) or default:
                        p4_command += [flag, workspace.get(key) or default]
        self.run_update_worker(url, cache, p4_command, lambda result: self.offer_update(result["manifest"], cache, p4_command))

    def run_update_worker(self, source, cache, p4_command, on_ready):
        from .updater import UpdateWorker

        worker = UpdateWorker(source, cache, self, p4_command=p4_command)
        self.update_worker = worker
        self.update_callback = on_ready
        worker.completed.connect(self.update_ready)
        worker.failed.connect(self.update_failed)
        worker.finished.connect(self.update_finished)
        worker.start()

    @Slot(object)
    def update_ready(self, result):
        if not self.closing and self.sender() is self.update_worker:
            self.update_callback(result)

    @Slot(str)
    def update_failed(self, message):
        if not self.closing:
            QMessageBox.warning(self, "Update failed", message)

    @Slot()
    def update_finished(self):
        worker = self.sender()
        if self.update_worker is worker:
            self.update_worker = None
            self.update_callback = None
        worker.deleteLater()

    def offer_update(self, manifest, cache, p4_command):
        from .updater import version_parts

        version = manifest["version"]
        source = manifest["source"]
        if version == __version__ or (source and version_parts(version) < version_parts(__version__)):
            QMessageBox.information(self, "Up to date", f"You're running v{__version__}.")
            return
        if not manifest.get("archive_url"):
            QMessageBox.information(self, "Manual update available", f"GitHub has v{version}. Download the source from GitHub Releases and run the installer to update.")
            return
        method = ("The installer builds the backend from your local Unreal Engine checkout."
                  if source else "The installer uses your team's Linux update package.")
        prompt = f"Installed version  {__version__}\nAvailable version  {version}\n\n{method}"
        dialog = QMessageBox(QMessageBox.Icon.Information, "Update available", prompt, parent=self)
        install_button = dialog.addButton("Install update", QMessageBox.ButtonRole.AcceptRole)
        dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.exec()
        if dialog.clickedButton() != install_button:
            return
        arguments = []
        if source:
            engine = os.environ.get("UGS_INSTALL_ENGINE", "")
            if not engine or not (Path(engine) / "Source").is_dir():
                engine = QFileDialog.getExistingDirectory(self, "Choose your Unreal Engine source checkout", engine)
                if not engine:
                    return
            arguments += ["--engine", engine]
            dotnet = os.environ.get("UGS_INSTALL_DOTNET")
            if dotnet and os.access(dotnet, os.X_OK):
                arguments += ["--dotnet", dotnet]
        bootstrap = os.environ.get("UGS_INSTALL_PIP_BOOTSTRAP")
        if bootstrap and Path(bootstrap).is_file():
            arguments += ["--pip-bootstrap", bootstrap]
        self.run_update_worker(
            manifest, cache, p4_command, lambda result: self.install_update(result["directory"], version, arguments),
        )

    def install_update(self, directory, version, arguments):
        if QMessageBox.question(
            self, "Update ready", f"v{version} was downloaded and verified. Close UnrealGameSyncLinux and run the installer in your terminal?",
        ) != QMessageBox.StandardButton.Yes:
            return
        if any(isinstance(self.tabs.widget(index), WorkspacePane) and self.tabs.widget(index).client.busy for index in range(self.tabs.count())):
            QMessageBox.information(self, "Finish active work", "Finish or cancel active workspace operations before installing the update.")
            return
        try:
            directory = Path(directory)
            terminal = tokens(self.store.options.get("terminal") or "konsole")
            argv = terminal + ["--hold", "-e", "bash", str(directory / "install.sh"), *arguments]
            prefix = os.environ.get("UGS_INSTALL_PREFIX")
            if prefix:
                argv += ["--prefix", prefix]
            launch_detached(argv, str(directory))
            self.quit_app()
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "Installer could not start", str(error))

    def run_custom_tool(self, tool):
        pane = self.tabs.currentWidget()
        if not isinstance(pane, WorkspacePane) or not pane.ready: return
        try: launch_detached(expanded_command(tool["command"], pane.snapshot, pane.selected_change()), pane.snapshot.get("rootDirectory", ""))
        except (ValueError, KeyError, OSError) as error: QMessageBox.warning(self, "Tool could not start", str(error))

    def initialize_workspace(self):
        class InitializationDialog(QDialog):
            def reject(inner):
                if process.state() == QProcess.ProcessState.NotRunning: super().reject()
                else: output.appendPlainText("Wait for initialization to finish before closing.")
            def closeEvent(inner, event):
                if process.state() != QProcess.ProcessState.NotRunning:
                    output.appendPlainText("Wait for initialization to finish before closing."); event.ignore()
                else: super().closeEvent(event)
        dialog = InitializationDialog(self); dialog.setWindowTitle("Create / initialize UGS workspace"); layout = QVBoxLayout(dialog); form = QFormLayout(); fields = {}
        for key, label, placeholder in (("directory", "Working directory", "/home/you/work/Main"), ("stream", "Stream (blank for existing workspace)", "//Depot/Main"), ("server", "Server", "ssl:server:1666"), ("user", "User", ""), ("client", "Client name", ""), ("project", "Project name or relative path", "Game/Game.uproject")):
            edit = QLineEdit(); edit.setPlaceholderText(placeholder); fields[key] = edit; form.addRow(label, edit)
        def browse_workspace(mode):
            from .discovery import PerforceBrowser
            current = fields["stream" if mode == "streams" else "client"].text().strip()
            browser = PerforceBrowser(fields["server"].text(), fields["user"].text(), mode=mode, current=current,
                                      directory=fields["directory"].text(), select_client=True,
                                      launcher=self.store.options.get("bridge", ""), parent=dialog)
            if browser.exec() != QDialog.DialogCode.Accepted or not browser.chosen:
                return
            chosen = browser.chosen
            for key in ("server", "user"):
                fields[key].setText(chosen[key])
            if mode == "streams":
                fields["stream"].setText(chosen["name"])
            else:
                fields["stream"].clear()
                fields["client"].setText(chosen["name"])
                if not fields["directory"].text().strip():
                    fields["directory"].setText(chosen["root"])
        browse_row = QHBoxLayout()
        for label, mode in (("Browse server streams…", "streams"), ("Browse existing workspaces…", "clients")):
            browse = QPushButton(label)
            browse.clicked.connect(lambda checked=False, mode=mode: browse_workspace(mode))
            browse_row.addWidget(browse)
        form.addRow(browse_row)
        layout.addLayout(form); output = QPlainTextEdit(); output.setReadOnly(True); layout.addWidget(output)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel); layout.addWidget(buttons)
        process = QProcess(dialog); process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels); process.readyReadStandardOutput.connect(lambda: output.appendPlainText(bytes(process.readAllStandardOutput()).decode("utf-8", "replace")))
        def run():
            if process.state() != QProcess.ProcessState.NotRunning: return
            values = {key: field.text().strip() for key, field in fields.items()}
            root = Path(values["directory"]).expanduser()
            if not values["directory"] or not root.is_absolute(): QMessageBox.warning(dialog, "Directory", "Enter an absolute local workspace directory."); return
            try:
                root.mkdir(parents=True, exist_ok=True); values["directory"] = str(root)
                command = tokens(self.store.options.get("bridge") or default_bridge()) + ["--cli", "init"]
                if values["stream"]: command.append(values["stream"])
                for key, option in (("server", "Server"), ("user", "User"), ("client", "Client"), ("project", "Project")):
                    if values[key]: command.append(f"-{option}={values[key]}")
                command.append(f'-ClientRoot={values["directory"]}')
                process.setWorkingDirectory(values["directory"]); process.setStandardInputFile(QProcess.nullDevice()); process.start(command[0], command[1:])
                buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            except (ValueError, OSError) as error: QMessageBox.warning(dialog, "Command", str(error))
        process.finished.connect(lambda code, _: (buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True), output.appendPlainText(f"\nExit {code}. Open the initialized folder from Project → Open project.")))
        process.errorOccurred.connect(lambda _: (buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True), output.appendPlainText(process.errorString())))
        buttons.accepted.connect(run); buttons.rejected.connect(lambda: dialog.reject() if process.state() == QProcess.ProcessState.NotRunning else output.appendPlainText("Wait for initialization to finish before closing."))
        dialog.resize(800, 620); dialog.exec()

    def tick_schedules(self):
        if self.automation.busy or QApplication.activeModalWidget() is not None or QApplication.activePopupWidget() is not None: return
        now = datetime.now()
        for profile in self.store.profiles:
            if not schedule_due(profile, now): continue
            pane = self.open_profile(profile)
            if pane.ready and not pane.needs_reopen and not pane.client.busy:
                profile.schedule_last = now.date().isoformat(); self.save(); pane.update("sync", latest=True, scheduled=True)

    def refresh_active_workspace(self):
        if self.closing or not self.isVisible() or self.isMinimized():
            return
        pane = self.tabs.currentWidget()
        if isinstance(pane, WorkspacePane):
            pane.refresh_monitor()
            if pane.login_prompt_pending:
                QTimer.singleShot(0, pane.maybe_prompt_perforce_login)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            self.refresh_active_workspace()

    def notify(self, title, message):
        if self.store.options.get("notifications") and self.tray.isSystemTrayAvailable(): self.tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, 8000)

    def update_issue_alerts(self, pane, alerts):
        if self.closing or self.tabs.indexOf(pane) < 0: return
        from .issues import IssueAlert
        active = set()
        for alert in alerts:
            key = (pane.snapshot.get("apiUrl"), alert["user"], alert["issue"]["Id"]); active.add(key)
            remaining = alert["reason"] & ~self.issue_dismissed.get(key, 0)
            if not remaining or not self.store.options.get("notifications"): continue
            alert = {**alert, "reason": remaining}
            if key in self.issue_alerts: self.issue_alerts[key].update_alert(alert)
            else:
                window = IssueAlert(pane, alert, key); self.issue_alerts[key] = window; window.show()
                area = self.screen().availableGeometry(); window.move(area.right() - window.width() - 20, max(area.top(), area.bottom() - (len(self.issue_alerts) * (window.height() + 10))))
        for key, window in list(self.issue_alerts.items()):
            if window.pane is pane and key not in active: window.reject()

    def configure_autostart(self):
        if not sys.platform.startswith("linux"): return
        path = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart/kubuntu-ugs.desktop"
        if self.store.options.get("startup"):
            path.parent.mkdir(parents=True, exist_ok=True)
            from shutil import which
            installed = Path.home() / ".local" / "bin" / APP_COMMAND
            executable = str(installed) if installed.is_file() else which(APP_COMMAND) or str(Path(sys.executable).parent / APP_COMMAND)
            path.write_text(f"[Desktop Entry]\nType=Application\nName={APP_NAME}\nExec={desktop_quote(executable)}\nTerminal=false\n", encoding="utf-8")
        elif path.is_file(): path.unlink()

    def close_tab(self, index):
        pane = self.tabs.widget(index)
        if not isinstance(pane, WorkspacePane): return
        if pane.client.busy and QMessageBox.question(self, "Operation running", "Cancel this workspace's operation and close the tab?") != QMessageBox.StandardButton.Yes: return
        pane.remember_pane_layout()
        pane.pane_layout_timer.stop()
        pane.client.stop(); self.tabs.removeTab(index); self.retired.append(pane)
        for window in list(self.issue_alerts.values()):
            if window.pane is pane: window.reject()
        pane.profile.is_open = False; self.save(); self.menu_ui()
        # Keep QObject ownership until the backend has stopped; never destroy a live QProcess.
        def retire(*_):
            if pane in self.retired: self.retired.remove(pane)
            pane.deleteLater()
        pane.hide(); pane.client.process.finished.connect(retire)
        if pane.client.process.state() == QProcess.ProcessState.NotRunning: retire()
        if self.tabs.count() == 0: self.tabs.addTab(self.empty, "Getting started")

    def quit_app(self): self.closing = True; self.close()

    def closeEvent(self, event):
        if not self.closing and self.store.options.get("minimize_to_tray") and self.tray.isSystemTrayAvailable(): self.hide(); event.ignore(); return
        panes = [self.tabs.widget(index) for index in range(self.tabs.count()) if isinstance(self.tabs.widget(index), WorkspacePane)] + list(self.retired)
        if any(pane.client.busy for pane in panes) and not self.closing:
            if QMessageBox.question(self, "Operations running", "Cancel active workspace operations and quit?") != QMessageBox.StandardButton.Yes: event.ignore(); return
        self.closing = True
        if self.update_worker and self.update_worker.isRunning():
            event.ignore(); QTimer.singleShot(100, self.close); return
        for pane in panes:
            pane.pane_layout_timer.stop()
            if pane not in self.retired:
                pane.remember_pane_layout()
            pane.client.stop()
        for window in list(self.issue_alerts.values()): window.reject()
        if any(pane.client.process.state() != QProcess.ProcessState.NotRunning for pane in panes):
            event.ignore(); QTimer.singleShot(100, self.close); return
        if not self.store.load_error: self.save()
        self.tray.hide(); event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName("IndependentTools")
    app.setDesktopFileName("kubuntu-ugs")
    app.setWindowIcon(QIcon(str(APP_ICON)))
    from .automation import InstanceServer
    uris = [value[5:] if value.lower().startswith("-uri=") else value for value in sys.argv[1:] if value.lower().startswith(("ugs://", "-uri="))]
    instance = InstanceServer(app)
    try:
        if not instance.start_or_handoff(uris): return 0
    except OSError as error:
        QMessageBox.warning(None, "UGS instance", str(error)); return 1
    store = DesktopStore()
    theme_manager = ThemeManager(app)
    theme_manager.apply({"theme": "system"} if "--system-theme" in sys.argv else store.options)
    window = DesktopWindow(store, auto_open=True, theme_manager=theme_manager); window.show()
    instance.callback = window.automation.uris
    if uris:
        deadline = datetime.now() + timedelta(minutes=2)
        def open_links():
            if any(hasattr(window.tabs.widget(index), "client") and window.tabs.widget(index).client.busy for index in range(window.tabs.count())) and datetime.now() < deadline:
                QTimer.singleShot(100, open_links)
            else: window.automation.uris(uris)
        QTimer.singleShot(100, open_links)
    return app.exec()
