"""Quick offline checks of the parts that are easy to break, so an edit can't quietly break them (idea from Oli's Jarvis).

    .venv/Scripts/python.exe -X utf8 selftest.py      # ~15 s; plays only silence, changes nothing of yours

Run it after editing Jarvis and before restarting it. Each check prints PASS or FAIL; the exit code is the number
of failures. State files go to a temp folder; nothing is sent anywhere, and no Claude, Telegram or account is used
(Smart Turn and the speech model are skipped if they aren't downloaded yet).
"""
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="jarvis-selftest-")
failures: list[str] = []


def check(name: str, ok) -> None:
    print(("PASS " if ok else "FAIL ") + name, flush=True)
    if not ok:
        failures.append(name)


# Sections to leave out, e.g. JARVIS_SELFTEST_SKIP=speaker on a machine with no sound card (the Windows test machine
# GitHub runs this on for every pull request).
SKIP = {s.strip().lower() for s in os.environ.get("JARVIS_SELFTEST_SKIP", "").split(",") if s.strip()}


def section(name: str, run) -> None:
    print(f"\n== {name}")
    if any(name.lower().startswith(s) for s in SKIP):
        print(f"skip {name} (JARVIS_SELFTEST_SKIP)")
        return
    try:
        run()
    except Exception as e:
        import traceback

        traceback.print_exc()
        check(f"{name} ran without crashing ({e})", False)


def imports() -> None:
    import importlib
    import pkgutil

    import main  # noqa: F401
    import team_service  # noqa: F401
    import tray  # noqa: F401
    from tools import registry

    # every module, including the ones only loaded later (team/telegram_team.py once broke the team service at start)
    broken = []
    for folder in ("team", "tools", "voice", "memory", "dashboard"):
        for found in pkgutil.iter_modules([os.path.join(ROOT, folder)]):
            try:
                importlib.import_module(f"{folder}.{found.name}")
            except Exception as e:
                broken.append(f"{folder}/{found.name}.py: {type(e).__name__}: {e}")
    for name in ("brain", "keepalive", "orb", "launcher", "telegram_bot", "startup"):   # mcp_server needs its session's env
        try:
            importlib.import_module(name)
        except Exception as e:
            broken.append(f"{name}.py: {type(e).__name__}: {e}")
    if broken:
        print("\n".join(broken))
    names = [t["name"] for t in registry.TOOLS]
    check("every module imports", not broken)
    check("every tool has a handler", not [n for n in names if n not in registry.TOOL_MAP])
    check("no tool is listed twice", len(names) == len(set(names)))
    with open(os.path.join(ROOT, "changes.json"), encoding="utf-8") as f:
        check("changes.json is valid", "done" in json.load(f))


def speaker() -> None:
    import numpy as np

    from voice import tts

    clean = 0
    for _ in range(30):  # the barge-in race that used to crash Jarvis: stop() from another thread mid-clip
        tts._interrupted.clear()
        t = threading.Thread(target=tts._play, args=(np.zeros((16000, 1), dtype=np.int16), 16000, tts._interrupted))
        t.start()
        time.sleep(random.uniform(0, 0.12))
        tts.stop()
        t.join(3)
        clean += not t.is_alive()
    check("stopping mid-sentence from another thread, 30 times", clean == 30 and not tts._clips)
    tts._interrupted.clear()
    began = time.monotonic()
    tts._play(np.zeros((8000, 1), dtype=np.int16), 16000)
    check("a 0.5 s clip plays in under 0.75 s (no gap between sentences)", time.monotonic() - began < 0.75)
    tts._eleven_down_until, tts.eleven_problem = 0.0, ""
    said = []
    from tools import system

    system.set_announcer(said.append)
    tts._eleven_failed(Exception("{'detail': {'code': 'quota_exceeded', 'message': 'This request exceeds your quota'}}"))
    time.sleep(0.2)
    check("out of ElevenLabs credits: skipped 15 min, said once",
          tts._eleven_down_until > time.time() + 800 and len(said) == 1)
    tts._eleven_down_until, tts.eleven_problem = 0.0, ""


def keepalive() -> None:
    folder = os.path.join(TMP, "keepalive")
    os.makedirs(os.path.join(folder, "memory"))
    shutil.copy(os.path.join(ROOT, "keepalive.py"), folder)
    with open(os.path.join(folder, "main.py"), "w") as f:  # crashes twice, then exits normally
        f.write("import os\nf = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'n')\n"
                "n = int(open(f).read()) if os.path.exists(f) else 0\nopen(f, 'w').write(str(n + 1))\n"
                "os._exit(3 if n < 2 else 0)\n")
    code = subprocess.call([sys.executable, os.path.join(folder, "keepalive.py"), "--tray"], timeout=40)
    with open(os.path.join(folder, "n")) as f:
        runs = int(f.read())
    check("keepalive restarts after a crash and stops on a normal exit", code == 0 and runs == 3)


def listening() -> None:
    import numpy as np

    from voice import mic, stt, turn

    real = mic.read
    blocks = iter([np.full(1280, 0.05, np.float32)] * 13 + [np.zeros(1280, np.float32)] * 80)
    mic.read = lambda timeout=None: next(blocks)
    seen = []
    watcher = threading.Thread(target=lambda: [seen.append(stt.listening.is_set()) or time.sleep(0.01) for _ in range(5)])
    try:
        watcher.start()
        audio = stt.record_until_silence()
    finally:
        mic.read = real
        watcher.join()
    check("a request is recorded up to the pause", 1.0 <= len(audio) / 16000 <= 3.5)
    check("the orb sees 'listening' while recording, and not after", any(seen) and not stt.listening.is_set())
    if os.path.exists(turn.MODEL_PATH):
        check("Smart Turn answers in under 0.5 s",
              (lambda t: (turn.probability(np.zeros(16000, np.float32)), time.monotonic() - t)[1] < 0.5)(time.monotonic()))
    else:
        print("skip Smart Turn (not downloaded yet; Jarvis gets it on first start)")


def messenger_and_approvals() -> None:
    from team import agents, approvals, events, messenger
    from tools import attention, registry

    messenger.STATE_FILE = os.path.join(TMP, "messenger.json")
    approvals.STATE_FILE = os.path.join(TMP, "approvals.json")
    attention.STATE_FILE = os.path.join(TMP, "attention.json")
    os.environ["JARVIS_QUIET_HOURS"] = ""
    posted = []
    messenger.post = lambda text, thread, quiet: posted.append((text, quiet))
    check("an answer to you buzzes now", messenger.notify_now("Chef", "Here's dinner", answer=True))
    check("a scheduled report waits for the digest", not messenger.notify_now("Trade Analyst", "Recap: 3 trades today"))
    check("the same report again is left out", not messenger.notify_now("Trade Analyst", "Recap: 5 trades today"))
    check("the digest is one loud message", "Trade Analyst" in messenger.digest() and posted[-1][1] is False)
    check("urgent things are never dropped as repeats",
          messenger.notify_now("X", "Delete report_2.txt?", urgent=True)
          and messenger.notify_now("X", "Delete report_3.txt?", urgent=True))
    os.environ["JARVIS_QUIET_HOURS"] = "00:00-23:59"
    check("quiet hours hold even urgent things", not messenger.notify_now("Job Hunter", "[urgent] closes tonight"))
    os.environ["JARVIS_QUIET_HOURS"] = ""

    emit, deliver = events.emit, agents.deliver
    seen, told = [], []
    events.emit = lambda kind, **d: seen.append(d) or {}
    agents.deliver = lambda sender, to, text, via="": told.append(to) or "ok"
    try:
        approvals.current.key = 'send_email:{"to": "a@b.c"}'
        check("an agent's risky action is parked with a card",
              "Parked" in str(approvals.request("Send it?", "Ghostwriter", "g1")) and seen[-1].get("parked"))
        check("Approve tells the agent", approvals.decide(seen[-1]["approval"], True) and told == ["g1"])
        check("the approved action then goes through, once",
              approvals.request("Send it?", "Ghostwriter", "g1") is True
              and "Parked" in str(approvals.request("Send it?", "Ghostwriter", "g1")))
        old = seen[-1]["approval"]
        os.remove(approvals.STATE_FILE)  # lost or unreadable: an old card must not match the next approval
        approvals.current.key = 'delete_file:{"path": "x"}'
        approvals.request("Delete it?", "Ghostwriter", "g1")
        check("an old card can't approve a different action", seen[-1]["approval"] != old
              and not approvals.decide(old, True))
        approvals.current.key = ""
        # a task agent (one job, then done) waits for the answer: a parked card would be answered after it had gone
        find, ask = agents.find, approvals.ask
        agents.find = lambda who: type("TaskAgent", (), {"kind": "agent", "task": "Redesign the app"})() if who == "t1" else None
        approvals.ask = lambda q, who, agent, timeout=0: ("waited", timeout)
        try:
            check("a task agent waits for your answer instead of a parked card",
                  approvals.request("Overwrite review.py?", "UI Rebuilder", "t1") == ("waited", approvals.TASK_WAIT_S))
        finally:
            agents.find, approvals.ask = find, ask
        reports = []
        report, messenger.report = messenger.report, lambda who, text, urgent=False: reports.append(text)
        deliver_ok, agents.deliver = agents.deliver, lambda s, to, text, via="": "No active teammate called 'g9'."
        try:
            approvals.current.key = 'write_file:{"path": "y"}'
            approvals.request("Overwrite y?", "Gone", "g9")
            approvals.decide(seen[-1]["approval"], True)
            check("an OK for an agent that's gone says so instead of vanishing",
                  seen[-1].get("gone") is True and reports and "already stopped" in reports[-1])
        finally:
            agents.deliver, messenger.report, approvals.current.key = deliver_ok, report, ""
        ran = []
        registry.TOOL_MAP["_selftest"] = lambda **kw: ran.append(1) or "done"
        real = registry.needs_confirmation
        registry.needs_confirmation = lambda name, inputs: "Risky?" if name == "_selftest" else real(name, inputs)
        try:
            parked = registry.run_tool("_selftest", {}, confirm=lambda q: "Parked: card sent",
                                       cancelled=threading.Event(), log=[])
            check("a parked answer never runs the tool", not ran and parked == "Parked: card sent")
            registry.run_tool("_selftest", {}, confirm=lambda q: True, cancelled=threading.Event(), log=[])
            check("a real yes does", ran == [1])
        finally:
            registry.needs_confirmation = real
            del registry.TOOL_MAP["_selftest"]
    finally:
        events.emit, agents.deliver, messenger.post = emit, deliver, None

    from team import cards

    short, full = cards.card("Saul", "Send an email to Mom saying hi?", "Check new emails", "it lets this go in 3 days.")
    check("a card has a short line and What / Why / if you don't answer",
          short == "Saul wants to: Send an email to Mom saying hi" and "What: Send an email" in full
          and "Why: it's on its job \"Check new emails\"" in full and "If you don't answer" in full)
    check("a card hides a labelled key but keeps a long link",
          "[hidden]" in cards.card("X", "set token=abc123")[1] and "x" * 40 in cards.card("X", "open https://a.b/" + "x" * 40)[1])

    said = []
    attention.setup(said.append, None)
    attention.deliver("Sir, Chef says: dinner")
    attention.deliver("Sir, Chef says: dinner")
    check("a repeat announcement isn't said twice", said == ["Sir, Chef says: dinner"])
    os.environ["JARVIS_QUIET_HOURS"] = "00:00-23:59"
    attention.deliver("Sir, your timer is done.")
    attention.deliver("Sir, Job Hunter has finished.")
    os.environ["JARVIS_QUIET_HOURS"] = ""
    check("quiet hours: timers still speak, agent news is held",
          said[-1] == "Sir, your timer is done." and "Job Hunter" in attention.missed())


def health() -> None:
    from team import health as h
    from team import ledger

    ledger.LEDGER_FILE = os.path.join(TMP, "ledger.jsonl")
    h.STATE_FILE = os.path.join(TMP, "health.json")
    h._sign_ins = lambda: []  # no accounts in a selftest
    ledger.add("service")
    ledger.add("started", agent="Chef", job="dinner")
    ledger.add("finished", agent="Chef", job="dinner", outcome="failed", error="boom")
    ledger.add("missed", agent="Ghostwriter", job="inbox", why="the agent isn't running")
    result = h.check()
    check("the health check reports failed and missed jobs", "boom" in result and "Ghostwriter" in result)
    reports = []
    from team import messenger

    messenger.report = lambda sender, text, urgent=False: reports.append(text)
    os.environ["JARVIS_HEALTH_TIME"] = "00:00"
    h.daily(datetime.now())
    h.daily(datetime.now())
    check("it runs once a day", len(reports) == 1)


def memory() -> None:
    from memory import archive, search

    os.environ["JARVIS_VAULT"] = os.path.join(TMP, "vault")
    os.makedirs(os.path.join(TMP, "vault", "Notes"))
    with open(os.path.join(TMP, "vault", "Notes", "Curry.md"), "w", encoding="utf-8") as f:
        f.write("# Green curry\n\nThai basil and coconut milk.\n")
    archive.TURNS, archive.AGENTS = os.path.join(TMP, "turns.jsonl"), os.path.join(TMP, "agents.jsonl")
    search.APPEND_ONLY = (archive.TURNS, archive.AGENTS, os.path.join(TMP, "messages.jsonl"))
    search.MESSAGES, search.NOTEBOOKS = search.APPEND_ONLY[2], os.path.join(TMP, "notebooks")
    search.FACTS, search.DB_FILE = os.path.join(TMP, "facts.json"), os.path.join(TMP, "search.db")
    archive.turn("history.json", "What did the dentist say?", "Wisdom teeth out in spring.")
    archive.agent_job("Chef", "(Scheduled job) dinners", "Monday: bibimbap.")
    check("an old chat is found", "spring" in search.recall("dentist"))
    check("an agent job is found", "bibimbap" in search.recall("bibimbap"))
    from tools import files

    real = files.allowed_folders
    try:
        files.allowed_folders = lambda: []  # not your real grants: they may well cover the temp folder
        check("a vault outside the folders Jarvis may read isn't searched", "Curry" not in search.recall("thai basil"))
        files.allowed_folders = lambda: [os.path.realpath(TMP)]   # like the real list: Windows' short names expanded
        check("your own vault notes are found once the folder is allowed", "Curry" in search.recall("thai basil"))
    finally:
        files.allowed_folders = real
    check("Jarvis's daily note is written for Obsidian",
          os.path.exists(os.path.join(TMP, "vault", "Jarvis", "Conversations", time.strftime("%Y-%m-%d") + ".md")))
    check("nothing new: the index reads nothing", search.update() == 0)
    log = search.MESSAGES  # the team service trims messages.jsonl by rewriting it without the oldest lines
    lines = [json.dumps({"from": "Chef", "to": "Jarvis", "text": f"message {i} " + "x" * 60, "time": i}) for i in range(6)]
    with open(log, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    search.update()
    with open(log, "w", encoding="utf-8") as f:
        f.write("\n".join(lines[3:] + [json.dumps({"from": "Chef", "to": "Jarvis", "text": "kimchi stew " + "y" * 200,
                                                   "time": 9})]) + "\n")
    check("a trimmed message log is re-read, nothing lost", "kimchi" in search.recall("kimchi stew"))
    check("...and nothing doubled", search.recall("message").count("team message") == 3)


def renaming() -> None:
    from team import agents, approvals, events, messages, standing

    folder = os.path.join(TMP, "rename")
    os.makedirs(os.path.join(folder, "notebooks"))
    messages.FOLDER = folder
    standing.AGENTS_DIR = os.path.join(folder, "agents")
    standing.NOTEBOOKS, standing.STATE_FILE = os.path.join(folder, "notebooks"), os.path.join(folder, "state.json")
    agents.STATE_FILE, approvals.STATE_FILE = os.path.join(folder, "agents.json"), os.path.join(folder, "approvals.json")
    from team import agentfiles

    agentfiles.write({"_about": "x", "Chef": {"role": "Cook", "instructions": "Cook."},
                      "Planner": {"role": "Plans", "instructions": "Ask the Chef for meals."}}, standing.AGENTS_DIR)
    with open(standing.notebook_path("Chef"), "w", encoding="utf-8") as f:
        f.write("Allergic to nuts.\n")
    with open(standing.STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"ran": {"Chef|0|07:30|2026-10-26": "2026-10-26T07:30"}}, f)   # the shape the scheduler writes
    emit, events.emit = events.emit, lambda kind, **d: {}
    try:
        chef = agents.Agent("Chef", "Cook", "Cook.", {"kind": "standing"})
        agents._agents[chef.id] = chef
        result = agents.rename_agent("chef", "Bruno")
        check("rename moves the definition, notebook and state",
              list(standing.definitions()) == ["Bruno", "Planner"] and "nuts" in standing.notebook("Bruno")
              and agents.find("Bruno") is chef
              and standing._state()["ran"] == {"Bruno|0|07:30|2026-10-26": "2026-10-26T07:30"})
        standing.due_jobs()   # the scheduler still reads the state after a rename (it once turned it into a list)
        check("...and the scheduler can still read the schedule state", isinstance(standing._state()["ran"], dict))
        check("...and says which agents still mention the old name", "Planner" in result)
        check("...with its own file renamed", sorted(os.listdir(standing.AGENTS_DIR)) == ["_team.json", "bruno.json", "planner.json"])
        check("a name that's taken is refused", "already called" in agents.rename_agent("Bruno", "Planner"))
    finally:
        events.emit = emit
        agents._agents.pop(chef.id, None)


def spending_ledger() -> None:
    from datetime import date as day

    from team import spending
    from tools import files

    folder = os.path.join(TMP, "spending")
    os.makedirs(folder)
    spending.LEDGER_FILE = os.path.join(folder, "spending.json")
    allowed, files.is_allowed = files.is_allowed, lambda p: True
    card, bank = os.path.join(folder, "card.csv"), os.path.join(folder, "checking.csv")
    with open(card, "w", encoding="utf-8") as f:  # a card export: purchases negative, a payment positive
        f.write("Transaction Date,Post Date,Description,Category,Type,Amount,Memo\n"
                "09/03/2026,09/04/2026,STARBUCKS STORE 1234,Food,Sale,-5.75,\n"
                "09/03/2026,09/04/2026,STARBUCKS STORE 1234,Food,Sale,-5.75,\n"
                "09/05/2026,09/05/2026,NETFLIX.COM,Bills,Sale,-15.49,\n"
                "10/05/2026,10/05/2026,NETFLIX.COM,Bills,Sale,-15.49,\n"
                "10/07/2026,10/08/2026,GLOWBERRY STUDIO,Shopping,Sale,-80.00,\n"
                "10/09/2026,10/09/2026,AMAZON MKTPL*AB12CD,Shopping,Return,20.00,\n"
                "10/10/2026,10/10/2026,AUTOMATIC PAYMENT - THANK,,Payment,400.00,\n")
    with open(bank, "w", encoding="utf-8") as f:  # a bank export: separate debit and credit columns
        f.write("Date,Description,Debit,Credit,Balance\n10/01/2026,WHOLE FOODS #10293,62.10,,900\n"
                "10/02/2026,ACME CORP PAYROLL,,1500.00,2400\n")
    try:
        tools = {name: handler for name, (schema, handler) in spending.spending_tools(
            None, lambda name, desc, props=None, req=None: {"name": name}, {"type": "string"}).items()}
        first = tools["spend_import"]({"path": card, "account": "Card"})
        check("a card statement imports, purchases read as spending", "Imported 7" in first
              and "purchases negative" in first)
        check("importing it again adds nothing", "Imported 0" in tools["spend_import"]({"path": card, "account": "Card"}))
        check("a debit/credit bank statement imports", "Imported 2" in tools["spend_import"]({"path": bank}))
        data = spending._load()
        coffee = [t for t in data["transactions"] if "STARBUCKS" in t["merchant"]]
        check("two real identical coffees on one day both count", len(coffee) == 2)
        payment = next(t for t in data["transactions"] if "PAYMENT" in t["merchant"])
        check("a card payment isn't spending", payment["category"] == "Transfers")
        check("payroll is income", next(t for t in data["transactions"] if "PAYROLL" in t["merchant"])["category"] == "Income")
        tools["spend_categorize"]({"merchant": "Glowberry Studio", "category": "Personal Care"})
        tools["spend_add"]({"transactions": [{"date": "2026-10-11", "amount": "$30", "merchant": "Glowberry Studio #2"}]})
        glow = [t for t in spending._load()["transactions"] if "GLOWBERRY" in t["merchant"].upper()]
        check("a correction applies to past and future purchases", {t["category"] for t in glow} == {"Personal Care"})
        tools["spend_budget"]({"category": "Personal Care", "monthly": 100})
        october = spending.report(spending._load(), "2026-10", today=day(2026, 10, 31))
        check("the month's total leaves out payments and income",   # 15.49 + 80 - 20 + 62.10 + 30
              "Spent $167.59" in october and "Income: $1,500.00" in october)
        check("going over a budget is flagged", "OVER by $10.00" in october)
        subs = spending.recurring(spending._load()["transactions"], today=day(2026, 10, 20))
        check("a monthly subscription is found", [s["merchant"] for s in subs] == ["NETFLIX.COM"]
              and subs[0]["every"] == "monthly")
        check("periods are understood", spending._period("last month", day(2026, 10, 15))[:2] == (day(2026, 9, 1), day(2026, 9, 30)))
    finally:
        files.is_allowed = allowed


def claude_code_crash() -> None:
    import brain

    # A stand-in for Claude Code that prints its error as plain text (not JSON) and exits, like a real failure
    fake = "import sys; sys.stdin.readline(); print('API Error: 529 overloaded_error', flush=True); sys.exit(3)"
    real_which = shutil.which   # the session looks for Claude Code first; this test doesn't need it installed
    shutil.which = lambda name, *a, **k: sys.executable if name == "claude" else real_which(name, *a, **k)
    try:
        session = brain.ClaudeCodeSession("test", set(), threading.Event(), label="selftest")
    finally:
        shutil.which = real_which
    session._cmd = [sys.executable, "-c", fake, "--system-prompt", "test"]
    printed = []
    brain.print = lambda *a, **k: printed.append(" ".join(map(str, a)))  # type: ignore[attr-defined]
    try:
        session.ask([{"role": "user", "content": "hi"}], lambda q: False)
        check("a crashed Claude Code is reported", False)
    except brain.BackendError as e:
        check("a crashed Claude Code's reason and exit code are kept", any(
            "529 overloaded_error" in p and "exit code 3" in p for p in printed))
        check("...and it's told in plain words", "overloaded" in str(e))
    finally:
        del brain.print  # back to the built-in
        session.close()


def documents_prices_downloads() -> None:
    import io as io_
    import urllib.request

    import docx as word
    import pymupdf
    from PIL import Image, ImageDraw

    from team import standing, video
    from tools import files, watch

    folder = os.path.join(TMP, "documents")
    os.makedirs(folder)
    allowed, files.is_allowed = files.is_allowed, lambda p: True
    try:
        text_pdf, scan_pdf, word_doc = (os.path.join(folder, n) for n in ("statement.pdf", "scan.pdf", "lease.docx"))
        doc = pymupdf.open()
        doc.new_page().insert_text((72, 72), "Statement total $123.45 for October")
        doc.new_page().insert_text((72, 72), "Page two: Netflix 15.49")
        doc.save(text_pdf)
        picture = Image.new("RGB", (600, 300), "white")
        ImageDraw.Draw(picture).text((20, 20), "a scanned receipt", fill="black")
        buffer = io_.BytesIO()
        picture.save(buffer, format="PNG")
        scan = pymupdf.open()
        scan.new_page().insert_image(pymupdf.Rect(0, 0, 600, 300), stream=buffer.getvalue())
        scan.save(scan_pdf)
        lease = word.Document()
        lease.add_paragraph("Monthly rent is $1,800.")
        table = lease.add_table(rows=1, cols=2)
        table.rows[0].cells[0].text, table.rows[0].cells[1].text = "Deposit", "$1,800"
        lease.save(word_doc)
        check("read_file reads a PDF's text", "$123.45" in files.read_file(text_pdf) and "Netflix" in files.read_file(text_pdf))
        check("...and only the pages asked for", "Netflix" in video.view_file(text_pdf, "2")
              and "$123.45" not in video.view_file(text_pdf, "2"))
        shown = video.view_file(scan_pdf)
        check("a scanned PDF is shown as pictures of its pages", isinstance(shown, list)
              and any(b.get("type") == "image" for b in shown) and "pictures" in files.read_file(scan_pdf))
        lease_text = files.read_file(word_doc)
        check("a Word document's paragraphs and tables are read", "$1,800." in lease_text and "Deposit | $1,800" in lease_text)
        old = os.path.join(folder, "old.doc")
        open(old, "wb").write(b"\xd0\xcf\x11\xe0old word")
        check("an old .doc says what to do", ".docx" in files.read_file(old))
    finally:
        files.is_allowed = allowed

    class Reply(io_.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    yahoo = json.dumps({"chart": {"result": [{"timestamp": [1790000000 + n * 86400 for n in range(40)],
                                              "indicators": {"quote": [{"close": [100.0 + n for n in range(39)] + [None]}]}}]}})
    stooq = "Date,Open,High,Low,Close\n2026-10-01,1,1,1,50\n2026-10-02,1,1,1,51\n"
    real_open = urllib.request.urlopen
    try:
        urllib.request.urlopen = lambda req, timeout=0: Reply((yahoo if "yahoo" in req.full_url else stooq).encode())
        check("prices come from Yahoo (a gap in the data skipped)", standing._prices("SPY")["close"] == 138.0)

        def yahoo_down(req, timeout=0):
            if "yahoo" in req.full_url:
                raise OSError("down")
            return Reply(stooq.encode())
        urllib.request.urlopen = yahoo_down
        check("...and from Stooq when Yahoo fails", standing._prices("SPY")["close"] == 51.0)
    finally:
        urllib.request.urlopen = real_open

    import yt_dlp
    from yt_dlp.utils import DownloadError

    attempts = []

    class FakeYDL:
        def __init__(self, options):
            self.options = options

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download):
            attempts.append(self.options["writesubtitles"])
            if self.options["writesubtitles"]:
                raise DownloadError("Unable to download video subtitles for 'en': HTTP Error 429: Too Many Requests")
            open(self.options["outtmpl"].replace("%(ext)s", "mp4"), "wb").write(b"video")
            return {"title": "t", "duration": 30}

    real_ydl, real_downloads = yt_dlp.YoutubeDL, watch.DOWNLOADS
    yt_dlp.YoutubeDL, watch.DOWNLOADS = FakeYDL, os.path.join(TMP, "downloads")
    try:
        got, meta, captions = watch._download("https://youtube.com/watch?v=selftest")
        check("refused captions: the video is still downloaded, without them",
              attempts == [True, False] and os.path.isfile(got) and captions is None)
    finally:
        yt_dlp.YoutubeDL, watch.DOWNLOADS = real_ydl, real_downloads


def travel_and_safety() -> None:
    import types

    from team import standing
    from tools import offline, search

    check("offline brain never shows a made-up tool's JSON",
          offline._parse('{"tool": "cleanup_processes", "args": {}}') == (None, ""))
    check("read_web_page won't read this PC or the home network",
          all("home network" in search.read_web_page(u) for u in ("http://localhost:8765/", "http://127.0.0.1/",
                                                                  "http://192.168.1.1/")))
    real_state = standing._travel_state
    standing._travel_state = lambda: {"wallet": {"Chase Ultimate Rewards": {"balance": 50000}}}
    try:
        tools = {n: h for n, (schema, h) in standing._travel_tools(types.SimpleNamespace(name="Turk")).items()}
        check("award_options finds Virgin Atlantic for a Delta flight", "Virgin Atlantic" in tools["award_options"]({"airline": "DL"}))
        check("a poor points price is called not worth it", "not worth it" in tools["award_value"](
            {"cash_price": 500, "points": 80000, "taxes_fees": 6, "program": "Virgin Atlantic", "transferred": True}))
        check("a good points price is called worth it", "✅" in tools["award_value"](
            {"cash_price": 500, "points": 25000, "taxes_fees": 6, "program": "Virgin Atlantic", "transferred": True}))
        check("airline_hubs knows Boston's airlines", "Delta" in tools["airline_hubs"]({"airports": "BOS"}))
    finally:
        standing._travel_state = real_state
    from team import agents

    check("agents are told how to lay out messages", "one item per" in agents.STYLE)
    check("agents are told how to lay out lists of options", "⭐ Pick" in agents.STYLE)
    with open(os.path.join(ROOT, "brain.py"), encoding="utf-8") as f:
        brain_text = f.read()
    with open(os.path.join(ROOT, "dashboard", "server.py"), encoding="utf-8") as f:
        dash_text = f.read()
    from tools import quiet

    check("background helpers open with no window; apps you open still show",
          quiet.background({"stdout": -1}) and not quiet.background({}) and not quiet.background({"stdout": -1, "creationflags": 8}))
    check("Jarvis lays out what's read on a screen like the agents do",
          "READ_LAYOUT" in brain_text and "READ_LAYOUT" in dash_text)
    with open(os.path.join(ROOT, "agents", "turk.json"), encoding="utf-8") as f:
        check("Turk has its tidy travel layout", "BEST PICK" in json.load(f)["Turk"]["instructions"])
    from team import telegram_team

    shaped = telegram_team._as_html("✈️ BOS → LAX\n\n1️⃣ Delta · 7:05a\n💵 $289 & up\n\n⭐ Pick: #1")
    check("each numbered flight is its own block on Telegram", shaped is not None and
          "<blockquote>1️⃣ Delta · 7:05a\n💵 $289 &amp; up</blockquote>" in shaped)
    check("a message without numbered items stays plain text", telegram_team._as_html("just text") is None)

def flight_scan() -> None:
    from datetime import date

    from team import flights

    def seg(o, d, dep, arr, oc="US", dc="US", ot=None, dt=None, airline="Delta"):
        return {"origin": {"iata_code": o, "iata_country_code": oc}, "destination": {"iata_code": d, "iata_country_code": dc},
                "departing_at": dep, "arriving_at": arr, "origin_terminal": ot, "destination_terminal": dt,
                "operating_carrier": {"name": airline}}

    ok, _ = flights.check_connections([seg("JFK", "ATL", "2027-08-01T08:00:00", "2027-08-01T10:00:00"),
                                       seg("ATL", "LAX", "2027-08-01T10:40:00", "2027-08-01T12:30:00")])
    check("a 40-minute connection is too tight", not ok)
    label = ("From 590 US dollars. 1 stop flight with Aer Lingus. Leaves Heathrow Airport at 9:10 AM on Saturday, "
             "August 9 and arrives at John F. Kennedy International Airport at 3:20 PM on Saturday, August 9. Total "
             "duration 11 hr 10 min. Layover (1 of 1) is a 1 hr 35 min layover at Dublin Airport in Dublin. Select flight")
    f = flights.parse_flight(label)
    check("a Google Flights result is read (airline, times, stops, price)", f and f["airline"] == "Aer Lingus"
          and f["depart"] == "9:10a" and f["stops"] == 1 and f["price"] == 590 and f["via"] == "Dublin")
    check("a too-tight connection on Google Flights is left out", flights.parse_flight(label.replace("1 hr 35 min", "45 min")) is None)
    check("calendar prices read from the day's text or its label",
          flights._cell_price("12\n$712") == 712 and flights._cell_price("Friday, August 1, 1,040 US dollars") == 1040
          and flights._cell_price("12") is None)
    ok, _ = flights.check_connections([seg("LHR", "JFK", "2027-08-01T08:00:00", "2027-08-01T11:00:00", oc="GB"),
                                       seg("JFK", "LAX", "2027-08-01T12:30:00", "2027-08-01T15:30:00")])
    check("landing in the US from abroad needs 2 hours", not ok)
    ok, notes = flights.check_connections([seg("JFK", "ATL", "2027-08-01T08:00:00", "2027-08-01T10:00:00"),
                                           seg("ATL", "LAX", "2027-08-01T17:30:00", "2027-08-01T19:30:00")])
    check("a 7.5-hour wait is allowed but flagged long", ok and any("long" in n for n in notes))

    def offer(price, segs, owner="Delta"):
        return {"total_amount": str(price), "total_currency": "USD", "owner": {"name": owner},
                "slices": [{"duration": "PT7H", "segments": segs}]}
    nonstop = offer(700, [seg("JFK", "LHR", "2027-08-02T18:00:00", "2027-08-03T06:00:00", dc="GB")])
    cheap_stop = offer(500, [seg("JFK", "DUB", "2027-08-02T18:00:00", "2027-08-03T05:00:00", dc="IE"),
                             seg("DUB", "LHR", "2027-08-03T07:30:00", "2027-08-03T08:45:00", oc="IE", dc="GB")])
    check("nonstop beats a cheaper connection", flights.best_offer([cheap_stop, nonstop])["price"] == 700)

    sent = []
    real_search, real_calendar, real_token = flights._duffel_search, flights.calendar_prices, flights.duffel_token
    flights._duffel_search = lambda body: sent.append(body) or {"offers": [nonstop, cheap_stop]}
    flights.calendar_prices = lambda *a: {"2027-08-02": 610, "2027-08-03": 640}
    flights.duffel_token = lambda: "test"
    try:
        out = flights.scan("NYC", "LON", date(2027, 8, 2), date(2027, 8, 4), 7)
        check("a scan fills the days the calendar missed and checks them live",
              "nonstop" in out and len(sent) == 3 and all(len(b["slices"]) == 2 for b in sent))
        check("the live search asks for nonstops first", sent[0]["max_connections"] == 0)
    finally:
        flights._duffel_search, flights.calendar_prices, flights.duffel_token = real_search, real_calendar, real_token
    check("flights can only search on Duffel, never book", "offer_requests" in flights.DUFFEL_URL
          and "/air/orders" not in open(flights.__file__, encoding="utf-8").read()
          and "/payments" not in open(flights.__file__, encoding="utf-8").read())

def dashboard_screenshots() -> None:
    from dashboard import server
    from team import events

    real_dir, server.SHOTS_DIR = server.SHOTS_DIR, os.path.join(TMP, "shots")
    seen = []
    real_emit, events.emit = events.emit, lambda kind, **kw: seen.append((kind, kw))
    try:
        for _ in range(server.KEEP_SHOTS + 3):
            server.share_screenshot(b"\xff\xd8fake", "📸 Your screen right now.")
        kept = os.listdir(server.SHOTS_DIR)
        check("a screenshot goes to the dashboard's feed", seen and seen[-1][1].get("image") in kept)
        check("only the newest screenshots are kept", len(kept) == server.KEEP_SHOTS)
        check("the screenshot address can't reach other files",
              not server.SHOT_NAME.match("../.env") and not server.SHOT_NAME.match("shot-1.jpg/../../x"))
        real_sent, server.SENT_DIR = server.SENT_DIR, os.path.join(TMP, "sent")
        try:
            doc = os.path.join(TMP, "Résumé 2026.pdf")
            with open(doc, "wb") as f:
                f.write(b"%PDF-1.4 test")
            check("a file sent to the phone can be downloaded from the dashboard too",
                  server.share_file(doc) and seen[-1][1].get("file") in os.listdir(server.SENT_DIR))
            check("the download address can't reach other files", not server.SENT_NAME.match("../../.env"))
        finally:
            server.SENT_DIR = real_sent
        real_env, server.ENV_FILE = server.ENV_FILE, os.path.join(TMP, ".env")
        try:
            with open(server.ENV_FILE, "w", encoding="utf-8") as f:
                f.write("# keep me\nDUFFEL_ACCESS_TOKEN=old\nOTHER=1\n")
            saved = server._setup_action({"action": "env", "key": "DUFFEL_ACCESS_TOKEN", "value": "new"})
            with open(server.ENV_FILE, encoding="utf-8") as f:
                text = f.read()
            check("the Setup tab saves a setting and keeps the rest of .env", saved.get("ok") and
                  "DUFFEL_ACCESS_TOKEN=new" in text and "OTHER=1" in text and "# keep me" in text and "old" not in text)
            check("the Setup tab can't change other settings",
                  "error" in server._setup_action({"action": "env", "key": "ANTHROPIC_API_KEY", "value": "x"})
                  and "error" in server._setup_action({"action": "env", "key": "DUFFEL_ACCESS_TOKEN", "value": "a\nB=1"}))
        finally:
            server.ENV_FILE = real_env
            os.environ.pop("DUFFEL_ACCESS_TOKEN", None)
        check("the dashboard has an app icon", server._icon(192)[:4] == b"\x89PNG")
        check("the chat keeps conversations but not agents' steps",
              server._for_chat({"type": "jarvis", "text": "hi"}) and server._for_chat({"type": "message", "sender": "a1", "to": "jarvis"})
              and not server._for_chat({"type": "activity", "agent": "a1"})
              and not server._for_chat({"type": "message", "sender": "a1", "to": "a2"}))
        real_chat, server.CHAT_FILE = server.CHAT_FILE, os.path.join(TMP, "chat.jsonl")
        try:
            with open(server.CHAT_FILE, "w", encoding="utf-8") as f:
                f.write(json.dumps({"id": 1, "type": "jarvis", "text": "kept"}) + "\n" + '{"id": 2, "type": "jar')  # cut off
            check("the saved chat comes back after a restart, even with a cut-off line",
                  [e["text"] for e in server.chat_history()] == ["kept"])
        finally:
            server.CHAT_FILE = real_chat
        check("the dashboard serves the chat panel", "/chat.js" in server.STATIC
              and os.path.exists(os.path.join(ROOT, "dashboard", "chat.js")))
        check("the dashboard knows Telegram's commands", "/screenshot" in server._slash("/help")
              and "don't know" in server._slash("/nonsense"))
    finally:
        server.SHOTS_DIR, events.emit = real_dir, real_emit

def tradelog_import() -> None:
    from team import standing
    from tools import notion_tradelog as nt

    fields = [{"id": "ls", "name": "LS (Liquidity Sweep)", "type": "multi", "options": ["5 min gap", "PDL"]},
              {"id": "entryModel", "name": "Entry Model", "type": "select", "options": ["Inversion"]},
              {"id": "smt", "name": "SMT", "type": "yesno", "options": []},
              {"id": "stop", "name": "Stop Loss", "type": "number", "options": [], "role": "stop"},
              {"id": "htf", "name": "HTF Narrative", "type": "select", "options": ["Bullish", "Bearish"]}]
    entry = {"notion_id": "n1", "Name": "eval (Asia)", "Date": "2026-12-02", "What time?": "9:42", "PO3": "9:30 pm",
             "Asset?": "NQ", "Result": "Win", "LS": ["5 min gap", "4 min gap"], "Model?": "PDI", "SMT": "Yes",
             "Stop Loss": 10, "HTF Narrative?": "Bullish", "Fomo?": "No", "Things to note for next trade": "ok"}
    no_trade = {"notion_id": "n2", "Name": "eval", "Date": "2026-12-03", "Result": "No Trades Taken", "Fomo?": "No"}
    trades = [{"id": "a", "account": "1", "product": "NQ", "direction": "Long", "entryPrice": 100, "pnl": 50,
               "entryTime": "2026-12-02T20:44:00", "dateISO": "2026-12-02", "tz": "America/Chicago",
               "fields": {"htf": "Bearish"}},
              {"id": "b", "account": "2", "product": "NQ", "direction": "Long", "entryPrice": 100, "pnl": 50,
               "entryTime": "2026-12-02T20:44:30", "dateISO": "2026-12-02", "tz": "America/Chicago"},
              {"id": "c", "account": "1", "product": "NQ", "direction": "Long", "entryPrice": 100, "pnl": 9,
               "entryTime": "2026-12-02T09:42:00", "dateISO": "2026-12-02", "tz": "America/Chicago"}]
    prefs = {"fields": fields, "dayNotes": [{"id": "x", "date": "2026-12-03", "reason": "", "note": "chop"}]}
    p = nt.plan([entry, no_trade], trades, prefs, {"Model?": ["PDI"]})
    new_trades, new_prefs = nt.build(trades, prefs, p)
    got = new_trades[0]["fields"]
    check("a Notion Asia trade finds its TradeLog trade across time zones, with its copy-traded twin",
          set(p["updates"]) == {"a", "b"})
    check("the Notion import fills only matching tags and leaves your own entries alone",
          got.get("ls") == ["5 min gap"] and "entryModel" not in got and got.get("smt") == "Yes"
          and got.get("htf") == "Bearish" and got.get("stop") == 90.0)
    check("the Notion import lists mismatched tags and columns",
          any("4 min gap" in m for m in p["mismatches"]) and any("PDI" in m for m in p["mismatches"])
          and "Fomo?" in p["no_field"] and any("Inversion" in u for u in p["unused_options"]))
    check("a Notion no-trade day joins that day's TradeLog note, and nothing is redone",
          len(new_prefs["dayNotes"]) == 1 and "No trades" in new_prefs["dayNotes"][0]["note"]
          and len(new_trades) == 3 and not nt.plan([entry, no_trade], new_trades, new_prefs)["updates"])
    check("Frank reads TradeLog's day notes", standing._day_notes(new_prefs).get("2026-12-03", "").startswith("chop"))
    tag_fields = [{"id": "tradeMgmt", "name": "Trade management", "type": "select",
                   "options": ["Full target", "Moved to BE", "Scaled out", "Hit it"]}]
    tag_trades = [{"id": "t1", "fields": {"tradeMgmt": "Moved to BE"}}, {"id": "t2", "fields": {"tradeMgmt": "Hit it"}}]
    notion_tags = {"Trade Management": ["Trailed Stop", "Full Target", "Stopped BE"], "Fomo?": []}
    f2, t2, _ = nt.align_tags(tag_fields, tag_trades, notion_tags)
    mgmt = f2[0]["options"]
    check("TradeLog's tags are made Notion's, renaming the ones on trades and keeping ones still in use",
          mgmt == ["Trailed Stop", "Full Target", "Stopped BE", "Hit it"] and t2[0]["fields"]["tradeMgmt"] == "Stopped BE"
          and t2[1]["fields"]["tradeMgmt"] == "Hit it" and any(f["name"] == "Fomo?" and f["type"] == "yesno" for f in f2)
          and nt.align_tags(f2, t2, notion_tags)[:2] == (f2, t2) and tag_fields[0]["options"][0] == "Full target")


def notion_reading() -> None:
    import io
    import urllib.error

    from dashboard import server
    from team import standing
    from tools import health as tools_health
    from tools import notion, registry
    from tools import notion_tradelog as nt

    db, page, child = "1f152d60-c1eb-8021-9a1f-e14a78172bc2", "11111111-2222-3333-4444-555555555555", "c" * 32
    text = lambda t: [{"plain_text": t}]
    sel = lambda name: {"type": "select", "select": {"name": name} if name else None}
    multi = lambda *names: {"type": "multi_select", "multi_select": [{"name": n} for n in names]}
    rich = lambda t: {"type": "rich_text", "rich_text": text(t) if t else []}
    options = lambda kind, *names: {"type": kind, kind: {"options": [{"name": n} for n in names]}}
    schema = {"object": "database", "id": db, "url": "https://www.notion.so/x", "title": text("Trading Journal"),
              "properties": {"Name": {"type": "title", "title": {}}, "Date": {"type": "date", "date": {}},
                             "Result": options("select", "Win", "Loss", "No Trades Taken", "BE"),
                             "LS": options("multi_select", "5 min gap", "4 min gap", "PDL"),
                             "Model?": options("select", "PDI", "Mech"), "Asset?": options("select", "NQ", "MNQ"),
                             "PO3": options("select", "9:30 pm"), "Fomo?": options("select", "Yes", "No"),
                             "Did I follow my rules?": options("select", "Yes", "No"),
                             "Stop Loss": {"type": "number", "number": {}}, "RR": {"type": "rich_text", "rich_text": {}},
                             "What time?": {"type": "rich_text", "rich_text": {}}}}
    trade_page = {"id": "aaaa1111-0000-0000-0000-000000000001", "url": "u1", "properties": {
        "Name": {"type": "title", "title": text("eval (Asia)")}, "Date": {"type": "date", "date": {"start": "2026-12-02"}},
        "Result": sel("Win"), "LS": multi("5 min gap", "4 min gap"), "Model?": sel("PDI"), "Asset?": sel("NQ"),
        "PO3": sel("9:30 pm"), "Fomo?": sel("No"), "Stop Loss": {"type": "number", "number": 10}, "RR": rich("1.5"),
        "What time?": rich("9:42"), "Things to note for next trade": rich("ok")}}
    no_trade_page = {"id": "aaaa1111-0000-0000-0000-000000000002", "url": "u2", "properties": {
        "Name": {"type": "title", "title": text("eval")}, "Date": {"type": "date", "date": {"start": "2026-12-03"}},
        "Result": sel("No Trades Taken"), "LS": multi(), "Model?": sel(None), "Stop Loss": {"type": "number", "number": None},
        "RR": rich(""), "What time?": rich("")}}
    sent = []

    class Reply:
        def __init__(self, data):
            self.data = json.dumps(data).encode()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return self.data

    def fake(req, timeout=30):
        body = json.loads(req.data) if req.data else None
        path = req.full_url.split("/v1", 1)[1]
        sent.append((req.get_method(), path, body, dict(req.header_items())))
        if path.startswith("/search"):
            found = [schema, {"object": "page", "id": page, "url": "https://www.notion.so/p", "last_edited_time": "2026-12-18",
                              "properties": {"title": {"type": "title", "title": text("Prop firm notes")}}}]
            kind = ((body or {}).get("filter") or {}).get("value")
            return Reply({"results": [r for r in found if not kind or r["object"] == kind]})
        if path.startswith(f"/blocks/{page}/children"):
            if "start_cursor=c2" in path:
                return Reply({"results": [{"type": "to_do", "to_do": {"rich_text": text("Journal every trade"), "checked": True}}],
                              "has_more": False})
            return Reply({"results": [{"type": "heading_1", "heading_1": {"rich_text": text("Rules")}},
                                      {"id": child, "type": "bulleted_list_item", "has_children": True,
                                       "bulleted_list_item": {"rich_text": text("No trading at lunch")}}],
                          "has_more": True, "next_cursor": "c2"})
        if path.startswith(f"/blocks/{child}/children"):
            return Reply({"results": [{"type": "paragraph", "paragraph": {"rich_text": text("even on green days")}}]})
        if path == f"/pages/{page}":
            return Reply({"object": "page", "url": "https://www.notion.so/p", "properties": {
                "Name": {"type": "title", "title": text("Prop firm notes")}, "Tags": multi("rules")}})
        if path == f"/databases/{db}":
            return Reply(schema)
        if path == f"/databases/{db}/query":
            if (body or {}).get("start_cursor") == "q2":
                return Reply({"results": [no_trade_page], "has_more": False})
            return Reply({"results": [trade_page], "has_more": True, "next_cursor": "q2"})
        if path == "/users/me":
            return Reply({"name": "Jarvis"})
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b'{"message": "not found"}'))

    def refusing(code):
        def run(req, timeout=30):
            raise urllib.error.HTTPError(req.full_url, code, "no", {}, io.BytesIO(b'{"message": "nope"}'))
        return run

    real_open = notion._urlopen
    real_env = {k: os.environ.get(k) for k in ("NOTION_TOKEN", "NOTION_TRADING_JOURNAL")}
    real_session, real_call, real_backups = nt._session, nt._call, nt.BACKUPS
    notion._urlopen = fake
    os.environ["NOTION_TOKEN"], os.environ["NOTION_TRADING_JOURNAL"] = "secret_test", ""
    try:
        check("a Notion link becomes its id (and a database view's ?v= is ignored)",
              notion.page_id("https://app.notion.com/p/1f152d60c1eb80219a1fe14a78172bc2?pvs=204") == db
              and notion.page_id("https://www.notion.so/ws/Trading-Journal-1f152d60c1eb80219a1fe14a78172bc2"
                                 "?v=20052d60c1eb8094bdaf000cafeaff1e") == db and notion.page_id(db.upper()) == db)
        found = notion.notion_search("journal")
        headers = {k.lower(): v for k, v in sent[-1][3].items()}
        check("Notion search lists pages and databases, marked as information, signed in with the token",
              "Trading Journal (database" in found and "Prop firm notes (page" in found and found.startswith(notion.UNTRUSTED)
              and headers.get("authorization") == "Bearer secret_test" and headers.get("notion-version") == notion.VERSION)
        body = notion.page_text(page)
        check("a long Notion page is read across pages of blocks, nested blocks included",
              "# Rules" in body and "• No trading at lunch" in body and "\n  even on green days" in body
              and "[x] Journal every trade" in body)
        samples = {"title": {"type": "title", "title": text("Hi")}, "select": sel("Win"), "multi": multi("a", "b"),
                   "number": {"type": "number", "number": 0}, "checkbox": {"type": "checkbox", "checkbox": False},
                   "date": {"type": "date", "date": {"start": "2026-12-01", "end": "2026-12-03"}},
                   "status": {"type": "status", "status": {"name": "Done"}}, "url": {"type": "url", "url": "https://x"},
                   "formula": {"type": "formula", "formula": {"type": "number", "number": 2.5}},
                   "empty": {"type": "rich_text", "rich_text": []}, "people": {"type": "people", "people": [{"name": "Matt"}]}}
        flat = {k: notion.flatten(v) for k, v in samples.items()}
        check("Notion property values come out as plain values",
              flat == {"title": "Hi", "select": "Win", "multi": ["a", "b"], "number": 0, "checkbox": False,
                       "date": "2026-12-01 → 2026-12-03", "status": "Done", "url": "https://x", "formula": 2.5,
                       "empty": None, "people": ["Matt"]})
        check("reading a database's link shows its columns and latest rows",
              "Database: Trading Journal" in notion.notion_read(db) and "eval (Asia)" in notion.notion_read(db))
        del sent[:]
        entries, sch = notion.journal("2026-12-01", "2026-12-05")
        query = next(b for m, pth, b, h in sent if pth == f"/databases/{db}/query")
        check("the Trading Journal is found by name and read for the days asked, page after page",
              len(entries) == 2 and query["filter"] == {"and": [{"property": "Date", "date": {"on_or_after": "2026-12-01"}},
                                                                {"property": "Date", "date": {"on_or_before": "2026-12-05"}}]}
              and any((b or {}).get("start_cursor") == "q2" for m, pth, b, h in sent))
        check("journal pages become import entries (lists for tags, empty columns left out)",
              entries[0]["notion_id"] == trade_page["id"] and entries[0]["Name"] == "eval (Asia)"
              and entries[0]["Date"] == "2026-12-02" and entries[0]["LS"] == ["5 min gap", "4 min gap"]
              and entries[0]["Stop Loss"] == 10 and entries[0]["Things to note for next trade"] == "ok"
              and set(entries[1]) == {"notion_id", "Name", "Date", "Result"})
        tags = nt.tag_options(sch)
        check("TradeLog's tag lists come from the journal's own columns",
              tags.get("LS") == ["5 min gap", "4 min gap", "PDL"] and tags.get("PO3") == ["9:30 pm"]
              and "Did I follow my rules?" not in tags and "Asset?" not in tags and "Fomo?" not in tags)
        fields = [{"id": "ls", "name": "LS (Liquidity Sweep)", "type": "multi", "options": ["5 min gap", "PDL"]},
                  {"id": "stop", "name": "Stop Loss", "type": "number", "options": [], "role": "stop"}]
        trades = [{"id": "t1", "account": "1", "product": "NQ", "direction": "Long", "entryPrice": 100, "pnl": 50,
                   "entryTime": "2026-12-02T21:43:00", "dateISO": "2026-12-02", "tz": "America/New_York"}]
        writes = []
        nt._session = lambda: ("https://tl", "key", "token", "user1")
        nt._call = lambda method, path, auth, body=None: (
            writes.append((method, path)) or [{}] if method == "PATCH"
            else [{"trades": trades, "prefs": {"fields": fields, "dayNotes": []}, "updated_at": "2026-12-19T00:00:00+00:00"}])
        nt.BACKUPS = os.path.join(TMP, "tradelog_backups")
        dry = notion.sync_trading_journal("2026-12-01", "2026-12-05")
        check("syncing the journal starts with a dry run that writes nothing",
              "Dry run" in dry and "eval (Asia)" in dry and not writes and not os.path.exists(nt.BACKUPS)
              and notion.confirmation("sync_trading_journal", {"since": "2026-12-01"}) is None)
        declined = registry.run_tool("sync_trading_journal", {"since": "2026-12-01", "until": "2026-12-05", "apply": True},
                                     confirm=lambda q: False)
        asked = notion.confirmation("sync_trading_journal", {"since": "2026-12-01", "apply": "true"}) or ""
        check("writing it to TradeLog needs a yes, and says to close TradeLog first",
              "declined" in declined and not writes and "Close TradeLog in every browser tab" in asked)
        done = registry.run_tool("sync_trading_journal", {"since": "2026-12-01", "until": "2026-12-05", "apply": True},
                                 confirm=lambda q: True)
        check("with a yes it backs TradeLog up and writes it once",
              "Written" in done and len([w for w in writes if w[0] == "PATCH"]) == 1 and os.listdir(nt.BACKUPS))
        frank = standing._tradelog_tools(None)
        said = frank["trading_journal"][1]({"since": "2026-12-01", "until": "2026-12-05"})
        check("Frank reads the Notion journal, and his trading tools only read",
              {"tradelog_summary", "tradelog_trades", "trading_journal"} <= set(frank)
              and not any(w in name for name in frank for w in ("write", "save", "add", "delete", "set", "update", "edit"))
              and "eval (Asia)" in said and said.startswith(notion.UNTRUSTED))
        check("the self-check shows Notion connected", tools_health._notion()[:2] == (True, "connected (Jarvis)"))
        notion._urlopen = refusing(404)
        check("a page not shared with Jarvis says how to share it", "Connections" in notion.notion_read(page))
        notion._urlopen = refusing(401)
        check("a wrong Notion token says to make a new one", "refused the token" in notion.notion_search("x")
              and tools_health._notion()[0] is False)
        os.environ["NOTION_TOKEN"] = ""
        check("without a token, Notion says it isn't connected",
              "isn't connected" in notion.notion_search("x") and tools_health._notion()[0] is None)
        check("the Notion token can be saved from the Setup tab and is never shown back",
              server.SETUP_KEYS["NOTION_TOKEN"][2] is True and "NOTION_TRADING_JOURNAL" in server.SETUP_KEYS)
        check("the copied journal file is gone from the repo",
              not os.path.exists(os.path.join(ROOT, "tools", "notion_trades.json")))
    finally:
        notion._urlopen = real_open
        nt._session, nt._call, nt.BACKUPS = real_session, real_call, real_backups
        for k, v in real_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


if __name__ == "__main__":
    os.environ.pop("JARVIS_QUIET_HOURS", None)
    for name, run in [("Imports", imports), ("Speaker", speaker), ("Keepalive", keepalive),
                      ("Listening", listening), ("Messenger, approvals, quiet hours", messenger_and_approvals),
                      ("Health check", health), ("Memory", memory), ("Renaming", renaming),
                      ("Spending ledger", spending_ledger), ("Claude Code crash", claude_code_crash),
                      ("Documents, prices, downloads", documents_prices_downloads),
                      ("Travel and safety", travel_and_safety), ("Flight scan", flight_scan),
                      ("Dashboard screenshots", dashboard_screenshots), ("TradeLog import", tradelog_import),
                      ("Notion", notion_reading)]:
        section(name, run)
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'All checks passed.' if not failures else f'{len(failures)} failed: ' + '; '.join(failures)}", flush=True)
    os._exit(len(failures))
