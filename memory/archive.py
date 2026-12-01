"""Keep everything (from Oli's Jarvis). Jarvis trims its chat histories to the last 20 exchanges so it stays quick;
everything said is also kept here, append-only, and never rewritten or deleted:

    memory/archive/turns.jsonl    every voice, Telegram and dashboard exchange
    memory/archive/agents.jsonl   every standing agent's job and its reply

It's also written as Markdown notes you can read, search and link in Obsidian, one file a day, in the vault folder
(JARVIS_VAULT, default memory/vault; point it at your own Obsidian vault and Jarvis only writes in its Jarvis folder):

    <vault>/Jarvis/Conversations/2026-10-26.md
    <vault>/Jarvis/Agents/2026-10-26.md

memory/search.py indexes all of it (and your own notes in the vault) for the recall tool.
"""
import json
import os
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARCHIVE_DIR = os.path.join(ROOT, "memory", "archive")
TURNS = os.path.join(ARCHIVE_DIR, "turns.jsonl")
AGENTS = os.path.join(ARCHIVE_DIR, "agents.jsonl")
SOURCES = {"history.json": "voice", "telegram_history.json": "telegram", "dashboard_history.json": "dashboard"}

_lock = threading.Lock()


def vault() -> str:
    return os.path.expanduser(os.environ.get("JARVIS_VAULT", "").strip()) or os.path.join(ROOT, "memory", "vault")


def _append(path: str, line: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)


def _quote(text: str) -> str:
    """Text as a Markdown blockquote, so a reply's own headings and lists don't break the day's note."""
    return "\n".join("> " + line if line.strip() else ">" for line in text.strip().splitlines())


def _keep(kind_file: str, folder: str, record: dict, heading: str, body: str) -> None:
    try:
        with _lock:
            _append(kind_file, json.dumps(record, ensure_ascii=False) + "\n")
            note = os.path.join(vault(), "Jarvis", folder, time.strftime("%Y-%m-%d") + ".md")
            new = not os.path.exists(note)
            _append(note, (f"# {folder} {time.strftime('%A %d %B %Y')}\n" if new else "") + f"\n## {heading}\n{body}\n")
    except OSError as e:  # the archive must never break a reply
        print(f"[archive] {e}")


def turn(history_file: str, user: str, reply: str) -> None:
    """One exchange with the user, from the chat whose history is in `history_file`."""
    source = SOURCES.get(os.path.basename(history_file), os.path.splitext(os.path.basename(history_file))[0])
    user = user.rsplit("]\n", 1)[-1].strip()  # without the [note] phone messages start with
    if not user and not reply:
        return
    _keep(TURNS, "Conversations", {"t": round(time.time(), 1), "source": source, "user": user, "jarvis": reply},
          f"{time.strftime('%H:%M')} · {source}", f"**You:** {user}\n\n**Jarvis:**\n{_quote(reply)}")


def agent_job(agent: str, job: str, reply: str) -> None:
    """One standing agent job: what it was asked (or scheduled) and what it said."""
    _keep(AGENTS, "Agents", {"t": round(time.time(), 1), "agent": agent, "job": job, "reply": reply},
          f"{time.strftime('%H:%M')} · {agent}", f"**Job:** {' '.join(job.split())[:500]}\n\n{_quote(reply)}")
