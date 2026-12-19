"""Jarvis checking himself: whether Claude, Telegram, the agent team, Tailscale, his connected accounts and the nightly
backup work, and telling you once, on Telegram, the moment something breaks (with the exact fix), and again when it's
fixed.

Claude is checked by use: brain.py reports each failure (signed out, usage limit) and each success, from Jarvis and
from the team service, so you hear about it the first time it happens, not after the backup brain gives you odd
answers. Everything else is checked when Jarvis starts and every hour after (start()), and on demand ("check
yourself", or /health on Telegram). The open problems are kept in memory/health.json, shared by both processes, so
each one is announced once.
"""
import json
import os
import threading
import time
import urllib.error

from tools import usage

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(ROOT, "memory", "health.json")
CHECK_EVERY_S = 3600
FIRST_CHECK_S = 60  # after Jarvis starts, so everything has had time to come up

NAMES = {"claude": "Claude", "telegram": "Telegram", "team": "The agent team", "tailscale": "Tailscale",
         "dashboard": "The dashboard link", "google": "Google Calendar", "spotify": "Spotify", "backups": "Backups"}
CLAUDE_FIXES = {
    "signed_out": ("Claude Code is signed out, so I can't think properly (only simple things offline).",
                   "On the PC open PowerShell, run `claude`, type /login and sign in, then /exit. Then send /restart."),
    "limit": ("Claude's usage limit is reached, so I'm on my offline brain until it resets.",
              "Nothing to do: it resets on its own. The dashboard's Usage tab shows when."),
    "error": ("Claude Code keeps failing, so I'm on my offline brain.",
              "Send /restart. If it keeps happening, check memory/jarvis.log on the PC for the [claude code] lines."),
}


def _state() -> dict:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save(state: dict) -> None:
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    os.replace(STATE_FILE + ".tmp", STATE_FILE)


def _tell(text: str) -> None:
    """To your Telegram chat (straight to Telegram, so it works from Jarvis and the team service alike) and the
    dashboard's feed."""
    print(f"[health] {text}")
    try:
        from team import events

        events.emit("jarvis", direction="out", text=text)
    except Exception:
        pass
    token, user = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_ALLOWED_USER_ID", "").strip()
    if not token or not user.isdigit():
        return
    try:
        from telegram_bot import TelegramAPI

        TelegramAPI(token).call("sendMessage", chat_id=int(user), text=text[:4000])
    except Exception as e:
        print(f"[health] couldn't send to Telegram: {e}")


def _tell_soon(text: str) -> None:
    """In the background: a reply that just failed or worked shouldn't wait on Telegram."""
    threading.Thread(target=_tell, args=(text,), daemon=True, name="health-tell").start()


def problem(key: str, what: str, fix: str) -> None:
    """Something's broken: say so once (again only if what's wrong changes)."""
    with usage._shared_lock(STATE_FILE + ".lock"):
        state = _state()
        known = state.get(key)
        if known and known.get("what") == what:
            return
        state[key] = {"what": what, "fix": fix, "since": known["since"] if known else time.time()}
        _save(state)
    _tell_soon(f"⚠️ {what}" + (f"\n\nTo fix it: {fix}" if fix else ""))


def ok(key: str) -> None:
    """It works (again): if it was broken, say it's fixed."""
    if key not in _state():  # the usual case, without the lock
        return
    with usage._shared_lock(STATE_FILE + ".lock"):
        state = _state()
        if state.pop(key, None) is None:
            return
        _save(state)
    _tell_soon(f"✅ {NAMES.get(key, key)} is working again.")


def claude_failed(kind: str) -> None:
    """From brain.py: "signed_out", "limit" or "error"."""
    what, fix = CLAUDE_FIXES.get(kind, CLAUDE_FIXES["error"])
    problem("claude", what, fix)


# ---------- the checks ----------
# Each returns (state, what's going on, how to fix it): True works, False broken, None not set up.

def _reconnect(name: str) -> str:
    return f"on the PC run `.venv\\Scripts\\python.exe connect.py {name}` and sign in again"


def _telegram() -> tuple[bool | None, str, str]:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        return None, "not set up", "add TELEGRAM_BOT_TOKEN to .env"
    from telegram_bot import TelegramAPI

    try:
        name = TelegramAPI(token).call("getMe", timeout=15).get("username", "")
    except urllib.error.HTTPError as e:
        if e.code in (401, 404):
            return False, "the bot token in .env was rejected", "make a new token with @BotFather and put it in .env"
        return True, f"couldn't check right now (error {e.code})", ""
    except Exception:
        return True, "couldn't check right now (no internet?)", ""
    return True, f"on (@{name})", ""


def _team() -> tuple[bool | None, str, str]:
    from team import client

    if client.ping() or client.ensure_running(wait_s=20):
        return True, "running", ""
    return False, "it isn't running and didn't start", "send /restart team, or check memory/team/service.log on the PC"


def _tailscale() -> list[tuple[str, bool | None, str, str]]:
    """Tailscale itself, and the dashboard's link from your phone (which needs it)."""
    from dashboard import server
    from tools import tailnet

    if not server.follows_tailscale():
        return [("tailscale", None, "not used", "set JARVIS_DASHBOARD_URL=auto in .env to open the dashboard from "
                                                "your phone (README: The dashboard from your phone)")]
    if not tailnet.installed():
        return [("tailscale", False, "it isn't installed on this PC, so the dashboard only opens on the PC",
                 "install Tailscale from tailscale.com and sign in")]
    if not tailnet.running():
        return [("tailscale", False, "it's off or signed out on this PC, so the dashboard won't open from your phone",
                 "click the Tailscale icon by the clock and connect")]
    rows: list[tuple[str, bool | None, str, str]] = [("tailscale", True, "connected", "")]
    address = tailnet.address()
    moved = server._server is not None and address != server.PUBLIC_URL
    if moved:
        server.set_public_url(address)
    served, note = tailnet.serve(server.PORT)
    if not served:
        rows.append(("dashboard", False, f"it isn't reachable from your phone ({note})",
                     f"on the PC run `tailscale serve --bg {server.PORT}`"))
        return rows
    rows.append(("dashboard", True, address, ""))
    if moved and server.public_url():
        _tell(f"🖥 This PC's Tailscale address changed, so the dashboard has a new link: {server.public_url()}\n\n"
              "Keep it private: it controls Jarvis.")
    return rows


def _account(name: str) -> tuple[bool | None, str, str]:
    """Google Calendar or Spotify: not connected (fine), or connected and still working (a real call)."""
    from tools import gcal, oauth, spotify

    if not os.path.exists(oauth._path(name)):
        return None, "not connected", _reconnect(name).replace(" again", "")
    try:
        if name == "google":
            gcal._call("GET", "/users/me/calendarList", maxResults=1)
        else:
            spotify._call("GET", "/me")
    except oauth.NotConnected:
        return False, "the sign-in expired or was revoked", _reconnect(name)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        if name == "google" and e.code == 403 and ("disabled" in detail.lower() or "not been used" in detail.lower()):
            return False, "the Google Calendar API is turned off in your Google Cloud project", (
                "open console.cloud.google.com, pick your project, then APIs & Services > Library > "
                "Google Calendar API > Enable")
        if e.code in (401, 403):
            return False, f"it refused the sign-in (error {e.code})", _reconnect(name)
        return True, f"couldn't check right now (error {e.code})", ""
    except Exception:
        return True, "couldn't check right now (no internet?)", ""
    return True, "connected", ""


def _backups() -> tuple[bool | None, str, str]:
    """The nightly encrypted backup (tools/backup.py): off, working, or not worked for 3 days."""
    from tools import backup

    s = backup.status()
    if not s["on"]:
        return None, "off (no backup password yet)", "set a Backup password in the dashboard's Setup tab"
    fix = ("send /backup to try one now and see what's wrong (and check the Backup folder in the Setup tab, or that "
           "OneDrive is running)")
    if s["error"] and not s["last_ok"]:
        return False, f"none has worked yet ({s['error']})", fix
    if s["stale"]:
        return False, (f"the last one that worked was {backup._when(s['last_ok'])}"
                       + (f" ({s['error']})" if s["error"] else "")), fix
    if not s["last_ok"]:
        return True, "the first one runs within a few minutes", ""
    return True, s["headline"].replace("Last backup: ", "last one "), ""


def _claude() -> tuple[bool | None, str, str]:
    known = _state().get("claude")
    return (False, known["what"], known["fix"]) if known else (True, "working", "")


def check(announce: bool = True) -> list[tuple[str, bool | None, str, str]]:
    """Run every check: [(key, state, what's going on, fix)]. With `announce`, new problems and fixed ones go to
    your phone."""
    rows = [("claude", *_claude())]
    for key, run in (("telegram", _telegram), ("team", _team), ("tailscale", _tailscale),
                     ("google", lambda: _account("google")), ("spotify", lambda: _account("spotify")),
                     ("backups", _backups)):
        try:
            found = run()
            rows.extend(found if isinstance(found, list) else [(key, *found)])
        except Exception as e:
            rows.append((key, True, f"couldn't check ({e})", ""))
    if announce:
        for key, good, what, fix in rows:
            if key in ("claude", "google", "spotify"):
                continue  # Claude is reported as it's used (brain.py); the sign-ins by the daily check (team/health.py)
            if good is False:
                problem(key, f"{NAMES[key]}: {what}.", fix)
            elif good:
                ok(key)
    return rows


def report() -> str:
    marks = {True: "✅", False: "⚠️", None: "➖"}
    lines = []
    for key, good, what, fix in check():
        lines.append(f"{marks[good]} {NAMES[key]}: {what}" + (f". To fix it: {fix}" if good is False and fix else ""))
    return "\n".join(lines)


def check_health() -> str:
    """The tool: check everything now, plus the team's daily check (sign-ins, disk, how the jobs ran)."""
    from team import client

    try:
        daily = client.health_check()
    except Exception as e:
        daily = f"couldn't run it ({e})"
    return f"Here's how everything is doing:\n{report()}\n\nDaily check (sign-ins, disk space, scheduled jobs): {daily}"


_started = False


def start() -> None:
    """Check when Jarvis has started, then every hour."""
    global _started
    if _started:
        return
    _started = True

    def loop():
        time.sleep(FIRST_CHECK_S)
        while True:
            try:
                check()
            except Exception as e:
                print(f"[health] {e}")
            time.sleep(CHECK_EVERY_S)

    threading.Thread(target=loop, daemon=True, name="health").start()


TOOLS = [{
    "name": "check_health",
    "description": "Check that everything Jarvis relies on works: Claude (signed in, usage limit), Telegram, the "
                   "agent team, Tailscale and the dashboard's phone link, Google Calendar, Spotify and Gmail sign-ins, "
                   "the nightly backup, disk space and how the scheduled jobs ran. Use when the user asks for a health "
                   "check, to check yourself, or whether something is set up or working.",
    "input_schema": {"type": "object", "properties": {}},
}]
TOOL_MAP = {"check_health": check_health}
