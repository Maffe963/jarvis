"""Keeps Jarvis running: starts main.py and, if it crashes, starts it again a few seconds later.

    .venv/Scripts/pythonw.exe keepalive.py --tray            # what the shortcuts and /on run
    .venv/Scripts/pythonw.exe keepalive.py --tray --remote   # phone only

A native crash (an access violation inside ntdll, e.g. from the audio driver) takes the whole process down without
a Python error, so nothing inside Jarvis can recover from it. A normal exit (Turn Jarvis off, the shortcut clicked
again, "goodbye") exits 0 and ends this too, so the shortcut is still an on/off switch. What each thread was doing
at a crash is in memory/crash.log (faulthandler, set up in tray.py). If voice Jarvis keeps crashing, this falls back
to phone-only Jarvis (--remote: tray, Telegram, timers and reminders; no mic or speech) so you can still reach it.
"""
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(ROOT, "memory", "jarvis.log")
MAX_CRASHES = 5        # in CRASH_WINDOW_S; more than that and something is badly wrong
CRASH_WINDOW_S = 30 * 60


def _log(line: str) -> None:
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as log:
            log.write(f"\n[keepalive] {time.strftime('%Y-%m-%d %H:%M:%S')}: {line}\n")
    except OSError:
        pass


def main() -> None:
    args = sys.argv[1:] or ["--tray"]
    crashes: list[float] = []
    while True:
        env = {k: v for k, v in os.environ.items() if k != "JARVIS_RESTARTED"}
        if crashes:  # tells tray.py not to treat this start as a click on the on/off switch
            env["JARVIS_RESTARTED"] = "1"
        code = subprocess.call([sys.executable, os.path.join(ROOT, "main.py"), *args], cwd=ROOT, env=env)
        if code == 0:
            return
        now = time.time()
        crashes = [t for t in crashes if now - t < CRASH_WINDOW_S] + [now]
        giving_up = len(crashes) > MAX_CRASHES
        _log(f"Jarvis stopped unexpectedly (exit code {code & 0xFFFFFFFF:#010x}); "
             + ("too many crashes in 30 minutes; " + ("stopping" if "--remote" in args
                else "falling back to phone-only Jarvis") if giving_up else "restarting"))
        if giving_up:
            if "--remote" not in args:  # phone only: no audio or speech model, the parts that crash
                subprocess.call([sys.executable, os.path.join(ROOT, "main.py"), *args, "--remote"], cwd=ROOT,
                                env=dict(os.environ, JARVIS_DEGRADED="1"))
            return
        time.sleep(min(60, 3 * 2 ** (len(crashes) - 1)))  # 3 s, then longer for crashes close together


if __name__ == "__main__":
    main()
