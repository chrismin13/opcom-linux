"""Keep the laptop awake with the screen on while something runs that must not be interrupted.

    awake = KeepAwake("Flashing the engine ECU")
    awake.start(log)         # log(text) gets one line saying what is really held, or a warning
    ...
    awake.stop()             # also released by itself if this program dies, even with kill -9

Two separate locks, so one still works if the other is refused:
    gnome-session-inhibit    idle + suspend: GNOME doesn't dim, blank or lock the screen and doesn't suspend
    systemd-inhibit          sleep, idle and the lid switch, for the whole system

Each tool runs a small command only once it holds its lock. That command says "held" and then waits for the end of its
input, which is a pipe from this program: that is how a refused lock is noticed, and how both locks end with the program.
Neither lock stops an emergency shutdown on an empty battery.
"""
import os
import select
import shutil
import signal
import subprocess
import time

HOLD = ["sh", "-c", "echo held; exec cat >/dev/null"]
TIMEOUT = 5.0


def _lock_commands(why: str) -> dict[str, list[str]]:
    return {
        "screen": ["gnome-session-inhibit", "--inhibit", "idle:suspend", "--reason", why],
        "sleep": ["systemd-inhibit", "--what=sleep:idle:handle-lid-switch", "--who=EHUConnect", f"--why={why}",
                  "--mode=block"],
    }


class KeepAwake:
    def __init__(self, why: str):
        self.why = why
        self.held: dict[str, subprocess.Popen] = {}

    def start(self, log=print) -> bool:
        """Take both locks. Never raises: returns True if both are held, otherwise logs what is missing."""
        procs, failed = {}, {}
        for name, cmd in _lock_commands(self.why).items():
            if not shutil.which(cmd[0]):
                failed[name] = f"{cmd[0]} is not installed"
                continue
            try:
                # its own session: Ctrl+C in the terminal must not release the locks, only stop() may
                procs[name] = subprocess.Popen(cmd + HOLD, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                               stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError as e:
                failed[name] = str(e)
        deadline = time.monotonic() + TIMEOUT
        for name, p in procs.items():
            ready, _, _ = select.select([p.stdout], [], [], max(0.0, deadline - time.monotonic()))
            if ready and os.read(p.stdout.fileno(), 16).startswith(b"held"):
                self.held[name] = p
            else:
                failed[name] = f"{p.args[0]} " + ("was refused" if ready else "did not answer")
                self._end(p)
        if not failed:
            log("keep-awake: the screen stays on, and sleep and the lid switch are blocked")
            return True
        what = {"screen": "the screen may turn off", "sleep": "the laptop may sleep when the lid is closed"}
        if len(failed) == 2:
            what["sleep"] = "the laptop may go to sleep"
        log("keep-awake WARNING: " + "; ".join(f"{what[n]} ({failed[n]})" for n in what if n in failed))
        return False

    def stop(self):
        for p in self.held.values():
            self._end(p)
        self.held = {}

    @staticmethod
    def _end(p: subprocess.Popen):
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        for f in (p.stdin, p.stdout):
            f.close()
        try:
            p.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
