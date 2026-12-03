"""One place that decides whether Jarvis says something you didn't just ask for (from Oli's Jarvis).

Reminders, timers, watchers, agents' questions and reports, finished background tasks: every announcement comes
through deliver() instead of being spoken straight away. It drops repeats (the same words within 10 minutes, except
timers and reminders). While do-not-disturb is on, or in quiet hours (JARVIS_QUIET_HOURS, e.g. "23:00-07:30"),
nothing is said aloud: the message goes into a "missed" list you can ask for, and to the phone as usual. Reminders
and timers you set still speak in quiet hours (you asked for those), but not in do-not-disturb.
Do-not-disturb survives a restart (memory/attention.json). Replies to what you just asked are spoken as normal.
"""
import json
import os
import re
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(ROOT, "memory", "attention.json")
DEDUP_S = 10 * 60
KEEP_MISSED = 30
ASKED_FOR = ("reminder", "timer")  # things you set up yourself, said even in quiet hours

_lock = threading.RLock()  # also held while reading the file: Windows can't replace a file that's open
_recent: dict[str, float] = {}
_say = print   # set by setup(): speaks a message aloud
_phone = None  # set by setup(): sends a message to the phone (or None)


def setup(say, phone=None) -> None:
    global _say, _phone
    _say, _phone = say, phone


def _state() -> dict:
    with _lock:
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}


def _save_state(state: dict) -> None:
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, STATE_FILE)


def dnd() -> bool:
    return bool(_state().get("dnd"))


def set_dnd(on: bool) -> str:
    with _lock:
        state = _state()
        state["dnd"] = on
        _save_state(state)
    if on:
        return "Do not disturb is on: I'll keep quiet and send anything that comes up to your phone."
    waiting = len(_state().get("missed", []))
    return "Do not disturb is off." + (f" {waiting} message{'s' if waiting != 1 else ''} came in meanwhile; "
                                       "ask me what you missed." if waiting else "")


def quiet_hours(now: time.struct_time | None = None) -> bool:
    span = os.environ.get("JARVIS_QUIET_HOURS", "").strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", span)
    if not m:
        return False
    now = now or time.localtime()
    minute = now.tm_hour * 60 + now.tm_min
    start, end = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
    return start <= minute < end if start < end else minute >= start or minute < end


def kind_of(text: str) -> str:
    t = text.lower()
    if "a reminder:" in t:
        return "reminder"
    if "timer is done" in t:
        return "timer"
    if "has a question" in t:
        return "question"
    return "info"


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def deliver(text: str, phone: bool = True, kind: str = "") -> str:
    """Say `text` now, or hold it (missed list, and the phone). Returns what happened: spoken, held or repeat."""
    if not text or not text.strip():
        return "empty"
    kind = kind or kind_of(text)
    now = time.time()
    with _lock:
        for k in [k for k, t in _recent.items() if now - t > DEDUP_S]:
            del _recent[k]
        if _key(text) in _recent and kind not in ("reminder", "timer"):  # two timers can both say "timer is done"
            return "repeat"
        _recent[_key(text)] = now
    hold = dnd() or (quiet_hours() and kind not in ASKED_FOR)
    if hold:
        with _lock:
            state = _state()
            state["missed"] = (state.get("missed", []) + [{"at": time.strftime("%I:%M %p"), "text": text}])[-KEEP_MISSED:]
            _save_state(state)
        print(f"[held: {'do not disturb' if dnd() else 'quiet hours'}] {text}")
    else:
        _say(text)
    try:  # the dashboard's feed shows it too, whether it was said or held
        from dashboard import server

        server.say(text)
    except Exception:
        pass
    if _phone is not None and phone:  # phone=False: the team service already messaged the phone
        try:
            _phone(text)
        except Exception as e:
            print(f"[attention] couldn't reach the phone ({e})")
    return "held" if hold else "spoken"


def missed(clear: bool = True) -> str:
    with _lock:
        state = _state()
        items = state.get("missed", [])
        if clear and items:
            state["missed"] = []
            _save_state(state)
    if not items:
        return "Nothing came in while you were away."
    return "\n".join(f"{m['at']}: {m['text']}" for m in items)


def attention(action: str = "status") -> str:
    if action == "dnd_on":
        return set_dnd(True)
    if action == "dnd_off":
        return set_dnd(False)
    if action == "missed":
        return missed()
    waiting = len(_state().get("missed", []))
    return (f"Do not disturb is {'on' if dnd() else 'off'}; quiet hours are "
            f"{'on now' if quiet_hours() else os.environ.get('JARVIS_QUIET_HOURS') or 'not set'}; "
            f"{waiting} held message{'s' if waiting != 1 else ''}.")


TOOLS = [{
    "name": "attention",
    "description": "Do not disturb and held messages. dnd_on when the user wants no unprompted speech (reminders, "
                   "agents, finished tasks go to their phone and a missed list instead; your replies to them are still "
                   "spoken), dnd_off when they're done, missed = what came in while held (then cleared), status.",
    "input_schema": {
        "type": "object",
        "properties": {"action": {"type": "string", "enum": ["dnd_on", "dnd_off", "missed", "status"]}},
        "required": ["action"]
    }
}]

TOOL_MAP = {"attention": attention}
