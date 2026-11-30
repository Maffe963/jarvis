"""Tailscale, for reaching the dashboard from your phone: this PC's address on your tailnet, and making sure
Tailscale is serving the dashboard there (`tailscale serve --bg 8765`). Reading never changes anything; serve()
only acts when the dashboard isn't served at all, or is served under an old name of this PC.
"""
import json
import os
import shutil
import subprocess

WINDOWS_EXE = r"C:\Program Files\Tailscale\tailscale.exe"


def _exe() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    return WINDOWS_EXE if os.name == "nt" and os.path.exists(WINDOWS_EXE) else None


def _run(*args: str, timeout: float = 15) -> tuple[int, str]:
    exe = _exe()
    if not exe:
        return 127, "Tailscale isn't installed"
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        done = subprocess.run([exe, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, creationflags=flags)
    except subprocess.TimeoutExpired:
        return 124, f"tailscale {args[0]} didn't finish"
    except OSError as e:
        return 1, str(e)
    return done.returncode, (done.stdout + done.stderr).strip()


def installed() -> bool:
    return _exe() is not None


def status() -> dict | None:
    """`tailscale status --json`, or None when Tailscale isn't installed or isn't answering."""
    code, out = _run("status", "--json")
    try:
        return json.loads(out) if out.startswith("{") else None
    except ValueError:
        return None


def running(data: dict | None = None) -> bool:
    data = data if data is not None else status()
    return bool(data) and data.get("BackendState") == "Running"


def host(data: dict | None = None) -> str:
    """This PC's name on the tailnet, like mattpc.tail1234.ts.net ("" when Tailscale isn't connected)."""
    data = data if data is not None else status()
    if not running(data):
        return ""
    return str((data.get("Self") or {}).get("DNSName") or "").rstrip(".")


def address() -> str:
    """https://<this PC>.<tailnet>.ts.net, or "" when Tailscale isn't connected."""
    name = host()
    return f"https://{name}" if name else ""


def _serve_config() -> dict | None:
    code, out = _run("serve", "status", "--json")
    if code != 0:
        return None
    try:
        return json.loads(out or "{}")
    except ValueError:
        return None


def serve(port: int) -> tuple[bool, str]:
    """Make sure the dashboard is served at this PC's current tailnet name. (ok, what happened)."""
    name = host()
    if not name:
        return False, "Tailscale isn't connected on this PC"
    config = _serve_config()
    if config is None:
        return False, "couldn't read Tailscale's serve settings"
    target = f"127.0.0.1:{port}"
    web = config.get("Web") or {}
    ours = {key for key, site in web.items() if target in json.dumps(site)}
    if f"{name}:443" in ours:
        return True, "already served"
    if web and ours != set(web):
        return False, (f"Tailscale is serving other things on this PC, so I left it alone. Run `tailscale serve "
                       f"--bg {port}` yourself to add the dashboard")
    funnel = any(config.get("AllowFunnel") or {})  # served to the whole internet before (password sign-in): keep that
    if web:  # only the dashboard, under an old name of this PC: start again under the new one
        _run("serve", "reset")
    code, out = _run("funnel" if funnel else "serve", "--bg", str(port), timeout=30)
    if code != 0:
        return False, f"`tailscale {'funnel' if funnel else 'serve'} --bg {port}` failed: {out[-200:]}"
    return True, f"now served at https://{name}"
