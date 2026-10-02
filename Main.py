#!/usr/bin/env python3
"""
crash_scraper.py - Log recent car-vs-pedestrian / car-vs-bicycle crashes from news sites
into spreadsheet rows, using a local Ollama model.

Each crash becomes one row with these columns:
  Date | City/Town | Fatality or Injury | Type of Injury | Location of Crash | General Location |
  Type of VRU | Minor Involved? | Hit-and-run? | Who Was Involved? |
  Person-first Reporting? Yes or No? | Does it fall in our realm? | Validated By: | Only LAR? |
  Link | Link 2 | Link 3 ...

If several outlets cover the same crash (across the sites you give it), they are merged into
one row with the extra articles in Link 2, Link 3, ...

Setup
  pip install requests beautifulsoup4 openpyxl      (openpyxl only needed for .xlsx output)
  ollama serve
  ollama pull llama3.1

Examples
  python crash_scraper.py https://www.wowt.com/news --out crashes.xlsx
  python crash_scraper.py https://site-one.com/local https://site-two.com/news --out crashes.xlsx --days 2
  python crash_scraper.py https://site.com/local --model qwen2.5:7b --default-city Omaha --out crashes.csv
  python crash_scraper.py https://site.com/local --no-llm        # keyword matching only (rough)
"""

import argparse
import csv
import email.utils
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from urllib.parse import urljoin, urlparse, urldefrag
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

USER_AGENT = "Mozilla/5.0 (compatible; CrashScraper/1.0; personal research)"

COLUMNS = [
    "Date", "City/Town", "Fatality or Injury", "Type of Injury", "Location of Crash",
    "General Location", "Type of VRU", "Minor Involved?", "Hit-and-run?", "Who Was Involved?",
    "Person-first Reporting? Yes or No?", "Does it fall in our realm?", "Validated By:", "Only LAR?",
]
MIN_LINK_COLUMNS = 3

# ----------------------------------------------------------------------------
# Keyword patterns (pre-filter, plus cross-checks on the model's answers)
# ----------------------------------------------------------------------------
CRASH_RE = re.compile(
    r"\b(crash(?:es|ed)?|collision|collided|struck|strikes|hit[- ]and[- ]run|hit by|"
    r"run over|ran over|killed|fatal(?:ly)?|dies|died|injur(?:ed|ies|y)|critically)\b", re.I)
VICTIM_RE = re.compile(
    r"\b(pedestrians?|cyclists?|bicyclists?|bicycles?|bikers?|bikes?|bicycling|biking|"
    r"walking|on foot)\b", re.I)
PED_RE = re.compile(r"\b(pedestrians?|on foot|walking)\b", re.I)
MOTORCYCLE_RE = re.compile(r"\b(motorcyclists?|motorcycles?|moped|scooter)\b", re.I)
NEGATION_RE = re.compile(
    r"\b(no|not|neither|nor|without)\b[^.]{0,40}?\b(pedestrians?|cyclists?|bicyclists?|bikers?)\b", re.I)

# Person-first reporting = the victim is described as a person, not labelled by travel mode.
LABEL_RE = re.compile(r"\b(pedestrians?|cyclists?|bicyclists?|bikers?|motorcyclists?)\b", re.I)

HIT_RUN_RE = re.compile(
    r"hit[- ]and[- ]run|(fled|left|leaving|flee(?:ing)?)\s+(?:from\s+)?(?:the\s+)?scene|"
    r"drove (?:off|away)|did not stop|failed to stop|never stopped|took off", re.I)
MINOR_AGE_RE = re.compile(r"\b(\d{1,2})[- ]year[- ]old", re.I)
MINOR_WORD_RE = re.compile(r"\b(juvenile|toddler|infant|boy|girl|child|children|schoolboy|schoolgirl)\b", re.I)

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DAY_REF_RE = re.compile(r"\b(" + "|".join(WEEKDAYS) + r"|yesterday|last night)\b", re.I)

STREET_SUFFIX = r"(?:Streets?|St\.?|Avenues?|Ave\.?|Roads?|Rd\.?|Drives?|Dr\.?|Boulevard|Blvd\.?|Parkway|Pkwy\.?|Highway|Hwy\.?)"
INTERSECTION_RE = re.compile(
    rf"\b\d{{1,3}}(?:st|nd|rd|th)?(?:\s+{STREET_SUFFIX})?\s+(?:and|&)\s+[A-Z][\w.]*(?:\s+{STREET_SUFFIX})?")
ADDRESS_RE = re.compile(rf"\b\d{{3,5}}\s+(?:block of\s+)?(?:[NSEW]\.?\s+)?[A-Z0-9][\w]*(?:\s+{STREET_SUFFIX})")


@dataclass
class Link:
    title: str
    url: str


@dataclass
class Crash:
    title: str
    published: datetime | None
    crash_date: date | None
    city: str
    outcome: str            # "Fatality", "Injury" or ""
    injury_detail: str
    location: str
    general_location: str
    vru: str                # "Pedestrian", "Bicyclist", ...
    minor: bool
    hit_and_run: bool
    who: str
    person_first: bool
    links: list[tuple[str, str]] = field(default_factory=list)  # (outlet name, url)


# ----------------------------------------------------------------------------
# Fetching helpers
# ----------------------------------------------------------------------------
def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
    return s


def get_html(session: requests.Session, url: str, timeout: int) -> str:
    r = session.get(url, timeout=timeout)
    r.raise_for_status()
    return r.text


_robots_cache: dict[str, RobotFileParser | None] = {}


def robots_allows(session: requests.Session, url: str, timeout: int) -> bool:
    """Best-effort robots.txt check (cached per site). If it can't be read, we allow."""
    p = urlparse(url)
    key = f"{p.scheme}://{p.netloc}"
    if key not in _robots_cache:
        rp: RobotFileParser | None = None
        try:
            r = session.get(f"{key}/robots.txt", timeout=timeout)
            if r.status_code < 400:
                rp = RobotFileParser()
                rp.parse(r.text.splitlines())
        except requests.RequestException:
            rp = None
        _robots_cache[key] = rp
    rp = _robots_cache[key]
    return True if rp is None else rp.can_fetch(USER_AGENT, url)


def host_key(url: str) -> str:
    h = urlparse(url).netloc.lower()
    return h[4:] if h.startswith("www.") else h


def outlet_from_url(url: str) -> str:
    parts = host_key(url).split(".")
    return (parts[-2] if len(parts) >= 2 else parts[0]).upper()


def extract_links(html: str, base_url: str, allow_offsite: bool) -> list[Link]:
    """Grab anchor links that look like headlines (4+ words), de-duplicated."""
    soup = BeautifulSoup(html, "html.parser")
    base_host = host_key(base_url)
    seen: set[str] = set()
    links: list[Link] = []
    for a in soup.find_all("a", href=True):
        title = " ".join(a.get_text(" ", strip=True).split())
        if len(title.split()) < 4:
            continue
        url = urldefrag(urljoin(base_url, a["href"]))[0]
        if urlparse(url).scheme not in ("http", "https"):
            continue
        if not allow_offsite and host_key(url) != base_host:
            continue
        if url in seen:
            continue
        seen.add(url)
        links.append(Link(title, url))
    return links


# ----------------------------------------------------------------------------
# Article parsing (text, publish date, outlet name)
# ----------------------------------------------------------------------------
def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)  # assume UTC when no timezone is given
    return dt


def _find_key(obj, key):
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            found = _find_key(v, key)
            if found:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _find_key(v, key)
            if found:
                return found
    return None


def extract_published(soup: BeautifulSoup) -> datetime | None:
    for attrs in ({"property": "article:published_time"}, {"property": "og:article:published_time"},
                  {"name": "pubdate"}, {"name": "date"}, {"itemprop": "datePublished"}):
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content"):
            dt = parse_dt(tag["content"])
            if dt:
                return dt
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        dt = parse_dt(_find_key(data, "datePublished"))
        if dt:
            return dt
    t = soup.find("time", attrs={"datetime": True})
    return parse_dt(t["datetime"]) if t else None


def parse_article(html: str, url: str, max_chars: int) -> tuple[str, datetime | None, str]:
    soup = BeautifulSoup(html, "html.parser")
    published = extract_published(soup)
    site_tag = soup.find("meta", attrs={"property": "og:site_name"})
    site_name = (site_tag.get("content", "").strip() if site_tag else "") or outlet_from_url(url)
    for tag in soup(["script", "style", "nav", "footer", "header", "aside", "form"]):
        tag.decompose()
    container = soup.find("article") or soup
    paragraphs = [p.get_text(" ", strip=True) for p in container.find_all("p")]
    text = "\n".join(p for p in paragraphs if len(p) > 30)
    return text[:max_chars], published, site_name


# ----------------------------------------------------------------------------
# Ollama extraction
# ----------------------------------------------------------------------------
SYSTEM_PROMPT = """You extract structured data from local news articles about traffic crashes.

Decide whether the article reports a specific, recent crash in which a motor vehicle (car, SUV, \
truck, van, bus{MOTO}) hit a pedestrian or a bicyclist. Set is_relevant to false for: \
vehicle-vs-vehicle crashes, train/plane/boat incidents, crashes with no pedestrian or bicyclist, \
opinion pieces, road-design or policy stories, court cases or lawsuits about old crashes, \
memorials/anniversaries, and general safety statistics.

Only use facts stated in the article. Never guess. Use "" (or false) when something is not stated.

Respond with ONLY a JSON object with exactly these keys:
{
  "is_relevant": true or false,
  "crash_date": "YYYY-MM-DD only if the article gives a full explicit date, else \\"\\"",
  "crash_day_reference": "the day words used for when the crash happened, e.g. \\"Monday\\", \\"yesterday\\", \\"last night\\", \\"today\\", else \\"\\"",
  "city": "city or town where the crash happened (e.g. \\"Omaha\\"), not a neighborhood",
  "outcome": "Fatality" | "Injury" | "Unknown",
  "injury_detail": "short description of injuries if stated (e.g. \\"serious injuries\\", \\"life-threatening\\", \\"broken leg\\", \\"died at hospital\\"), else \\"\\"",
  "crash_location": "the intersection or street/address of the crash, e.g. \\"31st and Ames Avenue\\"",
  "general_location": "Street" | "Highway" | "Parking lot" | "Driveway" | "Sidewalk" | "Trail" | "Other" | "Unknown",
  "vru_type": "Pedestrian" | "Bicyclist" | "Motorcyclist" | "Other" | "Unknown",
  "minor_involved": true if anyone involved (victim or driver) is under 18, else false,
  "hit_and_run": true if the driver left the scene, else false,
  "who_involved": "1-2 plain factual sentences in your own words: who was hit (age/sex if given), what hit them, where they were taken, and what the driver did"
}"""


def ask_ollama(args, title: str, text: str, published: datetime | None) -> dict | None:
    system = SYSTEM_PROMPT.replace("{MOTO}", ", motorcycle" if args.include_motorcycles else "")
    if published:
        pub_line = f"Article published: {published.date().isoformat()} ({published.strftime('%A')})"
    else:
        pub_line = "Article published: unknown"
    user = f"{pub_line}\nHeadline: {title}\n\nArticle text:\n{text or '(article text unavailable)'}"
    payload = {
        "model": args.model, "stream": False, "format": "json", "options": {"temperature": 0},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    try:
        r = requests.post(f"{args.ollama_url.rstrip('/')}/api/chat", json=payload, timeout=args.llm_timeout)
        r.raise_for_status()
        content = r.json()["message"]["content"]
    except (requests.RequestException, KeyError, ValueError) as e:
        print(f"    ! Ollama request failed: {e}", file=sys.stderr)
        return None
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", content, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
    print("    ! Could not parse model output as JSON", file=sys.stderr)
    return None


def check_ollama(args) -> None:
    """Fail early with a helpful message if Ollama isn't reachable."""
    base = args.ollama_url.rstrip("/")
    try:
        r = requests.get(f"{base}/api/tags", timeout=5)
        r.raise_for_status()
    except requests.RequestException:
        sys.exit(f"Can't reach Ollama at {base}.\n"
                 "Start it with `ollama serve`, or pass --ollama-url, or use --no-llm.")
    names = [m.get("name", "") for m in r.json().get("models", [])]
    wanted = args.model if ":" in args.model else args.model + ":latest"
    if wanted not in names and args.model not in names:
        print(f"Warning: model '{args.model}' not found in Ollama. Run `ollama pull {args.model}`. "
              f"Installed: {', '.join(names) or 'none'}", file=sys.stderr)


def keyword_only_extract(title: str, text: str) -> dict | None:
    """Rough fallback for --no-llm. Much less accurate than the Ollama path."""
    blob = NEGATION_RE.sub("", f"{title}\n{text}")
    if not (CRASH_RE.search(blob) and VICTIM_RE.search(blob)):
        return None
    if re.search(r"\b(killed|fatal|dies|died|dead|death|pronounced)\b", blob, re.I):
        outcome = "Fatality"
    elif re.search(r"\b(injur|hospital|transported|taken to)", blob, re.I):
        outcome = "Injury"
    else:
        outcome = "Unknown"
    loc_m = INTERSECTION_RE.search(text) or ADDRESS_RE.search(text)
    general = "Unknown"
    for pat, name in ((r"parking lot", "Parking lot"), (r"driveway", "Driveway"),
                      (r"interstate|highway|\bI-\d+", "Highway"), (r"sidewalk", "Sidewalk"), (r"trail", "Trail")):
        if re.search(pat, blob, re.I):
            general = name
            break
    if general == "Unknown" and loc_m:
        general = "Street"
    day_m = DAY_REF_RE.search(text[:600])
    first_sentence = re.split(r"(?<=[.!?])\s+", text.strip())[0] if text.strip() else title
    return {
        "is_relevant": True, "crash_date": "", "crash_day_reference": day_m.group(1) if day_m else "",
        "city": "", "outcome": outcome, "injury_detail": "",
        "crash_location": loc_m.group(0) if loc_m else "", "general_location": general,
        "vru_type": "Pedestrian" if PED_RE.search(blob) else "Bicyclist",
        "minor_involved": False, "hit_and_run": False, "who_involved": first_sentence[:300],
    }


# ----------------------------------------------------------------------------
# Turning the raw answer into clean spreadsheet values
# ----------------------------------------------------------------------------
def as_bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("true", "yes", "y")
    return bool(v)


def resolve_crash_date(verdict: dict, published: datetime | None) -> date | None:
    """Crash date = explicit date if given, else resolve 'Monday'/'yesterday' against publish date."""
    base = published.date() if published else None  # date as the article states it (its own timezone)
    iso = str(verdict.get("crash_date") or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", iso):
        try:
            d = date.fromisoformat(iso)
            if base is None or base - timedelta(days=60) <= d <= base + timedelta(days=1):
                return d
        except ValueError:
            pass
    if base is None:
        return None
    ref = str(verdict.get("crash_day_reference") or "").lower()
    for i, wd in enumerate(WEEKDAYS):
        if wd in ref:
            return base - timedelta(days=(base.weekday() - i) % 7)
    if "yesterday" in ref or "last night" in ref:
        return base - timedelta(days=1)
    return base  # "today", "tonight", or nothing stated -> publish date is the best guess


def norm_vru(v, allow_moto: bool) -> str | None:
    v = str(v or "").lower()
    if "pedestrian" in v or "walk" in v:
        return "Pedestrian"
    if "bic" in v or "cycl" in v or "bike" in v:
        return "Bicyclist"
    if "motorcycl" in v or "moped" in v:
        return "Motorcyclist" if allow_moto else None
    return "Other" if v not in ("", "unknown") else ""


def norm_general(v) -> str:
    v = str(v or "").lower()
    if v in ("", "unknown"):
        return ""
    for key, name in (("high", "Highway"), ("interstate", "Highway"), ("freeway", "Highway"),
                      ("parking", "Parking lot"), ("driveway", "Driveway"), ("side", "Sidewalk"),
                      ("trail", "Trail"), ("path", "Trail"), ("street", "Street"),
                      ("road", "Street"), ("intersection", "Street"), ("avenue", "Street")):
        if key in v:
            return name
    return "Other"


def build_crash(verdict: dict, link: Link, text: str, published: datetime | None,
                site_name: str, args) -> Crash | None:
    vru = norm_vru(verdict.get("vru_type"), args.include_motorcycles)
    if vru is None:  # motorcyclist when motorcycles aren't wanted
        return None
    blob = f"{link.title}\n{text}"

    outcome = {"fatality": "Fatality", "injury": "Injury"}.get(str(verdict.get("outcome", "")).lower(), "")

    minor = as_bool(verdict.get("minor_involved"))
    if any(int(a) < 18 for a in MINOR_AGE_RE.findall(blob)) or MINOR_WORD_RE.search(blob):
        minor = True  # cross-check: models often miss this

    hit_run = as_bool(verdict.get("hit_and_run")) or bool(HIT_RUN_RE.search(blob))

    city = str(verdict.get("city") or "").strip()
    if not city or city.lower() == "unknown":
        city = args.default_city or ""

    who = str(verdict.get("who_involved") or "").strip() or link.title
    loc = str(verdict.get("crash_location") or "").strip()

    return Crash(
        title=link.title, published=published, crash_date=resolve_crash_date(verdict, published),
        city=city, outcome=outcome, injury_detail=str(verdict.get("injury_detail") or "").strip(),
        location="" if loc.lower() == "unknown" else loc,
        general_location=norm_general(verdict.get("general_location")), vru=vru, minor=minor,
        hit_and_run=hit_run, who=who, person_first=not LABEL_RE.search(blob),
        links=[(site_name, link.url)],
    )


# ----------------------------------------------------------------------------
# Merging the same crash reported by several articles / outlets
# ----------------------------------------------------------------------------
_LOC_STOP = {"and", "the", "at", "near", "of", "block", "street", "st", "avenue", "ave", "road", "rd",
             "drive", "dr", "boulevard", "blvd", "n", "s", "e", "w", "north", "south", "east", "west"}


def _tokens(s: str) -> set[str]:
    return {t for t in re.sub(r"[^a-z0-9 ]", " ", s.lower()).split() if t not in _LOC_STOP}


def same_crash(a: Crash, b: Crash) -> bool:
    if a.crash_date and b.crash_date and abs((a.crash_date - b.crash_date).days) > 1:
        return False
    if a.vru and b.vru and a.vru != b.vru:
        return False
    if a.city and b.city:
        ca, cb = a.city.lower(), b.city.lower()
        if ca not in cb and cb not in ca:
            return False
    ta, tb = _tokens(a.location), _tokens(b.location)
    if ta and tb:
        return len(ta & tb) / len(ta | tb) >= 0.5
    return SequenceMatcher(None, a.title.lower(), b.title.lower()).ratio() >= 0.5


def merge_into(base: Crash, other: Crash) -> None:
    for name, url in other.links:
        if all(url != u for _, u in base.links):
            base.links.append((name, url))
    for attr in ("city", "injury_detail", "location", "general_location", "vru"):
        if not getattr(base, attr) and getattr(other, attr):
            setattr(base, attr, getattr(other, attr))
    if other.outcome == "Fatality" or not base.outcome:
        base.outcome = other.outcome or base.outcome
    base.minor = base.minor or other.minor
    base.hit_and_run = base.hit_and_run or other.hit_and_run
    if len(other.who) > len(base.who):
        base.who = other.who
    if not base.crash_date:
        base.crash_date = other.crash_date


# ----------------------------------------------------------------------------
# Output
# ----------------------------------------------------------------------------
def yn(b: bool) -> str:
    return "Yes" if b else "No"


def fmt_date(d: date | None) -> str:
    return f"{d.month}/{d.day}/{d.year}" if d else ""


def row_cells(c: Crash, date_as_text: bool) -> list:
    return [
        fmt_date(c.crash_date) if date_as_text else c.crash_date,
        c.city, c.outcome, c.injury_detail, c.location, c.general_location, c.vru,
        yn(c.minor), yn(c.hit_and_run), c.who, yn(c.person_first),
        "Yes",   # every row we keep is a motor vehicle vs. pedestrian/bicyclist crash
        "",      # Validated By: - a person fills this in
        "",      # Only LAR? - left blank for you
    ]


def header_for(crashes: list[Crash]) -> list[str]:
    n = max([MIN_LINK_COLUMNS] + [len(c.links) for c in crashes])
    return COLUMNS + ["Link"] + [f"Link {i}" for i in range(2, n + 1)]


def write_csv(path: str, crashes: list[Crash]) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig so Excel reads it right
        w = csv.writer(f)
        w.writerow(header_for(crashes))
        for c in crashes:
            w.writerow(row_cells(c, True) + [url for _, url in c.links])


def write_xlsx(path: str, crashes: list[Crash]) -> None:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font
        from openpyxl.utils import get_column_letter
    except ImportError:
        sys.exit("Writing .xlsx needs openpyxl:  pip install openpyxl   (or use a .csv output path)")
    header = header_for(crashes)
    wb = Workbook()
    ws = wb.active
    ws.title = "Crashes"
    ws.append(header)
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    for c in crashes:
        ws.append(row_cells(c, False))
        r = ws.max_row
        ws.cell(r, 1).number_format = "m/d/yyyy"
        ws.cell(r, COLUMNS.index("Who Was Involved?") + 1).alignment = Alignment(wrap_text=True, vertical="top")
        for i, (name, url) in enumerate(c.links):  # link text = outlet name, like "WOWT"
            cell = ws.cell(r, len(COLUMNS) + 1 + i)
            cell.value = name
            cell.hyperlink = url
            cell.style = "Hyperlink"
    widths = {"Date": 11, "City/Town": 13, "Location of Crash": 26, "Who Was Involved?": 60,
              "Type of Injury": 20}
    for i, h in enumerate(header, 1):
        ws.column_dimensions[get_column_letter(i)].width = widths.get(h, 14)
    ws.freeze_panes = "A2"
    wb.save(path)


def save(path: str, crashes: list[Crash]) -> None:
    low = path.lower()
    if low.endswith(".xlsx"):
        write_xlsx(path, crashes)
    elif low.endswith(".csv"):
        write_csv(path, crashes)
    elif low.endswith(".json"):
        out = [dict(zip(header_for(crashes), row_cells(c, True) + [u for _, u in c.links])) for c in crashes]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2)
    else:
        sys.exit(f"--out must end in .xlsx, .csv or .json (got {path})")
    print(f"Saved {len(crashes)} row(s) to {path}")


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Log recent car-vs-pedestrian/bicycle crashes from news sites into spreadsheet rows.")
    p.add_argument("urls", nargs="+", help="One or more news site / section pages to scan (change freely)")
    p.add_argument("--out", action="append", metavar="FILE", help="Save rows to .xlsx, .csv or .json (repeatable)")
    p.add_argument("--model", default="llama3.1", help="Ollama model name (default: llama3.1)")
    p.add_argument("--ollama-url", default="http://localhost:11434", help="Ollama server URL")
    p.add_argument("--default-city", default="", help="City to use when an article doesn't name one")
    p.add_argument("--days", type=float, default=3, help="Only keep articles from the last N days (default: 3)")
    p.add_argument("--max-articles", type=int, default=30, help="Max candidate articles per site (default: 30)")
    p.add_argument("--delay", type=float, default=1.0, help="Seconds to wait between site requests (default: 1)")
    p.add_argument("--timeout", type=int, default=15, help="HTTP timeout for news sites (default: 15)")
    p.add_argument("--llm-timeout", type=int, default=120, help="Timeout for each Ollama call (default: 120)")
    p.add_argument("--max-chars", type=int, default=4000, help="Article characters sent to the model (default: 4000)")
    p.add_argument("--include-motorcycles", action="store_true", help="Also count motorcycles/mopeds")
    p.add_argument("--allow-offsite", action="store_true", help="Follow links to other domains too")
    p.add_argument("--ignore-robots", action="store_true", help="Skip the robots.txt check")
    p.add_argument("--no-llm", action="store_true", help="Keyword matching only (no Ollama; rough)")
    return p


def main() -> None:
    args = build_parser().parse_args()
    session = make_session()
    if not args.no_llm:
        check_ollama(args)

    cutoff = datetime.now(timezone.utc) - timedelta(days=args.days)
    crashes: list[Crash] = []
    seen_urls: set[str] = set()

    for site in args.urls:
        if not urlparse(site).scheme:
            site = "https://" + site
        print(f"\nScanning {site} ...")
        try:
            home_html = get_html(session, site, args.timeout)
        except requests.RequestException as e:
            print(f"  Could not fetch {site}: {e}", file=sys.stderr)
            continue

        links = extract_links(home_html, site, args.allow_offsite)
        looks_relevant = lambda t: bool(CRASH_RE.search(t) or VICTIM_RE.search(t) or
                                        (args.include_motorcycles and MOTORCYCLE_RE.search(t)))
        candidates = [l for l in links if looks_relevant(l.title) and l.url not in seen_urls][: args.max_articles]
        print(f"Found {len(links)} headlines, {len(candidates)} look crash-related.\n")

        for i, link in enumerate(candidates, 1):
            seen_urls.add(link.url)
            print(f"[{i}/{len(candidates)}] {link.title}")
            if not args.ignore_robots and not robots_allows(session, link.url, args.timeout):
                print("    - skipped (robots.txt disallows)")
                continue
            try:
                time.sleep(args.delay)
                text, published, site_name = parse_article(
                    get_html(session, link.url, args.timeout), link.url, args.max_chars)
            except requests.RequestException as e:
                print(f"    - skipped (fetch failed: {e})")
                continue

            if published and published < cutoff:
                print(f"    - skipped (too old: {published.date()})")
                continue

            verdict = (keyword_only_extract(link.title, text) if args.no_llm
                       else ask_ollama(args, link.title, text, published))
            if not verdict or not as_bool(verdict.get("is_relevant")):
                print("    - not a car vs pedestrian/bike crash")
                continue
            crash = build_crash(verdict, link, text, published, site_name, args)
            if crash is None:
                print("    - not a car vs pedestrian/bike crash")
                continue

            existing = next((c for c in crashes if same_crash(c, crash)), None)
            if existing:
                merge_into(existing, crash)
                print(f"    + MATCH (same crash as an earlier article; added as Link {len(existing.links)})")
            else:
                crashes.append(crash)
                print(f"    + MATCH: {crash.vru}, {crash.outcome or 'outcome unknown'}, {crash.location or 'location unknown'}")

    crashes.sort(key=lambda c: (c.crash_date is None, c.crash_date or date.max))

    print("\n" + "=" * 72)
    print(f"{len(crashes)} recent car vs pedestrian/bicycle crash(es) found")
    print("=" * 72)
    for c in crashes:
        print(f"\n{fmt_date(c.crash_date) or 'date unknown'} | {c.city or '?'} | {c.outcome or '?'} | "
              f"{c.vru or '?'} | {c.location or 'location unknown'}")
        print(f"  Hit-and-run: {yn(c.hit_and_run)}  Minor: {yn(c.minor)}  Person-first: {yn(c.person_first)}")
        print(f"  {c.who}")
        for name, url in c.links:
            print(f"  {name}: {url}")

    for path in args.out or []:
        save(path, crashes)


if __name__ == "__main__":
    main()



