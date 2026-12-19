"""Encrypted backups of what can't be got back if the PC's disk dies: the agents' notebooks and everything else the
team keeps (cookbook, spending ledger, trips, job tracker...), the chat history and archive, saved facts, reminders
and lists, sign-in tokens, plus .env and your contacts, projects and code_repos settings files.

Every night at JARVIS_BACKUP_TIME (default 03:30), and a few minutes after Jarvis starts when the last backup is more
than a day old (the PC was off at that time, or the last try failed), it all goes into one zip that's encrypted on
its way to disk (AES-256-GCM, with a key made from JARVIS_BACKUP_PASSWORD by scrypt) and saved as
Jarvis-backup-YYYYMMDD-HHMM.jbk in JARVIS_BACKUP_DIR (default: OneDrive\\Jarvis backups, else Documents\\Jarvis
backups). The newest JARVIS_BACKUP_KEEP (default 14) are kept. Left out: what Jarvis can rebuild or download again
(speech models, the browser profile, coders' worktrees, the search index, video transcripts, logs, screenshots and
copies of files sent to you). Without a password nothing is backed up, and /health and the Setup tab say so.

The password is the only way to open a backup, so keep it in a password manager as well as in .env.

    .venv\\Scripts\\python.exe -X utf8 -m tools.backup now                       # make one now
    .venv\\Scripts\\python.exe -X utf8 -m tools.backup list                      # the backups there are
    .venv\\Scripts\\python.exe -X utf8 -m tools.backup restore <file> [folder]   # unpack one into a new folder

Restoring never touches Jarvis's live files: it unpacks into a new folder (default: restored\\<backup name> in the
Jarvis folder, which OneDrive doesn't sync), and you copy back what you need.
"""
import getpass
import hashlib
import hmac
import json
import os
import platform
import re
import shutil
import sys
import tempfile
import threading
import time
import unicodedata
import zipfile
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(ROOT, "memory", "backup.json")
LOCK_FILE = os.path.join(ROOT, "memory", "backup.lock")
RESTORE_DIR = os.path.join(ROOT, "restored")

MAGIC, VERSION = b"JARVISBK", 1
SALT_LEN, NONCE_LEN, CHECK_LEN, TAG_LEN = 16, 12, 16, 16
HEADER_LEN = len(MAGIC) + 1 + SALT_LEN + NONCE_LEN + CHECK_LEN
CHUNK = 1 << 20
MIN_PASSWORD = 8
MAX_FILE = 300 * 1024 * 1024  # a single file bigger than this is left out (and listed), so a stray video can't bloat it
START_DELAY_S = 300           # after Jarvis starts, before the first catch-up check
NAME = re.compile(r"^Jarvis-backup-(\d{8})-(\d{4})(?:-(\d+))?\.jbk$")

# Under memory/: what Jarvis can rebuild or download again, so it isn't worth the space.
SKIP_DIRS = {"models", "browser-profile", "screenshots", "sent", "__pycache__",
             os.path.join("team", "worktrees"), os.path.join("team", "video_cache")}
SKIP_ENDINGS = (".log", ".lock", ".tmp", ".part", ".py", ".pyc")
SKIP_NAMES = ("backup.json",)  # this file's own state, which changes while the backup runs
EXTRA_FILES = (".env", "contacts.json", "projects.json", "code_repos.json")  # in the Jarvis folder, if they're there

OFF = "Backups are off: set a backup password in the dashboard's Setup tab (Backup password) to turn them on."


class BackupError(Exception):
    """Why a backup or restore didn't work, in words for the user."""


# ---------- settings ----------

def password() -> str:
    value = os.environ.get("JARVIS_BACKUP_PASSWORD", "")
    return "" if not value.strip() or value.strip().startswith("your_") else value


def folder() -> str:
    """Where backups go: JARVIS_BACKUP_DIR, else OneDrive\\Jarvis backups, else Documents\\Jarvis backups."""
    chosen = os.environ.get("JARVIS_BACKUP_DIR", "").strip().strip('"')
    if chosen:
        return os.path.abspath(os.path.expandvars(os.path.expanduser(chosen)))
    onedrive = os.environ.get("OneDrive", "").strip()
    if onedrive and os.path.isdir(onedrive):
        return os.path.join(onedrive, "Jarvis backups")
    return os.path.join(os.path.expanduser("~"), "Documents", "Jarvis backups")


def keep() -> int:
    try:
        return max(1, int(os.environ.get("JARVIS_BACKUP_KEEP", "").strip() or 14))
    except ValueError:
        return 14


def backup_time() -> tuple[int, int]:
    try:
        hour, minute = (int(x) for x in (os.environ.get("JARVIS_BACKUP_TIME", "").strip() or "03:30").split(":"))
        if 0 <= hour < 24 and 0 <= minute < 60:
            return hour, minute
    except ValueError:
        pass
    return 3, 30


# ---------- making one ----------

def _keys(secret: str, salt: bytes) -> tuple[bytes, bytes]:
    """(the AES key, a short check value stored in the file so a wrong password is told apart from a damaged file)."""
    derived = hashlib.scrypt(unicodedata.normalize("NFC", secret).encode("utf-8"), salt=salt, n=2 ** 15, r=8, p=1,
                             maxmem=64 * 1024 * 1024, dklen=64)
    return derived[:32], hmac.new(derived[32:], b"jarvis backup password check", hashlib.sha256).digest()[:CHECK_LEN]


def _size(n: float) -> str:
    for unit in ("bytes", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit != "MB" or n >= 100 else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _inside(path: str, parent: str) -> bool:
    try:
        parent = os.path.abspath(parent) if parent else ""
        return bool(parent) and os.path.commonpath([os.path.abspath(path), parent]) == parent
    except ValueError:  # different drives
        return False


def _left_out(rel: str) -> bool:
    """`rel`: a file's path under memory/."""
    name = os.path.basename(rel)
    return (name.startswith("search.db") or name.endswith(SKIP_ENDINGS) or ".log." in name or name in SKIP_NAMES
            or name.startswith("."))


def _files(root: str, skip_under: str = "") -> tuple[list[tuple[str, str]], list[str]]:
    """[(path on disk, path in the zip)] to back up, and what was left out for being too big."""
    memory = os.path.join(root, "memory")
    found, too_big = [], []
    for here, dirs, names in os.walk(memory):
        rel_here = os.path.relpath(here, memory)
        rel_here = "" if rel_here == "." else rel_here
        dirs[:] = sorted(d for d in dirs if os.path.join(rel_here, d) not in SKIP_DIRS and d != "__pycache__"
                         and not os.path.islink(os.path.join(here, d))
                         and not _inside(os.path.join(here, d), skip_under))
        for name in sorted(names):
            rel, path = os.path.join(rel_here, name), os.path.join(here, name)
            if _left_out(rel) or os.path.islink(path):
                continue
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            arc = "memory/" + rel.replace(os.sep, "/")
            if size > MAX_FILE:
                too_big.append(f"{arc} ({_size(size)})")
                continue
            found.append((path, arc))
    for name in EXTRA_FILES:
        path = os.path.join(root, name)
        if os.path.isfile(path):
            found.append((path, name))
    return found, too_big


class _Sealed:
    """A write-only file that encrypts whatever is written to it on its way to `out`. zipfile writes the archive here,
    so the unencrypted zip never touches the disk."""

    def __init__(self, out, cipher) -> None:
        self.out, self.cipher = out, cipher

    def write(self, data) -> int:
        if data:
            self.out.write(self.cipher.encrypt(data))
        return len(data)

    def flush(self) -> None:
        self.out.flush()


def _new_name(where: str) -> str:
    """Jarvis-backup-YYYYMMDD-HHMM.jbk, or -2, -3... after any made the same minute (so the newest sorts last)."""
    stem = f"Jarvis-backup-{datetime.now():%Y%m%d-%H%M}"
    taken = [int(m.group(3) or 1) for name in os.listdir(where)
             if name.startswith(stem) and (m := NAME.match(name.removesuffix(".part")))]
    n = max(taken, default=0) + 1
    return f"{stem}.jbk" if n == 1 else f"{stem}-{n}.jbk"


def backups(where: str | None = None) -> list[str]:
    """This tool's backups in `where` (default: the backup folder), newest first."""
    where = where or folder()
    try:
        names = os.listdir(where)
    except OSError:
        return []
    found = [((m.group(1), m.group(2), int(m.group(3) or 1)), name) for name in names if (m := NAME.match(name))]
    return [os.path.join(where, name) for _, name in sorted(found, reverse=True)]


def _prune(where: str, how_many: int) -> list[str]:
    """Delete all but the newest `how_many` of this tool's backups there (nothing else), and old leftovers."""
    removed = []
    for path in backups(where)[max(1, how_many):]:
        try:
            os.remove(path)
            removed.append(os.path.basename(path))
        except OSError:
            pass
    for place in (where, os.path.join(tempfile.gettempdir(), "jarvis-backup")):
        try:
            for name in os.listdir(place):
                path = os.path.join(place, name)
                if (name.endswith(".jbk.part") and NAME.match(name[:-5])
                        and time.time() - os.path.getmtime(path) > 86400):
                    os.remove(path)
        except OSError:
            pass
    return removed


def make_backup(secret: str, where: str, root: str = ROOT, how_many: int = 14) -> dict:
    """Make one backup now: {"path", "size", "files", "left_out", "removed"}. Raises BackupError (or OSError)."""
    from Cryptodome.Cipher import AES  # pycryptodomex: comes with yt-dlp, and is in requirements.txt

    if len(secret) < MIN_PASSWORD:
        raise BackupError(f"the backup password is too short: use at least {MIN_PASSWORD} characters")
    os.makedirs(where, exist_ok=True)
    files, left_out = _files(root, skip_under=where)
    if not files:
        raise BackupError("there's nothing to back up yet")
    salt, nonce = os.urandom(SALT_LEN), os.urandom(NONCE_LEN)
    key, check = _keys(secret, salt)
    header = MAGIC + bytes([VERSION]) + salt + nonce + check
    name = _new_name(where)
    staging = os.path.join(tempfile.gettempdir(), "jarvis-backup")  # written here first, so OneDrive only sees it done
    os.makedirs(staging, exist_ok=True)
    part, final = os.path.join(staging, name + ".part"), os.path.join(where, name)
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce, mac_len=TAG_LEN)
    cipher.update(header)  # the header can't be changed without the file failing its check
    count = total = 0
    try:
        with open(part, "wb") as out:
            out.write(header)
            with zipfile.ZipFile(_Sealed(out, cipher), "w", zipfile.ZIP_DEFLATED, compresslevel=6,
                                 strict_timestamps=False) as archive:
                for path, arc in files:
                    try:
                        size = os.path.getsize(path)
                        archive.write(path, arc)
                    except OSError as e:  # gone since the list was made, or locked by another program
                        left_out.append(f"{arc} ({e.strerror or type(e).__name__})")
                        continue
                    count, total = count + 1, total + size
                archive.writestr("BACKUP-INFO.json", json.dumps(
                    {"made": datetime.now().isoformat(timespec="seconds"), "computer": platform.node(),
                     "from": root, "files": count, "bytes": total, "left_out": left_out}, indent=2))
            out.write(cipher.digest())
        shutil.move(part, final + ".part")
        os.replace(final + ".part", final)
    except BaseException:
        for leftover in (part, final + ".part"):
            try:
                os.remove(leftover)
            except OSError:
                pass
        raise
    return {"path": final, "size": os.path.getsize(final), "files": count, "bytes": total, "left_out": left_out,
            "removed": _prune(where, how_many)}


# ---------- restoring ----------

def restore(path: str, into: str | None = None, secret: str | None = None) -> dict:
    """Unpack a backup into a new or empty folder (never over anything): {"folder", "files"}. Raises BackupError."""
    from Cryptodome.Cipher import AES

    if not os.path.isfile(path):
        raise BackupError(f"there's no backup at {path}")
    into = os.path.abspath(into or os.path.join(RESTORE_DIR, os.path.splitext(os.path.basename(path))[0]))
    if os.path.exists(into) and (not os.path.isdir(into) or os.listdir(into)):
        raise BackupError(f"{into} already has something in it, so nothing was restored: pick a new or empty folder")
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        header = f.read(HEADER_LEN)
        if len(header) < HEADER_LEN or not header.startswith(MAGIC):
            raise BackupError("that isn't a Jarvis backup")
        if header[len(MAGIC)] != VERSION:
            raise BackupError("this backup was made by a newer Jarvis: update Jarvis, then restore it")
        start = len(MAGIC) + 1
        salt, nonce = header[start:start + SALT_LEN], header[start + SALT_LEN:start + SALT_LEN + NONCE_LEN]
        key, check = _keys(secret if secret is not None else password(), salt)
        if not hmac.compare_digest(check, header[-CHECK_LEN:]):
            raise BackupError("that password doesn't open this backup")
        body = size - HEADER_LEN - TAG_LEN
        if body < 0:
            raise BackupError("this backup is damaged (it's cut short), so it wasn't opened")
        cipher = AES.new(key, AES.MODE_GCM, nonce=nonce, mac_len=TAG_LEN)
        cipher.update(header)
        made = not os.path.exists(into)
        os.makedirs(into, exist_ok=True)
        temp = os.path.join(into, ".restoring.zip")
        try:
            with open(temp, "wb") as out:
                left = body
                while left:
                    chunk = f.read(min(CHUNK, left))
                    if not chunk:
                        raise BackupError("this backup is damaged (it's cut short), so it wasn't opened")
                    out.write(cipher.decrypt(chunk))
                    left -= len(chunk)
            try:
                cipher.verify(f.read(TAG_LEN))
            except ValueError:
                raise BackupError("this backup is damaged or was changed after it was made (it failed its integrity "
                                  "check), so it wasn't opened") from None
            with zipfile.ZipFile(temp) as archive:
                names = archive.namelist()
                for name in names:
                    parts = name.replace("\\", "/").split("/")
                    if name.startswith(("/", "\\")) or ".." in parts or ":" in parts[0]:
                        raise BackupError(f"this backup has an unsafe path in it ({name}), so it wasn't opened")
                archive.extractall(into)
        except BaseException:
            try:
                os.remove(temp)
            except OSError:
                pass
            if made:
                shutil.rmtree(into, ignore_errors=True)
            else:  # it was empty before, so everything in it now is from this restore
                for name in os.listdir(into):
                    target = os.path.join(into, name)
                    if os.path.isdir(target):
                        shutil.rmtree(target, ignore_errors=True)
                    else:
                        os.remove(target)
            raise
        os.remove(temp)
    return {"folder": into, "files": len([n for n in names if not n.endswith("/")])}


# ---------- the state, and running it for the user ----------

_running = threading.Lock()
_state_lock = threading.Lock()
_started_at = 0.0


def _state() -> dict:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _update(**changes) -> None:
    with _state_lock:
        state = _state()
        state.update(changes)
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
        os.replace(STATE_FILE + ".tmp", STATE_FILE)


def _take_lock() -> bool:
    """One backup at a time, across processes (e.g. `-m tools.backup now` while Jarvis makes the nightly one)."""
    for _ in range(2):
        try:
            handle = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(handle, str(os.getpid()).encode())
            os.close(handle)
            return True
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(LOCK_FILE) < 3 * 3600:
                    return False
                os.remove(LOCK_FILE)  # left behind by a crash
            except OSError:
                return False
        except OSError:
            return False
    return False


def run(why: str = "") -> str:
    """Make a backup now (the nightly one, the catch-up after a start, /backup), recording how it went. Returns what
    happened in a sentence for the user; never raises."""
    secret = password()
    if not secret:
        return OFF
    if not _running.acquire(blocking=False):
        return "A backup is already running."
    try:
        if not _take_lock():
            return "A backup is already running."
        try:
            where = folder()
            _update(last_try=time.time())
            try:
                made = make_backup(secret, where, how_many=keep())
            except BackupError as e:
                error = str(e)
            except ImportError:
                error = ("the encryption library isn't installed: on the PC run "
                         ".venv\\Scripts\\python.exe -m pip install pycryptodomex")
            except OSError as e:
                error = f"couldn't write to {where} ({e.strerror or e})"
            except Exception as e:
                error = f"{type(e).__name__}: {e}"
            else:
                _update(last_ok=time.time(), last_path=made["path"], last_size=made["size"], last_files=made["files"],
                        last_left_out=made["left_out"][:20], last_error="", last_error_at=0)
                print(f"[backup] {why or 'backup'}: {made['files']} files, {_size(made['size'])} -> {made['path']}")
                note = f" Left out (too big or locked): {', '.join(made['left_out'][:5])}." if made["left_out"] else ""
                return (f"💾 Backed up {made['files']:,} files ({_size(made['size'])}, encrypted) to {made['path']}. "
                        f"Keeping the newest {keep()}.{note}")
            _update(last_error=error, last_error_at=time.time())
            print(f"[backup] {why or 'backup'} failed: {error}")
            return f"⚠️ The backup didn't work: {error}."
        finally:
            try:
                os.remove(LOCK_FILE)
            except OSError:
                pass
    finally:
        _running.release()


def _when(stamp: float) -> str:
    then, now = datetime.fromtimestamp(stamp), datetime.now()
    clock = then.strftime("%I:%M %p").lstrip("0")
    if then.date() == now.date():
        return f"today {clock}"
    if then.date() == (now - timedelta(days=1)).date():
        return f"yesterday {clock}"
    return f"{then:%b} {then.day}, {clock}"


def _next() -> str:
    hour, minute = backup_time()
    now = datetime.now()
    due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    clock = due.strftime("%I:%M %p").lstrip("0")
    return f"today {clock}" if due > now and _state().get("night") != now.date().isoformat() else f"tomorrow {clock}"


def status() -> dict:
    """For the System tab, /health and the Setup tab: {"on", "headline", "detail", "last_ok", "error", "folder"}."""
    state = _state()
    on = bool(password())
    last_ok = state.get("last_ok") or 0
    error = state.get("last_error", "") if (state.get("last_error_at") or 0) > last_ok else ""
    where = os.path.dirname(state.get("last_path") or "") or folder()
    if not on:
        headline, detail = "Backups are off", "Set a backup password in the Setup tab to turn backups on."
    elif last_ok:
        headline = f"Last backup: {_when(last_ok)}, {_size(state.get('last_size') or 0)} → {where}"
        detail = f"Next: {_next()}" + (f" · the last try didn't work: {error}" if error else "")
    elif error:
        headline, detail = "No backup has worked yet", f"The last try didn't work: {error}"
    else:
        headline = "No backup yet"
        detail = f"The first one runs within a few minutes, then every night at {_next().split(' ', 1)[1]}."
    return {"on": on, "headline": headline, "detail": detail, "last_ok": last_ok, "error": error, "folder": where,
            "stale": bool(on and last_ok and time.time() - last_ok > 3 * 86400
                          and (not _started_at or time.time() - _started_at > 3600))}


def summary() -> str:
    s = status()
    return f"{s['headline']}. {s['detail']}"


# ---------- every night ----------

def _tick(now: datetime) -> None:
    """Once a minute: tonight's backup when it's due, or a catch-up when the last one is more than a day old."""
    if not password():
        return
    state = _state()
    hour, minute = backup_time()
    due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    since_ok = time.time() - (state.get("last_ok") or 0)
    since_try = time.time() - (state.get("last_try") or 0)
    if now >= due and state.get("night") != now.date().isoformat():
        _update(night=now.date().isoformat())
        if since_ok > 12 * 3600:
            run("nightly backup")
    elif since_ok > 24 * 3600 and since_try > 3600:  # missed while the PC was off, or the last try didn't work
        run("catch-up backup")


def start() -> None:
    """In the Jarvis process only (main.py): back up every night, and catch up a few minutes after starting."""
    global _started_at
    if _started_at:
        return
    _started_at = time.time()

    def loop():
        time.sleep(START_DELAY_S)
        while True:
            try:
                _tick(datetime.now())
            except Exception as e:
                print(f"[backup] {e}")
            time.sleep(60)

    threading.Thread(target=loop, daemon=True, name="backup").start()


# ---------- from the command line ----------

def _ask_password(prompt: str = "Backup password: ") -> str:
    return getpass.getpass(prompt)


def main(argv: list[str]) -> int:
    try:
        from dotenv import load_dotenv

        load_dotenv(os.path.join(ROOT, ".env"))
    except ImportError:
        pass
    what = argv[0] if argv else ""
    if what == "now":
        print(run("backup from the command line"))
        return 0
    if what == "list":
        found = backups()
        print(f"{len(found)} backup(s) in {folder()}" + (":" if found else "."))
        for path in found:
            print(f"  {os.path.basename(path)}  {_size(os.path.getsize(path))}")
        print(summary())
        return 0
    if what == "restore" and len(argv) >= 2:
        secret = password() or _ask_password()
        try:
            try:
                done = restore(argv[1], argv[2] if len(argv) > 2 else None, secret)
            except BackupError as e:
                if "password" not in str(e) or not password():
                    raise
                done = restore(argv[1], argv[2] if len(argv) > 2 else None, _ask_password(
                    "The password in .env doesn't open it. Backup password: "))
        except BackupError as e:
            print(f"Not restored: {e}.")
            return 1
        print(f"Restored {done['files']:,} files into {done['folder']}.\nNothing of Jarvis's was changed: with Jarvis "
              "off, copy back what you need from there (e.g. the memory folder and .env).")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
