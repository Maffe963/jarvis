"""Approval cards that say what they are (the idea from Oli's Jarvis): every card for the user gives a short line first,
then labelled lines, so it's clear at a glance what's being asked, why, and what happens if nobody answers.

    card(who, what, why, expires)  ->  (short, full)
        short   "Saul wants to: Send an email to Mom…"   (one line, 60 characters at most, for notifications)
        full    Saul needs your OK.
                What: Send an email to Mom (mom@example.com), subject "Dinner", saying: ...
                Why: it's on its job "Check for new emails and draft replies"
                If you don't answer: it lets this go in 3 days and tells Saul.
A labelled password, token or API key is hidden (Details shows the original). Text only: buttons stay where they are (team/telegram_team.py).
"""
import re

SHORT_MAX = 60
WHAT_MAX = 600
WHY_MAX = 140
# only clearly labelled secrets: a card must show what it would really do, so long codes and links stay visible
SECRET = re.compile(r"\b(sk-[A-Za-z0-9_-]{12,}|(?:password|passwd|token|api[_ ]?key)\s*[:=]\s*\S+)", re.I)


def _clean(text: str, limit: int) -> str:
    text = SECRET.sub("[hidden]", " ".join(str(text).split()))
    return text if len(text) <= limit else text[:limit - 1].rsplit(" ", 1)[0] + "…"


def card(who: str, what: str, why: str = "", expires: str = "") -> tuple[str, str]:
    what = _clean(what, WHAT_MAX).rstrip("?") or "do something that needs your OK"
    short = _clean(f"{who} wants to: {what}", SHORT_MAX)
    lines = [f"{who} needs your OK.", f"What: {what}"]
    if why:
        lines.append(f"Why: it's on its job \"{_clean(why, WHY_MAX)}\"")
    if expires:
        lines.append(f"If you don't answer: {expires}")
    return short, "\n".join(lines)
