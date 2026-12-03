"""Flight searches over a whole range of dates, for Turk (the travel specialist), in plain code so no date costs
Claude anything.

1. Google Flights' price calendar (a hidden browser on this PC, the same calendar you see when you pick a date):
   the lowest fare for every day in one go. Not an official API, so it can stop working; then step 2 covers it.
2. Duffel (DUFFEL_ACCESS_TOKEN in .env, free to search): live offers straight from the airlines. Used for the days
   the calendar didn't give, and for a live check of the cheapest days: nonstop first, then 1 connection, then 2.
3. Connections are checked against sensible minimum layovers, and the best flight per day is kept: fewest stops,
   then price.

Duffel is only ever asked for offers (POST /air/offer_requests). This module has no way to book or pay: that's
on purpose, whatever an agent is told.
"""
import gzip
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

DUFFEL_URL = "https://api.duffel.com/air/offer_requests?return_offers=true&supplier_timeout=20000"
DUFFEL_VERSION = "v2"
PARALLEL = 6          # Duffel searches at once
LIVE_DAYS = 8         # cheapest calendar days checked live
LEG_DAYS = 2          # without Duffel: the cheapest days whose actual flights (out and back) are read from Google
MAX_DAYS = 62         # most days one scan covers
CALENDAR_TIMEOUT_S = 90

# Minimum time between landing and the next take-off.
MIN_LAYOVER = 60                # same airport and terminal, domestic or international
MIN_LAYOVER_INTO_US = 120       # landing in the US from abroad: customs and re-checking bags
MIN_LAYOVER_TERMINALS = 120     # changing terminals (LHR, JFK, CDG ...)
LONG_LAYOVER = 6 * 60           # flagged as long
CABINS = ("economy", "premium_economy", "business", "first")

_calendar_lock = threading.Lock()


class SearchProblem(Exception):
    pass


# ---------- dates ----------

def days_between(start: date, end: date) -> list[date]:
    n = (end - start).days + 1
    return [start + timedelta(days=i) for i in range(max(0, min(n, MAX_DAYS)))]


# ---------- Google Flights' price calendar ----------

def _calendar_url(origin: str, destination: str, first: date, nights: int | None) -> str:
    words = f"Flights from {origin} to {destination} on {first.isoformat()}"
    words += f" through {(first + timedelta(days=nights)).isoformat()}" if nights else " one way"
    return "https://www.google.com/travel/flights?" + urllib.parse.urlencode({"q": words, "curr": "USD", "hl": "en"})


DEBUG_SHOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "memory", "flights_calendar.png")
last_problem = ""   # why the calendar couldn't be read last time (shown to Turk, and by the test below)


def _cell_price(text: str) -> int | None:
    found = re.search(r"\$\s?([\d,]+)", text or "") or re.search(r"([\d,]{2,})\s*(?:US dollars|USD)", text or "")
    return int(found.group(1).replace(",", "")) if found else None


def calendar_prices(origin: str, destination: str, start: date, end: date, nights: int | None) -> dict[str, int]:
    """{YYYY-MM-DD: lowest price in USD} from the date picker Google Flights shows (round trip prices are for
    `nights`). Empty when the page couldn't be read (the reason is in last_problem, and what the page looked like in
    memory/flights_calendar.png); never raises."""
    global last_problem
    last_problem = ""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        last_problem = "Playwright isn't installed (pip install playwright, then playwright install chromium)"
        return {}
    prices: dict[str, int] = {}
    page = None
    try:
        with _calendar_lock, sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel="chrome", headless=True)
            except Exception:
                browser = p.chromium.launch(headless=True)
            try:  # a fresh, empty browser: never the user's profile. A normal Chrome's user agent: Google gives
                # "HeadlessChrome" a stripped-down page
                agent = (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                         f"Chrome/{browser.version.split('.')[0]}.0.0.0 Safari/537.36")
                page = browser.new_context(accept_downloads=False, service_workers="block", locale="en-US",
                                           user_agent=agent, viewport={"width": 1400, "height": 1000}).new_page()
                page.set_default_timeout(15000)
                page.goto(_calendar_url(origin, destination, start, nights), wait_until="domcontentloaded",
                          timeout=30000)
                for consent in ("Accept all", "I agree", "Reject all"):  # Google's cookie page, outside the US
                    button = page.get_by_role("button", name=consent)
                    if button.count():
                        button.first.click()
                        page.wait_for_load_state("domcontentloaded")
                        break
                try:
                    page.wait_for_load_state("networkidle", timeout=10000)
                except Exception:
                    pass
                opened = False
                for selector in ('input[aria-label*="Departure" i]', 'input[placeholder*="Departure" i]',
                                 '[aria-label*="Departure date" i]', 'input[aria-label*="Depart" i]'):
                    target = page.locator(selector)
                    if target.count():
                        target.first.click()
                        opened = True
                        break
                if not opened:
                    raise RuntimeError("couldn't find the departure date box on the Google Flights page")
                page.wait_for_selector("[data-iso]", timeout=20000)
                for _ in range(6):  # a month or two is shown at a time: page forward until the range is covered
                    page.wait_for_timeout(2000)  # the prices fill in after the days
                    for iso, text, label in page.eval_on_selector_all(
                            "[data-iso]", "els => els.map(e => [e.getAttribute('data-iso'), e.innerText, "
                                          "e.getAttribute('aria-label') || ''])"):
                        price = _cell_price(text) or _cell_price(label)
                        if price and start.isoformat() <= iso <= end.isoformat():
                            prices[iso] = price
                    shown = page.eval_on_selector_all("[data-iso]", "els => els.map(e => e.getAttribute('data-iso'))")
                    if not shown or max(shown) >= end.isoformat():
                        break
                    page.locator('[aria-label*="Next" i]').last.click()
                if not prices:
                    raise RuntimeError("the calendar opened but showed no prices")
            except Exception as e:
                last_problem = str(e).splitlines()[0][:200]
                try:
                    os.makedirs(os.path.dirname(DEBUG_SHOT), exist_ok=True)
                    page and page.screenshot(path=DEBUG_SHOT)
                except Exception:
                    pass
            finally:
                browser.close()
    except Exception as e:
        last_problem = last_problem or str(e).splitlines()[0][:200]
    if last_problem:
        print(f"[flights] calendar: {last_problem}")
    return prices


# ---------- the flights on one day (Google Flights' results, one way) ----------
# Google lists a round trip's return flights only after an outbound one is picked, which a page reader can't do. So
# each direction is searched on its own, one way: the flights there on the outbound day, and back on the return day.

LABEL = re.compile(r"Leaves .+? at \d")


def _day_url(origin: str, destination: str, day: date) -> str:
    return "https://www.google.com/travel/flights?" + urllib.parse.urlencode(
        {"q": f"Flights from {origin} to {destination} on {day.isoformat()} one way", "curr": "USD", "hl": "en"})


def _minutes_of(text: str) -> int:
    h = re.search(r"(\d+)\s*hr", text or "")
    m = re.search(r"(\d+)\s*min", text or "")
    return (int(h.group(1)) * 60 if h else 0) + (int(m.group(1)) if m else 0)


def parse_flight(label: str) -> dict | None:
    """One flight from Google Flights' description of it (the result's aria-label), or None."""
    price = re.search(r"From ([\d,]+) US dollars", label)
    leaves = re.search(r"Leaves (.+?) at (\d{1,2}:\d{2}\s?[AP]M) on \w+, (\w+ \d+)", label)
    arrives = re.search(r"arrives at (.+?) at (\d{1,2}:\d{2}\s?[AP]M) on \w+, (\w+ \d+)", label)
    if not (price and leaves and arrives):
        return None
    stops = re.search(r"(Nonstop|(\d+) stops?) flight", label)
    airline = re.search(r"flight with ([^.]+?)\.", label)
    duration = re.search(r"Total duration ([^.]+?)\.", label)
    layovers = re.findall(r"is an? ((?:\d+ hr)?\s?(?:\d+ min)?) (overnight )?layover at ([^.]+?)\.", label)
    short = lambda name: re.sub(r" (International )?Airport.*$", "", name).strip()
    clock = lambda t: t.replace(" ", "").lower().replace("am", "a").replace("pm", "p")
    flight = {"price": int(price.group(1).replace(",", "")), "airline": airline.group(1) if airline else "?",
              "stops": 0 if not stops or stops.group(1) == "Nonstop" else int(stops.group(2) or 1),
              "from": short(leaves.group(1)), "to": short(arrives.group(1)),
              "depart": clock(leaves.group(2)), "arrive": clock(arrives.group(2)),
              "next_day": leaves.group(3) != arrives.group(3), "duration": duration.group(1) if duration else "",
              "via": ", ".join(short(place) for _, _, place in layovers), "notes": []}
    for wait, overnight, place in layovers:
        if _minutes_of(wait) and _minutes_of(wait) < MIN_LAYOVER:
            return None  # too tight to make
        if overnight:
            flight["notes"].append(f"⚠️ overnight in {short(place)}")
        elif _minutes_of(wait) > LONG_LAYOVER:
            flight["notes"].append(f"⚠️ long layover in {short(place)}")
    return flight


def day_flights(origin: str, destination: str, day: date, keep: int = 5) -> tuple[list[dict], str]:
    """(flights from origin to destination on day, fewest stops then cheapest, one-way prices; problem or "")."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return [], "Playwright isn't installed"
    labels, problem = [], ""
    try:
        with _calendar_lock, sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel="chrome", headless=True)
            except Exception:
                browser = p.chromium.launch(headless=True)
            try:
                agent = (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                         f"Chrome/{browser.version.split('.')[0]}.0.0.0 Safari/537.36")
                page = browser.new_context(accept_downloads=False, service_workers="block", locale="en-US",
                                           user_agent=agent, viewport={"width": 1400, "height": 1000}).new_page()
                page.goto(_day_url(origin, destination, day), wait_until="domcontentloaded", timeout=30000)
                for consent in ("Accept all", "I agree"):
                    button = page.get_by_role("button", name=consent)
                    if button.count():
                        button.first.click()
                        break
                try:
                    page.wait_for_function("() => [...document.querySelectorAll('[aria-label]')].some("
                                           "e => /Leaves .+ at \\d/.test(e.getAttribute('aria-label')))", timeout=25000)
                except Exception:
                    pass
                labels = page.eval_on_selector_all("[aria-label]", "els => els.map(e => e.getAttribute('aria-label'))")
                if not any(LABEL.search(label or "") for label in labels):
                    problem = "no flights showed on the Google Flights page"
                    os.makedirs(os.path.dirname(DEBUG_SHOT), exist_ok=True)
                    page.screenshot(path=DEBUG_SHOT)
            finally:
                browser.close()
    except Exception as e:
        problem = str(e).splitlines()[0][:200]
    seen, flights = set(), []
    for label in labels:
        f = parse_flight(label or "") if LABEL.search(label or "") else None
        key = f and (f["airline"], f["depart"], f["arrive"])
        if f and key not in seen:
            seen.add(key)
            flights.append(f)
    flights.sort(key=lambda f: (f["stops"], f["price"]))
    return flights[:keep], problem


def _day_line(f: dict) -> str:
    stops = "nonstop" if not f["stops"] else f"{f['stops']} stop{'s' if f['stops'] > 1 else ''}" + (
        f" {f['via']}" if f["via"] else "")
    notes = f" ({'; '.join(f['notes'])})" if f["notes"] else ""
    return (f"  {f['airline']} {f['from']} {f['depart']} → {f['to']} {f['arrive']}{'+1' if f['next_day'] else ''}"
            f" · {stops} · {f['duration']} · ${f['price']:,} one way{notes}")


def legs_section(origin: str, destination: str, days: list[date], nights: int | None) -> list[str]:
    """The actual flights, out and (for a round trip) back, on the given departure days."""
    lines = []
    for day in days:
        legs = [(origin, destination, day, "OUT")]
        if nights:
            legs.append((destination, origin, day + timedelta(days=nights), "BACK"))
        for frm, to, when, what in legs:
            flights, problem = day_flights(frm, to, when)
            lines.append(f"{what} {frm}→{to} {when.isoformat()}:" + ("" if flights else
                                                                      f" none found ({problem or 'no flights'})"))
            lines += [_day_line(f) for f in flights]
    return lines


def round_trip_options(origin: str, destination: str, depart: date, back: date, outbound_n: int = 3,
                       return_n: int = 3) -> tuple[list[dict], str]:
    """A round trip the way you'd pick one on Google Flights: open the round-trip search, click each of the best
    outbound flights (fewest stops, then cheapest), and read the return flights it then offers, priced as the
    round-trip total. [{"out": flight, "backs": [flights]}], and a problem ("" when fine)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return [], "Playwright isn't installed"
    url = "https://www.google.com/travel/flights?" + urllib.parse.urlencode(
        {"q": f"Flights from {origin} to {destination} on {depart.isoformat()} through {back.isoformat()}",
         "curr": "USD", "hl": "en"})
    labels_js = "() => [...document.querySelectorAll('[aria-label]')].map(e => e.getAttribute('aria-label'))"
    options, problem = [], ""

    def flights_in(labels: list[str], skip: set) -> list[tuple[dict, str]]:
        found, seen = [], set()
        for label in labels:
            if not label or label in skip or not LABEL.search(label):
                continue
            f = parse_flight(label)
            key = f and (f["airline"], f["depart"], f["arrive"])
            if f and key not in seen:
                seen.add(key)
                found.append((f, label))
        return sorted(found, key=lambda x: (x[0]["stops"], x[0]["price"]))

    def wait_for_new(page, before: set) -> None:
        page.wait_for_function(
            "before => [...document.querySelectorAll('[aria-label]')].some(e => { const l = e.getAttribute('aria-label');"
            " return l && /Leaves .+ at \\d/.test(l) && !before.includes(l); })", arg=list(before), timeout=25000)

    try:
        with _calendar_lock, sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel="chrome", headless=True)
            except Exception:
                browser = p.chromium.launch(headless=True)
            try:
                agent = (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                         f"Chrome/{browser.version.split('.')[0]}.0.0.0 Safari/537.36")
                page = browser.new_context(accept_downloads=False, service_workers="block", locale="en-US",
                                           user_agent=agent, viewport={"width": 1400, "height": 1000}).new_page()

                def open_search() -> list[tuple[dict, str]]:
                    page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    for consent in ("Accept all", "I agree"):
                        button = page.get_by_role("button", name=consent)
                        if button.count():
                            button.first.click()
                            break
                    wait_for_new(page, set())
                    page.wait_for_timeout(1500)  # the list keeps filling in for a moment
                    return flights_in(page.evaluate(labels_js), set())

                outbound = open_search()[:outbound_n]
                if not outbound:
                    raise RuntimeError("no outbound flights showed")
                for i, (out, label) in enumerate(outbound):
                    if i:  # the outbound list again for the next one: a fresh search (going back doesn't reliably
                        # bring the list back), and that flight found again by airline and times
                        again = {(f["airline"], f["depart"], f["arrive"]): l for f, l in open_search()}
                        label = again.get((out["airline"], out["depart"], out["arrive"]), "")
                        if not label:
                            continue
                    before = set(page.evaluate(labels_js))
                    clicked = page.evaluate("l => { const e = [...document.querySelectorAll('[aria-label]')]"
                                            ".find(x => x.getAttribute('aria-label') === l); if (e) e.click(); return !!e; }",
                                            label)
                    if not clicked:
                        continue
                    try:
                        wait_for_new(page, before)
                        page.wait_for_timeout(1500)
                    except Exception:
                        options.append({"out": out, "backs": []})
                        continue
                    backs = [f for f, _ in flights_in(page.evaluate(labels_js), before)][:return_n]
                    options.append({"out": out, "backs": backs})
                if not any(o["backs"] for o in options):
                    problem = "clicked the outbound flights but no return flights showed"
                    os.makedirs(os.path.dirname(DEBUG_SHOT), exist_ok=True)
                    page.screenshot(path=DEBUG_SHOT)
            finally:
                browser.close()
    except Exception as e:
        problem = str(e).splitlines()[0][:200]
    return options, problem


def round_trip_section(origin: str, destination: str, days: list[date], nights: int) -> list[str]:
    lines = []
    for day in days:
        back = day + timedelta(days=nights)
        options, problem = round_trip_options(origin, destination, day, back)
        lines.append(f"Round trip {origin}⇄{destination}, out {day.isoformat()}, back {back.isoformat()}"
                     + ("" if options else f": none found ({problem or 'no flights'})"))
        for n, o in enumerate(options, 1):
            lines.append(f" Option {n} OUT:" + _day_line(o["out"]).replace(" one way", " round trip, from"))
            if o["backs"]:
                lines += [" BACK:" + _day_line(b).replace(" one way", " round trip total") for b in o["backs"]]
            else:
                lines.append(" BACK: return flights didn't load for this one")
    return lines


# ---------- Duffel ----------

def duffel_token() -> str:
    value = os.environ.get("DUFFEL_ACCESS_TOKEN", "").strip()
    return "" if value.startswith("your_") else value


def _duffel_search(body: dict) -> dict:
    """POST an offer request: the only call this module makes to Duffel (searching; never booking)."""
    req = urllib.request.Request(DUFFEL_URL, data=json.dumps({"data": body}).encode(), method="POST", headers={
        "Authorization": f"Bearer {duffel_token()}", "Duffel-Version": DUFFEL_VERSION, "Accept": "application/json",
        "Accept-Encoding": "gzip", "Content-Type": "application/json", "User-Agent": "jarvis"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
    except urllib.error.HTTPError as e:
        detail = e.read()[:400].decode("utf-8", "replace")
        if e.code in (401, 403):
            raise SearchProblem("Duffel refused the token (DUFFEL_ACCESS_TOKEN in .env)") from None
        raise SearchProblem(f"Duffel error {e.code}: {detail}") from None
    return json.loads(raw).get("data") or {}


def _minutes(a: str, b: str) -> int:
    return int((datetime.fromisoformat(b[:19]) - datetime.fromisoformat(a[:19])).total_seconds() // 60)


def _clock(stamp: str) -> str:
    t = datetime.fromisoformat(stamp[:19])
    return t.strftime("%I:%M%p").lstrip("0").lower()[:-1]  # 7:05a


def check_connections(segments: list[dict]) -> tuple[bool, list[str]]:
    """(connections are workable, notes). Too-short layovers rule a flight out; long or overnight ones are noted."""
    notes = []
    for before, after in zip(segments, segments[1:]):
        wait = _minutes(before["arriving_at"], after["departing_at"])
        place = (before.get("destination") or {})
        into_us = place.get("iata_country_code") == "US" and (before.get("origin") or {}).get("iata_country_code") != "US"
        terminals = before.get("destination_terminal") and after.get("origin_terminal") and \
            before["destination_terminal"] != after["origin_terminal"]
        need = max(MIN_LAYOVER, MIN_LAYOVER_INTO_US if into_us else 0, MIN_LAYOVER_TERMINALS if terminals else 0)
        code = place.get("iata_code", "?")
        if wait < need:
            return False, [f"{wait} min in {code} is too tight"]
        if wait > LONG_LAYOVER:
            notes.append(f"⚠️ long layover in {code}")
        arrive = datetime.fromisoformat(before["arriving_at"][:19])
        if arrive.hour >= 22 and wait > 5 * 60:
            notes.append(f"⚠️ overnight in {code}")
    return True, notes


def _summarize(offer: dict) -> dict | None:
    """One offer as {price, airline, stops, legs: [...], notes} or None when a connection doesn't work."""
    legs, notes, stops = [], [], 0
    for sl in offer.get("slices") or []:
        segs = sl.get("segments") or []
        if not segs:
            return None
        ok, why = check_connections(segs)
        if not ok:
            return None
        notes += why
        stops = max(stops, len(segs) - 1)
        via = ", ".join((s.get("destination") or {}).get("iata_code", "?") for s in segs[:-1])
        first, last = segs[0], segs[-1]
        total = _duration_minutes(sl.get("duration", ""))  # the real time, across time zones
        hours, mins = divmod(total if total is not None else _minutes(first["departing_at"], last["arriving_at"]), 60)
        carriers = []
        for s in segs:
            name = (s.get("operating_carrier") or s.get("marketing_carrier") or {}).get("name", "?")
            if name not in carriers:
                carriers.append(name)
        legs.append({"from": (first.get("origin") or {}).get("iata_code", "?"),
                     "to": (last.get("destination") or {}).get("iata_code", "?"),
                     "date": first["departing_at"][:10],
                     "depart": _clock(first["departing_at"]), "arrive": _clock(last["arriving_at"]),
                     "next_day": last["arriving_at"][:10] > first["departing_at"][:10],
                     "stops": len(segs) - 1, "via": via, "duration": f"{hours}h {mins:02d}m",
                     "airlines": " / ".join(carriers)})
    try:
        price = round(float(offer["total_amount"]))
    except (KeyError, TypeError, ValueError):
        return None
    return {"price": price, "currency": offer.get("total_currency", "USD"), "stops": stops, "legs": legs,
            "airline": (offer.get("owner") or {}).get("name", legs[0]["airlines"] if legs else "?"), "notes": notes}


def _duration_minutes(iso: str) -> int | None:
    found = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?", iso or "")
    if not found:
        return None
    d, h, m = (int(x or 0) for x in found.groups())
    return d * 1440 + h * 60 + m


def best_offer(offers: list[dict]) -> dict | None:
    """Fewest stops first, then the lowest price."""
    found = [s for s in (_summarize(o) for o in offers) if s]
    return min(found, key=lambda s: (s["stops"], s["price"])) if found else None


def duffel_day(origin: str, destination: str, day: date, nights: int | None, cabin: str,
               max_connections: int) -> dict | None:
    slices = [{"origin": origin, "destination": destination, "departure_date": day.isoformat()}]
    if nights:
        slices.append({"origin": destination, "destination": origin,
                       "departure_date": (day + timedelta(days=nights)).isoformat()})
    data = _duffel_search({"slices": slices, "passengers": [{"type": "adult"}], "cabin_class": cabin,
                           "max_connections": max_connections})
    return best_offer(data.get("offers") or [])


def duffel_days(origin: str, destination: str, days: list[date], nights: int | None, cabin: str) -> dict[str, dict]:
    """{date: best offer}: nonstop where there is one on any day, else 1 connection, else 2."""
    results: dict[str, dict] = {}
    problems: list[str] = []
    for connections in (0, 1, 2):
        def one(day):
            try:
                return day.isoformat(), duffel_day(origin, destination, day, nights, cabin, connections)
            except SearchProblem as e:
                problems.append(str(e))
                return day.isoformat(), None
            except Exception as e:
                problems.append(f"{type(e).__name__}: {e}")
                return day.isoformat(), None
        with ThreadPoolExecutor(PARALLEL) as pool:
            found = {d: r for d, r in pool.map(one, days) if r}
        if found:
            results = found
            break
        if problems and any("refused the token" in p for p in problems):
            break
    if not results and problems:
        raise SearchProblem(problems[0])
    return results


# ---------- the scan ----------

def _line(day: str, offer: dict) -> str:
    out = []
    for leg in offer["legs"]:
        stops = "nonstop" if not leg["stops"] else f"{leg['stops']} stop{'s' if leg['stops'] > 1 else ''} {leg['via']}"
        out.append(f"{leg['date']} {leg['from']}→{leg['to']} {leg['airlines']} {leg['depart']}→{leg['arrive']}"
                   f"{'+1' if leg['next_day'] else ''} · {stops} · {leg['duration']}")
    notes = f" ({'; '.join(offer['notes'])})" if offer["notes"] else ""
    return f"{day}: ${offer['price']:,} {offer['currency']}{notes}\n  " + "\n  ".join(out)


def scan(origin: str, destination: str, start: date, end: date, nights: int | None, cabin: str = "economy") -> str:
    """Every day from start to end: the calendar's lowest fares, then live airline offers (Duffel) for the days it
    missed and the cheapest days, fewest stops first. A compact table for Turk."""
    days = days_between(start, end)
    if not days:
        return "The date range is empty."
    calendar = calendar_prices(origin, destination, days[0], days[-1], nights)
    lines = [f"{origin} → {destination}, {days[0]} to {days[-1]}, " + (f"{nights} nights" if nights else "one way")
             + f", {cabin.replace('_', ' ')}."]
    if calendar:
        cheapest = sorted(calendar.items(), key=lambda kv: kv[1])
        lines.append(f"Google Flights calendar (lowest fare per day, any stops; {len(calendar)} of {len(days)} days): "
                     + ", ".join(f"{d[5:]} ${p:,}" for d, p in sorted(calendar.items())))
    else:
        cheapest = []
        lines.append(f"Google Flights calendar: couldn't read it this time ({last_problem or 'no reason given'}; "
                     "what the page looked like is in memory/flights_calendar.png on the PC).")
    missing = [d for d in days if d.isoformat() not in calendar]
    live_days = missing + [date.fromisoformat(d) for d, _ in cheapest[:LIVE_DAYS]]
    if not duffel_token():
        lines.append("Live airline prices: not set up (DUFFEL_ACCESS_TOKEN in .env). Days missing from the calendar: "
                     + (", ".join(d.isoformat()[5:] for d in missing) or "none") + ".")
        best = [date.fromisoformat(d) for d, _ in cheapest[:LEG_DAYS]] or days[:1]
        if nights:
            lines.append("Actual round trips on the cheapest dates (Google Flights' round-trip search: each of the best "
                         "outbound flights clicked, and the return flights it then offers, priced as the round-trip "
                         "total for that pair; fewest stops first):")
            lines += round_trip_section(origin, destination, best, nights)
        else:
            lines.append("Actual flights on the cheapest dates (Google Flights, fewest stops first):")
            lines += legs_section(origin, destination, best, None)
        return "\n".join(lines)
    try:
        live = duffel_days(origin, destination, sorted(set(live_days)), nights, cabin)
    except SearchProblem as e:
        lines.append(f"Live airline prices: {e}.")
        return "\n".join(lines)
    if not live:
        lines.append("Live airline prices: no flights with workable connections found on those days.")
        return "\n".join(lines)
    fewest = min(o["stops"] for o in live.values())
    kind = "nonstop" if fewest == 0 else f"{fewest} connection{'s' if fewest > 1 else ''} (no nonstop found)"
    ranked = sorted(live.items(), key=lambda kv: (kv[1]["stops"], kv[1]["price"]))
    lines.append(f"Live airline prices (Duffel), best per day, {kind}, cheapest first:")
    lines += [_line(d, o) for d, o in ranked[:12]]
    return "\n".join(lines)


def scan_tool(i: dict) -> str:
    origin = str(i.get("origin", "")).strip().upper()
    destination = str(i.get("destination", "")).strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", origin) or not re.fullmatch(r"[A-Z]{3}", destination):
        return "origin and destination must be 3-letter airport or city codes (e.g. NYC, LON, JFK, LHR)."
    try:
        start = date.fromisoformat(str(i.get("start", "")))
        end = date.fromisoformat(str(i.get("end") or i.get("start")))
    except ValueError:
        return "start and end must be dates like 2027-08-01."
    if start < date.today():
        start = date.today()
    nights = i.get("nights")
    nights = int(nights) if nights not in (None, "", 0) else None
    cabin = str(i.get("cabin") or "economy").lower().replace(" ", "_")
    if cabin not in CABINS:
        return f"cabin must be one of {', '.join(CABINS)}."
    return scan(origin, destination, start, end, nights, cabin)


TOOL = ("scan_flights", "Prices for every day in a date range in one step (up to 62 days): Google Flights' calendar "
        "for the lowest fare per day, then live offers straight from the airlines for the cheapest days and any the "
        "calendar missed, fewest stops first, with connections checked for enough time between flights. Use it "
        "first for any flight search. Codes can be cities (NYC, LON) or airports (JFK, LHR).",
        {"origin": {"type": "string", "description": "e.g. NYC"},
         "destination": {"type": "string", "description": "e.g. LON"},
         "start": {"type": "string", "description": "First departure date, YYYY-MM-DD"},
         "end": {"type": "string", "description": "Last departure date, YYYY-MM-DD"},
         "nights": {"type": "integer", "description": "Round trip length; leave out for one way"},
         "cabin": {"type": "string", "description": "economy (default), premium_economy, business or first"}},
        ["origin", "destination", "start", "end"])



if __name__ == "__main__":  # a test on the PC: .venv\Scripts\python.exe -m team.flights NYC LON 2027-08-01 2027-08-31 7
    import sys

    if sys.argv[1:2] == ["trip"]:  # a round trip: python -m team.flights trip NYC LON 2027-08-02 2027-08-09
        out_day, back_day = date.fromisoformat(sys.argv[4]), date.fromisoformat(sys.argv[5])
        print("\n".join(round_trip_section(sys.argv[2], sys.argv[3], [out_day], (back_day - out_day).days)))
        sys.exit()
    if sys.argv[1:2] == ["day"]:  # one day's flights: python -m team.flights day NYC LON 2027-08-02
        found, why = day_flights(sys.argv[2], sys.argv[3], date.fromisoformat(sys.argv[4]))
        print("\n".join(_day_line(f) for f in found) or f"No flights found ({why}). Page: {DEBUG_SHOT}")
        sys.exit()
    a = sys.argv[1:] or ["NYC", "LON", (date.today() + timedelta(days=60)).isoformat(),
                         (date.today() + timedelta(days=74)).isoformat(), "7"]
    found = calendar_prices(a[0], a[1], date.fromisoformat(a[2]), date.fromisoformat(a[3]),
                            int(a[4]) if len(a) > 4 and a[4] != "0" else None)
    print(f"{len(found)} days with prices" + (f": {dict(list(sorted(found.items()))[:10])}" if found else ""))
    if last_problem:
        print(f"Problem: {last_problem}\nWhat the page looked like: {DEBUG_SHOT}")
