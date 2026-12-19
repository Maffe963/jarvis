"""Read the Jarvis Codex profile's account limits without opening a model thread."""
import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time


def windows(snapshot):
    result = []
    for key, fallback in (("primary", "Primary"), ("secondary", "Secondary")):
        w = snapshot.get(key) or {}
        pct = w.get("usedPercent")
        if not isinstance(pct, (int, float)):
            continue
        minutes = w.get("windowDurationMins")
        name = fallback
        if isinstance(minutes, int) and minutes > 0:
            name = ("Weekly" if minutes == 10080 else f"{minutes // 60}h" if minutes % 60 == 0 else f"{minutes} min")
        result.append({"name": name, "percent": min(100, max(0, pct)), "resets": w.get("resetsAt")})
    return result


def read_limits():
    from codex_session import find_cli

    home = Path.home() / ".jarvis-codex"
    exe = find_cli()
    if not exe or not home.is_dir():
        return {"error": "Set up the Jarvis Codex profile first."}
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "SYSTEMROOT", "WINDIR", "APPDATA", "LOCALAPPDATA", "USERPROFILE",
        "TEMP", "TMP", "HOME", "PATHEXT", "COMSPEC", "PROGRAMFILES", "SYSTEMDRIVE"}}
    env["CODEX_HOME"] = str(home)
    events = queue.Queue()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as cwd, subprocess.Popen(
            [exe, "app-server", "--listen", "stdio://"], cwd=cwd, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        def read():
            try:
                for line in proc.stdout:
                    events.put(json.loads(line))
            except (ValueError, OSError):
                pass
            finally:
                events.put(None)

        def send(message):
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()

        threading.Thread(target=read, daemon=True).start()
        try:
            send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "jarvis", "version": "1.0"}}})
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                event = events.get(timeout=max(0, deadline - time.monotonic()))
                if not event or "error" in event:
                    break
                if event.get("id") == 1:
                    send({"method": "initialized"})
                    send({"id": 2, "method": "account/rateLimits/read", "params": {}})
                elif event.get("id") == 2:
                    data = event["result"]
                    snapshot = (data.get("rateLimitsByLimitId") or {}).get("codex") or data["rateLimits"]
                    rows = windows(snapshot)
                    if rows:
                        return {"windows": rows, "at": int(time.time())}
                    break
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=3)
    return {"error": "No limits reported. Check the Jarvis Codex sign-in."}


_lock = threading.Lock()
_snapshot = {}
_checked = 0


def plan():
    """One background refresh per five minutes. Never block the other Usage cards."""
    global _checked
    if os.getenv("JARVIS_PLAN_USAGE", "").strip().lower() in ("off", "0", "no", "false"):
        return {"error": "Plan checks are disabled."}

    def refresh():
        global _snapshot
        try:
            data = read_limits()
        except Exception:
            data = {"error": "Codex limits unavailable. Retrying shortly."}
        with _lock:
            _snapshot = data

    with _lock:
        if time.time() - _checked >= (60 if "error" in _snapshot else 300):
            _checked = time.time()
            threading.Thread(target=refresh, daemon=True).start()
        return _snapshot or {"loading": True}
