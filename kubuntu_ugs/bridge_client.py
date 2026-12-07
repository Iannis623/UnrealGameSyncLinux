"""Asynchronous, bounded JSON transport to the source-built UGS domain host."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import uuid

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal
from .core import tokens


class BridgeClient(QObject):
    event = Signal(str, object)
    output = Signal(str)
    busy_changed = Signal(bool)

    def __init__(self, launcher: str, parent=None):
        super().__init__(parent)
        self.launcher = launcher
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        if os.name == "posix":
            parameters = QProcess.UnixProcessParameters()
            parameters.flags = QProcess.UnixProcessFlag.CreateNewSession
            self.process.setUnixProcessParameters(parameters)
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.readyReadStandardError.connect(lambda: self.output.emit(bytes(self.process.readAllStandardError()).decode("utf-8", "replace")))
        self.process.errorOccurred.connect(self.failed)
        self.process.finished.connect(self.finished)
        self.buffer = bytearray()
        self.pending: dict[str, tuple[object, object]] = {}
        self.queued: list[bytes] = []
        self.stopping = False
        self.process.started.connect(self.flush)

    @property
    def busy(self):
        return bool(self.pending)

    def start(self):
        argv = tokens(self.launcher)
        self.stopping = False
        self.process.start(argv[0], argv[1:])

    def request(self, operation: str, on_result=None, on_error=None, **payload):
        if self.stopping:
            raise RuntimeError("The workspace backend is closing.")
        identifier = uuid.uuid4().hex
        frame = json.dumps({"id": identifier, "operation": operation, **payload}, ensure_ascii=False).encode("utf-8") + b"\n"
        if len(frame) > 4 * 1024 * 1024:
            raise ValueError("The request exceeds the backend's 4 MiB limit.")
        self.pending[identifier] = (on_result, on_error)
        self.busy_changed.emit(True)
        self.queued.append(frame)
        try:
            if self.process.state() == QProcess.ProcessState.NotRunning:
                self.start()
            else:
                self.flush()
        except (ValueError, OSError):
            self.fail_pending("Could not start the configured backend launcher.")
            raise
        return identifier

    def flush(self):
        if self.process.state() == QProcess.ProcessState.Running:
            while self.queued:
                self.process.write(self.queued.pop(0))

    def cancel(self):
        if self.process.state() == QProcess.ProcessState.Running:
            self.process.write(b'{"operation":"cancel"}\n')

    def read_output(self):
        self.buffer.extend(bytes(self.process.readAllStandardOutput()))
        if len(self.buffer) > 16 * 1024 * 1024:
            self.output.emit("Backend frame exceeded 16 MiB; disconnecting.\n")
            self.stop(force=True)
            return
        while b"\n" in self.buffer:
            line, _, remainder = self.buffer.partition(b"\n")
            self.buffer = bytearray(remainder)
            text = line.decode("utf-8", "replace").rstrip("\r")
            if not text.startswith("@ugs-json "):
                self.output.emit(text + "\n")
                continue
            try:
                frame = json.loads(text[len("@ugs-json "):])
                kind, value = frame["kind"], frame.get("value")
                identifier = frame.get("id")
                if identifier in self.pending and kind in ("result", "error", "cancelled"):
                    success, failure = self.pending.pop(identifier)
                    callback = success if kind == "result" else failure
                    try:
                        if callback: callback(value)
                        elif kind != "result": self.event.emit(kind, value)
                    except Exception as error:
                        self.output.emit(f"Backend result handler failed: {error}\n")
                        self.event.emit("error", {"message": str(error)})
                    finally:
                        self.busy_changed.emit(bool(self.pending))
                else:
                    self.event.emit(kind, value)
            except (ValueError, KeyError, TypeError) as error:
                self.output.emit(f"Invalid backend frame: {error}\n")

    def failed(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.fail_pending(self.process.errorString())

    def finished(self, *_):
        self.read_output()
        self.fail_pending("Workspace backend exited.")

    def fail_pending(self, message):
        waiting, self.pending = self.pending, {}
        self.queued.clear()
        self.buffer.clear()
        for _, callback in waiting.values():
            if callback:
                try: callback({"message": message})
                except Exception as error: self.output.emit(f"Backend failure handler failed: {error}\n")
        if waiting:
            self.event.emit("error", {"message": message})
        self.busy_changed.emit(False)

    def stop(self, force=False):
        self.stopping = True
        if self.process.state() == QProcess.ProcessState.NotRunning:
            return
        if force:
            pid = self.process.processId()
            if os.name == "posix" and pid:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                self.process.kill()
        else:
            self.cancel()
            self.process.closeWriteChannel()
            QTimer.singleShot(10_000, lambda: self.stop(force=True) if self.process.state() != QProcess.ProcessState.NotRunning else None)


def default_bridge() -> str:
    configured = os.environ.get("UGS_BRIDGE")
    if configured:
        if Path(configured).is_file():
            import shlex
            return shlex.quote(configured)
        return configured
    candidates = [Path(__file__).resolve().parent.parent / "runtime" / "UgsBridge", Path.home() / ".local/share/kubuntu-ugs/runtime/UgsBridge"]
    for path in candidates:
        if path.is_file():
            import shlex
            return shlex.quote(str(path))
    return "UgsBridge"
