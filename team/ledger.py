"""The run ledger, so a job that didn't happen leaves a trace (from Oli's Jarvis).

One JSON line per event in memory/team/ledger.jsonl (append-only; at 2 MB it moves to ledger.jsonl.old):

    service    the team service came up (its pid and code version)
    queued     a scheduled job was handed to a standing agent
    missed     a scheduled job's agent wasn't running, so nothing happened
    started    a standing agent began a job
    finished   ...and ended it: outcome ok / failed, and how many seconds it took

The daily health check (team/health.py) reads it: restarts, failed jobs, jobs that were queued and never ran.
"""
import json
import os
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEDGER_FILE = os.path.join(ROOT, "memory", "team", "ledger.jsonl")
MAX_BYTES = 2_000_000

_lock = threading.Lock()


def add(kind: str, **fields) -> None:
    line = json.dumps({"t": round(time.time(), 1), "kind": kind, **fields}, default=str)
    with _lock:
        try:
            os.makedirs(os.path.dirname(LEDGER_FILE), exist_ok=True)
            if os.path.exists(LEDGER_FILE) and os.path.getsize(LEDGER_FILE) > MAX_BYTES:
                os.replace(LEDGER_FILE, LEDGER_FILE + ".old")
            with open(LEDGER_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError as e:
            print(f"[ledger] {e}")


def since(seconds: float) -> list[dict]:
    """Every event in the last `seconds`, oldest first."""
    cutoff, found = time.time() - seconds, []
    for path in (LEDGER_FILE + ".old", LEDGER_FILE):
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue  # a line cut off by a crash
                    if event.get("t", 0) >= cutoff:
                        found.append(event)
        except FileNotFoundError:
            pass
    return found
