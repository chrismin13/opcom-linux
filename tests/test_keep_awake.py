"""python3 -m unittest tools.test_keep_awake   (fake inhibitor tools, nothing on the computer is changed)"""
import contextlib
import io
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    from opcom_linux import keep_awake
    from opcom_linux.keep_awake import KeepAwake
except ImportError:
    from tools import keep_awake
    from tools.keep_awake import KeepAwake

ROOT = Path(__file__).parent.parent
# Like the real tools: skip the options, run the command as a child, note when it has ended.
GRANT = """#!/bin/sh
while [ "$1" != sh ]; do shift; done
echo $$ > "$0.pid"
"$@"
"""
REFUSE = "#!/bin/sh\necho denied >&2\nexit 1\n"
HANG = "#!/bin/sh\nexec sleep 60\n"


def alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


class KeepAwakeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.lines = []
        patch = mock.patch.dict(os.environ, PATH=f"{self.dir}:{os.environ['PATH']}")
        patch.start()
        self.addCleanup(patch.stop)

    def tools(self, gnome, systemd):
        for name, text in (("gnome-session-inhibit", gnome), ("systemd-inhibit", systemd)):
            (self.dir / name).write_text(text)
            (self.dir / name).chmod(0o755)

    def pids(self):
        return [int(p.read_text()) for p in self.dir.glob("*.pid")]

    def test_held_then_released(self):
        self.tools(GRANT, GRANT)
        k = KeepAwake("test")
        self.assertTrue(k.start(self.lines.append))
        pids = self.pids()
        self.assertEqual(len(pids), 2)
        self.assertTrue(all(map(alive, pids)))
        self.assertNotIn("WARNING", self.lines[0])
        k.stop()
        k.stop()
        self.assertFalse(any(map(alive, pids)))

    def test_one_refused_keeps_the_other(self):
        self.tools(GRANT, REFUSE)
        k = KeepAwake("test")
        self.addCleanup(k.stop)
        self.assertFalse(k.start(self.lines.append))
        self.assertEqual(list(k.held), ["screen"])
        self.assertIn("WARNING", self.lines[0])
        self.assertIn("systemd-inhibit was refused", self.lines[0])

    def test_tool_that_hangs(self):
        self.tools(HANG, GRANT)
        k = KeepAwake("test")
        self.addCleanup(k.stop)
        with mock.patch.object(keep_awake, "TIMEOUT", 0.5):
            self.assertFalse(k.start(self.lines.append))
        self.assertIn("gnome-session-inhibit did not answer", self.lines[0])
        self.assertEqual(list(k.held), ["sleep"])

    def test_nothing_installed(self):
        with mock.patch.object(keep_awake.shutil, "which", return_value=None):
            self.assertFalse(KeepAwake("test").start(self.lines.append))
        self.assertIn("the laptop may go to sleep", self.lines[0])

    def test_released_when_the_program_is_killed(self):
        self.tools(GRANT, GRANT)
        p = subprocess.Popen([sys.executable, "-c", f"import time; from {keep_awake.__name__} import KeepAwake\n"
                              "k = KeepAwake('t'); print(k.start(lambda s: None), flush=True); time.sleep(60)"],
                             cwd=ROOT, stdout=subprocess.PIPE, text=True)
        self.assertEqual(p.stdout.readline().strip(), "True")
        pids = self.pids()
        self.assertTrue(all(map(alive, pids)))
        p.send_signal(signal.SIGKILL)
        p.wait()
        p.stdout.close()
        t = time.monotonic() + 5
        while any(map(alive, pids)) and time.monotonic() < t:
            time.sleep(0.05)
        self.assertFalse(any(map(alive, pids)))

    def test_flasher_holds_it_and_simulate_does_not(self):
        try:
            from tools.simtec_flash import __main__ as M
        except ImportError:
            self.skipTest("tools.simtec_flash not available in standalone opcom-linux")
        self.tools(GRANT, GRANT)
        seen = []

        class Link:
            def close(self):
                pass

        with mock.patch.object(M, "_open", return_value=Link()), \
                mock.patch.object(M, "_log_path", return_value=self.dir / "x.log"), \
                mock.patch.object(M, "Session"), \
                mock.patch.object(M.P, "status", side_effect=lambda s: seen.extend(map(alive, self.pids()))), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(M.main(["status"]), 0)
        self.assertEqual(seen, [True, True])
        self.assertFalse(any(map(alive, self.pids())))
        self.assertIn("keep-awake", (self.dir / "x.log").read_text())
        with mock.patch.object(M.KeepAwake, "start") as start, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(M.main(["simulate"]), 0)
        start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
