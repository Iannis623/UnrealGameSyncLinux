import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

from unrealgamesynclinux.process import Job


def finish(job, timeout=8):
    deadline = time.monotonic() + timeout
    output = ""
    while time.monotonic() < deadline:
        chunk, code = job.poll()
        output += chunk
        if code is not None:
            return output, code
        time.sleep(0.01)
    job.cancel()
    raise AssertionError("Job did not finish")


class ProcessTests(unittest.TestCase):
    def test_output_exit_environment_working_directory_and_closed_stdin(self):
        with tempfile.TemporaryDirectory(prefix="ugs space ") as directory:
            env = dict(os.environ, UGS_TEST="inherited")
            code = "import os,sys; print(os.getcwd()); print(os.environ['UGS_TEST']); print(repr(sys.stdin.read())); print('err',file=sys.stderr); sys.exit(7)"
            job = Job([sys.executable, "-c", code], directory, env)
            output, status = finish(job)
            self.assertEqual(status, 7)
            self.assertIn(directory, output)
            self.assertIn("inherited", output)
            self.assertIn("''", output)
            self.assertIn("err", output)

    def test_utf8_decoding_across_chunks(self):
        code = "import os,time; os.write(1,b'\\xe2'); time.sleep(.05); os.write(1,b'\\x82\\xac')"
        job = Job([sys.executable, "-c", code], os.getcwd(), dict(os.environ))
        output, status = finish(job)
        self.assertEqual((output, status), ("€", 0))

    def test_missing_program(self):
        with self.assertRaises(OSError):
            Job(["/this/executable/does/not/exist"], os.getcwd(), dict(os.environ))

    def test_cancel_running_process(self):
        job = Job([sys.executable, "-c", "import time; print('started',flush=True); time.sleep(30)"], os.getcwd(), dict(os.environ))
        deadline = time.monotonic() + 5
        while "started" not in job.capture and time.monotonic() < deadline:
            job.poll()
            time.sleep(.01)
        self.assertIn("started", job.capture)
        job.cancel()
        _, status = finish(job)
        self.assertTrue(job.cancelled)
        self.assertNotEqual(status, 0)
        self.assertIsNotNone(job.process.poll())

    @unittest.skipUnless(os.name == "posix", "Linux/POSIX process-group check")
    def test_cancellation_kills_descendant_after_parent_exits(self):
        code = "import subprocess,sys; subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); print('child',flush=True)"
        job = Job([sys.executable, "-c", code], os.getcwd(), dict(os.environ))
        deadline = time.monotonic() + 5
        while job.process.poll() is None and time.monotonic() < deadline:
            job.poll()
            time.sleep(.01)
        self.assertIsNotNone(job.process.poll())
        job.cancel()
        finish(job)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                os.killpg(job.group, 0)
            except ProcessLookupError:
                break
            time.sleep(.01)
        with self.assertRaises(ProcessLookupError):
            os.killpg(job.group, 0)

    @unittest.skipUnless(os.name == "posix", "Linux/POSIX process-group escalation")
    def test_cancellation_escalates_when_term_is_ignored(self):
        code = "import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); print('started',flush=True); time.sleep(30)"
        job = Job([sys.executable, "-c", code], os.getcwd(), dict(os.environ))
        deadline = time.monotonic() + 5
        while "started" not in job.capture and time.monotonic() < deadline:
            job.poll()
            time.sleep(.01)
        self.assertIn("started", job.capture)
        job.cancel()
        _, status = finish(job)
        self.assertEqual(status, -9)

    def test_capture_is_bounded(self):
        job = Job([sys.executable, "-c", "import sys; sys.stdout.write('x'*9*1024*1024)"], os.getcwd(), dict(os.environ))
        _, status = finish(job, 15)
        self.assertEqual(status, 0)
        self.assertTrue(job.truncated)
        self.assertEqual(len(job.capture), 8 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
