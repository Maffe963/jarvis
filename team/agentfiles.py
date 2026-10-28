"""The standing agents' set-up, one file per agent (from Oli's Jarvis, where it replaced one big file).

    agents/<slug>.json   one agent: {"Rusty": {...its spec...}} (slug = the name in lower case, "-" for spaces)
    agents/_team.json    team-wide: "_about" (how to edit them) and "_order" (the order they're listed in)

It used to be one standing_agents.json, so a slip anywhere in it switched every agent off. read() gives back the same
{name: spec} dict that file held, in the same order: the agents named in "_order" first, then any others by file
name, so a new agent needs only its own file. Each file keeps its last good copy while it's mid-write or broken (bad
JSON, cut off, briefly missing), and a file left with Git conflict markers reads as this checkout's side of the merge.
Stdlib only.
"""
import json
import os
import re
import time

FOLDER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents")
TEAM = "_team.json"

GONE_S = 30   # a file that read before and has vanished counts as mid-rewrite this long, then as removed

_last_good: dict[str, dict] = {}   # path -> the last copy that parsed
_gone: dict[str, float] = {}       # path -> when it was first found missing


def slug(name: str) -> str:
    """'Jarvis Builder' -> 'jarvis-builder' (the agent's file name, like its notebook's)."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "agent"


def path(name: str, folder: str = FOLDER) -> str:
    return os.path.join(folder, slug(name) + ".json")


def ours(text: str) -> dict | None:
    """A file with Git conflict markers, read as this checkout's side of the merge (None if that doesn't parse)."""
    kept, side = [], ""
    for line in text.splitlines():
        if line.startswith("<<<<<<<"):
            side = "ours"
        elif line.startswith(("|||||||", "=======")) and side:
            side = "theirs"
        elif line.startswith(">>>>>>>") and side:
            side = ""
        elif side != "theirs":
            kept.append(line)
    try:
        found = json.loads("\n".join(kept))
    except json.JSONDecodeError:
        return None
    return found if isinstance(found, dict) else None


def _files(folder: str) -> list[str]:
    return sorted(n for n in os.listdir(folder) if n.lower().endswith(".json"))


def stamp(folder: str = FOLDER) -> tuple:
    """Changes whenever any file in the folder does (added, removed or edited): for caches."""
    try:
        return tuple((n, os.stat(os.path.join(folder, n)).st_mtime_ns) for n in _files(folder))
    except OSError:
        return ()


def _read_one(file: str) -> tuple[dict, str]:
    """(the file as a dict, "" if it read exactly as it is on disk, else what was wrong)."""
    text = ""
    try:
        with open(file, "r", encoding="utf-8-sig") as f:
            text = f.read()
        found = json.loads(text)
        if not isinstance(found, dict):
            raise json.JSONDecodeError("not an object", text, 0)
        _last_good[file] = found
        return found, ""
    except (OSError, ValueError) as e:   # ValueError: bad JSON, or cut off mid-character
        if file in _last_good:
            return _last_good[file], f"{os.path.basename(file)}: {e}"
        return (ours(text) if text else None) or {}, f"{os.path.basename(file)}: {e}"


def read(folder: str = FOLDER) -> tuple[dict, list[str]]:
    """({name: spec} for every agent, "_about" first, in "_order"; what couldn't be read exactly, [] = all of it).
    A folder that can't be listed gives every file's last good copy (or {})."""
    try:
        names = _files(folder)
    except OSError as e:
        kept = [p for p in _last_good if os.path.dirname(p) == folder]
        names, problems = [os.path.basename(p) for p in kept], [f"{os.path.basename(folder)}: {e}"]
    else:
        problems = []
        # a file that read before and is gone now: a checkout or merge rewriting it, for a moment, so its last good
        # copy stands (not exact, so nobody is switched off); still gone after GONE_S, the agent was removed
        now = time.time()
        for p in [p for p in _last_good if os.path.dirname(p) == folder and os.path.basename(p) not in names]:
            since = _gone.setdefault(p, now)
            if now - since < GONE_S:
                names.append(os.path.basename(p))
            else:
                _last_good.pop(p, None)
                _gone.pop(p, None)
        for p in [p for p in _gone if os.path.dirname(p) == folder and os.path.basename(p) in names
                  and os.path.exists(p)]:
            _gone.pop(p, None)
    team, agents = {}, {}
    for name in names:
        found, wrong = _read_one(os.path.join(folder, name))
        if wrong:
            problems.append(wrong)
        if name == TEAM:
            team = found
        else:
            agents.update((k, v) for k, v in found.items() if isinstance(v, dict))
    order = [n for n in team.get("_order", []) if n in agents]
    out = {k: v for k, v in team.items() if k != "_order"}
    out.update((n, agents[n]) for n in order + [n for n in agents if n not in order])
    return out, problems


def remove(name: str, folder: str = FOLDER) -> None:
    """Delete an agent's file on purpose (a rename): it's gone now, not mid-rewrite, so no last good copy stands in."""
    file = path(name, folder)
    os.remove(file)
    _last_good.pop(file, None)
    _gone.pop(file, None)


def write(found: dict, folder: str = FOLDER) -> list[str]:
    """Write a {name: spec} dict (as read() gives it) out as the folder: one file per agent plus _team.json. Only for
    setting one up (the split, the selftest's scratch teams) and for renames (team/standing.py rename)."""
    os.makedirs(folder, exist_ok=True)
    team = {k: v for k, v in found.items() if k.startswith("_")}
    team["_order"] = [k for k in found if not k.startswith("_")]
    written = []
    for name, content in [(TEAM, team)] + [(os.path.basename(path(k)), {k: v}) for k, v in found.items()
                                           if not k.startswith("_")]:
        with open(os.path.join(folder, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(content, ensure_ascii=False, indent=2) + "\n")
        written.append(name)
    return written
