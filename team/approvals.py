"""Yes/no questions from agents (or dashboard commands) that need the user: shown on the dashboard and, if phone
control is on, sent to the phone too. Whichever is answered first counts; no answer in time means no.

In the team service the team's Telegram bot puts agents' questions in their own topic instead (phone_prompts off),
and agents park theirs (request(), below) rather than wait."""
import hashlib
import json
import os
import threading
import time
import uuid

from team import events

TIMEOUT_S = 600
# A task agent (one job, then it's done) waits this long for the answer, so an approval lands in the same run: parked
# cards are only for standing agents, who are still there when the answer comes. Under the agents' 2-hour turn limit.
TASK_WAIT_S = float(os.environ.get("JARVIS_APPROVAL_WAIT_S", "5400"))


def _minutes(seconds: float) -> str:
    m = round(seconds / 60)
    return f"{m // 60} hour{'s' if m // 60 != 1 else ''}" if m >= 60 and m % 60 == 0 else f"{m} minutes"
_pending: dict[str, dict] = {}
_lock = threading.Lock()
phone_prompts = True  # also ask through Jarvis's phone bot


def ask(question: str, who: str = "jarvis", agent: str = "", timeout: float = TIMEOUT_S) -> bool:
    approval_id = uuid.uuid4().hex[:8]
    done, answer = threading.Event(), []
    with _lock:
        _pending[approval_id] = {"question": question, "who": who, "done": done, "answer": answer}
    events.emit("approval", approval=approval_id, who=who, question=question, agent=agent, why=_why(agent),
                wait=f"{who} waits {_minutes(timeout)}, then counts it as a no.")
    phone = _phone() if phone_prompts else None
    if phone:
        threading.Thread(target=lambda: decide(approval_id, phone._ask(f"({who}) {question}")), daemon=True).start()
    done.wait(timeout)
    decide(approval_id, False)  # no-op if already answered; otherwise a timeout counts as no
    return bool(answer and answer[0])


# ---------- parked approvals (from Oli's Jarvis) ----------
# Agents don't sit waiting on a yes/no any more (that timed out after 10 minutes and counted as no). The action is
# parked with an Approve / Skip / Details card in the agent's Telegram topic, the agent carries on with anything else,
# and when you tap, the agent is told: approved means "do that exact action again and it goes through" (single use,
# tied to the exact tool call), skipped means drop it. Nobody answering in 3 days lets it go, never silently "no".
# Without the team's Telegram group, agents still use ask() (on the dashboard).

current = threading.local()  # the tool call being confirmed on this thread (set by tools/registry.run_tool)
STATE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "memory", "team",
                          "approvals.json")
EXPIRE_S = 3 * 24 * 3600
DECLINED_S = 7 * 24 * 3600
KEEP_S = 30 * 24 * 3600
PARKED = ("Parked: this needs the user's OK, so they've been sent a card (approval {id}). Don't wait for it and don't "
          "ask again: carry on with anything else. If they tap Approve you'll get a message; then do this exact action "
          "again and it goes through. If they tap Skip, drop it.")


def _load() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"items": []}


def _save(state: dict) -> None:
    now = time.time()
    state["items"] = [i for i in state["items"] if i["status"] == "waiting" or now - i["created"] < KEEP_S]
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, STATE_FILE)


def _key(question: str, who: str) -> str:  # who = the agent's id when known, so a rename keeps its approvals
    action = getattr(current, "key", "") or question
    return hashlib.sha1(f"{who}|{action}".encode("utf-8", "replace")).hexdigest()


def request(question: str, who: str, agent_id: str = "") -> bool | str:
    """For agents: True if the user already said yes to exactly this; otherwise park it with a card and return the
    note the agent sees instead (a string, which tools/registry.run_tool hands back as the tool's result)."""
    from team import agents, messenger

    asker = agents.find(agent_id) if agent_id else None
    if asker is not None and asker.kind != "standing":
        # a task agent ends when its job does, so a parked card's answer would find nobody: it waits for the answer
        return ask(question, who, agent_id, timeout=TASK_WAIT_S)
    if messenger.post is None:  # no team group to put a card in: ask on the dashboard as before
        return ask(question, who, agent_id)
    key, now = _key(question, agent_id or who), time.time()
    with _lock:
        state = _load()
        mine = [i for i in state["items"] if i["key"] == key]
        last = mine[-1] if mine else None
        if last and last["status"] == "approved":
            last["status"] = "used"
            _save(state)
            return True
        if last and last["status"] == "waiting" and now - last["created"] < EXPIRE_S:
            return f"Still waiting for the user's OK on this (approval {last['id']}). Carry on with anything else."
        if last and last["status"] == "declined" and now - last.get("decided", 0) < DECLINED_S:
            return "The user said no (Skip) to exactly this recently. Don't do it, and don't ask again unless they bring it up."
        approval_id = "p" + uuid.uuid4().hex[:10]  # random: a card from before a lost file can never match a new one
        state["items"].append({"id": approval_id, "key": key, "who": who, "agent_id": agent_id,
                               "question": question[:4000], "status": "waiting", "created": now, "why": _why(agent_id)})
        _save(state)
    events.emit("approval", approval=approval_id, who=who, question=question, agent=agent_id, parked=True,
                why=_why(agent_id))
    return PARKED.format(id=approval_id)


def _why(agent_id: str) -> str:
    """What the agent asking is working on: a standing agent's current job, else a task agent's task."""
    from team import agents

    agent = agents.find(agent_id) if agent_id else None
    if agent is None:
        return ""
    return getattr(agent, "job", "") if agent.kind == "standing" else agent.task


def details(approval_id: str) -> str:
    with _lock:  # never read while _save replaces the file (Windows refuses the replace then)
        item = next((i for i in _load()["items"] if i["id"] == approval_id), None)
    return f"{item['who']} ({item['status']}):\n{item['question']}" if item else "That approval is gone."


def _decide_parked(approval_id: str, yes: bool) -> bool:
    from team import agents

    with _lock:
        state = _load()
        item = next((i for i in state["items"] if i["id"] == approval_id and i["status"] == "waiting"), None)
        if item is None:
            return False
        item["status"], item["decided"] = ("approved" if yes else "declined"), time.time()
        _save(state)
    note = (f"The user approved: {item['question'][:300]}\nDo that exact action again now; it'll go through without "
            "asking." if yes else f"The user skipped: {item['question'][:300]}\nDrop it.")
    told = agents.deliver("user", item["agent_id"] or item["who"], note, via="telegram")
    gone = told.startswith("No active teammate")   # it finished or was stopped before the answer came
    events.emit("approval_done", approval=approval_id, who=item["who"], approved=bool(yes), gone=gone)
    if gone and yes:
        from team import messenger

        messenger.report("Approvals", f"{item['who']} had already stopped, so your OK for this didn't run anything: "
                         f"{' '.join(item['question'].split())[:160]} Ask again if you still want it done.", urgent=True)
    return True


def expire_old() -> None:
    """Parked approvals nobody answered in 3 days: tell the agent and let them go (never silently 'no')."""
    from team import agents

    now, expired = time.time(), []
    with _lock:
        state = _load()
        for item in state["items"]:
            if item["status"] == "waiting" and now - item["created"] > EXPIRE_S:
                item["status"], item["decided"] = "expired", now
                expired.append(item)
        if expired:
            _save(state)
    for item in expired:
        events.emit("approval_done", approval=item["id"], who=item["who"], approved=False, expired=True)
        agents.deliver("user", item["agent_id"] or item["who"], f"No answer from the user in 3 days on: "
                       f"{item['question'][:200]}\nIf it still matters, mention it once in your next report.",
                       via="telegram")


def decide(approval_id: str, yes: bool) -> bool:
    if str(approval_id).startswith("p"):
        return _decide_parked(approval_id, yes)
    with _lock:
        item = _pending.pop(approval_id, None)
    if item is None:
        return False
    item["answer"].append(bool(yes))
    item["done"].set()
    events.emit("approval_done", approval=approval_id, who=item["who"], approved=bool(yes))
    return True


def rename(old: str, new: str) -> None:
    """An agent was renamed: its waiting cards show the new name (they're matched by its id, which stays)."""
    with _lock:
        state = _load()
        changed = [i for i in state["items"] if i["who"] == old]
        for item in changed:
            item["who"] = new
        if changed:
            _save(state)


def pending() -> list[dict]:
    with _lock:
        waiting = [{"approval": k, "who": v["who"], "question": v["question"]} for k, v in _pending.items()]
        waiting += [{"approval": i["id"], "who": i["who"], "question": i["question"]}
                    for i in _load()["items"] if i["status"] == "waiting"]
    return waiting


def _phone():
    try:
        import telegram_bot

        bot = telegram_bot.active
        return bot if bot is not None and bot.chat_id is not None else None
    except Exception:
        return None
