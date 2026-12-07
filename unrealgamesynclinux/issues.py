"""Build health browser backed by the matching UGS issue service contracts."""
from __future__ import annotations
import html

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QPushButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QTextBrowser, QVBoxLayout


class IssueNotificationSettings(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent); self.setWindowTitle("Build issue notifications")
        self.projects = QLineEdit(" ".join(settings.get("NotifyProjects") or [])); self.projects.setPlaceholderText("All projects when blank")
        self.minutes = {}; form = QFormLayout(); form.addRow("Projects", self.projects)
        for key, label in (("NotifyUnassignedMinutes", "Unassigned after (minutes)"), ("NotifyUnacknowledgedMinutes", "Unacknowledged after (minutes)"), ("NotifyUnresolvedMinutes", "Unresolved after (minutes)")):
            spin = QSpinBox(); spin.setRange(-1, 65535); spin.setSpecialValueText("Disabled"); spin.setValue(settings.get(key, -1)); self.minutes[key] = spin; form.addRow(label, spin)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel); buttons.accepted.connect(self.accept); buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self); layout.addLayout(form); layout.addWidget(buttons)

    def value(self): return {"NotifyProjects": self.projects.text().split(), **{key: spin.value() for key, spin in self.minutes.items()}}


class IssueAlert(QDialog):
    def __init__(self, pane, alert, key):
        super().__init__(pane.owner, Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.pane = pane; self.key = key; self.alert = alert; self.dismissed = False
        self.setWindowTitle(f"Build issue #{alert['issue']['Id']}"); self.resize(460, 220)
        self.text = QLabel(); self.text.setTextFormat(Qt.TextFormat.PlainText); self.text.setWordWrap(True)
        row = QHBoxLayout(); accept = QPushButton("Accept / acknowledge"); accept.clicked.connect(self.take); dismiss = QPushButton("Dismiss"); dismiss.clicked.connect(self.reject); details = QPushButton("Details…"); details.clicked.connect(lambda: pane.build_issues(self.alert['issue']['Id'])); row.addWidget(accept); row.addWidget(dismiss); row.addWidget(details)
        layout = QVBoxLayout(self); layout.addWidget(self.text, 1); layout.addLayout(row); self.update_alert(alert)

    def update_alert(self, alert):
        self.alert = alert; issue = alert["issue"]
        owner = issue.get("Owner") or "Unassigned"
        self.text.setText(f"{issue.get('Summary', '')}\n\nOwner: {owner}\n{issue.get('Details', '')}")

    def take(self):
        self.pane.call("issues", issue=self.alert["issue"]["Id"], update={"Owner": self.alert["user"], "Acknowledged": True, "NominatedBy": None}); self.reject()

    def done(self, result):
        if not self.dismissed:
            owner = self.pane.owner
            owner.issue_dismissed[self.key] = owner.issue_dismissed.get(self.key, 0) | self.alert["reason"]
            owner.issue_alerts.pop(self.key, None); self.dismissed = True
        super().done(result)


class IssuesDialog(QDialog):
    def __init__(self, pane, issue=0):
        super().__init__(pane); self.pane = pane; self.count = 100; self.user = ""; self.initial_issue = issue
        self.setWindowTitle("UGS build issues / health"); self.resize(1150, 800)
        self.search = QComboBox(); self.search.addItem("All projects", ""); self.search.currentIndexChanged.connect(lambda *_: self.refresh())
        self.resolved = QCheckBox("Include resolved"); self.resolved.toggled.connect(lambda *_: self.refresh())
        refresh = QPushButton("Refresh"); refresh.clicked.connect(self.refresh)
        more = QPushButton("Load more"); more.clicked.connect(self.more)
        row = QHBoxLayout(); row.addWidget(self.search, 1); row.addWidget(self.resolved); row.addWidget(refresh); row.addWidget(more)
        self.table = QTableWidget(0, 7); self.table.setHorizontalHeaderLabels(["Issue", "Summary", "Owner", "Acknowledged", "Fix CL", "Streams", "Created"]); self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch); self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows); self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection); self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers); self.table.itemSelectionChanged.connect(self.details)
        self.description = QTextBrowser(); self.description.setOpenExternalLinks(True)
        split = QSplitter(Qt.Orientation.Vertical); split.addWidget(self.table); split.addWidget(self.description); split.setSizes([350, 350])
        actions = QHBoxLayout(); self.actions = []
        for label, handler in (("Take ownership", lambda: self.update(Owner=self.user)), ("Assign…", self.assign), ("Acknowledge", lambda: self.update(Acknowledged=True)), ("Unacknowledge", lambda: self.update(Acknowledged=False)), ("Mark fixed…", self.fix), ("Mark unfixed", lambda: self.update(FixChange=0, Resolved=False)), ("Resolve", lambda: self.update(Resolved=True)), ("Reopen", lambda: self.update(Resolved=False))):
            button = QPushButton(label); button.clicked.connect(handler); actions.addWidget(button); self.actions.append(button)
        self.status = QLabel(); self.status.setWordWrap(True)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close); close.rejected.connect(self.reject)
        layout = QVBoxLayout(self); layout.addLayout(row); layout.addWidget(split, 1); layout.addLayout(actions); layout.addWidget(self.status); layout.addWidget(close)
        pane.client.busy_changed.connect(self.enabled)
        self.timer = QTimer(self); self.timer.setInterval(30000); self.timer.timeout.connect(self.refresh); self.timer.start()
        QTimer.singleShot(0, self.refresh)

    def enabled(self, busy):
        self.table.setEnabled(not busy)
        for button in self.actions: button.setEnabled(not busy and (self.selected() > 0 or getattr(self, "current_issue", 0) > 0))

    def selected(self):
        return int(self.table.item(self.table.currentRow(), 0).text()) if self.table.currentRow() >= 0 else 0

    def more(self): self.count += 100; self.refresh()

    def request(self, callback, **payload):
        if self.pane.client.busy: return
        try: self.pane.client.request("issues", on_result=callback, on_error=lambda value: self.status.setText(value.get("message", str(value))), **payload)
        except (OSError, ValueError, RuntimeError) as error: self.status.setText(str(error))

    def refresh(self):
        fields = {"resolved": self.resolved.isChecked(), "count": self.count}
        if self.search.count() > 1: fields["filter"] = self.search.currentData()
        self.request(self.loaded, **fields)

    def loaded(self, value):
        selected = self.initial_issue or self.selected(); self.initial_issue = 0; self.user = value.get("user", "")
        self.search.blockSignals(True)
        current = value.get("filter", ""); self.search.clear(); self.search.addItem("All projects", "")
        for name in value.get("filters") or []: self.search.addItem(name, name)
        self.search.setCurrentIndex(max(0, self.search.findData(current))); self.search.blockSignals(False)
        self.table.blockSignals(True); self.table.setRowCount(0)
        for issue in value.get("issues") or []:
            row = self.table.rowCount(); self.table.insertRow(row)
            values = [issue["Id"], issue.get("Summary", ""), issue.get("Owner", ""), issue.get("AcknowledgedAt") or "", issue.get("FixChange", 0), ", ".join(issue.get("Streams") or []), issue.get("CreatedAt", "")]
            for col, text in enumerate(values): self.table.setItem(row, col, QTableWidgetItem(str(text)))
            if issue["Id"] == selected: self.table.selectRow(row)
        self.table.blockSignals(False); self.status.setText(value.get("status", "") + (" · Updates queued" if value.get("pending") else ""))
        if selected and self.selected() != selected: self.request(self.render_details, issue=selected)
        else: self.details()

    def details(self):
        if self.selected(): self.request(self.render_details, issue=self.selected())

    def render_details(self, value):
        issue = value["issue"]; self.current_issue = int(issue["Id"])
        escaped = lambda value: html.escape(str(value or ""))
        parts = [f"<h2>#{issue['Id']} — {escaped(issue.get('Summary'))}</h2>", f"<p>Owner: {escaped(issue.get('Owner'))} · Nominated by: {escaped(issue.get('NominatedBy'))} · Fix: {issue.get('FixChange', 0)}</p>", f"<pre>{escaped(issue.get('Details'))}</pre>"]
        for build in value.get("builds") or []:
            parts.append(f"<p>CL {build['Change']} · {escaped(build.get('JobName'))} / {escaped(build.get('JobStepName'))} — {escaped(build.get('Outcome'))}<br>")
            for field, label in (("JobUrl", "Job"), ("JobStepUrl", "Step"), ("ErrorUrl", "Errors")):
                if build.get(field): parts.append(f'<a href="{html.escape(build[field], quote=True)}">{label}</a> · ')
            parts.append("</p>")
        for diagnostic in value.get("diagnostics") or []:
            parts.append(f"<pre>{escaped(diagnostic.get('Message'))}</pre>")
            if diagnostic.get("Url"): parts.append(f'<a href="{html.escape(diagnostic["Url"], quote=True)}">Diagnostic log</a>')
        self.description.setHtml("".join(parts))

    def update(self, **fields):
        issue = self.selected() or getattr(self, "current_issue", 0)
        if issue: self.request(lambda value: self.status.setText("Update queued for the issue service; refresh after it is delivered."), issue=issue, update=fields)

    def assign(self):
        owner, accepted = QInputDialog.getText(self, "Assign issue", "Perforce user (blank unassigns):")
        if accepted: self.update(Owner=owner, NominatedBy=self.user)

    def fix(self):
        number, accepted = QInputDialog.getInt(self, "Mark issue fixed", "Fix changelist (-1 for systemic issue):", 0, -1, 2147483647)
        if accepted: self.update(FixChange=number)

    def done(self, result):
        self.timer.stop()
        try: self.pane.client.busy_changed.disconnect(self.enabled)
        except RuntimeError: pass
        super().done(result)
