"""One-off: copy the Notion Trading Journal entries in tools/notion_trades.json into TradeLog.

    .venv\\Scripts\\python.exe -X utf8 -m tools.notion_tradelog            dry run: shows what it would do, writes nothing
    .venv\\Scripts\\python.exe -X utf8 -m tools.notion_tradelog --apply    does it (backs the journal up first)
    .venv\\Scripts\\python.exe -X utf8 -m tools.notion_tradelog --undo     puts the last backup back

Signs in to TradeLog as the user with the TRADELOG_* settings in .env (the same ones Frank reads with).

- A Notion trade is matched to the TradeLog trade it describes: same instrument, entry within MATCH_MIN minutes
  (times compared in New York time). Its copy-traded twins on other accounts get the same journal.
- Only journal fields that are still empty are filled, and only with a value TradeLog already has: a tag that
  isn't one of the field's options, or a Notion column with no TradeLog field, is listed as a mismatch and left
  out. Options TradeLog has that Notion never uses are listed too.
- A Notion trade with no matching TradeLog trade is listed, not added (it has no prices or P&L).
- A "No Trades Taken" day becomes a TradeLog day note (added to that day's note if there is one).
- Running it again skips what it already did.
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "tools", "notion_trades.json")
BACKUPS = os.path.join(ROOT, "memory", "tradelog_backups")
MARKET_TZ = "America/New_York"
MATCH_MIN = 20       # a Notion entry time and a TradeLog fill this far apart are the same trade
TWIN_MIN = 2         # copy-traded fills on other accounts within this of the matched one

# Notion column -> (TradeLog default field id, TradeLog default field name). Found by id, then by name.
FIELD_MAP = {
    "FVG/IFVG": ("fvg", "FVG / IFVG"),
    "LS": ("ls", "LS (Liquidity Sweep)"),
    "DOL": ("dol", "DOL (Draw on Liquidity)"),
    "HTF Narrative?": ("htf", "HTF Narrative"),
    "LTF Narrative?": ("ltf", "LTF Narrative"),
    "Model?": ("entryModel", "Entry Model"),
    "Equilibrium": ("equilibrium", "Equilibrium"),
    "SMT": ("smt", "SMT"),
    "RR": ("rr", "RR"),
    "Early/Late Entry?": ("timing", "Early / Late Entry"),
    "What time?": ("whatTime", "What time?"),
    "Result": ("result", "Result"),
    "Trades should've taken": ("tradeReview", "Trade review"),
    "Did I follow my rules?": ("followedRules", "Did I follow my rules?"),
    "Feeling in trade?": ("feelIn", "Feeling in trade"),
    "Feeling after the trade?": ("feelAfter", "Feeling after"),
    "Trade Management": ("tradeMgmt", "Trade management"),
    "Stop Loss": ("stop", "Stop Loss"),
}
# Notion columns used for matching or the note, not a journal field.
NOT_FIELDS = {"notion_id", "Name", "Date", "Asset?", "Contracts", "Things to note for next trade"}


def _norm(s) -> str:
    return " ".join(str(s).replace("’", "'").replace("‘", "'").split()).casefold()


# ---------- times ----------

def _zone(name: str):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:  # no tz database (Windows without tzdata): read stamps as New York wall clock
        return None


def _clock(text: str, pm_hint: bool = False) -> tuple[int, int] | None:
    found = re.search(r"(\d{1,2}):(\d{2})(?::\d{2})?\s*([ap]\.?m\.?)?", str(text or ""), re.IGNORECASE)
    if not found:
        return None
    hour, minute, ampm = int(found.group(1)), int(found.group(2)), (found.group(3) or "").lower()
    if ampm.startswith("p") and hour < 12:
        hour += 12
    elif ampm.startswith("a") and hour == 12:
        hour = 0
    elif not ampm and pm_hint and hour < 12:
        hour += 12
    return hour, minute


def notion_when(entry: dict) -> datetime | None:
    """When a Notion trade was entered, New York wall clock. Asia-session times without am/pm are evening."""
    pm = "asia" in _norm(entry.get("Name", "")) or _norm(entry.get("PO3", "")).endswith("pm")
    hm = _clock(entry.get("What time?"), pm_hint=pm)
    if not hm or not entry.get("Date"):
        return None
    return datetime.fromisoformat(entry["Date"]).replace(hour=hm[0], minute=hm[1])


def trade_when(trade: dict, data_tz: str | None) -> datetime | None:
    """A TradeLog trade's entry, re-expressed in New York wall clock (stamps are stored in the zone recorded)."""
    stamp = str(trade.get("entryTime") or "")
    hm = _clock(stamp)
    found = re.search(r"(\d{4})-(\d{2})-(\d{2})", stamp)
    if found:
        day = datetime(int(found.group(1)), int(found.group(2)), int(found.group(3)))
    else:
        us = re.search(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", stamp)
        if us:
            year = int(us.group(3)) + (2000 if len(us.group(3)) == 2 else 0)
            day = datetime(year, int(us.group(1)), int(us.group(2)))
        elif trade.get("dateISO"):
            day = datetime.fromisoformat(trade["dateISO"])
        else:
            return None
    if not hm:
        return None
    when = day.replace(hour=hm[0], minute=hm[1])
    src, ny = _zone(trade.get("tz") or data_tz or MARKET_TZ), _zone(MARKET_TZ)
    if src and ny and src != ny:
        when = when.replace(tzinfo=src).astimezone(ny).replace(tzinfo=None)
    return when


# ---------- fields ----------

def _find_field(fields: list, column: str) -> dict | None:
    fid, fname = FIELD_MAP.get(column, (None, column))
    by_id = next((f for f in fields if f.get("id") == fid), None) if fid else None
    return by_id or next((f for f in fields if _norm(f.get("name", "")) in (_norm(fname), _norm(column))), None)


def _option(field: dict, value) -> str | None:
    """The field's own spelling of `value`, or None when TradeLog has no such option."""
    want = _norm(value)
    return next((o for o in field.get("options") or [] if _norm(o) == want), None)


MGMT = {"full target": ["full target"], "full stop": ["full stop"], "stopped be": ["moved to be", "stopped be"],
        "trailed stop": ["trailed stop", "trailed out"], "partial": ["partial", "partial + runner"],
        "no trades": ["no trades"]}


def field_value(field: dict, column: str, value, trade: dict | None):
    """(value to store, mismatch text or None). value None = leave the field alone."""
    kind = field.get("type")
    if value in (None, "", []):
        return None, None
    if column == "Stop Loss":   # Notion has points; TradeLog's stop field is a price
        if field.get("role") == "stop":
            if not trade or not trade.get("entryPrice") or trade.get("direction") not in ("Long", "Short"):
                return None, None
            sign = -1 if trade["direction"] == "Long" else 1
            return round(float(trade["entryPrice"]) + sign * float(value), 2), None
        kind = "number"
    if kind == "yesno":
        word = _norm(value)
        if word.startswith("yes"):
            return "Yes", None
        if word.startswith("no"):
            return "No", None
        return None, f"{column}: \"{value}\" isn't Yes or No"
    if kind == "number":
        try:
            return float(value), None
        except (TypeError, ValueError):
            return None, f"{column}: \"{value}\" isn't a number"
    if kind == "text":
        return str(value), None
    if kind == "select":
        own = _option(field, value)
        if not own and column == "Trade Management":
            own = next((o for alt in MGMT.get(_norm(value), []) for o in [_option(field, alt)] if o), None)
        return (own, None) if own else (None, f"{column} → {field.get('name')}: \"{value}\" isn't a TradeLog option")
    if kind == "multi":
        values = value if isinstance(value, list) else [value]
        kept = [o for o in (_option(field, v) for v in values) if o]
        missing = [v for v in values if not _option(field, v)]
        miss = f"{column} → {field.get('name')}: {', '.join(chr(34) + m + chr(34) for m in missing)} not TradeLog options" \
            if missing else None
        return (kept or None), miss
    return None, f"{column}: TradeLog field type {kind} not handled"


# ---------- the plan ----------

def plan(entries: list, trades: list, prefs: dict, notion_options: dict | None = None) -> dict:
    """Work out every change without writing anything."""
    fields = prefs.get("fields") or []
    data_tz = prefs.get("dataTz")
    out = {"updates": {}, "matched": [], "unmatched": [], "skipped": [], "notes": [], "mismatches": [],
           "no_field": set(), "unused_options": []}
    claimed = {t.get("id") for t in trades if (t.get("notion") or "")}
    done_notion = {t.get("notion") for t in trades if t.get("notion")}
    done_notion |= {n.get("notion") for n in prefs.get("dayNotes") or [] if isinstance(n, dict) and n.get("notion")}
    whens = {t.get("id"): trade_when(t, data_tz) for t in trades}
    for entry in entries:
        nid = entry.get("notion_id")
        if nid in done_notion:
            out["skipped"].append(entry)
            continue
        if _norm(entry.get("Result", "")) == "no trades taken":
            out["notes"].append(entry)
            continue
        when, asset = notion_when(entry), _norm(entry.get("Asset?", ""))
        best, gap = None, None
        for t in trades:
            tw = whens.get(t.get("id"))
            if t.get("id") in claimed or not tw or not when:
                continue
            if asset and _norm(t.get("product", "")) != asset:
                continue
            diff = abs((tw - when).total_seconds()) / 60
            if diff <= MATCH_MIN and (gap is None or diff < gap):
                best, gap = t, diff
        if not best:
            out["unmatched"].append(entry)
            continue
        twins = [t for t in trades if t.get("id") not in claimed and t.get("dateISO") == best.get("dateISO")
                 and t.get("product") == best.get("product") and t.get("direction") == best.get("direction")
                 and whens.get(t.get("id")) and abs((whens[t["id"]] - whens[best["id"]]).total_seconds()) <= TWIN_MIN * 60]
        changes, misses = {}, []
        for column, value in entry.items():
            if column in NOT_FIELDS:
                continue
            field = _find_field(fields, column)
            if not field:
                out["no_field"].add(column)
                continue
            if (best.get("fields") or {}).get(field["id"]) not in (None, "", []):
                continue   # already filled in TradeLog: keep it
            stored, miss = field_value(field, column, value, best)
            if miss:
                misses.append(miss)
            if stored is not None:
                changes[field["id"]] = stored
        note = (entry.get("Things to note for next trade") or "").strip()
        for t in twins:
            claimed.add(t["id"])
            out["updates"][t["id"]] = {"fields": changes, "note": note, "notion": nid}
        out["matched"].append((entry, best, len(twins), changes))
        out["mismatches"] += [f"{entry['Date']} {entry.get('What time?', '')}: {m}" for m in misses]
    # tags TradeLog has that the Notion journal doesn't, for the same fields
    for column, options in (notion_options or {}).items():
        field = _find_field(fields, column)
        if field and field.get("type") in ("select", "multi"):
            known = {_norm(x) for x in options} | {alt for x in options for alt in MGMT.get(_norm(x), [])
                                                    if column == "Trade Management"}
            extra = [o for o in field.get("options") or [] if _norm(o) not in known]
            if extra:
                out["unused_options"].append(f"{field.get('name')}: {', '.join(extra)}")
    return out


def note_text(entry: dict) -> str:
    bits = [f"{label}: {entry[key]}" for key, label in (
        ("Did I follow my rules?", "Followed my rules"), ("Fomo?", "FOMO"), ("Hesitated?", "Hesitated"),
        ("Revenge Trade?", "Revenge trade"), ("Win the day psych wise?", "Won the day psych-wise")) if entry.get(key)]
    return "No trades (from Notion)." + (" " + ". ".join(bits) + "." if bits else "")


def build(trades: list, prefs: dict, p: dict) -> tuple[list, dict]:
    """The new trades and prefs with the plan applied (nothing is removed)."""
    new_trades = []
    for t in trades:
        u = p["updates"].get(t.get("id"))
        if u:
            t = dict(t, fields={**(t.get("fields") or {}), **u["fields"]}, notion=u["notion"])
            if u["note"] and u["note"] not in (t.get("note") or ""):
                t["note"] = ((t.get("note") or "").rstrip() + "\n\n" + u["note"]).strip()
        new_trades.append(t)
    notes = [dict(n) for n in prefs.get("dayNotes") or [] if isinstance(n, dict)]
    for entry in p["notes"]:
        text, same_day = note_text(entry), next((n for n in notes if n.get("date") == entry["Date"]), None)
        if same_day:
            if text not in (same_day.get("note") or ""):
                same_day["note"] = ((same_day.get("note") or "").rstrip() + "\n\n" + text).strip()
            same_day.setdefault("notion", entry["notion_id"])
        else:
            notes.append({"id": f"notion-{entry['notion_id'][:8]}", "date": entry["Date"], "reason": "",
                          "note": text, "screenshots": [], "notion": entry["notion_id"]})
    return new_trades, dict(prefs, dayNotes=notes)


# ---------- TradeLog ----------

def _env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    return "" if value.startswith("your_") else value


def _session() -> tuple[str, str, str, str]:
    url, key = _env("TRADELOG_SUPABASE_URL").rstrip("/"), _env("TRADELOG_SUPABASE_ANON_KEY")
    if not (url and key and _env("TRADELOG_EMAIL") and _env("TRADELOG_PASSWORD")):
        sys.exit("TradeLog isn't connected: set the TRADELOG_* settings in .env (or the dashboard Setup tab).")
    req = urllib.request.Request(f"{url}/auth/v1/token?grant_type=password",
                                 data=json.dumps({"email": _env("TRADELOG_EMAIL"),
                                                  "password": _env("TRADELOG_PASSWORD")}).encode(),
                                 headers={"apikey": key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        s = json.loads(resp.read())
    return url, key, s["access_token"], s["user"]["id"]


def _call(method: str, path: str, auth: tuple, body: dict | None = None):
    url, key, token, _ = auth
    req = urllib.request.Request(f"{url}/rest/v1/{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"apikey": key, "Authorization": f"Bearer {token}",
                                          "Content-Type": "application/json", "Prefer": "return=representation"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read() or b"null")


def _load(auth) -> dict:
    rows = _call("GET", f"journals?select=trades,prefs,updated_at&user_id=eq.{auth[3]}", auth)
    if not rows:
        sys.exit("No TradeLog journal found for this login.")
    return rows[0]


def _save(auth, trades: list, prefs: dict, expect_updated: str) -> None:
    """One write for both columns, and only if nobody saved since we read (else TradeLog changed underneath us)."""
    rows = _call("PATCH", f"journals?user_id=eq.{auth[3]}&updated_at=eq.{urllib.parse.quote(expect_updated)}", auth,
                 {"trades": trades, "prefs": prefs, "updated_at": datetime.utcnow().isoformat() + "Z"})
    if not rows:
        sys.exit("TradeLog changed while this ran (is it open somewhere?). Nothing was written; run it again.")


def _report(p: dict, entries: list) -> str:
    lines = [f"Notion entries: {len(entries)}"]
    for entry, best, twins, changes in p["matched"]:
        lines.append(f"  ✅ {entry['Date']} {entry.get('What time?', '')} {entry.get('Name', '')} ({entry.get('Result')})"
                     f" → TradeLog {best.get('product')} {best.get('direction')} {best.get('entryTime')} "
                     f"pnl ${best.get('pnl')}" + (f" + {twins - 1} copy-traded" if twins > 1 else "")
                     + f": {len(changes)} field(s)")
    for entry in p["unmatched"]:
        lines.append(f"  ❓ {entry['Date']} {entry.get('What time?', '')} {entry.get('Name', '')} ({entry.get('Result')}):"
                     " no TradeLog trade within "
                     f"{MATCH_MIN} min, not added")
    for entry in p["notes"]:
        lines.append(f"  📝 {entry['Date']} no trades → day note")
    if p["skipped"]:
        lines.append(f"  ⏭ {len(p['skipped'])} already imported")
    if p["mismatches"]:
        lines.append("\nNotion tags TradeLog doesn't have (left blank):")
        lines += [f"  • {m}" for m in p["mismatches"]]
    if p["no_field"]:
        lines.append("\nNotion columns with no TradeLog field (left out): " + ", ".join(sorted(p["no_field"])))
    if p["unused_options"]:
        lines.append("\nTradeLog options the Notion journal doesn't have:")
        lines += [f"  • {u}" for u in p["unused_options"]]
    return "\n".join(lines)


def main(argv: list) -> None:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(ROOT, ".env"))
    auth = _session()
    if "--undo" in argv:
        files = sorted(f for f in os.listdir(BACKUPS) if f.endswith(".json")) if os.path.isdir(BACKUPS) else []
        if not files:
            sys.exit("No backup to restore.")
        with open(os.path.join(BACKUPS, files[-1]), encoding="utf-8") as f:
            saved = json.load(f)
        row = _load(auth)
        _save(auth, saved["trades"], saved["prefs"], row["updated_at"])
        print(f"Restored TradeLog from {files[-1]}. Reload TradeLog.")
        return
    with open(DATA, encoding="utf-8") as f:
        data = json.load(f)
    entries = data["entries"]
    row = _load(auth)
    trades, prefs = row.get("trades") or [], row.get("prefs") or {}
    if not prefs.get("fields"):
        sys.exit("TradeLog hasn't saved its journal fields yet: open TradeLog once, then run this again.")
    p = plan(entries, trades, prefs, data.get("notion_options"))
    print(_report(p, entries))
    if "--apply" not in argv:
        print("\nDry run: nothing written. Close TradeLog in every browser tab, then run again with --apply.")
        return
    if not p["updates"] and not p["notes"]:
        print("\nNothing to write.")
        return
    os.makedirs(BACKUPS, exist_ok=True)
    backup = os.path.join(BACKUPS, f"tradelog-{time.strftime('%Y%m%d-%H%M%S')}.json")
    with open(backup, "w", encoding="utf-8") as f:
        json.dump({"trades": trades, "prefs": prefs}, f)
    new_trades, new_prefs = build(trades, prefs, p)
    if len(new_trades) != len(trades):
        sys.exit("Refusing to write: the trade count would change.")
    _save(auth, new_trades, new_prefs, row["updated_at"])
    print(f"\nWritten. Backup: {backup} (undo with --undo). Reload TradeLog to see it.")


if __name__ == "__main__":
    main(sys.argv[1:])
