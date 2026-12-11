"""UGS URI handoff and the original loopback binary automation protocol."""
from __future__ import annotations
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import time
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import QObject, QTimer
from PySide6.QtNetwork import QHostAddress, QLocalServer, QLocalSocket, QTcpServer
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QMessageBox


def parse_uri(uri):
    if len(uri) > 65536: raise ValueError("UGS URI exceeds 64 KiB")
    parsed = urlparse(uri)
    if parsed.scheme.casefold() != "ugs": raise ValueError("Expected a ugs:// link")
    action = parsed.netloc.casefold()
    query = {key.casefold(): values[-1] for key, values in parse_qs(parsed.query, keep_blank_values=True, max_num_fields=20).items()}
    required = {"openproject": ("stream", "project"), "findproject": ("stream", "project"), "execute": ("stream", "changelist", "command"), "openissue": ("id",), "runcustomtool": ("toolname", "args"), "buildstep": ("project", "stream", "step", "changelist", "arguments")}
    if action not in required: raise ValueError("Unknown UGS link action: " + action)
    if any(key not in query for key in required[action]): raise ValueError("UGS link is missing required parameters")
    if action == "openproject":
        if query.get("sync", "false").casefold() not in ("true", "false"): raise ValueError("sync must be true or false")
        if query.get("sync", "false").casefold() == "true": action = "syncproject"
    for key in ("id", "changelist"):
        if key in query and action != "buildstep":
            query[key] = int(query[key])
            if not -2147483648 <= query[key] <= 2147483647: raise ValueError("Integer outside UGS protocol range")
    return {"action": action, **query}


def decode_request(kind, payload):
    stream = io.BytesIO(payload)
    def integer():
        data = stream.read(4)
        if len(data) != 4: raise ValueError("Truncated UGS integer")
        return struct.unpack("<i", data)[0]
    def string():
        length = 0
        for shift in range(0, 35, 7):
            value = stream.read(1)
            if not value: raise ValueError("Truncated UGS string length")
            byte = value[0]; length |= (byte & 127) << shift
            if not byte & 128: break
        else: raise ValueError("Invalid UGS string length")
        if length > 65536: raise ValueError("UGS string exceeds 64 KiB")
        data = stream.read(length)
        if len(data) != length: raise ValueError("Truncated UGS string")
        return data.decode("utf-8")
    if kind in (0, 1, 2): return {"action": {0: "syncproject", 1: "findproject", 2: "openproject"}[kind], "stream": string(), "project": string()}
    if kind == 3: return {"action": "execute", "stream": string(), "changelist": integer(), "command": string(), "project": string()}
    if kind == 4: return {"action": "openissue", "id": integer()}
    if kind == 5: return {"action": "runcustomtool", "toolname": string(), "args": string()}
    raise ValueError("Unknown UGS automation request type")


class InstanceServer(QObject):
    """User-scoped Unix socket replaces the Windows named pipe and activation event."""
    def __init__(self, parent=None):
        super().__init__(parent); self.server = QLocalServer(self); self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.name = "kubuntu-ugs-" + hashlib.sha256(str(Path.home()).encode()).hexdigest()[:20]
        self.callback = None; self.clients = {}
        self.server.newConnection.connect(self.accept)

    def start_or_handoff(self, uris):
        socket = QLocalSocket(); socket.connectToServer(self.name)
        if socket.waitForConnected(300):
            socket.write(json.dumps({"uris": uris}).encode() + b"\n"); socket.waitForBytesWritten(1000); socket.disconnectFromServer(); return False
        if socket.error() not in (QLocalSocket.LocalSocketError.ServerNotFoundError, QLocalSocket.LocalSocketError.ConnectionRefusedError): raise OSError(socket.errorString())
        QLocalServer.removeServer(self.name)
        if not self.server.listen(self.name): raise OSError(self.server.errorString())
        return True

    def accept(self):
        while self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection(); self.clients[socket] = bytearray()
            socket.readyRead.connect(lambda peer=socket: self.read(peer)); socket.disconnected.connect(lambda peer=socket: (self.clients.pop(peer, None), peer.deleteLater()))
            QTimer.singleShot(10000, lambda peer=socket: peer.disconnectFromServer() if peer in self.clients else None)

    def read(self, socket):
        data = self.clients[socket]; data.extend(bytes(socket.readAll()))
        if len(data) > 262144: socket.disconnectFromServer(); return
        if b"\n" not in data: return
        try:
            value = json.loads(data.partition(b"\n")[0]); uris = value["uris"]
            if not isinstance(uris, list) or len(uris) > 8 or any(not isinstance(uri, str) for uri in uris): raise ValueError("Invalid URI handoff")
            if self.callback: self.callback(uris)
        except (ValueError, KeyError, TypeError): pass
        socket.disconnectFromServer()


class AutomationController(QObject):
    def __init__(self, window):
        super().__init__(window); self.window = window; self.busy = False; self.tcp = QTcpServer(self); self.peers = {}; self.timers = set()
        self.tcp.newConnection.connect(self.accept)

    def configure(self):
        self.tcp.close()
        port = self.window.store.options.get("automation_port", 0)
        if port and not self.tcp.listen(QHostAddress.SpecialAddress.LocalHost, int(port)): self.window.notify("UGS automation", self.tcp.errorString())

    def accept(self):
        while self.tcp.hasPendingConnections():
            peer = self.tcp.nextPendingConnection()
            if len(self.peers) >= 8: peer.disconnectFromHost(); continue
            self.peers[peer] = bytearray(); peer.readyRead.connect(lambda socket=peer: self.read(socket)); peer.disconnected.connect(lambda socket=peer: (self.peers.pop(socket, None), socket.deleteLater()))
            QTimer.singleShot(10000, lambda socket=peer: socket.disconnectFromHost() if isinstance(self.peers.get(socket), bytearray) else None)

    def read(self, peer):
        data = self.peers.get(peer)
        if not isinstance(data, bytearray): return
        data.extend(bytes(peer.readAll()))
        if len(data) < 8: return
        kind, length = struct.unpack("<ii", data[:8])
        if length < 0 or length > 1048576: self.reply(peer, 1); return
        if len(data) < 8 + length: return
        self.peers[peer] = None
        try: self.dispatch(decode_request(kind, bytes(data[8:8 + length])), lambda result, payload=b"": self.reply(peer, result, payload))
        except (ValueError, UnicodeError): self.reply(peer, 1)

    def reply(self, peer, result, payload=b""):
        if peer in self.peers:
            peer.write(struct.pack("<ii", result, len(payload)) + payload); peer.disconnectFromHost()

    def uris(self, values):
        self.window.showNormal(); self.window.raise_(); self.window.activateWindow()
        for uri in values:
            try:
                self.dispatch(parse_uri(uri), lambda code, payload=b"": self.window.notify("UGS link", "Action completed." if code == 0 else {1: "Invalid request", 2: "UGS is busy", 3: "Action cancelled", 4: "Action failed", 5: "Project not found"}.get(code, "Action failed")))
            except (ValueError, TypeError) as error: QMessageBox.warning(self.window, "Invalid UGS link", str(error))

    def dispatch(self, request, reply):
        if self.busy or QApplication.activeModalWidget() is not None or QApplication.activePopupWidget() is not None: reply(2); return
        self.busy = True
        def done(code=0, payload=b""):
            self.busy = False; reply(code, payload)
        action = request["action"]
        panes = [self.window.tabs.widget(index) for index in range(self.window.tabs.count()) if hasattr(self.window.tabs.widget(index), "snapshot")]
        if action == "buildstep":
            # The matching Windows source displays these fields; it does not execute a build step.
            QMessageBox.information(self.window, "UGS build step link", "\n".join(f"{name}: {request.get(name, '')}" for name in ("project", "stream", "step", "changelist", "arguments"))); done(); return
        if action in ("openissue", "runcustomtool"):
            pane = next((pane for pane in panes if pane.ready and not pane.client.busy), None)
            if pane is None: done(5); return
            if action == "openissue": pane.build_issues(request["id"]); done(); return
            if QMessageBox.question(self.window, "Run configured tool", f"Run {request['toolname']} with arguments:\n{request['args']}?") != QMessageBox.StandardButton.Yes: done(3); return
            self.send(pane, "toolRun", lambda plan: done(0 if pane.linux_action(plan["name"], plan["program"], plan["arguments"], directory=plan["directory"]) else 4), done, name=request["toolname"], command=request["args"]); return
        def matches(pane):
            settings = pane.snapshot.get("workspace") or {}
            project = settings.get("BranchPath", "") + settings.get("ProjectPath", "")
            return pane.ready and (not request.get("stream") or (pane.snapshot.get("stream") or "").casefold() == request["stream"].casefold()) and (not request.get("project") or project.casefold() == request["project"].casefold())
        pane = next((pane for pane in panes if matches(pane)), None)
        if action == "findproject": done(0, pane.snapshot["projectFile"].encode() if pane else b"") if pane else done(5); return
        if pane is None:
            from .desktop_store import DesktopProfile
            from .native_dialogs import WorkspaceDialog
            dialog = WorkspaceDialog(DesktopProfile(), self.window, self.window.store.options.get("bridge", "")); dialog.setWindowTitle(f"Choose workspace for {request.get('stream', '')} {request.get('project', '')}")
            if dialog.exec() != QDialog.DialogCode.Accepted: done(3); return
            profile = dialog.value()
            if not Path(profile.directory).exists(): done(5); return
            self.window.store.profiles.append(profile); pane = self.window.open_profile(profile); self.window.save()
        elif pane.client.busy: done(2); return
        self.window.tabs.setCurrentWidget(pane)
        self.wait_ready(pane, lambda: self.target(pane, request, done), done)

    def wait_ready(self, pane, callback, done):
        timer = QTimer(self); timer.setInterval(100); self.timers.add(timer); deadline = time.monotonic() + 120
        def poll():
            if pane.ready and not pane.client.busy:
                timer.stop(); self.timers.discard(timer); timer.deleteLater(); callback()
            elif time.monotonic() > deadline or not pane.client.busy and not pane.ready:
                timer.stop(); self.timers.discard(timer); timer.deleteLater(); done(4)
        timer.timeout.connect(poll); timer.start()

    def send(self, pane, operation, callback, done, **fields):
        def failed(value): pane.failed(value); done(4)
        try: pane.client.request(operation, on_result=callback, on_error=failed, **fields)
        except (ValueError, OSError, RuntimeError) as error: failed({"message": str(error)})

    def target(self, pane, request, done, switched=0):
        workspace = pane.snapshot.get("workspace") or {}; requested_stream = request.get("stream"); requested_project = request.get("project")
        current_project = workspace.get("BranchPath", "") + workspace.get("ProjectPath", "")
        switch = requested_stream if requested_stream and (pane.snapshot.get("stream") or "").casefold() != requested_stream.casefold() else requested_project if requested_project and current_project.casefold() != requested_project.casefold() else ""
        if switch:
            if switched >= 2: done(5); return
            if QMessageBox.question(self.window, "Switch workspace for UGS link", f"Switch {workspace.get('ClientName')} to:\n{switch}?") != QMessageBox.StandardButton.Yes: done(3); return
            def changed(_):
                pane.profile.client_project = ""; pane.profile.directory = pane.snapshot["rootDirectory"]; self.window.save(); pane.connect_backend()
                self.wait_ready(pane, lambda: self.target(pane, request, done, switched + 1), done)
            self.send(pane, "cli", changed, done, arguments=["switch", switch]); return
        action = request["action"]
        if action == "execute":
            command, accepted = QInputDialog.getMultiLineText(self.window, "Run Linux build command", "Review the shell command for this workspace:", request["command"])
            if not accepted: done(3); return
            def run(): self.run_update(pane, {"mode": "exec", "program": "/bin/bash", "arguments": subprocess.list2cmdline(["-lc", command])}, done, lambda: done())
            number = request["changelist"]
            if number > 0:
                choice = QMessageBox.question(self.window, "Sync before command", f"Sync CL {number} before running the command?\nYes: sync then run. No: run in the current workspace.", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel)
                if choice == QMessageBox.StandardButton.Cancel: done(3); return
                if choice == QMessageBox.StandardButton.Yes: self.run_update(pane, {"mode": "sync", "change": number}, done, run); return
            run(); return
        payload = {"mode": "sync", "latestType": pane.latest.currentData() or "LatestChange", "visibleChanges": [row["number"] for row in pane.rows], **pane.archive_update_options(), "build": pane.profile.build_after, "generateProjectFiles": pane.profile.generate_project_files}
        if action == "openproject":
            pane.client.request("launch", on_result=lambda _: done(0, pane.snapshot["projectFile"].encode()), on_error=lambda _: self.run_update(pane, payload, done, lambda: done(0, pane.snapshot["projectFile"].encode())))
            return
        self.run_update(pane, payload, done, lambda: done(0, pane.snapshot["projectFile"].encode()))

    def run_update(self, pane, payload, done, success):
        def result(value):
            if value.get("result") == "ConfirmEarlierSync":
                target, last_submitted = value["change"], value["lastSubmitted"]
                if pane.confirm_earlier_sync(target, last_submitted):
                    self.run_update(pane, {**payload, "approvedTarget": target, "approvedLastSubmitted": last_submitted}, done, success)
                else:
                    done(3)
                return
            pane.set_status(value.get("message") or "")
            if value.get("result") in ("FilesToDelete", "FilesToClobber"):
                from .native_dialogs import ChoicesDialog
                key = "deleteFiles" if value["result"] == "FilesToDelete" else "clobberFiles"
                dialog = ChoicesDialog("Review automation file changes", [{"id": path, "path": path, "action": key, "selected": selected} for path, selected in value.get(key, {}).items()], pane)
                if dialog.exec() != QDialog.DialogCode.Accepted: done(3); return
                self.run_update(pane, {"mode": "sync", "retry": True, "conflictToken": value["conflictToken"], key: dialog.selected_ids()}, done, success); return
            if value.get("state"): pane.snapshot["state"] = value["state"]; pane.apply_snapshot(pane.snapshot)
            if value.get("success"): success()
            else: done(3 if value.get("result") == "Canceled" else 4)
        self.send(pane, "update", result, done, **payload)
