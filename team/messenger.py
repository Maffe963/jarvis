"""Messenger: decides which of the agents' messages buzz your phone now, and which wait for a digest (from Oli's Jarvis).

Plain code, no Claude, so it costs nothing and can't make anything up. The team's Telegram bot asks notify_now()
before posting an agent's report or reply in its topic:

- an answer to something you asked, a question for you, an approval or a problem, or a message starting
  "[urgent]": your phone buzzes now (during quiet hours, JARVIS_QUIET_HOURS, it's held until they end);
- everything else (scheduled reports and the like) is posted quietly in the agent's topic, so the topic still reads
  like a chat, and listed in the next digest (JARVIS_DIGEST_TIMES, default 09:00,13:00,18:30): one message for the lot;
- the same news from the same agent within 12 hours is posted quietly and left out of the digest.

State (held messages, what was sent lately) is in memory/team/messenger.json.
"""
import difflib
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(ROOT, "memory", "team", "messenger.json")
URGENT_TAG = "[urgent]"
DUPLICATE_S = 12 * 3600
SIMILAR = 0.8
CHECK_S = 30
KEEP = 200  # recent messages remembered for the repeat check

_lock = threading.Lock()
_started = threading.Event()
post = None  # set by telegram_team: post(text, thread, quiet) to the team group (None until it's set up)


def _load() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        state = {}
    state.setdefault("held", [])
    state.setdefault("recent", [])
    return state


def _save(state: dict) -> None:
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, STATE_FILE)


def _norm(text: str) -> str:
    """Wording that changes between two tellings of the same news (times, numbers, punctuation) taken out."""
    return re.sub(r"\s+", " ", re.sub(r"[\d\W_]+", " ", text.lower())).strip()[:2000]


def _short(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n - 1].rsplit(" ", 1)[0] + "…"


def split_urgent(text: str) -> tuple[bool, str]:
    """('[urgent] Due tonight...') -> (True, 'Due tonight...')."""
    stripped = text.strip()
    if stripped.lower().startswith(URGENT_TAG):
        return True, stripped[len(URGENT_TAG):].strip()
    return False, stripped


def quiet_hours(now: datetime | None = None) -> bool:
    from tools import attention

    return attention.quiet_hours((now or datetime.now()).timetuple())


def notify_now(agent: str, text: str, answer: bool = False, urgent: bool = False) -> bool:
    """Should this message buzz the phone now? If not, it's held for the digest (or dropped as a repeat)."""
    tagged, clean = split_urgent(text)
    urgent = urgent or tagged
    norm, now = _norm(clean), time.time()
    with _lock:
        state = _load()
        recent = [r for r in state["recent"] if now - r["t"] < DUPLICATE_S]
        repeat = not (answer or urgent) and any(r["agent"] == agent and difflib.SequenceMatcher(None, r["norm"], norm).ratio()
                                    >= SIMILAR for r in recent)
        state["recent"] = (recent + [{"agent": agent, "norm": norm, "t": now}])[-KEEP:]
        if repeat:
            _save(state)
            return False
        loud = (answer or urgent) and not quiet_hours()
        if not loud:
            state["held"].append({"agent": agent, "text": clean[:4000], "urgent": answer or urgent, "t": now})
        _save(state)
        return loud


def report(sender: str, text: str, urgent: bool = False) -> None:
    """Something from the team itself (the health check): posted in General, buzzing only if notify_now says so."""
    loud = notify_now(sender, text, urgent=urgent)
    if post is not None:
        post(f"🩺 {sender}: {text}", None, not loud)
    else:
        print(f"[{sender}] {text}")


def digest(urgent_only: bool = False) -> str:
    """Post what's been held as one message in General (with a notification). Returns what was sent (or why not)."""
    with _lock:
        state = _load()
        held = [h for h in state["held"] if h["urgent"] or not urgent_only]
        if not held:
            return "Nothing waiting."
        if post is None:
            return "The team's Telegram group isn't set up."
        by_agent: dict[str, list[str]] = {}
        for h in held:
            by_agent.setdefault(h["agent"], []).append(h["text"])
        lines = ["🔔 While it was quiet hours:" if urgent_only else "🗞 Digest"]
        for agent, texts in by_agent.items():  # the full messages are already in each agent's topic
            lines.append(f"• {agent}: {_short(texts[-1], 160)}" + (f" (+{len(texts) - 1} more)" if len(texts) > 1 else ""))
        text = "\n".join(lines)
        post(text, None, False)
        state["held"] = [h for h in state["held"] if h not in held]
        _save(state)
    return text


def _digest_times() -> list[str]:
    raw = os.environ.get("JARVIS_DIGEST_TIMES", "09:00,13:00,18:30")
    return [t.strip() for t in raw.split(",") if re.fullmatch(r"\d{1,2}:\d{2}", t.strip())]


def _loop() -> None:
    sent_slots: set[str] = set()
    was_quiet = quiet_hours()
    while True:
        try:
            now = datetime.now()
            quiet = quiet_hours(now)
            if was_quiet and not quiet:  # quiet hours just ended: the urgent things that waited
                digest(urgent_only=True)
            was_quiet = quiet
            for slot in _digest_times():
                hour, minute = map(int, slot.split(":"))
                due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                key = f"{now:%Y-%m-%d} {slot}"
                if due <= now < due + timedelta(minutes=30) and key not in sent_slots and not quiet:
                    sent_slots.add(key)
                    digest()
            from team import approvals

            approvals.expire_old()
            for job in jobs:
                job(now)
        except Exception as e:
            print(f"[messenger] {e}")
        time.sleep(CHECK_S)


jobs: list = []  # more things to check every 30 s, each called with the time (the daily health check adds itself)


def start() -> None:
    """Run the digests and the other timed checks (in the team service)."""
    if _started.is_set():
        return
    _started.set()
    threading.Thread(target=_loop, daemon=True, name="messenger").start()
