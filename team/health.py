"""A free daily health check, so silent breakage gets noticed (from Oli's Jarvis).

Once a day (JARVIS_HEALTH_TIME, default 08:45, so it's in the 9:00 digest) it checks, without Claude:
- the Google Calendar, Spotify and Gmail sign-ins (the ones set up in .env) and the ElevenLabs credits;
- free disk space;
- the run ledger (team/ledger.py) for the last day: jobs that failed, jobs that never ran, jobs still going after
  two hours, and how often the team service restarted.
Anything wrong goes to the team's Telegram group through Messenger. A restart storm (more than 3 starts in an hour)
is reported straight away. Ask Jarvis for a health check to run it now.

    .venv/Scripts/python.exe -m team.health      # run it once and print the result
"""
import imaplib
import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta

from team import ledger

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(ROOT, "memory", "team", "health.json")
TOKENS = os.path.join(ROOT, "memory", "tokens")
LOW_DISK_GB = 5
STUCK_S = 2 * 3600
STORM_RESTARTS = 3   # more starts than this in an hour
DAILY_RESTARTS = 6   # more than this in a day is worth a line too
ELEVEN_LOW = 0.15    # warn when less than this share of the ElevenLabs credits is left

_lock = threading.Lock()


def _sign_ins() -> list[str]:
    from tools import oauth

    problems = []
    if os.environ.get("GOOGLE_CLIENT_ID"):
        if not os.path.exists(os.path.join(TOKENS, "google.json")):
            problems.append("Google Calendar isn't connected: run connect.py google.")
        else:
            try:
                from tools import gcal

                now = datetime.now().astimezone()
                gcal._events(now, now + timedelta(hours=1))
            except oauth.NotConnected:
                problems.append("Google Calendar is signed out (Google ends the sign-in after 7 days while the app "
                                "is in Testing mode): run connect.py google.")
            except Exception as e:
                problems.append(f"Google Calendar sign-in problem (connect.py google fixes it): {str(e)[:160]}")
    if os.environ.get("SPOTIFY_CLIENT_ID"):
        if not os.path.exists(os.path.join(TOKENS, "spotify.json")):
            problems.append("Spotify isn't connected: run connect.py spotify.")
        else:
            try:
                from tools import spotify

                spotify._call("GET", "/me")
            except oauth.NotConnected:
                problems.append("Spotify is signed out: run connect.py spotify.")
            except Exception as e:
                problems.append(f"Spotify sign-in problem (connect.py spotify fixes it): {str(e)[:160]}")
    address, password = os.environ.get("GMAIL_ADDRESS", ""), os.environ.get("GMAIL_APP_PASSWORD", "")
    if address and password:
        try:
            with imaplib.IMAP4_SSL("imap.gmail.com", timeout=20) as imap:
                imap.login(address, password)
        except Exception as e:
            problems.append(f"Gmail sign-in failed (the app password may have been revoked): {str(e)[:120]}")
    return problems + eleven_credits()


def eleven_credits() -> list[str]:
    """ElevenLabs credits left. Needs the key's "user read" permission; without it this says nothing."""
    key = os.environ.get("ELEVENLABS_API_KEY", "")
    if not key or key.startswith("your_"):
        return []
    try:
        req = urllib.request.Request("https://api.elevenlabs.io/v1/user/subscription", headers={"xi-api-key": key})
        with urllib.request.urlopen(req, timeout=15) as resp:
            sub = json.load(resp)
        limit, used = int(sub["character_limit"]), int(sub["character_count"])
    except urllib.error.HTTPError as e:
        return [] if e.code in (401, 403) else [f"Couldn't check the ElevenLabs credits (HTTP {e.code})."]
    except Exception as e:
        return [f"Couldn't check the ElevenLabs credits: {str(e)[:100]}"]
    if limit and (limit - used) / limit < ELEVEN_LOW:
        again = sub.get("next_character_count_reset_unix")
        when = f"; they reset on {time.strftime('%a %d %b', time.localtime(again))}" if again else ""
        return [f"ElevenLabs credits are low: {max(0, limit - used):,} of {limit:,} left{when}."]
    return []


def _disk() -> list[str]:
    free = shutil.disk_usage(ROOT).free / 1e9
    return [f"Only {free:.1f} GB free on the drive Jarvis is on."] if free < LOW_DISK_GB else []


def _ledger() -> list[str]:
    events, now, problems = ledger.since(24 * 3600), time.time(), []
    failed = [e for e in events if e["kind"] == "finished" and e.get("outcome") == "failed"]
    for e in failed[-5:]:
        problems.append(f"{e['agent']}'s job \"{e['job']}\" failed: {e.get('error', '')[:160]}")
    if len(failed) > 5:
        problems.append(f"...and {len(failed) - 5} more failed jobs.")
    for e in [e for e in events if e["kind"] == "missed"][-5:]:
        problems.append(f"{e['agent']}'s scheduled job \"{e['job']}\" didn't run: {e.get('why', '')}.")
    open_jobs: dict[str, dict] = {}
    for e in events:
        if e["kind"] == "started":
            open_jobs[e["agent"]] = e
        elif e["kind"] == "finished":
            open_jobs.pop(e["agent"], None)
        elif e["kind"] == "service":
            open_jobs.clear()  # a restart ends whatever was running
    for agent, e in open_jobs.items():
        if now - e["t"] > STUCK_S:
            problems.append(f"{agent} has been on \"{e['job']}\" for {int((now - e['t']) // 3600)} hours.")
    starts = sum(1 for e in events if e["kind"] == "service")
    if starts > DAILY_RESTARTS:
        problems.append(f"The team service restarted {starts} times in the last day (see memory/team/service.log).")
    return problems


def check() -> str:
    """Run every check now. Returns the problems, or that all is well."""
    problems = []
    for part in (_sign_ins, _disk, _ledger):
        try:
            problems += part()
        except Exception as e:
            problems.append(f"The {part.__name__.strip('_')} check itself failed: {e}")
    return "Things that need fixing:\n- " + "\n- ".join(problems) if problems else "All good: nothing needs fixing."


def _report(text: str, urgent: bool = False) -> None:
    from team import messenger

    messenger.report("Health check", text, urgent=urgent)


def _load() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def daily(now: datetime) -> None:
    """Called every 30 s by Messenger; runs the check once a day at JARVIS_HEALTH_TIME."""
    hour, _, minute = os.environ.get("JARVIS_HEALTH_TIME", "08:45").partition(":")
    try:
        due = now.replace(hour=int(hour), minute=int(minute or 0), second=0, microsecond=0)
    except ValueError:
        return
    today = f"{now:%Y-%m-%d}"
    with _lock:
        if now < due or _load().get("last") == today:
            return
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"last": today}, f)
    result = check()
    print(f"[health] {result}")
    if not result.startswith("All good"):
        _report(result)


def _storm() -> None:
    starts = [e for e in ledger.since(3600) if e["kind"] == "service"]
    if len(starts) > STORM_RESTARTS:
        _report(f"The team service has started {len(starts)} times in the last hour, so something keeps stopping it. "
                "memory/team/service.log says why.", urgent=True)


def start() -> None:
    from team import messenger

    messenger.jobs.append(daily)
    timer = threading.Timer(60, _storm)  # once Telegram is up
    timer.daemon = True
    timer.start()


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(os.path.join(ROOT, ".env"))
    print(check())
