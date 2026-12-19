"""The Spending Tracker's toolkit: a ledger of what the user spends, from bank and card statements (CSV),
receipts and screenshots (read by the agent with view_file), and things they just say ("$14 on lunch").

No bank logins: the user downloads a statement and the agent imports it. Everything stays in
memory/team/spending.json. Spending is positive; refunds and income are negative. Transfers, card payments and
income never count as spending, so paying off a card isn't counted twice.
"""
import csv
import hashlib
import io
import json
import os
import re
import threading
from datetime import date, datetime, timedelta

from team import events, messages
from tools import files

LEDGER_FILE = os.path.join(messages.FOLDER, "spending.json")
CATEGORIES = ("Groceries", "Dining", "Coffee", "Transport", "Gas", "Shopping", "Subscriptions", "Bills & Utilities",
              "Housing", "Health", "Entertainment", "Travel", "Education", "Personal Care", "Gifts", "Fees",
              "Other", "Income", "Transfers")
NOT_SPENDING = ("Income", "Transfers")
MAX_ROWS_SHOWN = 60
# A first guess from the merchant's name; the user's own corrections (rules) always come first.
GUESSES = [
    (r"payment|autopay|thank you|transfer|zelle|venmo|cash app|paypal transfer|xfer|ach (?:credit|debit) .*(?:chase|amex|discover|citi|capital one)", "Transfers"),
    (r"payroll|direct dep|salary|interest paid|dividend", "Income"),
    (r"starbucks|dunkin|peet|coffee|cafe|tim hortons|blue bottle", "Coffee"),
    (r"whole foods|trader joe|kroger|safeway|aldi|stop ?& ?shop|market basket|wegmans|publix|h-?e-?b|costco|sam'?s club|instacart|grocery|star market|shaw'?s|hannaford", "Groceries"),
    (r"uber ?eats|doordash|grubhub|postmates|chipotle|mcdonald|burger|pizza|taco|wendy|chick-?fil|subway|panera|sweetgreen|restaurant|grill|kitchen|sushi|ramen|bar\b|pub\b|diner|bistro", "Dining"),
    (r"uber|lyft|mbta|metro|transit|parking|toll|e-?z ?pass|amtrak|zipcar", "Transport"),
    (r"shell|exxon|mobil|chevron|sunoco|citgo|bp\b|gulf|speedway|wawa|gas station|fuel", "Gas"),
    (r"netflix|spotify|hulu|disney|hbo|max\b|youtube premium|apple\.com/bill|icloud|prime video|audible|patreon|chatgpt|openai|anthropic|claude|adobe|microsoft 365|xbox|playstation|nintendo|subscription", "Subscriptions"),
    (r"verizon|t-?mobile|at&t|comcast|xfinity|spectrum|eversource|national grid|electric|water|utility|insurance|geico|progressive|state farm", "Bills & Utilities"),
    (r"rent|apartment|mortgage|property|hoa\b", "Housing"),
    (r"cvs|walgreens|rite aid|pharmacy|doctor|dental|clinic|hospital|medical|optometr", "Health"),
    (r"amc|regal|cinema|theater|ticketmaster|steam|epic games|concert|bowling", "Entertainment"),
    (r"airline|delta|jetblue|united|american air|southwest|spirit|frontier|airbnb|hotel|marriott|hilton|hyatt|expedia|booking\.com|vrbo", "Travel"),
    (r"tuition|university|college|bookstore|coursera|udemy|chegg", "Education"),
    (r"salon|barber|haircut|spa\b|sephora|ulta", "Personal Care"),
    (r"fee|interest charge|late charge|overdraft|atm", "Fees"),
    (r"amazon|amzn|target|walmart|best buy|ebay|etsy|ikea|home depot|lowe'?s|apple store|nike|zara|h&m|uniqlo|shein|temu", "Shopping"),
]

_lock = threading.Lock()


# ---------- the ledger ----------

def _load() -> dict:
    try:
        with open(LEDGER_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {}
    except json.JSONDecodeError:
        raise RuntimeError(f"{LEDGER_FILE} is damaged; ask the user to check it") from None
    data.setdefault("transactions", [])
    data.setdefault("budgets", {})
    data.setdefault("rules", {})
    return data


def _save(data: dict) -> None:
    os.makedirs(os.path.dirname(LEDGER_FILE), exist_ok=True)
    temp = LEDGER_FILE + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(temp, LEDGER_FILE)   # a crash midway leaves the old ledger, never half of the new one


def _merchant_key(text: str) -> str:
    """What identifies a merchant across statements: lower case, without card numbers, dates and store numbers."""
    text = re.sub(r"(?i)\b(pos|debit|purchase|card|visa|mastercard|recurring|sq \*|tst\*|sp \*|pp\*)\b", " ", text or "")
    text = re.sub(r"[#*]\s*\d+|\d{2,}[/-]\d{2,}|\b\d{3,}\b|x{2,}\d+", " ", text.lower())
    return re.sub(r"[^a-z&']+", " ", text).strip()[:40]


def _category(data: dict, merchant: str) -> str | None:
    key = _merchant_key(merchant)
    for pattern, category in sorted(data["rules"].items(), key=lambda r: -len(r[0])):  # most specific rule first
        if pattern and pattern in key:
            return category
    for pattern, category in GUESSES:
        if re.search(pattern, merchant or "", re.IGNORECASE):
            return category
    return None


def _fingerprint(day: str, amount: float, merchant: str, account: str, n: int) -> str:
    """The same purchase on the same day: imported twice it's skipped, but two real ones (n = 0, 1) both count."""
    raw = f"{day}|{amount:.2f}|{_merchant_key(merchant)}|{account.lower()}|{n}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _day(text: str) -> str:
    text = str(text or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%d/%m/%Y", "%Y/%m/%d", "%b %d, %Y", "%B %d, %Y", "%d %b %Y",
                "%m-%d-%Y"):
        try:
            return datetime.strptime(text[:20].strip(), fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"'{text}' isn't a date I can read")


def _money(text) -> float | None:
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text or "").strip()
    if not s:
        return None
    negative = s.startswith("(") and s.endswith(")") or s.startswith("-") or s.endswith("-") or s.upper().endswith("CR")
    digits = re.sub(r"[^\d.]", "", s)
    if not digits or digits == ".":
        return None
    value = float(digits)
    return -value if negative else value


def _add(data: dict, rows: list[dict], source: str) -> tuple[int, int, list[str]]:
    """Add rows ({date, amount, merchant, category?, note?, account?}); returns (added, duplicates, uncategorised)."""
    seen = {t["id"] for t in data["transactions"]}
    counts: dict[str, int] = {}
    added, duplicates, unknown = 0, 0, []
    for row in rows:
        day, amount = row["date"], round(float(row["amount"]), 2)
        merchant, account = str(row.get("merchant", "")).strip()[:120], str(row.get("account", "")).strip()[:40]
        base = f"{day}|{amount}|{_merchant_key(merchant)}|{account.lower()}"
        n = counts.get(base, 0)
        counts[base] = n + 1
        tid = _fingerprint(day, amount, merchant, account, n)
        if tid in seen:
            duplicates += 1
            continue
        category = row.get("category") if row.get("category") in CATEGORIES else _category(data, merchant)
        data["transactions"].append({"id": tid, "date": day, "amount": amount, "merchant": merchant,
                                     "category": category or "Other", "guessed": not category, "account": account,
                                     "note": str(row.get("note", "")).strip()[:200], "source": source})
        seen.add(tid)
        added += 1
        if not category:
            unknown.append(merchant)
    data["transactions"].sort(key=lambda t: t["date"])
    return added, duplicates, unknown


# ---------- reading statements ----------

def _pick(headers: list[str], *names: str) -> str | None:
    lowered = {h.lower().strip(): h for h in headers}
    for name in names:
        for low, original in lowered.items():
            if low == name or (len(name) > 4 and name in low):
                return original
    return None


def parse_statement(text: str) -> tuple[list[dict], str]:
    """Rows from a bank or card statement CSV, with spending positive. Returns (rows, how the amounts were read)."""
    lines = text.splitlines()
    start = next((n for n, line in enumerate(lines[:30]) if re.search(r"(?i)\bdate\b", line) and "," in line), 0)
    reader = csv.DictReader(io.StringIO("\n".join(lines[start:])))
    headers = list(reader.fieldnames or [])
    date_col = _pick(headers, "transaction date", "trans. date", "date", "posted date", "posting date")
    merchant_col = _pick(headers, "description", "merchant", "payee", "name", "details", "memo")
    amount_col = _pick(headers, "amount", "transaction amount")
    debit_col = _pick(headers, "debit", "withdrawal", "withdrawals", "money out")
    credit_col = _pick(headers, "credit", "deposit", "deposits", "money in")
    type_col = _pick(headers, "type", "transaction type")
    if not date_col or not merchant_col or not (amount_col or debit_col):
        raise ValueError("couldn't find the date, description and amount columns in that file (found: "
                         + ", ".join(headers[:12]) + ")")
    raw = []
    for row in reader:
        try:
            day = _day(row.get(date_col, ""))
        except ValueError:
            continue  # a summary or blank line
        merchant = (row.get(merchant_col) or "").strip()
        kind = (row.get(type_col) or "").strip().lower() if type_col else ""
        if debit_col:
            out, back = _money(row.get(debit_col)), _money(row.get(credit_col)) if credit_col else None
            if out is None and back is None and amount_col:
                out = _money(row.get(amount_col))
            amount = abs(out) if out else -abs(back or 0)
        else:
            amount = _money(row.get(amount_col))
        if amount is None or amount == 0:
            continue
        raw.append({"date": day, "merchant": merchant, "amount": amount, "kind": kind})
    if not raw:
        raise ValueError("found the columns but no transactions in that file")
    how = "debit and credit columns"
    if not debit_col:
        # One amount column: banks differ on whether a purchase is + or -. Purchases far outnumber refunds and
        # deposits, so the sign most rows have is the spending sign (a "sale"/"debit" type settles it if present).
        typed = [r for r in raw if re.search(r"sale|debit|purchase", r["kind"])]
        sign = (1 if sum(r["amount"] > 0 for r in typed) > len(typed) / 2 else -1) if typed else \
            (1 if sum(r["amount"] > 0 for r in raw) > len(raw) / 2 else -1)
        for r in raw:
            r["amount"] *= sign
        how = "one amount column, purchases " + ("positive" if sign > 0 else "negative")
    rows = [{"date": r["date"], "merchant": r["merchant"], "amount": r["amount"],
             "category": "Transfers" if re.search(r"payment|transfer", r["kind"]) else None} for r in raw]
    return rows, how


# ---------- periods and reports ----------

def _period(text: str, today: date | None = None) -> tuple[date, date, str]:
    """(first day, last day, label) for "this month", "last month", "this week", "last 30 days", "2026-10",
    "2026", "ytd" or "2026-10-01 to 2026-10-15"."""
    today = today or date.today()
    t = (text or "this month").lower().strip()
    if " to " in t:
        a, b = t.split(" to ", 1)
        first, last = date.fromisoformat(_day(a)), date.fromisoformat(_day(b))
        return first, last, f"{first} to {last}"
    month_start = today.replace(day=1)
    if t in ("this month", "month", "mtd"):
        return month_start, today, today.strftime("%B %Y so far")
    if t == "last month":
        last = month_start - timedelta(days=1)
        return last.replace(day=1), last, last.strftime("%B %Y")
    if t in ("this week", "week"):
        first = today - timedelta(days=today.weekday())
        return first, today, "this week"
    if t == "last week":
        first = today - timedelta(days=today.weekday() + 7)
        return first, first + timedelta(days=6), "last week"
    found = re.fullmatch(r"(?:last|past) (\d+) days?", t)
    if found:
        return today - timedelta(days=int(found.group(1)) - 1), today, f"the last {found.group(1)} days"
    if t in ("ytd", "this year", "year"):
        return today.replace(month=1, day=1), today, f"{today.year} so far"
    if re.fullmatch(r"\d{4}-\d{2}", t):
        first = date.fromisoformat(t + "-01")
        last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        return first, last, first.strftime("%B %Y")
    if re.fullmatch(r"\d{4}", t):
        return date(int(t), 1, 1), date(int(t), 12, 31), t
    raise ValueError(f"I don't know the period '{text}' (try this month, last month, 2026-09, or 2026-09-01 to 2026-09-15)")


def _in(transactions: list, first: date, last: date) -> list:
    a, b = first.isoformat(), last.isoformat()
    return [t for t in transactions if a <= t["date"] <= b]


def _spent(transactions: list) -> float:
    return sum(t["amount"] for t in transactions if t["category"] not in NOT_SPENDING)


def _by(transactions: list, key) -> dict:
    out: dict[str, float] = {}
    for t in transactions:
        if t["category"] not in NOT_SPENDING:
            out[key(t)] = out.get(key(t), 0) + t["amount"]
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def recurring(transactions: list, today: date | None = None) -> list[dict]:
    """Charges that come back about monthly (or weekly, or yearly) at a similar price: subscriptions and bills."""
    today = today or date.today()
    groups: dict[str, list] = {}
    for t in transactions:
        if t["amount"] > 0 and t["category"] not in NOT_SPENDING:
            groups.setdefault(_merchant_key(t["merchant"]), []).append(t)
    found = []
    for key, items in groups.items():
        if len(items) < 2 or not key:
            continue
        items.sort(key=lambda t: t["date"])
        days = [(date.fromisoformat(b["date"]) - date.fromisoformat(a["date"])).days for a, b in zip(items, items[1:])]
        gap = sorted(days)[len(days) // 2]
        every = next((name for name, (lo, hi) in {"weekly": (6, 8), "monthly": (27, 34), "yearly": (355, 375)}.items()
                      if lo <= gap <= hi), None)
        amounts = [t["amount"] for t in items[-4:]]
        if every and max(amounts) - min(amounts) <= max(2.0, .15 * max(amounts)):
            last = date.fromisoformat(items[-1]["date"])
            stale = (today - last).days > gap * 1.6   # stopped: probably cancelled
            found.append({"merchant": items[-1]["merchant"], "every": every, "amount": amounts[-1],
                          "last": items[-1]["date"], "times": len(items), "active": not stale,
                          "yearly_cost": amounts[-1] * {"weekly": 52, "monthly": 12, "yearly": 1}[every]})
    return sorted(found, key=lambda r: -r["yearly_cost"])


def report(data: dict, period: str = "this month", today: date | None = None) -> str:
    today = today or date.today()
    first, last, label = _period(period, today)
    rows = _in(data["transactions"], first, last)
    if not rows:
        return f"No transactions for {label}." + ("" if data["transactions"] else
                                                   " The ledger is empty: import a statement or add some spending.")
    span = (last - first).days + 1
    before = _in(data["transactions"], first - timedelta(days=span), first - timedelta(days=1))
    total, prev = _spent(rows), _spent(before)
    lines = [f"Spent {fmt(total)} in {label} ({len([t for t in rows if t['category'] not in NOT_SPENDING])} purchases)"
             + (f"; the {span} days before: {fmt(prev)} ({_change(total, prev)})" if before else ".")]
    income = -sum(t["amount"] for t in rows if t["category"] == "Income")
    if income > 0:
        lines.append(f"Income: {fmt(income)}; left over: {fmt(income - total)}.")
    lines.append("By category:")
    budgets = data["budgets"]
    # budgets are monthly: a calendar month (or the month so far) gets the whole budget, other spans a share of it
    month_share = 1.0 if first.day == 1 and span <= 31 else span / 30.44
    for category, amount in _by(rows, lambda t: t["category"]).items():
        budget = budgets.get(category)
        note = ""
        if budget:
            allowed = budget * month_share
            note = f"  [budget {fmt(allowed)}: {'OVER by ' + fmt(amount - allowed) if amount > allowed else fmt(allowed - amount) + ' left'}]"
        lines.append(f"  {category}: {fmt(amount)}{note}")
    lines.append("Top merchants: " + ", ".join(f"{m} {fmt(a)}" for m, a in list(
        _by(rows, lambda t: t["merchant"][:30]).items())[:8]))
    big = sorted([t for t in rows if t["category"] not in NOT_SPENDING], key=lambda t: -t["amount"])[:5]
    lines.append("Biggest: " + "; ".join(f"{t['date'][5:]} {t['merchant'][:30]} {fmt(t['amount'])}" for t in big))
    guessed = sum(1 for t in rows if t.get("guessed"))
    if guessed:
        lines.append(f"({guessed} transactions had no clear category and are under Other: categorise them with "
                     "spend_categorize.)")
    return "\n".join(lines)


def category_series(data: dict, period: str = "this month", today: date | None = None) -> tuple[str, list, list, float]:
    """(period label, categories, amounts, total spent) for a by-category chart, biggest first; categories that come
    to nothing or less (all refunds) are left out."""
    first, last, label = _period(period, today)
    by = {c: round(a, 2) for c, a in _by(_in(data["transactions"], first, last), lambda t: t["category"]).items() if a > 0}
    return label, list(by), list(by.values()), round(sum(by.values()), 2)


def fmt(amount: float) -> str:
    return f"-${-amount:,.2f}" if amount < 0 else f"${amount:,.2f}"


def _change(now: float, then: float) -> str:
    if not then:
        return "nothing before"
    pct = (now - then) / then * 100
    return f"{'up' if pct >= 0 else 'down'} {abs(pct):.0f}%"


def _readable(path: str) -> str:
    real = files.resolve(path)
    if not os.path.isfile(real):
        raise ValueError(f"No file at {real}. Use find_files to locate it.")
    if files.is_sensitive(real) or not files.is_allowed(real):
        raise ValueError(f"{real} is outside the folders Jarvis may use; ask the user to put it in Downloads or "
                         "Documents.")
    return real


# ---------- the tools ----------

def spending_tools(agent, tool, text_prop) -> dict:
    """The toolkit for standing.py: {name: (schema, handler)}."""
    TEXT = text_prop

    def add(i: dict) -> str:
        items = i.get("transactions") or []
        if isinstance(items, dict):
            items = [items]
        rows, problems = [], []
        for item in items[:500]:
            try:
                amount = _money(item.get("amount"))
                if amount is None:
                    raise ValueError("no amount")
                rows.append({"date": _day(item.get("date") or date.today().isoformat()), "amount": amount,
                             "merchant": item.get("merchant") or item.get("what") or "", "category": item.get("category"),
                             "note": item.get("note", ""), "account": item.get("account", "")})
            except ValueError as e:
                problems.append(f"{item.get('merchant') or item}: {e}")
        if not rows:
            return "Nothing added. " + "; ".join(problems[:5])
        with _lock:
            data = _load()
            added, dupes, unknown = _add(data, rows, str(i.get("source") or "told me")[:40])
            _save(data)
        return (f"Added {added}" + (f", skipped {dupes} already in the ledger" if dupes else "")
                + (f". Put under Other for now (no clear category): {', '.join(sorted(set(unknown))[:15])}" if unknown else "")
                + (f". Couldn't add: {'; '.join(problems[:5])}" if problems else "") + ".")

    def import_csv(i: dict) -> str:
        path = _readable(i.get("path", ""))
        with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
            text = f.read(5_000_000)
        rows, how = parse_statement(text)
        account = str(i.get("account") or os.path.splitext(os.path.basename(path))[0])[:40]
        for r in rows:
            r["account"] = account
        with _lock:
            data = _load()
            added, dupes, unknown = _add(data, rows, "statement")
            _save(data)
        spread = f"{min(r['date'] for r in rows)} to {max(r['date'] for r in rows)}"
        top = sorted({u for u in unknown}, key=lambda m: -unknown.count(m))[:25]
        return (f"Imported {added} transactions from {os.path.basename(path)} ({spread}; {how})"
                + (f"; skipped {dupes} already imported" if dupes else "") + "."
                + (f"\nNo clear category (under Other for now), most frequent first: {'; '.join(top)}. "
                   "Ask the user about any you can't tell, then use spend_categorize." if top else ""))

    def categorize(i: dict) -> str:
        category = next((c for c in CATEGORIES if c.lower() == str(i.get("category", "")).lower().strip()), None)
        if not category:
            return f"category must be one of: {', '.join(CATEGORIES)}."
        with _lock:
            data = _load()
            tid = str(i.get("id", "")).strip()
            if tid:
                hit = [t for t in data["transactions"] if t["id"] == tid]
            else:
                key = _merchant_key(str(i.get("merchant", "")))
                if not key:
                    return "Give a merchant (or a transaction id)."
                data["rules"][key] = category   # from now on too
                hit = [t for t in data["transactions"] if key in _merchant_key(t["merchant"])]
            for t in hit:
                t["category"], t["guessed"] = category, False
            _save(data)
        if tid and not hit:
            return f"No transaction with id {tid}."
        return (f"{len(hit)} transaction(s) now under {category}"
                + ("" if tid else f", and future ones from '{i.get('merchant')}' will be too") + ".")

    def transactions(i: dict) -> str:
        data = _load()
        try:
            first, last, label = _period(i.get("period") or "last 30 days")
        except ValueError as e:
            return str(e)
        rows = _in(data["transactions"], first, last)
        words = str(i.get("search", "")).lower().split()
        category = str(i.get("category", "")).lower().strip()
        rows = [t for t in rows if all(w in (t["merchant"] + " " + t["note"]).lower() for w in words)
                and (not category or t["category"].lower() == category)]
        if not rows:
            return f"No matching transactions in {label}."
        shown = rows[-MAX_ROWS_SHOWN:]
        return (f"{len(rows)} transaction(s) in {label}" + (f" (latest {MAX_ROWS_SHOWN})" if len(rows) > len(shown) else "")
                + f", total {fmt(sum(t['amount'] for t in rows))}:\n" + "\n".join(
                    f"[{t['id']}] {t['date']} {t['merchant'][:40]} {fmt(t['amount'])} {t['category']}"
                    + (f" ({t['note']})" if t["note"] else "") for t in shown))

    def remove(i: dict) -> str:
        tid = str(i.get("id", "")).strip()
        with _lock:
            data = _load()
            gone = [t for t in data["transactions"] if t["id"] == tid]
            if not gone:
                return f"No transaction with id {tid}."
            data["transactions"] = [t for t in data["transactions"] if t["id"] != tid]
            _save(data)
        t = gone[0]
        return f"Removed {t['date']} {t['merchant']} {fmt(t['amount'])}."

    def budget(i: dict) -> str:
        category = next((c for c in CATEGORIES if c.lower() == str(i.get("category", "")).lower().strip()), None)
        if not category and str(i.get("category", "")).lower().strip() not in ("total", "all", "overall"):
            return f"category must be one of: {', '.join(CATEGORIES)} (or 'total')."
        category = category or "Total"
        amount = _money(i.get("monthly"))
        with _lock:
            data = _load()
            if not amount:
                data["budgets"].pop(category, None)
            else:
                data["budgets"][category] = abs(amount)
            _save(data)
            budgets = dict(data["budgets"])
        listed = ", ".join(f"{c} {fmt(a)}" for c, a in budgets.items()) or "none"
        return (f"{'Removed the' if not amount else 'Set the'} {category} budget"
                + (f" to {fmt(abs(amount))} a month" if amount else "") + f". Budgets: {listed}.")

    def spend_report(i: dict) -> str:
        data = _load()
        try:
            text = report(data, i.get("period") or "this month")
        except ValueError as e:
            return str(e)
        total_budget = data["budgets"].get("Total")
        if total_budget and (i.get("period") or "this month") in ("this month", "month", "mtd"):
            today = date.today()
            spent = _spent(_in(data["transactions"], today.replace(day=1), today))
            days_in = ((today.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)).day
            pace = spent / today.day * days_in
            text += (f"\nMonthly budget {fmt(total_budget)}: {fmt(spent)} spent, on pace for {fmt(pace)}"
                     + (" (over)" if pace > total_budget else "") + ".")
        return text

    def subscriptions(i: dict) -> str:
        found = recurring(_load()["transactions"])
        if not found:
            return "No repeating charges found yet (it needs at least two of the same charge)."
        live = [r for r in found if r["active"]]
        lines = [f"- {r['merchant'][:40]}: {fmt(r['amount'])} {r['every']} (about {fmt(r['yearly_cost'])} a year; "
                 f"last {r['last']}, {r['times']}x)" + ("" if r["active"] else " - seems to have stopped") for r in found[:30]]
        return (f"{len(live)} active repeating charges, about {fmt(sum(r['yearly_cost'] for r in live))} a year:\n"
                + "\n".join(lines))

    def chart(i: dict) -> str:
        try:
            label, cats, amounts, total = category_series(_load(), i.get("period") or "this month")
        except ValueError as e:
            return str(e)
        if not cats:
            return f"No spending for {label}, so there's no chart to show."
        events.emit("chart", agent=getattr(agent, "id", str(agent)), title=f"Spending by category · {label} · {fmt(total)}"[:120],
                    kind="bar", labels=[c[:24] for c in cats[:20]], values=amounts[:20], unit="$")
        return (f"Shown on the dashboard: spending by category for {label} ({fmt(total)} in {len(cats)} categories). "
                "Telegram doesn't show charts, so still give the numbers in your message.")

    item = {"type": "object", "properties": {
        "date": {"type": "string", "description": "YYYY-MM-DD (default today)"},
        "amount": {"type": "number", "description": "Spent is positive; a refund or income is negative"},
        "merchant": TEXT, "category": {"type": "string", "enum": list(CATEGORIES)}, "note": TEXT,
        "account": {"type": "string", "description": "e.g. 'Chase card'"}}, "required": ["amount", "merchant"]}
    period = {"type": "string", "description": "this month (default), last month, this week, last week, "
              "last 30 days, 2026-09, 2026, ytd, or 2026-09-01 to 2026-09-15"}
    return {
        "spend_add": (tool("spend_add", "Add spending to the ledger: what the user tells you (\"$14 on lunch\"), or "
                           "each line of a receipt or screenshot you read with view_file. Duplicates are skipped.",
                           {"transactions": {"type": "array", "items": item},
                            "source": {"type": "string", "description": "e.g. 'receipt', 'screenshot', 'told me'"}},
                           ["transactions"]), add),
        "spend_import": (tool("spend_import", "Import a bank or credit card statement saved as CSV (from the bank's "
                              "website: Download / Export transactions). Works with most banks' formats; importing "
                              "the same statement again skips what's already there.",
                              {"path": TEXT, "account": {"type": "string", "description": "e.g. 'Chase checking' "
                               "(default: the file's name)"}}, ["path"]), import_csv),
        "spend_categorize": (tool("spend_categorize", "Put a merchant's transactions under a category, now and from "
                                  "then on (learn the user's corrections), or one transaction by its id.",
                                  {"merchant": TEXT, "id": TEXT, "category": {"type": "string", "enum": list(CATEGORIES)}},
                                  ["category"]), categorize),
        "spend_report": (tool("spend_report", "Spending for a period: total and the change from the period before, "
                              "by category against the budgets, top merchants, biggest purchases, and income.",
                              {"period": period}), spend_report),
        "spend_transactions": (tool("spend_transactions", "List transactions (with ids) for a period, optionally only "
                                    "matching words or a category.",
                                    {"period": period, "search": TEXT, "category": TEXT}), transactions),
        "spend_budget": (tool("spend_budget", "Set a monthly budget for a category, or 'total' for everything; 0 "
                              "removes it.", {"category": TEXT, "monthly": {"type": "number"}},
                              ["category", "monthly"]), budget),
        "spend_subscriptions": (tool("spend_subscriptions", "Repeating charges (subscriptions, bills) found in the "
                                     "ledger, with what each costs a year and whether it seems to have stopped."),
                                subscriptions),
        "spend_remove": (tool("spend_remove", "Remove one transaction by its id (one that was added by mistake).",
                              {"id": TEXT}, ["id"]), remove),
        "spending_chart": (tool("spending_chart", "Show spending by category for a period as a bar chart in your chat "
                                "on the dashboard.", {"period": period}), chart),
    }
