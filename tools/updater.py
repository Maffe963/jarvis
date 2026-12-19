"""Jarvis updates itself from GitHub ("update yourself", /update on Telegram or in the dashboard), then restarts.

If the code on this PC has changes of its own (edited files, or commits that aren't on GitHub), they're saved first
to a new pc-work-<date> branch, pushed to GitHub when possible, and the update goes ahead: nothing is lost, and the
saved branch can be merged later. A half-finished merge, or a copy that isn't on a branch, still stops the update.
"""
import os
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYTHON = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
PYTHONW = os.path.join(ROOT, ".venv", "Scripts", "pythonw.exe")


# Run in a separate process: waits for Jarvis (argv[1] = its PID) to exit, then starts argv[2:]. The new Jarvis
# messages the phone when it's back (JARVIS_RESTART_NOTE); if it quits within a minute instead, this says so.
RESTART_SCRIPT = (
    "import ctypes, json, os, subprocess, sys, time, urllib.request\n"
    "pid = int(sys.argv[1])\n"
    "handle = ctypes.windll.kernel32.OpenProcess(0x00100000, False, pid)\n"
    "if handle:\n"
    "    ctypes.windll.kernel32.WaitForSingleObject(handle, 60000)\n"
    "time.sleep(1)\n"
    "proc = subprocess.Popen(sys.argv[2:])\n"
    "time.sleep(60)\n"
    "token, chat = os.environ.get('TELEGRAM_BOT_TOKEN', ''), os.environ.get('TELEGRAM_ALLOWED_USER_ID', '')\n"
    "if proc.poll() is not None and token and chat.isdigit():\n"
    "    text = \"⚠️ Jarvis didn't come back after restarting. Check memory/jarvis.log on the PC, or send /on.\"\n"
    "    req = urllib.request.Request(f'https://api.telegram.org/bot{token}/sendMessage',\n"
    "                                 data=json.dumps({'chat_id': int(chat), 'text': text}).encode(),\n"
    "                                 headers={'Content-Type': 'application/json'})\n"
    "    try:\n"
    "        urllib.request.urlopen(req, timeout=20)\n"
    "    except Exception:\n"
    "        pass\n"
)


def _git(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    git = shutil.which("git")
    if not git:
        raise RuntimeError("git isn't installed or isn't on PATH.")
    return subprocess.run([git, *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout,
                          creationflags=subprocess.CREATE_NO_WINDOW)


def _branch() -> str:
    return _git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def _in_progress() -> bool:
    """A merge, rebase or cherry-pick left half-done on this PC."""
    for marker in ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD"):
        path = _git("rev-parse", "--git-path", marker).stdout.strip()
        if path and os.path.exists(os.path.join(ROOT, path)):
            return True
    return False


def _pending() -> tuple[list[str], str | None, str]:
    """(new commits on GitHub, a reason updating isn't possible, what this PC has of its own that an update would
    first save to a branch: '' when nothing)."""
    fetch = _git("fetch", "--quiet", "origin")
    if fetch.returncode != 0:
        return [], f"Couldn't reach GitHub: {fetch.stderr.strip()[:200]}", ""
    branch = _branch()
    if branch in ("", "HEAD"):
        return [], "The code on this PC isn't on a branch (detached HEAD), so I won't update it.", ""
    if _git("rev-parse", "--verify", "--quiet", f"origin/{branch}").returncode != 0:
        return [], f"GitHub has no '{branch}' branch to update from.", ""
    new = _git("log", "--format=%s", f"HEAD..origin/{branch}").stdout.splitlines()
    if _in_progress():
        return new, "A merge or rebase is half-finished on this PC; finish or abort it first.", ""
    edited = [line for line in _git("status", "--porcelain", "--untracked-files=no").stdout.splitlines() if line.strip()]
    ahead = int(_git("rev-list", "--count", f"origin/{branch}..HEAD").stdout.strip() or 0)
    local = ", ".join(part for part in (f"{len(edited)} changed file(s)" if edited else "",
                                        f"{ahead} commit(s) that aren't on GitHub" if ahead else "") if part)
    return new, None, local


def _park_local_changes(branch: str) -> str:
    """Save what this PC has of its own (edited tracked files, local commits, and new files an update would
    overwrite) on a new pc-work-<date> branch, push it to GitHub if possible, and leave `branch` checked out and clean
    at its last commit, ready to update. Returns a note for the user. Raises UpdateProblem with nothing changed if the
    changes couldn't be saved."""
    saved = f"pc-work-{time.strftime('%Y%m%d-%H%M%S')}"
    if _git("switch", "-c", saved).returncode != 0:   # the working copy's changes come along
        raise UpdateProblem("Couldn't save this PC's changes to a branch, so nothing was updated.")
    incoming = set(_git("ls-tree", "-r", "--name-only", f"origin/{branch}").stdout.splitlines())
    in_the_way = [p for p in _git("ls-files", "--others", "--exclude-standard").stdout.splitlines() if p in incoming]
    _git("add", "-u")   # only files git already tracks: never ignored ones like .env or memory/
    if in_the_way:
        _git("add", "--", *in_the_way)
    if _git("diff", "--cached", "--quiet").returncode != 0:
        who = [] if _git("config", "user.email").stdout.strip() else ["-c", "user.name=Jarvis",
                                                                      "-c", "user.email=jarvis@localhost"]
        commit = _git(*who, "commit", "--no-verify", "-q", "-m",
                      "Changes made on the PC (saved by Jarvis before updating)")
        if commit.returncode != 0:
            _git("reset", "-q")   # unstage, keep the edits
            _git("switch", branch)
            _git("branch", "-D", saved)
            raise UpdateProblem(f"Couldn't save this PC's changes, so nothing was updated: {commit.stderr.strip()[:200]}")
    push = _git("push", "-q", "-u", "origin", saved, timeout=120)
    if _git("switch", "-q", branch).returncode != 0:
        raise UpdateProblem(f"Saved this PC's changes on the branch {saved}, but couldn't switch back to {branch}; "
                            "nothing was updated.")
    if push.returncode == 0:
        return f"Your changes on this PC were saved to the branch {saved} on GitHub, so nothing was lost (ask me to merge them)."
    return (f"Your changes on this PC were saved to the branch {saved} on this PC (pushing it to GitHub failed: "
            f"{push.stderr.strip()[:150]}).")


def status() -> dict:
    """For the dashboard's Updates card: what's new on GitHub, what this PC has of its own, or why it can't update."""
    try:
        new, problem, local = _pending()
    except Exception as e:
        return {"new": [], "count": 0, "problem": f"Couldn't check: {e}", "local": "", "checked": time.time()}
    return {"new": new[:15], "count": len(new), "problem": problem or "", "local": local, "checked": time.time()}


def check_for_updates() -> str:
    try:
        new, problem, local = _pending()
    except Exception as e:
        return f"Couldn't check for updates: {e}"
    if not new:
        return "Jarvis is up to date." + (f" (Note: {problem})" if problem and "reach" not in problem else "")
    listing = "\n".join(f"- {line}" for line in new[:15]) + (f"\n...and {len(new) - 15} more" if len(new) > 15 else "")
    if problem:
        return f"{len(new)} update(s) available:\n{listing}\nBut: {problem}"
    return (f"{len(new)} update(s) available:\n{listing}"
            + (f"\nThis PC has changes of its own ({local}); they'll be saved to a branch on GitHub first." if local else "")
            + "\nSay 'update yourself' or send /update to install them.")


class UpdateProblem(RuntimeError):
    """Why an update can't be installed right now (GitHub unreachable, local changes, ...); nothing was changed."""

    def __init__(self, message: str, retry: bool = False) -> None:
        super().__init__(message)
        self.retry = retry  # worth trying again later by itself (e.g. GitHub was unreachable)


def pull() -> tuple[list[str], str]:
    """Install what's new on GitHub without restarting: (the new commits' subjects, a note about packages and any
    saved local changes). Raises UpdateProblem when it can't, leaving everything as it was."""
    new, problem, local = _pending()
    if problem:
        raise UpdateProblem(problem, retry=problem.startswith("Couldn't reach"))
    if not new:
        return [], ""
    branch = _branch()
    before = _git("rev-parse", "HEAD").stdout.strip()
    parked = _park_local_changes(branch) if local else ""
    if parked:   # this PC's own changes are safe on their branch: take GitHub's version exactly
        result = _git("reset", "-q", "--hard", f"origin/{branch}")
    else:
        result = _git("pull", "--ff-only", "--quiet", timeout=120)
    if result.returncode != 0:
        raise UpdateProblem(f"The update failed, nothing changed: {result.stderr.strip()[:300]}"
                            + (f" {parked}" if parked else ""), retry=True)
    changed = _git("diff", "--name-only", before, "HEAD").stdout.split()
    note = ""
    if "requirements.txt" in changed:
        try:
            pip = subprocess.run([PYTHON, "-m", "pip", "install", "-q", "-r", "requirements.txt"], cwd=ROOT,
                                 capture_output=True, text=True, timeout=900, creationflags=subprocess.CREATE_NO_WINDOW)
            note = " New packages installed." if pip.returncode == 0 else f" (Installing new packages failed: {pip.stderr[-200:]})"
        except (OSError, subprocess.TimeoutExpired) as e:  # the code is updated either way
            note = f" (Installing new packages failed: {e})"
    return new, note + (f" {parked}" if parked else "")


def install() -> tuple[str, str | None]:
    """Update without restarting yet: (the reply, the note the restarted Jarvis sends; None when there's nothing to
    restart for). /update on Telegram and in the dashboard sends the reply first, then restarts."""
    try:
        new, note = pull()
    except UpdateProblem as e:
        return str(e), None
    except Exception as e:
        return f"Couldn't update: {e}", None
    if not new:
        return "Already up to date; nothing to install.", None
    changes = "\n".join(f"• {subject}" for subject in new[:10]) + (f"\n• and {len(new) - 10} more" if len(new) > 10 else "")
    return (f"Installed {len(new)} update(s):\n{changes}\n{note.strip()}\nRestarting now; I'll be back in a few seconds.".replace("\n\n", "\n"),
            f"✅ Updated and back online. Installed {len(new)} update(s):\n{changes}{note}")


def update_jarvis() -> str:
    reply, back = install()
    if back:
        _restart_after_reply(back)
    return reply


def _restart_after_reply(note: str = "✅ Restarted and back online.") -> None:
    """Start a fresh Jarvis once this one has exited (a new copy can't start while this one runs). The new one sends
    `note` to the phone once it's up."""
    os.environ["JARVIS_RESTART_NOTE"] = note  # the restart helper, and so the new Jarvis, inherit it
    tray = "--tray" in sys.argv
    script = "keepalive.py" if tray else "main.py"  # in the tray, come back under keepalive (restarts after a crash)
    args = [PYTHONW if tray else PYTHON, os.path.join(ROOT, script), *sys.argv[1:]]
    subprocess.Popen([PYTHONW, "-c", RESTART_SCRIPT, str(os.getpid()), *args], cwd=ROOT,
                     creationflags=subprocess.DETACHED_PROCESS)
    from tools import system

    system.quit_requested.set()  # main.py exits after this reply is spoken / sent


def confirmation(name: str, inputs: dict) -> str | None:
    if name == "update_jarvis":
        return "Update Jarvis from GitHub and restart?"
    return None


TOOLS = [
    {
        "name": "check_for_updates",
        "description": "See whether there's a newer version of Jarvis's own code on GitHub, and what changed.",
        "input_schema": {"type": "object", "properties": {}, "required": []}
    },
    {
        "name": "update_jarvis",
        "description": "Install the newest version of Jarvis from GitHub and restart (the user confirms first). "
                       "Use when they say 'update yourself'. Check for updates first if unsure.",
        "input_schema": {"type": "object", "properties": {}, "required": []}
    },
]

TOOL_MAP = {"check_for_updates": check_for_updates, "update_jarvis": update_jarvis}
