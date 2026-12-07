"""Native, read-only Perforce workspace/stream/project discovery."""
from __future__ import annotations

from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout

from .bridge_client import BridgeClient, default_bridge


class PerforceBrowser(QDialog):
    def __init__(self, server="", user="", *, streams=False, launcher="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Perforce streams" if streams else "Perforce workspaces and projects")
        self.resize(1000, 650)
        self.mode = "streams" if streams else "clients"
        self.client_name = ""; self.client_root = ""; self.chosen = None; self.closing_code = None
        self.backend = BridgeClient(launcher or default_bridge(), self)
        self.backend.process.finished.connect(self._stopped)
        self.server = QLineEdit(server); self.user = QLineEdit(user)
        form = QFormLayout(); form.addRow("Perforce server (blank inherits)", self.server); form.addRow("Perforce user (blank inherits)", self.user)
        row = QHBoxLayout(); self.load = QPushButton("Load"); self.load.clicked.connect(self.query); row.addWidget(self.load)
        login = QPushButton("Perforce login…"); login.clicked.connect(self.login); row.addWidget(login)
        self.back = QPushButton("Back to workspaces"); self.back.clicked.connect(self.clients); self.back.hide(); row.addWidget(self.back)
        self.filter = QLineEdit(); self.filter.setPlaceholderText("Filter results…"); self.filter.textChanged.connect(self.filter_rows); row.addWidget(self.filter, 1)
        self.table = QTableWidget(0, 3); self.table.setHorizontalHeaderLabels(["Name", "Local root / project", "Stream / description"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch); self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows); self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection); self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers); self.table.itemDoubleClicked.connect(lambda *_: self.choose())
        self.status = QLabel("Load server workspaces, then choose one to discover its Unreal projects." if not streams else "Load streams and choose one."); self.status.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Open | QDialogButtonBox.StandardButton.Cancel); buttons.accepted.connect(self.choose); buttons.rejected.connect(self.reject)
        self.backend.busy_changed.connect(lambda busy: (self.load.setEnabled(not busy), self.back.setEnabled(not busy), buttons.button(QDialogButtonBox.StandardButton.Open).setEnabled(not busy)))
        layout = QVBoxLayout(self); layout.addLayout(form); layout.addLayout(row); layout.addWidget(self.table, 1); layout.addWidget(self.status); layout.addWidget(buttons)

    def clients(self):
        self.mode = "clients"; self.back.hide(); self.query()

    def login(self):
        if self.backend.busy: return
        password, accepted = QInputDialog.getText(self, "Perforce login", "Perforce password:", QLineEdit.EchoMode.Password)
        if accepted:
            try: self.backend.request("p4Login", server=self.server.text().strip(), user=self.user.text().strip(), password=password, on_result=lambda _: self.query(), on_error=lambda error: self.status.setText(error.get("message", str(error))))
            except (ValueError, OSError, RuntimeError) as error: self.status.setText(str(error))

    def query(self):
        if self.backend.busy: return
        self.status.setText("Reading Perforce…")
        try: self.backend.request("discover", kind=self.mode, server=self.server.text().strip(), user=self.user.text().strip(), client=self.client_name, on_result=self.loaded, on_error=lambda error: self.status.setText(error.get("message", str(error))))
        except (ValueError, OSError, RuntimeError) as error: self.status.setText(str(error))

    def loaded(self, result):
        if self.closing_code is not None: return
        self.server.setText(result.get("server", self.server.text())); self.user.setText(result.get("user", self.user.text()))
        self.table.setRowCount(0)
        for data in result.get("items") or []:
            row = self.table.rowCount(); self.table.insertRow(row)
            for col, value in enumerate((data["name"], data.get("root", data.get("localPath", "")), data.get("stream") or data.get("description") or data.get("depotPath", ""))):
                item = QTableWidgetItem(str(value)); item.setData(Qt.ItemDataRole.UserRole, data); self.table.setItem(row, col, item)
        self.status.setText(f"{self.table.rowCount()} {self.mode}. " + ("Choose a workspace to browse projects." if self.mode == "clients" else "Choose an item to continue.")); self.filter_rows()

    def filter_rows(self, *_):
        search = self.filter.text().casefold()
        for row in range(self.table.rowCount()): self.table.setRowHidden(row, search not in " ".join(self.table.item(row, col).text() for col in range(3)).casefold())

    def choose(self):
        if self.backend.busy or self.table.currentRow() < 0: return
        data = dict(self.table.item(self.table.currentRow(), 0).data(Qt.ItemDataRole.UserRole))
        if self.mode == "clients":
            self.client_name = data["name"]; self.client_root = data["root"]; self.mode = "projects"; self.back.show(); self.filter.clear(); self.query(); return
        self.chosen = {**data, "server": self.server.text().strip(), "user": self.user.text().strip(), "client": self.client_name, "root": self.client_root}
        self.finish(QDialog.DialogCode.Accepted)

    def finish(self, code):
        self.closing_code = code
        if self.backend.process.state() != QProcess.ProcessState.NotRunning:
            self.status.setText("Closing the Perforce connection…"); self.backend.stop()
        else: super().done(code)

    def _stopped(self, *_):
        if self.closing_code is not None: super().done(self.closing_code)

    def reject(self): self.finish(QDialog.DialogCode.Rejected)

    def closeEvent(self, event):
        if self.backend.process.state() != QProcess.ProcessState.NotRunning: event.ignore(); self.reject()
        else: super().closeEvent(event)
