"""How much Claude gets used: every Claude Code turn Jarvis, its background tasks and its agents run (by who ran
it), the plan's rate-limit notices Claude Code passes on, and the user's own Claude Code sessions on this PC.

Jarvis's sessions run with --no-session-persistence, so they never show up in Claude Code's own transcripts
(~/.claude/projects); those transcripts are the user's own sessions, read here for the dashboard.
"""
import contextlib
import glob
import json
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_FILE = os.path.join(ROOT, "memory", "usage.jsonl")
LIMITS_FILE = os.path.join(ROOT, "memory", "usage_limits.json")
# One small line per day, who and model, kept for months: usage.jsonl keeps only KEEP_DAYS, too little to compare
# one week with the one before.
DAILY_FILE = os.path.join(ROOT, "memory", "usage_daily.json")
KEEP_DAILY_DAYS = 120
TRANSCRIPTS = os.path.join(os.path.expanduser("~"), ".claude", "projects")
MAX_LOG_BYTES = 3_000_000
KEEP_DAYS = 8

_lock = threading.Lock()


@contextlib.contextmanager
def _shared_lock(path: str = LOG_FILE + ".lock"):
    """Jarvis and the team service both write these files: one at a time, across both processes."""
    with _lock:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a+b") as handle:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)  # retries for up to 10 seconds
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_UN)


def tokens(usage: dict) -> dict:
    """An API usage block as {in, cached, out}: fresh input (with cache writes), cache reads, output."""
    usage = usage or {}
    return {"in": int(usage.get("input_tokens") or 0) + int(usage.get("cache_creation_input_tokens") or 0),
            "cached": int(usage.get("cache_read_input_tokens") or 0), "out": int(usage.get("output_tokens") or 0)}


def record(who: str, by_message: dict, model: str = "", arm: str = "") -> None:
    """One turn's usage. `by_message` is {message id: usage block}: the last block seen for each API message,
    because Claude Code repeats a message's usage on each of its parts. `arm`: the session's side of the
    Caveman test (tools/caveman.py), if one is running."""
    total = {"in": 0, "cached": 0, "out": 0}
    for usage in by_message.values():
        for k, v in tokens(usage).items():
            total[k] += v
    if not any(total.values()):
        return
    entry = {"t": round(time.time()), "who": who, "model": model, "calls": len(by_message), **total}
    if arm:
        entry["arm"] = arm
    line = json.dumps(entry)
    try:
        with _shared_lock():
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            if os.path.getsize(LOG_FILE) > MAX_LOG_BYTES:
                _trim()
            _add_to_daily(entry)
    except OSError as e:
        print(f"[usage] couldn't record: {e}")


def _trim() -> None:
    cutoff = time.time() - KEEP_DAYS * 86400
    keep = [e for e in _entries() if e.get("t", 0) >= cutoff]
    tmp = f"{LOG_FILE}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(e) + "\n" for e in keep[-20000:])
    os.replace(tmp, LOG_FILE)


def record_limit(event: dict) -> None:
    """A rate_limit_event from Claude Code: the plan's limit status (and when it resets), by limit type."""
    info = event.get("rate_limit_info") or {}
    if not isinstance(info, dict) or not info:
        return
    kind = str(info.get("rateLimitType") or info.get("type") or "limit")
    try:
        with _shared_lock():
            limits = _limits()
            limits[kind] = {**{k: v for k, v in info.items() if isinstance(v, (str, int, float, bool))},
                            "seen": round(time.time())}
            tmp = f"{LIMITS_FILE}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(limits, f, indent=2)
            os.replace(tmp, LIMITS_FILE)
    except OSError:
        pass


def _limits() -> dict:
    try:
        with open(LIMITS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def limits() -> dict:
    return _limits()


def _entries() -> list[dict]:
    try:
        with open(LOG_FILE, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except FileNotFoundError:
        return []
    found = []
    for line in lines:
        try:
            found.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a line cut short by a crash
    return found


# ---------- day by day, and this week against the one before ----------

def family(model: str) -> str:
    """haiku, sonnet or opus, from a model name (Jarvis's default is Sonnet)."""
    model = (model or "").lower()
    return "haiku" if "haiku" in model else "opus" if "opus" in model else "sonnet"


def _day(t: float) -> str:
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d")


def _read_daily() -> dict | None:
    try:
        with open(DAILY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return None
    except (json.JSONDecodeError, OSError):
        return {}


def _bump(daily: dict, entry: dict) -> None:
    row = daily.setdefault(_day(entry.get("t", 0)), {}).setdefault(
        f"{entry.get('who') or 'Jarvis'}|{family(entry.get('model', ''))}", {"in": 0, "cached": 0, "out": 0, "turns": 0})
    for k in ("in", "cached", "out"):
        row[k] += int(entry.get(k) or 0)
    row["turns"] += 1


def _write_daily(daily: dict) -> None:
    for old in sorted(daily)[:-KEEP_DAILY_DAYS]:
        daily.pop(old)
    tmp = f"{DAILY_FILE}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(daily, f, separators=(",", ":"))
    os.replace(tmp, DAILY_FILE)


def _add_to_daily(entry: dict) -> None:
    """Called with the shared lock held, after `entry` was appended to usage.jsonl. The first time, the daily file is
    built from what usage.jsonl still has (which already includes `entry`)."""
    daily = _read_daily()
    if daily is None:
        daily = {}
        for e in _entries():
            _bump(daily, e)
    else:
        _bump(daily, entry)
    _write_daily(daily)


def daily() -> dict:
    """{day: {"who|family": {in, cached, out, turns}}}, built from usage.jsonl the first time it's asked for."""
    data = _read_daily()
    if data is None:
        data = {}
        for e in _entries():
            _bump(data, e)
        try:
            with _shared_lock():
                if _read_daily() is None:
                    _write_daily(dict(data))
        except OSError:
            pass
    return data


def cost(row: dict, model_family: str) -> float:
    """The API-price equivalent of some usage, in dollars (Jarvis is on the subscription, so this isn't a bill;
    it's a fair measure of how fast the plan's limits go)."""
    from tools import caveman

    fresh, cached, out = caveman.PRICES.get(model_family, caveman.PRICES["sonnet"])
    return (row.get("in", 0) * fresh + row.get("cached", 0) * cached + row.get("out", 0) * out) / 1_000_000


def compare(days: int = 7, split: str = "") -> dict:
    """The last `days` days against the `days` before them, or the `days` days before `split` (YYYY-MM-DD, e.g. the
    day a change went in) against `split` and the days after: by who and by model, in tokens and dollars."""
    days = max(1, min(int(days or 7), 60))
    if split:
        recent_start = date.fromisoformat(split)
    else:
        recent_start = date.today() - timedelta(days=days - 1)
    before_start = recent_start - timedelta(days=days)
    ends = {"before": (before_start, recent_start), "recent": (recent_start, recent_start + timedelta(days=days))}
    data = daily()
    first = min(data) if data else ""
    sides = {k: {"from": a.isoformat(), "to": (b - timedelta(days=1)).isoformat(), "tokens": 0, "cost": 0.0, "turns": 0,
                 "models": {}} for k, (a, b) in ends.items()}
    who: dict[str, dict] = {}
    for day, rows in data.items():
        try:
            d = date.fromisoformat(day)
        except ValueError:
            continue
        side = next((k for k, (a, b) in ends.items() if a <= d < b), None)
        if not side:
            continue
        for key, row in rows.items():
            name, _, fam = key.rpartition("|")
            tokens_used, dollars = row.get("in", 0) + row.get("out", 0), cost(row, fam)
            for target in (sides[side], who.setdefault(name, {k: {"tokens": 0, "cost": 0.0, "turns": 0, "models": {}}
                                                                   for k in ends})[side]):
                target["tokens"] += tokens_used
                target["cost"] += dollars
                target["turns"] += row.get("turns", 0)
                target["models"][fam] = target["models"].get(fam, 0) + tokens_used
    jobs = _job_stats(ends)
    change = lambda a, b: round((b - a) / a * 100) if a else None
    rows = [{"who": name, "before": v["before"], "recent": v["recent"],
             "change": change(v["before"]["cost"], v["recent"]["cost"]), "jobs": jobs.get(name, {})}
            for name, v in sorted(who.items(), key=lambda kv: -(kv[1]["recent"]["cost"] + kv[1]["before"]["cost"]))]
    return {"days": days, "split": split, "before": sides["before"], "recent": sides["recent"],
            "change": change(sides["before"]["cost"], sides["recent"]["cost"]), "rows": rows,
            "complete": bool(first) and first <= before_start.isoformat(), "history_from": first}


def _job_stats(ends: dict) -> dict:
    """Per agent, for the recent side: jobs started by depth, and how many the quick model handed over."""
    try:
        from team import ledger

        events = ledger.since(86400 * 70)
    except Exception:
        return {}
    a, b = ends["recent"]
    stats: dict[str, dict] = {}
    for e in events:
        try:
            d = datetime.fromtimestamp(e.get("t", 0)).date()
        except (OverflowError, OSError, ValueError):
            continue
        if not (a <= d < b) or not e.get("agent"):
            continue
        row = stats.setdefault(e["agent"], {"jobs": 0, "quick": 0, "handed_over": 0})
        if e.get("kind") == "started":
            row["jobs"] += 1
            row["quick"] += e.get("depth") == "quick"
        elif e.get("kind") == "handed_over":
            row["handed_over"] += 1
    return stats


def comparison_text(days: int = 7, split: str = "") -> str:
    """compare() in a few lines for a phone or a voice answer."""
    c = compare(days, split)
    before, recent = c["before"], c["recent"]
    if not recent["turns"] and not before["turns"]:
        return "No usage recorded for those days yet."
    pct = lambda v: "" if v is None else f" ({'+' if v > 0 else ''}{v}%)"
    mix = lambda side: ", ".join(f"{fam.title()} {round(n / side['tokens'] * 100)}%"
                                 for fam, n in sorted(side["models"].items(), key=lambda kv: -kv[1])) if side["tokens"] else "none"
    head = (f"Claude usage, {recent['from']} to {recent['to']} vs {before['from']} to {before['to']} "
            "(API-price equivalent; you're on the subscription, so this is how fast the limits go, not a bill):")
    lines = [head, f"Total: ${recent['cost']:.2f} vs ${before['cost']:.2f}{pct(c['change'])} · "
                   f"{recent['tokens']:,} vs {before['tokens']:,} tokens · {recent['turns']} vs {before['turns']} turns",
             f"Models now: {mix(recent)} (before: {mix(before)})"]
    for row in c["rows"][:8]:
        jobs = row["jobs"]
        extra = (f"; {jobs['quick']} of {jobs['jobs']} jobs on the quick model, {jobs['handed_over']} handed over"
                 if jobs.get("jobs") else "")
        lines.append(f"• {row['who']}: ${row['recent']['cost']:.2f} vs ${row['before']['cost']:.2f}{pct(row['change'])}{extra}")
    if not c["complete"]:
        lines.append(f"(History starts {c['history_from'] or 'today'}, so the earlier side is incomplete.)")
    return "\n".join(lines)


TOOLS = [{
    "name": "usage_comparison",
    "description": "Compare Claude usage (Jarvis and the agents) between two periods: the last N days against the N "
                   "days before, or before and after a date (e.g. when a change went in). By agent and model, in "
                   "tokens and API-price dollars. Use for 'how's my usage this week?' or 'did the Haiku change help?'.",
    "input_schema": {"type": "object", "properties": {
        "days": {"type": "integer", "description": "Days on each side (default 7)"},
        "split": {"type": "string", "description": "YYYY-MM-DD: compare the days before this date with it and after"},
    }, "required": []},
}]
TOOL_MAP = {"usage_comparison": lambda i: comparison_text(i.get("days") or 7, i.get("split") or "")}


def jarvis_entries(since: float) -> list[dict]:
    """Turns run by Jarvis and its agents since `since` (a timestamp)."""
    return [e for e in _entries() if e.get("t", 0) >= since]


# ---------- the user's own Claude Code sessions ----------

_files: dict[str, dict] = {}  # transcript path -> what's been read of it so far
_files_lock = threading.Lock()


def _read_transcript(path: str) -> dict | None:
    """A transcript's session, reading only what was added since last time."""
    try:
        size, mtime = os.path.getsize(path), os.path.getmtime(path)
    except OSError:
        return None
    s = _files.get(path)
    if s is None or size < s["offset"]:  # new, or rewritten
        s = _files[path] = {"offset": 0, "messages": {}, "title": "", "summary": "", "cwd": "", "model": "",
                            "first": "", "last": "", "prompts": 0, "branch": "", "id": os.path.basename(path)[:-6]}
    if size > s["offset"]:
        with open(path, "rb") as f:
            f.seek(s["offset"])
            chunk = f.read(size - s["offset"])
        end = chunk.rfind(b"\n") + 1  # leave a half-written last line for next time
        s["offset"] += end
        for raw in chunk[:end].splitlines():
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            kind, when = line.get("type"), line.get("timestamp") or ""
            if kind == "summary" and line.get("summary"):
                s["summary"] = str(line["summary"])[:120]
                continue
            if when:
                s["first"] = s["first"] or when
                s["last"] = max(s["last"], when)
            s["cwd"] = line.get("cwd") or s["cwd"]
            s["branch"] = line.get("gitBranch") or s["branch"]
            message = line.get("message") or {}
            if kind == "assistant" and message.get("usage"):
                key = message.get("id") or line.get("uuid")
                s["messages"][key] = (when, tokens(message["usage"]))  # the last copy of a message wins
                s["model"] = message.get("model") or s["model"]
            elif kind == "user" and not line.get("isMeta") and not line.get("toolUseResult"):
                content = message.get("content")
                text = content if isinstance(content, str) else " ".join(
                    b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")
                text = text.strip()
                if text and not text.startswith("<"):  # not a command or a system note
                    s["prompts"] += 1
                    s["title"] = s["title"] or text.splitlines()[0][:100]
    s["mtime"] = mtime
    return s


def claude_code_sessions(days: int = KEEP_DAYS) -> list[dict]:
    """The user's Claude Code sessions on this PC active in the last `days` days, most recent first."""
    cutoff = time.time() - days * 86400
    found = []
    with _files_lock:
        for path in glob.glob(os.path.join(TRANSCRIPTS, "*", "*.jsonl")):
            try:
                if os.path.getmtime(path) < cutoff:
                    continue
            except OSError:
                continue
            s = _read_transcript(path)
            if s and s["messages"]:
                found.append({**s, "messages": dict(s["messages"])})  # a copy: other requests keep reading files
        for path in [p for p, s in _files.items() if s.get("mtime", 0) < cutoff]:
            _files.pop(path, None)  # don't keep old sessions in memory
    return sorted(found, key=lambda s: s["last"], reverse=True)


def session_tokens(s: dict, since: str = "") -> dict:
    total = {"in": 0, "cached": 0, "out": 0, "calls": 0}
    for when, t in s["messages"].values():
        if when >= since:
            for k, v in t.items():
                total[k] += v
            total["calls"] += 1
    return total


def iso_since(hours: float) -> str:
    """A transcript-style UTC timestamp for `hours` ago, to compare with theirs."""
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")
