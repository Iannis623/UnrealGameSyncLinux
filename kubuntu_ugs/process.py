"""One foreground job at a time, with bounded streaming and process-group cancellation."""
from __future__ import annotations

import codecs
import os
import queue
import signal
import subprocess
import threading
import time


class Job:
    def __init__(self, argv: list[str], cwd: str, env: dict[str, str]):
        self.events: queue.Queue[tuple[str, str]] = queue.Queue(maxsize=256)
        self.cancelled = False
        self.stop_at: float | None = None
        self.hard_stopped = False
        self.eof = False
        self.capture = ""
        self.truncated = False
        self.process = subprocess.Popen(
            argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, shell=False,
            start_new_session=(os.name == "posix"),
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        self.group = self.process.pid
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        assert self.process.stdout is not None
        try:
            while data := self.process.stdout.read1(8192):
                self.events.put(("output", decoder.decode(data)))
            tail = decoder.decode(b"", final=True)
            if tail:
                self.events.put(("output", tail))
        except OSError as exc:
            self.events.put(("output", f"\nOutput read error: {exc}\n"))
        finally:
            self.process.stdout.close()
            self.events.put(("eof", ""))

    def _signal_group(self, force: bool) -> None:
        if os.name == "posix":
            try:
                os.killpg(self.group, signal.SIGKILL if force else signal.SIGTERM)
            except ProcessLookupError:
                pass
        elif self.process.poll() is None:
            # Windows is a test/preview host. Linux cancellation uses its own session.
            subprocess.run(["taskkill", "/PID", str(self.group), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, check=False)
            # taskkill can be denied by a sandbox even when our child handle is valid.
            if self.process.poll() is None:
                self.process.kill()

    def cancel(self) -> None:
        if not self.cancelled:
            self.cancelled = True
            self.stop_at = time.monotonic()
            self._signal_group(False)

    def poll(self) -> tuple[str, int | None]:
        parts = []
        for _ in range(128):
            try:
                kind, data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "eof":
                self.eof = True
            else:
                parts.append(data)
        output = "".join(parts)
        # Keep only bounded text for structured operations. The UI separately bounds its log.
        room = max(0, 8 * 1024 * 1024 - len(self.capture))
        self.capture += output[:room]
        self.truncated |= len(output) > room
        code = self.process.poll()
        if self.cancelled and not self.hard_stopped and (code is not None or time.monotonic() - (self.stop_at or 0) >= 3):
            self._signal_group(True)
            self.hard_stopped = True
        return output, code if self.eof and code is not None else None
