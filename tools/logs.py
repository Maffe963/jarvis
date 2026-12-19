"""The ends of Jarvis's log files, for the dashboard's System tab and /logs on Telegram and in the dashboard, so
you don't have to screenshot them on the PC.

Secrets are blanked out before anything is shown (a bot token can end up in an error message, for example):
every .env value whose name looks secret, plus token patterns. Only the four files below can be read.
"""
import os
import re
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MEMORY = os.path.join(ROOT, "memory")

# name -> (label, file under memory/). The first is the default for /logs.
LOGS = {
    "jarvis": ("Jarvis", "jarvis.log"),
    "team": ("Agent team", os.path.join("team", "service.log")),
    "launcher": ("Launcher (/on)", "launcher.log"),
    "crash": ("Crashes", "crash.log"),
}
READ_BYTES = 256 * 1024   # only the end of a file is read, however big it gets
SECRET_NAME = re.compile(r"TOKEN|KEY|PASSWORD|PASS|SECRET|COOKIE|AUTH", re.IGNORECASE)
SECRET_PATTERNS = [
    re.compile(r"bot\d{6,}:[A-Za-z0-9_-]{20,}"),           # a Telegram bot token inside an API address
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{10,}"),             # Anthropic keys
    re.compile(r"\b(?:ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{10,}"),  # GitHub tokens
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(r"(?i)([?&](?:token|key|access_token|password)=)[^&\s]+"),
]
ERROR = re.compile(r"error|exception|traceback|failed|failure|fatal|crash|refused|denied|⚠️|❌", re.IGNORECASE)
WARN = re.compile(r"warn|retry|retrying|timed out|timeout|couldn't|could not|can't|cannot|not available|skipped",
                  re.IGNORECASE)


def _secret_values() -> list[str]:
    """The values of settings that look secret (from the environment .env was loaded into), longest first."""
    values = {v.strip() for k, v in os.environ.items() if SECRET_NAME.search(k) and len(v.strip()) >= 6}
    return sorted(values, key=len, reverse=True)


def redact(text: str, secrets: list[str] | None = None) -> str:
    for value in _secret_values() if secrets is None else secrets:
        text = text.replace(value, "•••")
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) if m.groups() else "") + "•••", text)
    return text


def level(line: str) -> str:
    """'error', 'warn' or '' for a log line, for colouring."""
    return "error" if ERROR.search(line) else "warn" if WARN.search(line) else ""


def _path(name: str) -> str:
    return os.path.join(MEMORY, LOGS[name][1])


def tail(name: str, lines: int = 150) -> dict:
    """The last `lines` lines of one log, newest last, each with its level; secrets blanked out."""
    if name not in LOGS:
        raise KeyError(name)
    path = _path(name)
    info = {"name": name, "label": LOGS[name][0], "file": "memory/" + LOGS[name][1].replace(os.sep, "/"),
            "exists": os.path.exists(path), "lines": [], "updated": 0, "size": 0}
    if not info["exists"]:
        return info
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - READ_BYTES))
            raw = f.read()
        info.update(size=size, updated=os.path.getmtime(path))
    except OSError as e:
        info["error"] = str(e)
        return info
    text = raw.decode("utf-8", errors="replace")
    rows = text.splitlines()
    if size > READ_BYTES and rows:
        rows = rows[1:]   # the first line was cut in the middle
    secrets = _secret_values()
    info["lines"] = [{"text": redact(row, secrets)[:600], "level": level(row)} for row in rows[-lines:] if row.strip()]
    return info


def overview(lines: int = 150) -> dict:
    """Every log for the dashboard, with how many problem lines each has at its end."""
    logs = []
    for name in LOGS:
        info = tail(name, lines)
        info["errors"] = sum(1 for row in info["lines"] if row["level"] == "error")
        logs.append(info)
    return {"logs": logs, "now": time.time()}


def _ago(stamp: float) -> str:
    seconds = max(0, time.time() - stamp)
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{round(seconds / 60)} min ago"
    if seconds < 172800:
        return f"{round(seconds / 3600)} h ago"
    return f"{round(seconds / 86400)} days ago"


def for_phone(arg: str = "", lines: int = 30, limit: int = 3500) -> str:
    """/logs [jarvis|team|launcher|crash] [errors]: the end of a log as a message, problem lines marked."""
    words = arg.lower().split()
    errors_only = "errors" in words or "error" in words
    name = next((w for w in words if w in LOGS), "jarvis")
    info = tail(name, 400 if errors_only else lines)
    if not info["exists"]:
        return f"There's no {info['label'].lower()} log yet ({info['file']})."
    rows = [r for r in info["lines"] if r["level"] == "error"] if errors_only else info["lines"]
    rows = rows[-lines:]
    if not rows:
        return f"🧾 {info['label']} log: " + ("no problem lines near the end. 👍" if errors_only else "empty.")
    mark = {"error": "❗ ", "warn": "· ", "": "  "}
    body = "\n".join(mark[r["level"]] + r["text"] for r in rows)
    head = (f"🧾 {info['label']} log ({info['file']}, updated {_ago(info['updated'])})"
            + (", problem lines only" if errors_only else "") + ":\n")
    if len(head) + len(body) > limit:
        body = "…\n" + body[-(limit - len(head) - 2):]
    others = " ".join(f"/logs {n}" for n in LOGS if n != name)
    return f"{head}{body}\n\nAlso: {others}, or add 'errors' for problem lines only."
