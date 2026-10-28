"""What the team made: every file Jarvis or an agent creates (a saved note, a draft, a rendered video, a report), so
the dashboard can list it under "Made by your team" and open it in place (the idea from Oli's Jarvis).

Nothing has to remember to log it: after each tool call, note() looks in the tool's result for file paths that were
just written (write_file says "Written ... to C:\\...", a render names its new file) and keeps one line per file in
memory/made.jsonl (append-only, newest last): when, who made it, with which tool, and the path. The dashboard only
ever serves files that are on this list (and never secret-looking ones), so it can't be used to read anything else.
"""
import json
import os
import re
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MADE_FILE = os.path.join(ROOT, "memory", "made.jsonl")
FRESH_S = 15 * 60  # a path counts as made by this tool call if the file changed this recently
KINDS = {"text": (".md", ".txt", ".csv", ".json", ".log"), "page": (".html", ".htm"), "pdf": (".pdf",),
         "doc": (".docx",), "image": (".png", ".jpg", ".jpeg", ".gif", ".webp"),
         "video": (".mp4", ".mov", ".webm", ".m4v"), "audio": (".mp3", ".wav", ".m4a", ".ogg")}
EXTS = tuple(e for group in KINDS.values() for e in group)
PATH = re.compile(r"[A-Za-z]:\\[^\n\r\"'<>|*?]*?(?:" + "|".join(re.escape(e) for e in EXTS) + r")(?![\w])", re.I)
MAX_LINES = 5000

_lock = threading.Lock()


def kind_of(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    return next((k for k, exts in KINDS.items() if ext in exts), "file")


def note(who: str, tool: str, result) -> int:
    """Log the files a tool call just made. Returns how many. Never raises (it runs after every tool call)."""
    try:
        text = result if isinstance(result, str) else json.dumps(result, default=str)
        found, now = [], time.time()
        for path in dict.fromkeys(m.group(0).strip().rstrip(".,;:)") for m in PATH.finditer(text)):
            from tools import files

            if os.path.isfile(path) and now - os.path.getmtime(path) < FRESH_S and not files.is_sensitive(path):
                found.append({"t": round(now, 1), "who": who or "Jarvis", "tool": tool, "path": os.path.abspath(path)})
        if found:
            with _lock:
                os.makedirs(os.path.dirname(MADE_FILE), exist_ok=True)
                with open(MADE_FILE, "a", encoding="utf-8") as f:
                    f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in found))
        return len(found)
    except Exception as e:
        print(f"[made] {e}")
        return 0


def _rows() -> list[dict]:
    try:
        with open(MADE_FILE, encoding="utf-8") as f:
            lines = f.readlines()[-MAX_LINES:]
    except FileNotFoundError:
        return []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a line cut off by a crash
    return rows


def item_id(path: str) -> str:
    import hashlib

    return hashlib.sha1(os.path.normcase(os.path.abspath(path)).encode("utf-8", "replace")).hexdigest()[:12]


def recent(limit: int = 40) -> list[dict]:
    """The newest made files that still exist, one entry per file (its latest maker), newest first."""
    out, seen = [], set()
    for row in reversed(_rows()):
        key = os.path.normcase(row["path"])
        if key in seen or not os.path.isfile(row["path"]):
            continue
        seen.add(key)
        out.append({"id": item_id(row["path"]), "name": os.path.basename(row["path"]), "path": row["path"],
                    "who": row.get("who", ""), "tool": row.get("tool", ""), "t": row.get("t", 0),
                    "kind": kind_of(row["path"]), "size": os.path.getsize(row["path"])})
        if len(out) >= limit:
            break
    return out


def find(file_id: str) -> str | None:
    """The path of a made file by its id, only if it's on the list, still there and not secret-looking."""
    from tools import files

    for row in reversed(_rows()):
        if item_id(row["path"]) == file_id and os.path.isfile(row["path"]) and not files.is_sensitive(row["path"]):
            return row["path"]
    return None


def doc_text(path: str) -> str:
    """A Word file's text, paragraph by paragraph (for the dashboard's viewer)."""
    import docx

    return "\n\n".join(p.text for p in docx.Document(path).paragraphs if p.text.strip())
