"""Searchable Perforce stream, workspace, and project discovery."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer, Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from .bridge_client import BridgeClient, default_bridge
from .native_dialogs import perforce_password


class PerforceBrowser(QDialog):
    COLUMNS = {
        "streams": (("Stream", "name"), ("Name", "description"), ("Type", "type")),
        "clients": (("Workspace", "name"), ("Local root", "root"), ("Stream", "stream")),
        "projects": (("Project", "name"), ("Local path", "localPath"), ("Depot path", "depotPath")),
    }

    def __init__(self, server="", user="", *, mode="clients", client="", branch="", directory="",
                 current="", select_client=False, fixed_connection=False, launcher="", parent=None):
        super().__init__(parent)
        self.setWindowTitle({"streams": "Select Perforce Stream", "clients": "Browse Perforce Workspaces", "projects": "Select Unreal Project"}[mode])
        self.resize(960, 600)
        self.mode = self.initial_mode = mode
        self.client_name, self.branch, self.current = client, branch, current
        self.select_client = select_client
        self.client_root = directory if mode == "projects" else ""
        self.chosen = None
        self.closing_code = None
        self.results_loaded = False
        self.has_shown = False
        self.login_error = None
        self.login_dialog_open = False
        self.backend = BridgeClient(launcher or default_bridge(), self)
        self.backend.process.finished.connect(self._stopped)
        base = Path(directory).expanduser() if directory else None
        if base and base.is_dir():
            self.backend.process.setWorkingDirectory(str(base.resolve()))
            if os.name == "posix":
                environment = QProcessEnvironment.systemEnvironment()
                environment.insert("PWD", str(base.resolve()))
                self.backend.process.setProcessEnvironment(environment)

        self.server = QLineEdit(server)
        self.user = QLineEdit(user)
        form = QFormLayout()
        for label, field in (("Perforce server", self.server), ("Perforce user", self.user)):
            field.setPlaceholderText("Use Perforce defaults")
            field.setReadOnly(fixed_connection)
            field.textEdited.connect(self.connection_edited)
            form.addRow(label, field)

        row = QHBoxLayout()
        self.load = QPushButton("Reload")
        self.load.clicked.connect(self.query)
        row.addWidget(self.load)
        self.login_button = QPushButton("Perforce login…")
        self.login_button.clicked.connect(self.login)
        row.addWidget(self.login_button)
        self.back = QPushButton("Back to workspaces")
        self.back.clicked.connect(self.clients)
        row.addWidget(self.back)
        self.filter = QLineEdit()
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self.filter_rows)
        self.filter.returnPressed.connect(self.choose)
        row.addWidget(self.filter, 1)

        self.table = QTableWidget(0, 3)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.itemDoubleClicked.connect(lambda *_: self.choose())
        self.table.itemSelectionChanged.connect(self.update_controls)
        self.status = QLabel()
        self.status.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Open | QDialogButtonBox.StandardButton.Cancel)
        self.open_button = buttons.button(QDialogButtonBox.StandardButton.Open)
        buttons.accepted.connect(self.choose)
        buttons.rejected.connect(self.reject)
        self.backend.busy_changed.connect(self.update_controls)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addLayout(row)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status)
        layout.addWidget(buttons)
        self.update_columns()
        self.update_controls()
        self.filter.setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.has_shown:
            self.has_shown = True
            QTimer.singleShot(0, self.query)

    def update_columns(self):
        self.table.setHorizontalHeaderLabels([label for label, _ in self.COLUMNS[self.mode]])
        self.filter.setPlaceholderText(f"Filter {self.mode if self.mode != 'clients' else 'workspaces'}…")
        self.back.setVisible(self.mode == "projects" and self.initial_mode == "clients")

    def selected_item(self):
        row = self.table.currentRow()
        if row >= 0 and not self.table.isRowHidden(row):
            item = self.table.item(row, 0)
            if item and item.isSelected():
                return item
        return None

    def update_controls(self, *_):
        idle = not self.backend.busy and self.closing_code is None
        for widget in (self.load, self.back, self.login_button, self.server, self.user):
            widget.setEnabled(idle)
        self.open_button.setEnabled(idle and self.selected_item() is not None)

    def clients(self):
        self.mode = "clients"
        self.filter.clear()
        self.query()

    def connection_edited(self):
        self.login_error = None
        self.results_loaded = False
        self.table.setRowCount(0)
        if self.initial_mode == "clients":
            self.mode = "clients"
            self.client_name = ""
            self.update_columns()
        self.status.setText("Reload to read from the selected Perforce connection.")
        self.update_controls()

    def show_error(self, error):
        if self.closing_code is None:
            self.status.setText(error.get("message", str(error)))

    def login(self):
        if self.backend.busy or self.closing_code is not None or self.login_dialog_open:
            return
        error = self.login_error or {}
        server = error.get("server") or self.server.text().strip()
        user = error.get("user") or self.user.text().strip()
        self.login_dialog_open = True
        try:
            password = perforce_password(self, server, user)
        finally:
            self.login_dialog_open = False
        if password and self.closing_code is None:
            self.status.setText("Signing in to Perforce…")
            try:
                self.backend.request("p4Login", server=server, user=user, password=password,
                                     on_result=lambda _: self.query(prompt_login=False), on_error=self.show_error)
            except (ValueError, OSError, RuntimeError) as error:
                self.status.setText(str(error))

    def query_failed(self, error, prompt_login):
        self.show_error(error)
        if self.closing_code is None and error.get("type") == "PerforceLoginRequiredException":
            self.login_error = error
            if prompt_login:
                QTimer.singleShot(0, lambda: self.login() if self.isVisible() and self.login_error is error else None)

    def query(self, *, prompt_login=True):
        if self.backend.busy or self.closing_code is not None:
            return
        self.login_error = None
        self.results_loaded = False
        self.table.setRowCount(0)
        self.update_columns()
        self.status.setText("Reading Perforce…")
        try:
            self.backend.request("discover", kind=self.mode, server=self.server.text().strip(), user=self.user.text().strip(),
                                 client=self.client_name if self.mode == "projects" else "", branch=self.branch,
                                 on_result=self.loaded, on_error=lambda error: self.query_failed(error, prompt_login))
        except (ValueError, OSError, RuntimeError) as error:
            self.status.setText(str(error))

    def loaded(self, result):
        if self.closing_code is not None:
            return
        self.server.setText(result.get("server") or self.server.text())
        self.user.setText(result.get("user") or self.user.text())
        records = result.get("items") or []
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(records))
        for row, data in enumerate(records):
            for col, (_, key) in enumerate(self.COLUMNS[self.mode]):
                item = QTableWidgetItem(data.get(key) or "")
                item.setData(Qt.ItemDataRole.UserRole, data)
                self.table.setItem(row, col, item)
        self.table.setSortingEnabled(True)
        self.table.sortItems(0, Qt.SortOrder.AscendingOrder)
        self.table.clearSelection()
        self.results_loaded = True
        self.filter_rows(preferred=self.current if self.mode == self.initial_mode else "")

    def filter_rows(self, *_args, preferred=""):
        words = self.filter.text().casefold().split()
        first = preferred_row = None
        visible = 0
        for row in range(self.table.rowCount()):
            text = " ".join(self.table.item(row, col).text() for col in range(self.table.columnCount())).casefold()
            matches = all(word in text for word in words)
            self.table.setRowHidden(row, not matches)
            if matches:
                visible += 1
                if first is None:
                    first = row
                if preferred and self.table.item(row, 0).text() == preferred:
                    preferred_row = row
        if preferred_row is not None or not self.selected_item():
            row = preferred_row if preferred_row is not None else first
            if row is not None:
                self.table.selectRow(row)
                self.table.scrollToItem(self.table.item(row, 0))
            else:
                self.table.clearSelection()
        if self.results_loaded:
            label = "workspaces" if self.mode == "clients" else self.mode
            self.status.setText(f"{visible} of {self.table.rowCount()} {label}" if words else f"{visible} {label}")
        self.update_controls()

    def choose(self):
        if self.backend.busy or self.closing_code is not None or (item := self.selected_item()) is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if self.mode == "clients":
            self.client_name, self.client_root = data["name"], data["root"]
            if not self.select_client:
                self.mode = "projects"
                self.filter.clear()
                self.query()
                return
        self.chosen = {**data, "server": self.server.text().strip(), "user": self.user.text().strip(),
                       "client": self.client_name, "root": self.client_root}
        self.finish(QDialog.DialogCode.Accepted)

    def finish(self, code):
        self.closing_code = code
        self.update_controls()
        if self.backend.process.state() != QProcess.ProcessState.NotRunning:
            self.status.setText("Closing the Perforce connection…")
            self.backend.stop()
        else:
            super().done(code)

    def _stopped(self, *_):
        if self.closing_code is not None:
            super().done(self.closing_code)

    def reject(self):
        self.finish(QDialog.DialogCode.Rejected)

    def closeEvent(self, event):
        if self.backend.process.state() != QProcess.ProcessState.NotRunning:
            event.ignore()
            self.reject()
        else:
            super().closeEvent(event)
