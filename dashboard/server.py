"""The live agent dashboard: a page on this PC (http://127.0.0.1:8765) showing Jarvis and its agents.

The agents run in the team service (team_service.py); the page shows them through team/client.py, merged with
Jarvis's own events (the command box, theme changes).

Every request must carry the dashboard's secret token (it's in the link Jarvis opens), so other websites open in
the browser can't send Jarvis commands through it. It only listens on this PC; to open it from your phone when
you're out, put it on your private Tailscale network and set JARVIS_DASHBOARD_URL=auto (or the address Tailscale
gives you): Jarvis then finds this PC's current Tailscale address himself and keeps it served (tools/tailnet.py), so
renaming the PC doesn't break the link. The token then stays the same across restarts (memory/dashboard_token,
delete it to make a new one) so the link keeps working; Telegram's /dashboard sends it to your phone.
"""
import hashlib
import http.cookies
import io
import json
import mimetypes
import os
import re
import secrets
import subprocess
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from dashboard import insights
from team import approvals, client, events
from tools import made

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("JARVIS_DASHBOARD_PORT", "8765"))
TOKEN_FILE = os.path.join(os.path.dirname(HERE), "memory", "dashboard_token")
HISTORY_FILE = os.path.join(os.path.dirname(HERE), "memory", "dashboard_history.json")
# Blank: only on this PC. "auto" or a Tailscale address: this PC's Tailscale address, whatever it is now. Anything
# else (your own address in front of the dashboard) is used as it is.
CONFIGURED_URL = os.environ.get("JARVIS_DASHBOARD_URL", "").strip().rstrip("/")
ELSEWHERE = CONFIGURED_URL.lower() not in ("", "off", "no", "0", "false")  # reachable from other devices
PASSWORD = os.environ.get("JARVIS_DASHBOARD_PASSWORD", "").strip()  # lets any browser sign in, without the secret link
SESSIONS_FILE = os.path.join(os.path.dirname(HERE), "memory", "dashboard_sessions.json")
SESSION_DAYS = 30
MAX_FAILURES = 5          # wrong passwords allowed per FAILURE_WINDOW_S from one address before it's paused
MAX_ALL_FAILURES = 30     # from everywhere together; past that the password pauses for everyone (the /dashboard link
FAILURE_WINDOW_S = 15 * 60  # from Telegram still works, so you're never locked out)
MAX_UPLOAD_BYTES = 50_000_000  # biggest file the dashboard takes


def _token() -> str:
    """A new secret each run, unless the dashboard is reachable from elsewhere: then one that lasts, so the link
    on your phone keeps working."""
    if not ELSEWHERE:
        return secrets.token_urlsafe(24)
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            saved = f.read().strip()
        if len(saved) >= 32:
            return saved
    except FileNotFoundError:
        pass
    token = secrets.token_urlsafe(32)
    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        f.write(token)
    return token


def follows_tailscale() -> bool:
    return ELSEWHERE and (CONFIGURED_URL.lower() == "auto" or
                          (urllib.parse.urlparse(CONFIGURED_URL).hostname or "").endswith(".ts.net"))


def _public_url() -> str:
    if not ELSEWHERE:
        return ""
    if follows_tailscale():
        from tools import tailnet

        found = tailnet.address()
        if found or CONFIGURED_URL.lower() == "auto":
            return found
    return CONFIGURED_URL


def _hosts(public: str) -> set[str]:
    return {"127.0.0.1", "localhost"} | ({urllib.parse.urlparse(public).hostname} if public else set())


TOKEN = _token()
PUBLIC_URL = _public_url()  # e.g. https://my-pc.tail1234.ts.net
HOOK_TOKEN_FILE = os.path.join(os.path.dirname(HERE), "memory", "hook_token")  # this run's TOKEN, for claude_hooks.py
HOSTS = _hosts(PUBLIC_URL)


def set_public_url(public: str) -> None:
    """This PC's Tailscale address changed while Jarvis was running (tools/health.py noticed)."""
    global PUBLIC_URL, HOSTS
    PUBLIC_URL, HOSTS = public, _hosts(public)

_server: ThreadingHTTPServer | None = None
_respond = None  # main.respond, so the command box works like talking to Jarvis
_history: list[dict] = []
_busy = threading.Lock()


SETTINGS_FILE = os.path.join(os.path.dirname(HERE), "memory", "dashboard.json")
STATIC = {"/scene3d.js": "text/javascript; charset=utf-8", "/panels.js": "text/javascript; charset=utf-8",
          "/chat.js": "text/javascript; charset=utf-8"}  # other files the page loads (fixed list, nothing else)
THEMES = {"command": "Command Center", "village": "Village", "hud": "Stark HUD", "synthwave": "Synthwave",
          "galaxy": "Deep Space", "matrix": "Mainframe", "abyss": "The Abyss", "forge": "Dragon Forge", "aurora": "Aurora",
          "zen": "Zen Garden", "clockwork": "Clockwork Workshop", "mars": "Mars Colony",
          "skyports": "Sky Islands", "crossroads": "Midnight City", "reserve": "Wildlife Reserve", "tidewater": "Port Azure"}
NICKNAMES = {"village": ("clash", "clash of clans", "coc", "town", "castle"),
             "hud": ("iron man", "stark", "jarvis", "hologram"),
             "command": ("default", "normal", "original", "classic", "war room", "tactical", "war table"),
             "synthwave": ("synth", "neon", "retro", "outrun", "80s", "eighties", "vaporwave", "retrowave"),
             "galaxy": ("space", "galaxy", "planets", "cosmos", "solar system", "stars", "universe"),
             "matrix": ("matrix", "hacker", "code", "terminal", "cyber", "digital rain"),
             "abyss": ("ocean", "underwater", "sea", "deep sea", "water", "submarine", "jellyfish"),
             "forge": ("volcano", "lava", "fire", "dragon", "fantasy", "medieval"),
             "aurora": ("snow", "ice", "winter", "arctic", "frost", "northern lights", "frozen"),
             "zen": ("japan", "japanese", "garden", "japanese garden", "sakura", "cherry blossom", "zen", "calm", "peaceful", "light"),
             "clockwork": ("steampunk", "brass", "gears", "victorian", "clock", "workshop"),
             "mars": ("mars", "red planet", "colony", "space base", "martian", "nasa", "rover"),
             "skyports": ("floating islands", "airships", "sky islands", "sky"),
             "crossroads": ("city", "traffic", "midnight", "living city"),
             "reserve": ("wildlife", "animals", "sanctuary", "wildlife sanctuary", "safari"),
             "tidewater": ("harbor", "harbour", "port", "ships", "boats")}


def theme() -> str:
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            value = json.load(f).get("theme", "command")
    except (FileNotFoundError, json.JSONDecodeError):
        value = "command"
    return value if value in THEMES else "command"


def set_theme(name: str) -> str:
    """Switch the dashboard's look (any open dashboard changes at once)."""
    filler = {"mode", "theme", "style", "look", "the", "dashboard", "skin", "view"}  # "village mode" -> "village"
    wanted = " ".join(w for w in name.lower().split() if w not in filler).strip() or name.lower().strip()
    key = next((k for k, label in THEMES.items() if wanted in (k, label.lower()) or wanted in label.lower()
                or wanted in NICKNAMES.get(k, ())), None)
    if key is None:
        return f"No dashboard theme like '{name}'. Themes: {', '.join(THEMES.values())}."
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump({"theme": key}, f)
    events.emit("theme", theme=key)
    return f"Dashboard theme set to {THEMES[key]}."


def url() -> str | None:
    return f"http://127.0.0.1:{PORT}/?token={TOKEN}" if _server else None


def public_url() -> str | None:
    """The link that works from your phone, if the dashboard is set up for that."""
    return f"{PUBLIC_URL}/?token={TOKEN}" if _server and PUBLIC_URL else None


SHOTS_DIR = os.path.join(os.path.dirname(HERE), "memory", "screenshots")  # screenshots shown in the feed
KEEP_SHOTS = 40
SHOT_NAME = re.compile(r"^shot-\d{8}-\d{6}-\d+\.jpg$")


def share_screenshot(jpeg: bytes, caption: str = "") -> None:
    """Show a screenshot in the dashboard's feed too (kept in memory/screenshots, the newest 40)."""
    try:
        os.makedirs(SHOTS_DIR, exist_ok=True)
        name = f"shot-{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns()}{secrets.randbelow(10**6):06d}.jpg"
        with open(os.path.join(SHOTS_DIR, name), "wb") as f:
            f.write(jpeg)
        for old in sorted(n for n in os.listdir(SHOTS_DIR) if SHOT_NAME.match(n))[:-KEEP_SHOTS]:
            os.remove(os.path.join(SHOTS_DIR, old))
        events.emit("jarvis", direction="out", text=caption or "📸 Screenshot", image=name)
    except OSError as e:
        print(f"[dashboard] couldn't keep the screenshot: {e}")


SENT_DIR = os.path.join(os.path.dirname(HERE), "memory", "sent")  # files Jarvis sent you, to download here too
KEEP_SENT = 30
SENT_NAME = re.compile(r"^sent-\d+-[\w .()&,'+-]{1,120}$")
MAX_SENT_BYTES = 200 * 1024 * 1024


def share_file(path: str, caption: str = "") -> bool:
    """Offer a file Jarvis sent you (on Telegram) for download in the dashboard's feed too: a copy in
    memory/sent, the newest 30."""
    import shutil

    try:
        if os.path.getsize(path) > MAX_SENT_BYTES:
            return False
        os.makedirs(SENT_DIR, exist_ok=True)
        safe = re.sub(r"[^\w .()&,'+-]", "_", os.path.basename(path))[:120] or "file"
        name = f"sent-{time.time_ns()}-{safe}"
        shutil.copyfile(path, os.path.join(SENT_DIR, name))
        for old in sorted(n for n in os.listdir(SENT_DIR) if SENT_NAME.match(n))[:-KEEP_SENT]:
            os.remove(os.path.join(SENT_DIR, old))
        events.emit("jarvis", direction="out", text=caption or f"📎 {os.path.basename(path)}", file=name,
                    file_label=os.path.basename(path))
        return True
    except OSError as e:
        print(f"[dashboard] couldn't offer the file: {e}")
        return False


def say(text: str) -> None:
    """Something Jarvis tells you unasked (a reminder, a timer, an agent's news): in the feed too."""
    if _server is not None and text and text.strip():
        events.emit("jarvis", direction="out", text=text.strip())


MAX_VOICE_BYTES = 20 * 1024 * 1024   # about 20 minutes of speech
_icons: dict[int, bytes] = {}


def _icon(size: int) -> bytes:
    """The app icon: a glowing ring with a J, drawn once per size."""
    if size not in _icons:
        from PIL import Image, ImageDraw, ImageFont

        img = Image.new("RGB", (size, size), (11, 15, 20))
        d = ImageDraw.Draw(img)
        m = size // 8
        d.ellipse((m, m, size - m, size - m), outline=(56, 189, 248), width=max(4, size // 24))
        d.ellipse((size * 3 // 8, size * 3 // 8, size * 5 // 8, size * 5 // 8), fill=(56, 189, 248))
        try:
            font = ImageFont.truetype("arialbd.ttf", size // 3)
            d.text((size / 2, size / 2), "J", font=font, fill=(11, 15, 20), anchor="mm")
        except OSError:
            pass  # no Arial (not Windows): the ring alone
        out = io.BytesIO()
        img.save(out, format="PNG")
        _icons[size] = out.getvalue()
    return _icons[size]


def _search(query: str) -> list[dict]:
    """Everything said or written (chats with Jarvis, agents' messages and jobs, notebooks, facts, notes), newest
    matches first among the best."""
    if len(query) < 2:
        return []
    try:
        from memory import search

        found = search.search(query, 30)
    except Exception as e:
        return [{"kind": "error", "title": "Search isn't working", "when": "", "text": str(e)}]
    return [{"kind": r["kind"], "title": r["title"], "when": r["when"], "text": r["text"]} for r in found]


# Settings the Setup tab may change in .env: never anything else (and never shown back once set).
PROVIDER_CHOICES = {
    "JARVIS_BACKEND": ("AI mode", ("subscription", "hybrid", "codex", "api")),
    "JARVIS_DEFAULT_PROVIDER": ("Hybrid · conversation and general agents", ("claude", "codex")),
    "JARVIS_CODING_PROVIDER": ("Hybrid · coder", ("codex", "claude")),
    "JARVIS_REVIEW_PROVIDER": ("Hybrid · reviewer", ("claude", "codex")),
    "JARVIS_BACKGROUND_PROVIDER": ("Hybrid · background", ("claude", "codex")),
    "JARVIS_AUTO_FALLBACK": ("Hybrid · share context on quota failure before tools or output", ("false", "true")),
    "JARVIS_CODEX_EFFORT": ("Codex reasoning", ("low", "medium", "high")),
}
SETUP_KEYS = {
    **{key: (name, "Restart Jarvis and the team service after saving", False)
       for key, (name, _) in PROVIDER_CHOICES.items()},
    "JARVIS_CODEX_MODEL": ("Codex model", "Optional model ID supported by your account", False),
    "JARVIS_USER_NAME": ("Your name", "Shown on the dashboard instead of You / OPERATOR", False),
    "TELEGRAM_BOT_TOKEN": ("Telegram bot token", "From @BotFather", True),
    "TELEGRAM_ALLOWED_USER_ID": ("Your Telegram user ID", "Only this account can control Jarvis", False),
    "DUFFEL_ACCESS_TOKEN": ("Duffel token", "Live flight prices for Turk (search only)", True),
    "ALPHAVANTAGE_API_KEY": ("Alpha Vantage key", "Market data for Frank and Reuben", True),
    "ELEVENLABS_API_KEY": ("ElevenLabs key", "A more natural voice", True),
    "SPOTIFY_CLIENT_ID": ("Spotify client ID", "Then Connect below", False),
    "GOOGLE_CLIENT_ID": ("Google client ID", "Google Calendar; then Connect below", False),
    "GOOGLE_CLIENT_SECRET": ("Google client secret", "Google Calendar", True),
    "JARVIS_DASHBOARD_URL": ("Dashboard address", "auto = this PC's Tailscale address", False),
}
ENV_FILE = os.path.join(os.path.dirname(HERE), ".env")


def setup_status() -> dict:
    """For the Setup tab: how each connection is doing (Jarvis's self-check) and which settings are filled in."""
    from tools import health

    try:
        rows = [{"key": k, "name": health.NAMES.get(k, k), "ok": good, "what": what, "fix": fix}
                for k, good, what, fix in health.check(announce=False)]
    except Exception as e:
        rows = [{"key": "check", "name": "Self-check", "ok": False, "what": str(e), "fix": ""}]
    settings = [{"key": k, "label": label, "help": help_, "secret": secret, "set": bool(os.environ.get(k, "").strip())}
                for k, (label, help_, secret) in SETUP_KEYS.items()]
    import shutil
    import brain
    for item in settings:
        key = item["key"]
        if key in PROVIDER_CHOICES:
            item["choices"] = PROVIDER_CHOICES[key][1]
            item["value"] = os.getenv(key, "")
    from codex_session import find_cli
    active = brain.conversation_provider()
    for cli in ("claude", "codex"):
        found = bool(find_cli() if cli == "codex" else shutil.which(cli))
        rows.append({"name": cli.title() + " CLI", "ok": True if found else None,
                     "what": "Installed (sign-in not checked)" if found else "Not found on PATH", "fix": ""})
    rows.append({"name": "Conversation", "ok": None, "what": active, "fix": ""})
    return {"checks": rows, "settings": settings, "services": ["spotify", "google"],
            "conversation": active if brain.BACKEND == "hybrid" else None}


def _write_env(key: str, value: str) -> None:
    """Set one line of .env (replacing it or adding it), keeping everything else as it is."""
    try:
        with open(ENV_FILE, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        lines = []
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
    found = False
    for i, line in enumerate(lines):
        if pattern.match(line):
            lines[i], found = f"{key}={value}", True
    if not found:
        lines.append(f"{key}={value}")
    with open(ENV_FILE + ".tmp", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(ENV_FILE + ".tmp", ENV_FILE)
    os.environ[key] = value


def _setup_action(body: dict) -> dict:
    action = body.get("action")
    if action == "provider":
        import brain
        try:
            return {"ok": True, "result": brain.switch_conversation(body.get("provider"))}
        except brain.BackendError as exc:
            return {"error": str(exc)}
    if action == "env":
        key, value = str(body.get("key", "")), str(body.get("value", "")).strip()
        if key not in SETUP_KEYS:
            return {"error": "That setting can't be changed here."}
        if any(c in value for c in "\r\n\0") or len(value) > 500:
            return {"error": "That value can't be used."}
        if key in PROVIDER_CHOICES and value not in PROVIDER_CHOICES[key][1]:
            return {"error": "Choose a listed value."}
        if key == "JARVIS_CODEX_MODEL" and not re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", value):
            return {"error": "Invalid Codex model ID."}
        _write_env(key, value)
        return {"ok": True, "result": f"Saved {SETUP_KEYS[key][0]}. Restart Jarvis to use it."}
    if action == "connect":
        service = body.get("service")
        if service not in ("spotify", "google"):
            return {"error": "Unknown service."}
        from tools import gcal, spotify

        threading.Thread(target=(spotify.connect if service == "spotify" else gcal.connect), daemon=True).start()
        return {"ok": True, "result": "A sign-in page opened in the browser on the PC: finish it there (you have 5 "
                                      "minutes). If you're not at the PC, use Remote Desktop."}
    if action == "restart":
        from tools import updater

        threading.Timer(1.0, updater._restart_after_reply).start()
        return {"ok": True, "result": "Restarting Jarvis. This page reconnects when he's back."}
    return {"error": "Unknown action."}


CHAT_FILE = os.path.join(os.path.dirname(HERE), "memory", "dashboard_chat.jsonl")  # the Chat tab's history
KEEP_CHAT = 2000   # messages kept (the file is trimmed back to this when it's twice as long)
USER_IDS = ("user", "jarvis", "the user")
_chat_lock = threading.Lock()
_names: dict[str, str] = {}   # agent id -> name, so old messages still say whose they were
_names_at = 0.0


def _for_chat(e: dict) -> bool:
    """Events the Chat tab shows (conversations, results, approvals), not agents' step-by-step work."""
    kind = e.get("type")
    if kind in ("jarvis", "result", "approval", "approval_done", "agent"):
        return True
    if kind == "message":
        return str(e.get("sender", "")) in USER_IDS or str(e.get("to", "")) in USER_IDS
    return kind == "status" and e.get("status") in ("failed", "needs you")


def _agent_name(agent_id: str) -> str:
    global _names_at
    if agent_id and agent_id not in _names and time.time() - _names_at > 60:
        _names_at = time.time()
        for a in (client.state() or {}).get("agents", []):
            _names[a["id"]] = a.get("name", "")
    return _names.get(agent_id, "")


def _keep_chat() -> None:
    """Save every chat event to memory/dashboard_chat.jsonl, so the Chat tab survives a refresh and a restart."""
    listener = events.subscribe()
    while True:
        e = listener.get()
        if not _for_chat(e) or e.get("type") == "jarvis" and e.get("image") is None and not e.get("text"):
            continue
        e = dict(e)
        if e.get("type") == "agent":
            _names[str(e.get("agent", ""))] = e.get("name", "")
        who = e.get("agent") or e.get("sender")
        if who and str(who) not in USER_IDS:
            e.setdefault("agent_name", _agent_name(str(who)))
        try:
            with _chat_lock:
                os.makedirs(os.path.dirname(CHAT_FILE), exist_ok=True)
                with open(CHAT_FILE, "a", encoding="utf-8") as f:
                    f.write(json.dumps(e, ensure_ascii=False) + "\n")
                if os.path.getsize(CHAT_FILE) > 4_000_000 or e["id"] and isinstance(e["id"], int) and e["id"] % 200 == 0:
                    _trim_chat()
        except OSError as err:
            print(f"[dashboard] couldn't save the chat: {err}")


def _trim_chat() -> None:
    with open(CHAT_FILE, "r", encoding="utf-8") as f:
        lines = f.readlines()
    if len(lines) > 2 * KEEP_CHAT:
        with open(CHAT_FILE + ".tmp", "w", encoding="utf-8") as f:
            f.writelines(lines[-KEEP_CHAT:])
        os.replace(CHAT_FILE + ".tmp", CHAT_FILE)


def chat_history() -> list[dict]:
    """The saved chat, oldest first (the newest KEEP_CHAT)."""
    try:
        with _chat_lock, open(CHAT_FILE, "r", encoding="utf-8") as f:
            lines = f.readlines()[-KEEP_CHAT:]
    except FileNotFoundError:
        return []
    found = []
    for line in lines:
        try:
            found.append(json.loads(line))
        except ValueError:
            pass  # a line cut off by a crash
    return found


def snapshot() -> dict:
    team = client.state() or {"agents": [], "approvals": [], "events": [], "max_agents": client.MAX_AGENTS}
    mine = [e for e in events.recent() if e["type"] != "theme"]
    return {"agents": team["agents"], "approvals": approvals.pending() + team["approvals"],
            "events": sorted(mine + team["events"], key=lambda e: e["time"])[-400:],
            "max_agents": team["max_agents"], "theme": theme(), "themes": THEMES,
            "user_name": os.environ.get("JARVIS_USER_NAME", "").strip()[:30], "chat": chat_history()}


SLASH_HELP = ("Commands (same as on Telegram):\n/stop - stop what I'm doing\n/screenshot - your screen (add left, "
              "right, main, all, an app or a browser tab)\n/voice on or /voice off - \"hey Jarvis\"\n/status - CPU, "
              "memory and open apps\n/health - check that everything I need works\n/restart - restart me (/restart "
              "team: the agent team, /restart all: both)\n/off - turn me off on the PC\n/help - this list\n\nAnything "
              "else you type, I do as if you'd said it.")


def _slash(text: str) -> str | None:
    """A /command typed in the dashboard, the same ones Telegram has. Returns the reply (None: nothing to say)."""
    command, _, arg = text.partition(" ")
    command, arg = command.lower(), arg.strip()
    if command in ("/help", "/start", "/commands"):
        return SLASH_HELP
    if command == "/stop":
        import brain

        brain.cancel_task()
        return "🛑 Stopping."
    if command == "/screenshot":
        from tools import phone

        jpeg, what = phone.capture(arg)
        if jpeg is None:
            return what
        share_screenshot(jpeg, f"📸 Your {what} right now.")
        return None
    if command == "/status":
        from tools import system

        apps = sorted({system._app_label(w) for w in system._app_windows()})
        return f"{system.system_info()}\nOpen apps: {', '.join(apps) or 'none'}"
    if command == "/voice":
        from tools import voice_settings
        from voice import mic

        if arg.lower() in ("on", "off"):
            return voice_settings.set_listening(arg.lower() == "on")
        return f"Voice activation is {'on' if mic.listening() else 'off'}. Type /voice on or /voice off."
    if command == "/health":
        from tools import health

        return health.check_health()
    if command == "/dashboard":
        return public_url() or url() or "The dashboard isn't running."
    if command == "/restart":
        from tools import updater

        if arg.lower() in ("team", "agents", "all", "both", "everything"):
            events.emit("jarvis", direction="out", text="🔄 Restarting the agent team...")
            back = client.restart_service()
            if arg.lower() in ("team", "agents") or not back:
                return ("✅ The agent team is back; unfinished agents carry on." if back
                        else "⚠️ The agent team didn't come back. Check memory/team/service.log on the PC.")
        events.emit("jarvis", direction="out", text="🔄 Restarting Jarvis. This page reconnects when I'm back.")
        updater._restart_after_reply()
        return None
    if command == "/off":
        if approvals.ask("Turn Jarvis off on the PC?", "Jarvis"):
            import tray

            events.emit("jarvis", direction="out", text="Turning off. 👋 Send /on on Telegram to start me again.")
            threading.Timer(1.0, tray.turn_off).start()
            return None
        return "OK, staying on."
    if command == "/on":
        return "I'm already on. 👍"
    return "I don't know that command. /help shows what I can do."


def _command(text: str, via: str = "") -> None:
    """Run a typed command through Jarvis, as if spoken, reporting the reply as an event. /commands work too.
    `via`: "dashboard voice" when it was said into the dashboard's mic."""
    global _history
    events.emit("jarvis", direction="in", text=text, **({"via": via} if via else {}))
    if text.startswith("/"):
        try:
            reply = _slash(text)
        except Exception as e:
            reply = f"That didn't work: {e}"
        if reply:
            events.emit("jarvis", direction="out", text=reply)
        return
    with _busy:
        try:
            from brain import READ_LAYOUT

            note = f"[Typed in the dashboard. {READ_LAYOUT}]\n" if via != "dashboard voice" else \
                f"[Said into the dashboard's microphone; the reply is shown and read aloud. {READ_LAYOUT}]\n"
            _history, reply = _respond(_history, note + text, lambda q: approvals.ask(q, "Jarvis"),
                                       lambda said: events.emit("jarvis", direction="out", text=said),
                                       history_file=HISTORY_FILE)
        except Exception as e:
            reply = f"Something went wrong: {e}"
    if reply:
        events.emit("jarvis", direction="out", text=reply)
    elif reply is None:
        events.emit("jarvis", direction="out", text="Stopped.")


# ---------- signing in with a password (when JARVIS_DASHBOARD_PASSWORD is set) ----------

_failures: list[tuple[float, str]] = []  # (when, from which address)
_login_lock = threading.Lock()


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


PASSWORD_ID = _hash("jarvis-dashboard:" + PASSWORD)[:16]  # sign-ins made with an earlier password stop working


def _sessions() -> dict:
    """{sha256 of a session key: {"expires", "password"}}. Only hashes are stored, so the file can't sign anyone in."""
    try:
        with open(SESSIONS_FILE, "r", encoding="utf-8") as f:
            found = json.load(f)
        return {k: v for k, v in found.items() if isinstance(v, dict) and v.get("expires", 0) > time.time()}
    except (FileNotFoundError, json.JSONDecodeError, AttributeError, OSError):
        return {}


def _save_sessions(sessions: dict) -> None:
    tmp = SESSIONS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(sessions, f)
    os.replace(tmp, SESSIONS_FILE)  # never half-written while someone is being checked


def _new_session() -> str:
    key = secrets.token_urlsafe(32)
    with _login_lock:
        sessions = _sessions()
        sessions[_hash(key)] = {"expires": time.time() + SESSION_DAYS * 86400, "password": PASSWORD_ID}
        _save_sessions(sessions)
    return key


def _end_session(key: str) -> None:
    with _login_lock:
        sessions = _sessions()
        if sessions.pop(_hash(key), None) is not None:
            _save_sessions(sessions)


def _check_password(given: str, address: str) -> str:
    """'ok', 'wrong' or 'paused' (too many wrong tries lately from that address, or from everywhere)."""
    with _login_lock:
        now = time.time()
        _failures[:] = [f for f in _failures if now - f[0] < FAILURE_WINDOW_S]
        if len(_failures) >= MAX_ALL_FAILURES or sum(1 for _, a in _failures if a == address) >= MAX_FAILURES:
            return "paused"
        if PASSWORD and secrets.compare_digest(given.encode(), PASSWORD.encode()):
            return "ok"
        _failures.append((now, address))
    time.sleep(1)  # slows guessing down
    return "wrong"


LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Jarvis sign in</title><style>
body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: radial-gradient(circle at 50% 40%, #12202e, #05080c);
       font: 15px/1.4 "Segoe UI", system-ui, sans-serif; color: #dce9f5; }
form { width: min(340px, calc(100% - 32px)); padding: 26px; border-radius: 14px; background: #0c141ccc; border: 1px solid #23415a;
       box-shadow: 0 0 40px #4fe3ff22; }
h1 { margin: 0 0 4px; font-size: 20px; letter-spacing: .25em; color: #4fe3ff; } p { margin: 0 0 18px; color: #7d97ad; font-size: 13px; }
input { width: 100%; box-sizing: border-box; padding: 11px 13px; border-radius: 8px; border: 1px solid #23415a; background: #060b10; color: #fff; font: inherit; }
button { width: 100%; margin-top: 12px; padding: 11px; border: 0; border-radius: 8px; background: #4fe3ff; color: #021018; font: 700 15px inherit; cursor: pointer; }
.err { color: #ff6b7d; font-size: 13px; margin-top: 10px; min-height: 18px; }
</style></head><body><form method="post" action="/login"><h1>J.A.R.V.I.S.</h1><p>Sign in to your dashboard.</p>
<input type="password" name="password" placeholder="Dashboard password" autofocus autocomplete="current-password">
<button>Sign in</button><div class="err">{error}</div></form></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def _host_ok(self) -> bool:
        return self.headers.get("Host", "").split(":")[0].lower() in HOSTS

    def _session_key(self) -> str:
        cookie = http.cookies.SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except http.cookies.CookieError:
            return ""
        key = cookie.get("jarvis_session")
        return key.value if key else ""

    def _signed_in(self) -> bool:
        key = self._session_key() if PASSWORD else ""
        return bool(key) and (_sessions().get(_hash(key)) or {}).get("password") == PASSWORD_ID

    def _address(self) -> str:
        """Who's asking: behind Tailscale Funnel every request comes from this PC, with the visitor's address added."""
        if self.client_address[0] in ("127.0.0.1", "::1"):
            forwarded = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            return forwarded or "this PC"
        return self.client_address[0]

    def _authorized(self) -> bool:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        given = self.headers.get("X-Jarvis-Token") or query.get("token", [""])[0]
        if not self._host_ok():
            return False
        return secrets.compare_digest(given.encode(), TOKEN.encode()) or self._signed_in()

    def _login(self) -> None:
        try:
            length = max(0, min(int(self.headers.get("Content-Length", 0) or 0), 4000))
        except ValueError:
            length = 0
        form = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        result = _check_password(form.get("password", [""])[0], self._address())
        if result != "ok":
            error = ("Too many wrong tries. Wait 15 minutes, or open the link from /dashboard in Telegram."
                     if result == "paused" else "That's not the password.")
            if result == "wrong":
                events.emit("jarvis", direction="out", text="Someone typed a wrong dashboard password.")
            self._send(401, LOGIN_PAGE.replace("{error}", error).encode(), "text/html; charset=utf-8")
            return
        secure = "; Secure" if PUBLIC_URL.startswith("https://") else ""
        self.send_response(303)
        self.send_header("Set-Cookie", f"jarvis_session={_new_session()}; Path=/; HttpOnly; SameSite=Strict; "
                                       f"Max-Age={SESSION_DAYS * 86400}{secure}")
        self.send_header("Location", "/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, code: int = 200) -> None:
        self._send(code, json.dumps(data).encode(), "application/json")

    def do_GET(self):
        if not self._authorized():
            if PASSWORD and self._host_ok() and urllib.parse.urlparse(self.path).path in ("/", "/login"):
                self._send(200, LOGIN_PAGE.replace("{error}", "").encode(), "text/html; charset=utf-8")
            else:
                self._send(403, b"Open the dashboard from Jarvis (say 'open the dashboard').", "text/plain")
            return
        path = urllib.parse.urlparse(self.path).path
        if path == "/":
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif path in STATIC:
            with open(os.path.join(HERE, path.lstrip("/")), "rb") as f:
                self._send(200, f.read(), STATIC[path])
        elif path == "/state":
            self._json(snapshot())
        elif path == "/events":
            self._stream()
        elif path == "/made":
            self._json({"items": made.recent()})
        elif path in ("/made/file", "/made/text"):
            self._made(path, urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("id", [""])[0])
        elif path == "/shot":
            name = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("name", [""])[0]
            try:
                if not SHOT_NAME.match(name):
                    raise FileNotFoundError
                with open(os.path.join(SHOTS_DIR, name), "rb") as f:
                    self._send(200, f.read(), "image/jpeg")
            except OSError:
                self._send(404, b"That screenshot is gone.", "text/plain")
        elif path == "/sent":
            name = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("name", [""])[0]
            try:
                if not SENT_NAME.match(name) or "/" in name or "\\" in name or ".." in name:
                    raise FileNotFoundError
                with open(os.path.join(SENT_DIR, name), "rb") as f:
                    data = f.read()
                label = name.split("-", 2)[2]
                self.send_response(200)
                self.send_header("Content-Type", mimetypes.guess_type(label)[0] or "application/octet-stream")
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{urllib.parse.quote(label)}")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                self._send(404, b"That file is gone.", "text/plain")
        elif path == "/manifest.webmanifest":  # so the dashboard installs as an app (Chrome/Edge: Install, phone: Add to Home)
            given = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("token", [""])[0]
            start = f"/?token={TOKEN}" if given and secrets.compare_digest(given.encode(), TOKEN.encode()) else "/"
            icon = f"/icon.png?token={urllib.parse.quote(given)}&size=" if given else "/icon.png?size="
            self._send(200, json.dumps({
                "name": "J.A.R.V.I.S.", "short_name": "Jarvis", "start_url": start, "scope": "/", "display": "standalone",
                "background_color": "#0b0f14", "theme_color": "#0b0f14",
                "icons": [{"src": icon + str(n), "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any"} for n in (192, 512)],
            }).encode(), "application/manifest+json")
        elif path == "/icon.png":
            size = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("size", ["192"])[0]
            self._send(200, _icon(512 if size == "512" else 192), "image/png")
        elif path == "/sw.js":  # an installed app needs a service worker; this one only passes requests through
            self._send(200, b"self.addEventListener('fetch', () => {});\n", "text/javascript; charset=utf-8")
        elif path == "/search":
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("q", [""])[0].strip()[:200]
            self._json({"results": _search(query)})
        elif path == "/inbox":  # what needs the user besides approvals: problems from Jarvis's self-check
            from tools import health

            problems = [{"key": k, "what": v.get("what", ""), "fix": v.get("fix", "")}
                        for k, v in health._state().items() if isinstance(v, dict)]
            self._json({"problems": problems})
        elif path == "/insights":
            tab = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("tab", [""])[0]
            try:
                team = (client.state() or {}) if tab in insights.SECTIONS else {}
                self._json(insights.get(tab, team))
            except KeyError:
                self._json({"error": "unknown tab"}, 404)
            except Exception as e:  # one tab failing never takes the dashboard down
                self._json({"error": f"{type(e).__name__}: {e}"}, 500)
        else:
            self._send(404, b"", "text/plain")

    def _made(self, path: str, file_id: str) -> None:
        """A file the team made (tools/made.py), for the dashboard's viewer. Only files on that list are served; a
        video or audio file is sent in the ranges the browser asks for, so it can seek; a Word file comes as text."""
        found = made.find(file_id)
        if not found:
            self._send(404, b"Not one of the team's files (or it's gone).", "text/plain")
            return
        if path == "/made/text":
            try:
                self._send(200, made.doc_text(found).encode("utf-8"), "text/plain; charset=utf-8")
            except Exception as e:
                self._send(500, f"Couldn't read it: {e}".encode(), "text/plain")
            return
        kind = mimetypes.guess_type(found)[0] or "application/octet-stream"
        if kind.startswith("text/") or kind in ("application/json",):
            kind = kind.split(";")[0] + "; charset=utf-8"
        size = os.path.getsize(found)
        start, end = 0, size - 1
        wanted = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if wanted and (wanted.group(1) or wanted.group(2)):
            if wanted.group(1):
                start, end = int(wanted.group(1)), min(size - 1, int(wanted.group(2) or size - 1))
            else:  # the last N bytes
                start = max(0, size - int(wanted.group(2)))
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
        self.send_response(206 if wanted and (wanted.group(1) or wanted.group(2)) else 200)
        self.send_header("Content-Type", kind)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if self.headers.get("Range"):
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if kind.startswith("text/html"):  # a page the team wrote runs in a sandbox, never as the dashboard
            self.send_header("Content-Security-Policy", "sandbox")
        self.end_headers()
        try:
            with open(found, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the viewer was closed, or the browser asked for another range

    def _stream(self) -> None:
        """Server-sent events: the page gets each new event the moment it happens."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        listener = events.subscribe()
        try:
            while True:
                try:
                    event = listener.get(timeout=15)
                    payload = f"data: {json.dumps(event)}\n\n"
                except Exception:
                    payload = ": keep-alive\n\n"
                self.wfile.write(payload.encode())
                self.wfile.flush()
        except (ConnectionError, OSError):
            pass
        finally:
            events.unsubscribe(listener)

    def _upload(self) -> None:
        """A file attached in the command box (or an agent's message box): saved where files from the phone go.
        The body is the raw file; its name comes in the X-File-Name header (URL-encoded). Only as
        application/octet-stream, which other websites can't send here without the browser asking first."""
        from telegram_bot import incoming_path

        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/octet-stream":
            self._json({"error": "send the file as application/octet-stream"}, 415)
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._json({"error": "missing Content-Length"}, 411)
            return
        if length < 0 or length > MAX_UPLOAD_BYTES:
            self.close_connection = True  # don't read it
            self._json({"error": f"files can be up to {MAX_UPLOAD_BYTES // 1_000_000} MB"}, 413)
            return
        name = urllib.parse.unquote(self.headers.get("X-File-Name", "")) or "file"
        path = incoming_path(name)
        left = length
        try:
            with open(path, "wb") as f:
                while left > 0:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        raise ConnectionError("the upload stopped part-way")
                    f.write(chunk)
                    left -= len(chunk)
        except (OSError, ConnectionError) as e:
            try:
                os.remove(path)
            except OSError:
                pass
            self._json({"error": f"couldn't save it: {e}"}, 500)
            return
        events.emit("jarvis", direction="in", text=f"📎 {os.path.basename(path)} ({length / 1_000_000:.1f} MB)")
        self._json({"path": path, "name": os.path.basename(path), "size": length})

    def do_POST(self):
        if PASSWORD and self._host_ok() and urllib.parse.urlparse(self.path).path == "/login":
            self._login()
            return
        if PASSWORD and self._host_ok() and urllib.parse.urlparse(self.path).path == "/logout":
            if self._session_key():
                _end_session(self._session_key())
            self.send_response(303)
            self.send_header("Set-Cookie", "jarvis_session=; Path=/; Max-Age=0")
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self._authorized() and urllib.parse.urlparse(self.path).path == "/upload":
            self._upload()
            return
        if self._authorized() and urllib.parse.urlparse(self.path).path == "/voice":
            self._voice()
            return
        if not self._authorized() or (not self.headers.get("Content-Type", "").startswith("application/json")):
            self._send(403, b"", "text/plain")
            return
        try:
            length = max(0, min(int(self.headers.get("Content-Length", 0) or 0), 100_000))
        except ValueError:
            length = 0
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._json({"error": "bad request"}, 400)
            return
        path = urllib.parse.urlparse(self.path).path
        if path == "/command" and body.get("text", "").strip():
            if _respond is None:
                self._json({"error": "commands aren't available in this mode"}, 400)
                return
            threading.Thread(target=_command, args=(body["text"].strip(),), daemon=True).start()
            self._json({"ok": True})
        elif path == "/message":
            self._json({"result": client.message_agent(body.get("agent", ""), body.get("text", ""), "dashboard")})
        elif path == "/stop":
            self._json({"result": client.stop_agent(body.get("agent", ""))})
        elif path == "/brain":
            from memory import learning
            import sqlite3
            try:
                self._json(learning.manage(body))
            except (ValueError, TypeError, sqlite3.IntegrityError):
                self._json({"error": "Check the scope and lesson. Use one non-sensitive line, up to 280 characters."}, 400)
            except (OSError, sqlite3.Error):
                self._json({"error": "Memory unavailable. Try again shortly."}, 503)
        elif path == "/theme":
            self._json({"result": set_theme(body.get("theme", ""))})
        elif path == "/announce" and body.get("text", "").strip():  # claude_hooks.py: the user's Claude Code needs them
            text = body["text"].strip()[:300]
            events.emit("jarvis", direction="out", text=f"🔔 {text}")
            if speaker is not None:
                threading.Thread(target=speaker, args=(text,), daemon=True).start()
            self._json({"ok": True})
        elif path == "/setup":
            self._json(_setup_action(body))
        elif path == "/approve":
            self._json({"ok": client.answer_approval(body.get("approval", ""), bool(body.get("yes")))})
        elif path == "/made/open":  # on this PC: open a made file in its own app, or show it in its folder
            found = made.find(str(body.get("id", "")))
            if not found:
                self._json({"error": "not found"}, 404)
            elif body.get("how") == "folder":
                subprocess.Popen(["explorer", "/select,", found])
                self._json({"ok": True})
            else:
                os.startfile(found)
                self._json({"ok": True})
        else:
            self._json({"error": "unknown"}, 404)

    def _voice(self) -> None:
        """A voice message recorded in the dashboard: transcribed on this PC (the same speech model as voice mode),
        then sent like typed text, to Jarvis or to the agent whose chat is open."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            length = 0
        if not 0 < length <= MAX_VOICE_BYTES:
            self._json({"error": "That recording is empty or too long."}, 400)
            return
        audio = self.rfile.read(length)
        agent = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("agent", [""])[0]
        try:
            from faster_whisper.audio import decode_audio

            from voice import stt

            text = stt.transcribe(decode_audio(io.BytesIO(audio), sampling_rate=16000)).strip()
        except Exception as e:
            self._json({"error": f"Couldn't make out the recording ({type(e).__name__})."}, 500)
            return
        if not text:
            self._json({"error": "I couldn't make out any words."})
            return
        if agent:
            self._json({"text": text, "result": client.message_agent(agent, text, "dashboard")})
            return
        if _respond is None:
            self._json({"error": "commands aren't available in this mode"}, 400)
            return
        threading.Thread(target=_command, args=(text, "dashboard voice"), daemon=True).start()
        self._json({"text": text})

    def log_message(self, *args) -> None:
        pass


speaker = None  # voice mode's speak(), so notices from the user's own Claude Code sessions are said aloud


def start(respond=None) -> str | None:
    """Start the dashboard (once). `respond` is main.respond, for the command box."""
    global _server, _respond, _history
    if _server is not None:
        return url()
    _respond = respond
    try:
        from memory.conversation import load_history

        _history = load_history(HISTORY_FILE)
        _server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as e:
        print(f"[dashboard] couldn't start on port {PORT}: {e}")
        return None
    _server.daemon_threads = True
    threading.Thread(target=_server.serve_forever, daemon=True, name="dashboard").start()
    threading.Thread(target=_keep_chat, daemon=True, name="dashboard-chat").start()
    try:
        with open(HOOK_TOKEN_FILE, "w", encoding="utf-8") as f:
            f.write(TOKEN)
    except OSError:
        pass
    print(f"[dashboard] {url()}")
    return url()
