"""
crash_common.py - the shared engine behind the four station scrapers.

Do not run this file. Run one of the station scripts instead:

    wowt_scraper_merged.py        WOWT   (wowt.com)
    ketv_scraper.py               KETV   (ketv.com)
    koln_scraper.py               KOLN   (1011now.com)
    three_news_now_scraper.py     KMTV   (3newsnow.com)
    run_all.py                    runs all four, one after another

Every station writes to the SAME CSV (crash_stories.csv by default) with the
same columns, one of which is "station". The category column holds:

    new crash       a crash story, crash word in the headline
    possible crash  crash word only in the summary (a weaker signal)
    follow-up       coverage of what happened AFTER a crash: who was charged or
                    sentenced, who the victim was, vigils and remembrances,
                    updates (saved, not discarded; the followup_type column
                    says which kind)
    not Nebraska    crash story that never mentions Nebraska (kept, labelled;
                    wins over the other categories)

The same story often runs on several stations (WOWT and KOLN share content).
After every run the duplicate_group / duplicate_of columns are refreshed: rows
that match a story from another station (by headline and summary) share a
group id, and every copy after the earliest points to it in duplicate_of.
To count unique stories, keep the rows where duplicate_of is blank.

Discovery uses three sources: RSS feeds, the site's sitemaps (found through
robots.txt) and the section page(s) with "Load more" / scrolling. Sites whose
story URLs carry a date (/YYYY/MM/DD/slug/) skip old stories without opening
them; sites without dates stop after a run of old / already-checked stories.
"""
import argparse
import asyncio
import csv
import gzip
import hashlib
import html
import io
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter, deque
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urljoin, urlencode, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

from dateutil import parser as date_parser

OUTPUT_DEFAULT = "crash_stories.csv"

FIELDS = [
    "station", "headline", "url", "published", "author", "summary",
    "category", "followup_type", "fatal_mentioned", "injury_mentioned", "roads_mentioned",
    "scraped_at", "duplicate_group", "duplicate_of",
]

# Domain -> value of the "station" column (also labels rows from older CSVs).
STATION_BY_DOMAIN = {
    "wowt.com": "WOWT",
    "ketv.com": "KETV",
    "1011now.com": "KOLN",
    "3newsnow.com": "KMTV",
}


@dataclass
class Station:
    """Everything that differs between the news sites."""
    name: str                     # value of the "station" column
    default_start: str            # section page to read
    article_pattern: str          # regex for story URL paths
    default_feeds: list = field(default_factory=list)
    dated_urls: bool = False      # story URLs contain /YYYY/MM/DD/
    doc: str = ""                 # shown by --help
    video_pattern: str = ""       # video-page URLs to read when --include-videos is given


COMMON_SITEMAPS = ["/sitemap.xml", "/news-sitemap.xml", "/sitemap-news.xml", "/sitemap_news.xml",
                   "/arc/outboundfeeds/sitemap/?outputType=xml", "/arc/outboundfeeds/news-sitemap/?outputType=xml"]

MORE_RX = re.compile(r"load more|show more|see more|view more|more stories", re.I)

# --------------------------------------------------------------------------
# Classification (identical to wowt_scraper_merged.py)
# --------------------------------------------------------------------------

CRASH = re.compile(
    r"\b("
    r"crash(?:es|ed)?|collisions?|collided|wrecks?|wrecked|"
    r"rollovers?|rolled over|hit[- ]and[- ]run|head-on|"
    r"(?:car|vehicle|traffic|motor vehicle|motorcycle|semi|truck) accidents?|"
    r"pedestrian (?:struck|hit)|(?:struck|hit) by (?:a )?(?:car|vehicle|truck|semi|motorcycle)|"
    r"vehicle (?:strikes|struck|hit)"
    r")\b",
    re.I,
)
EXCLUDE_TOPIC = re.compile(
    r"\b(plane|airplane|aircraft|helicopter|jets?|learjet|airliner|drone|aviation|"
    r"crash course|crash landing|"
    r"stock market|crypto|bitcoin)\b",
    re.I,
)
ROUNDUP = re.compile(
    r"\b(top \d+ on \d+|things you need to know|newscast|most-watched|week in review|"
    r"travel guide|(?:daily|morning|evening) (?:news )?(?:brief|briefing|roundup))\b",
    re.I,
)
# Headline wording for coverage of what happened AFTER a crash. Matching stories are saved as
# category "follow-up", and the group name below goes in the followup_type column.
#
# Where the line is:  follow-up = who was charged or sentenced, who the victim was, who is
#                     mourning, or an update.
#                     new crash = the crash itself, even if the story mentions an arrest or a
#                     traffic citation ("arrested" and "cited" are deliberately NOT listed).
# Overlap to expect: a first report that says "driver charged with DUI after crash" counts as a
# follow-up. To move the line, edit these lists. Only the headline is checked.
FOLLOWUP_TERMS = {
    "legal": [
        r"charged", r"charges?", r"charging", r"found guilty", r"guilty", r"sentenced", r"sentencing",
        r"pleads?", r"pleaded", r"plea", r"bond", r"bail", r"arraign\w*", r"indicted", r"indictment",
        r"trial", r"jury", r"verdict", r"convicted", r"lawsuit", r"sues", r"judge",
        r"court(?! (?:street|st|avenue|ave|road|rd|drive|dr)\b)", r"hearing", r"prosecutors?",
        r"motor vehicle homicide", r"in connection (?:to|with)", r"wanted",
    ],
    "identified": [
        r"identif\w+", r"id'?d", r"names? (?:the )?(?:victim|driver)s?", r"(?:victim|driver)s? named",
    ],
    "remembrance": [
        r"vigil", r"remember\w*",
        r"memorial(?! (?:stadium|park|drive|hospital|highway|bridge|school|field|road|avenue|street|"
        r"hall|arena|parkway|boulevard|blvd|way|lane))",
        r"funeral", r"tribute", r"honou?r\w*", r"mourn\w*", r"celebration of life",
        r"in memory of", r"fundraiser", r"gofundme", r"loved ones", r"anniversary",
        r"years? later", r"year after", r"supports? (?:the |a )?family", r"rall(?:y|ies|ied) around",
    ],
    "update": [r"update", r"updated", r"recovering", r"new details"],
}
FOLLOWUP_RX = {kind: re.compile(r"\b(?:" + "|".join(words) + r")\b", re.I)
               for kind, words in FOLLOWUP_TERMS.items()}


def followup_type(headline):
    """The followup_type for a headline, or "" when it reads like a first report."""
    for kind, rx in FOLLOWUP_RX.items():
        if rx.search(headline or ""):
            return kind
    return ""


NE_HINTS = re.compile(
    r"\b(?:Nebraskans?|Omaha|Lincoln|Bellevue|Papillion|La Vista|Ralston|Boys Town|Bennington|"
    r"Millard|Elkhorn|Gretna|Plattsmouth|Wahoo|Fremont|Grand Island|Kearney|North Platte|"
    r"Scottsbluff|Norfolk|Douglas County|Sarpy County|Lancaster County|Cass County|"
    r"Saunders County|Gage County|Papio|Offutt|UNL|UNO|UNMC|Creighton|Cornhuskers?|Huskers?|"
    r"Benson|Dundee|Aksarben|Westroads|Old Market|Blair|Beatrice|Hastings|Seward|Nebraska City|"
    r"Yutan|Ashland|Dodge County|Washington County|Platte County|Hall County|Buffalo County|"
    r"I-480|I-680|I-180)\b|\bNeb\."
)
IOWA_HINTS = re.compile(r"\b(Iowa|Council Bluffs|Pottawattamie|Sioux City)\b")
ROAD = re.compile(
    r"\b(?:I-\d{1,3}|Interstate \d{1,3}|Highway \d{1,3}|US-?\d{1,3}|Nebraska \d{1,3}|"
    r"\d{1,3}(?:st|nd|rd|th) (?:and|&) [A-Z]\w+|\d{1,3}(?:st|nd|rd|th) Street|"
    r"[B-Z] Street|(?:[A-Z][a-z]+ ){1,2}(?:Road|Street|Avenue|Boulevard|Parkway|Drive|Expressway|Way))\b"
)
FATAL = re.compile(r"\b(dead|died|killed|fatal|fatality|deadly|pronounced)\b", re.I)
INJURY = re.compile(r"\b(injur\w+|hospitali[sz]ed|transported|airlifted|hurt)\b", re.I)


def classify(headline, summary):
    """Return (category, reason). category is None when the story is rejected."""
    in_headline = bool(CRASH.search(headline))
    if not in_headline and not CRASH.search(summary):
        return None, "no crash keyword"
    if EXCLUDE_TOPIC.search(headline):
        return None, "non-car topic"
    if ROUNDUP.search(headline):
        return None, "roundup/newscast"
    kind = followup_type(headline)
    if kind:
        return "follow-up", kind
    # A crash word only in the summary is a weaker signal (roundups, side mentions).
    return ("new crash" if in_headline else "possible crash"), ""


def details(blob):
    roads = sorted(set(m.strip() for m in ROAD.findall(blob)))[:8]
    return {
        "roads_mentioned": "; ".join(roads),
        "fatal_mentioned": "yes" if FATAL.search(blob) else "no",
        "injury_mentioned": "yes" if INJURY.search(blob) else "no",
    }


def nebraska_ok(blob):
    """True when the story mentions a Nebraska place, road, or the 'Neb.' dateline."""
    return bool(NE_HINTS.search(blob))


# --------------------------------------------------------------------------
# URL, date and feed helpers
# --------------------------------------------------------------------------

def host_key(url):
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def normalize_url(url):
    p = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(p.query)
             if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid")]
    return urlunparse((p.scheme, p.netloc, p.path, "", urlencode(query), ""))


def is_article_url(url, host, pattern):
    return host_key(url) == host and bool(pattern.match(urlparse(url).path))


def station_from_url(url):
    host = host_key(url)
    for domain, name in STATION_BY_DOMAIN.items():
        if host == domain or host.endswith("." + domain):
            return name
    return host


def url_date(url):
    """The /YYYY/MM/DD/ date in a story URL, or None."""
    m = re.match(r"^/(\d{4})/(\d{2})/(\d{2})/", urlparse(url).path)
    if not m:
        return None
    try:
        return date(*map(int, m.groups()))
    except ValueError:
        return None


def parse_date(value):
    if not value:
        return None
    value = str(value).strip()
    value = re.sub(r"\bCDT\b", "-0500", value)
    value = re.sub(r"\bCST\b", "-0600", value)
    value = re.sub(r"\bUTC\b", "+0000", value)
    value = re.sub(r"^\s*(Published|Posted)(\s+on)?:?\s*", "", value, flags=re.I)
    try:
        result = date_parser.parse(value, fuzzy=True)
        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)
        return result.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def strip_ns(tag):
    return tag.rsplit("}", 1)[-1]


def clean_text(value):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", value or "")).split())


def parse_feed(xml_bytes):
    """Return [{url, title, summary, published}] from an RSS or Atom document."""
    out = []
    root = ET.fromstring(xml_bytes)
    for node in root.iter():
        if strip_ns(node.tag) not in ("item", "entry"):
            continue
        link, fields = "", {}
        for child in node:
            name = strip_ns(child.tag)
            if name == "link":
                if child.get("rel") in (None, "alternate"):
                    link = (child.get("href") or child.text or "").strip() or link
            else:
                fields.setdefault(name, (child.text or "").strip())
        if not link:
            continue
        published = (fields.get("pubDate") or fields.get("published")
                     or fields.get("updated") or fields.get("date"))
        out.append({
            "url": normalize_url(link),
            "title": clean_text(fields.get("title")),
            "summary": clean_text(fields.get("description") or fields.get("summary")),
            "published": parse_date(published),
        })
    return out


# --------------------------------------------------------------------------
# CSV + "seen" bookkeeping
# --------------------------------------------------------------------------

def prepare_csv(path):
    """Return the set of URLs already saved; upgrade an older CSV's header."""
    if not path.exists() or path.stat().st_size == 0:
        return set()
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        header = reader.fieldnames or []
        rows = list(reader)
    if header != FIELDS:
        for r in rows:
            if not r.get("station"):
                r["station"] = station_from_url(r.get("url", ""))
        with path.open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=FIELDS, restval="", extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        print(f"Upgraded {path.name} to the new column layout ({len(rows)} existing rows kept).")
    return {r.get("url", "") for r in rows}


def append_row(path, row):
    new = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="", encoding="utf-8-sig" if new else "utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS, restval="", extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow(row)


def load_seen(path):
    """Read the memory file. Returns (checked, legacy_evergreen, old_dates).

    Each line is one of:
        url                      a story that was checked and classified
        url <TAB> old <TAB> date a story checked but OUTSIDE the date window. Its publish date is
                                 remembered so a wider --days later re-opens it instead of
                                 wrongly treating it as done
        url <TAB> evergreen      (older versions) a very old page, publish date unknown
    """
    checked, evergreen, old_dates = set(), set(), {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.strip().split("\t")
            url = parts[0]
            if not url:
                continue
            if len(parts) >= 3 and parts[1] == "old":
                when = parse_date_fast(parts[2])
                if when is not None:
                    old_dates[url] = when
                    checked.discard(url)
                    continue
            if len(parts) > 1 and parts[1] == "evergreen":
                evergreen.add(url)
            checked.add(url)
            old_dates.pop(url, None)
    return checked, evergreen, old_dates


def mark_seen(path, url, old_published=None):
    """Remember a story. Give old_published for a story that was outside the date window."""
    with path.open("a", encoding="utf-8") as fh:
        if old_published is not None:
            fh.write(f"{url}\told\t{old_published.isoformat()}\n")
        else:
            fh.write(url + "\n")


# --------------------------------------------------------------------------
# Post-processing: duplicate stories across stations, and re-checking categories
# --------------------------------------------------------------------------

_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
                         "\u2013": "-", "\u2014": "-"})
_LEAD_TAG = re.compile(r"^\s*(?:breaking|update[d]?|developing|just in|watch|video|photos?)\s*[:|\-]\s*", re.I)
_STOPWORDS = frozenset("a an the and or of in on at to for with by from after as is are was were be been "
                       "it its this that his her their into over than has have had who which".split())
STATION_ORDER = ["WOWT", "KOLN", "KETV", "KMTV"]


def _norm_text(text):
    text = _LEAD_TAG.sub("", (text or "").translate(_QUOTES))
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", text.lower()).split())


def _tokens(text):
    return {w for w in _norm_text(text).split() if len(w) > 2 and w not in _STOPWORDS}


def _prepare(headline, summary):
    """Normalise a story's text once so it is not redone for every comparison."""
    norm = _norm_text(headline)
    return norm, _tokens(summary), {w for w in norm.split() if w not in _STOPWORDS}


def _compare(prep_a, prep_b, matcher=None):
    """(is_same_story, score) for two prepared stories (see story_similarity).

    `matcher` may be a SequenceMatcher whose second sequence is already prep_a's headline."""
    (ha, ta, wa), (hb, tb, wb) = prep_a, prep_b
    # Word check first (nearly free): two copies of one story share most of their headline words.
    if len(wa) >= 3 and len(wb) >= 3:
        shared = len(wa & wb)
        if shared < 2 or shared / len(wa | wb) < 0.35:
            return False, 0.0
    if matcher is None:
        matcher = SequenceMatcher(None, "", ha)
    matcher.set_seq1(hb)
    # Cheap upper bounds on the headline ratio. A match needs a headline ratio of at least 0.77
    # (even a perfect summary match cannot rescue less), so these skip hopeless pairs exactly.
    if matcher.real_quick_ratio() < 0.77 or matcher.quick_ratio() < 0.77:
        return False, 0.0
    h = matcher.ratio()
    if not ta or not tb:
        return h >= 0.90, h
    sm = len(ta & tb) / len(ta | tb)
    score = 0.65 * h + 0.35 * sm
    return (h >= 0.97 and sm >= 0.5) or score >= 0.85, score


def story_similarity(headline_a, summary_a, headline_b, summary_b):
    """(is_same_story, score). Compares headlines, and summaries when both stories have one."""
    return _compare(_prepare(headline_a, summary_a), _prepare(headline_b, summary_b))


def _read_csv(path):
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def _write_csv(path, rows):
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS, restval="", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def mark_duplicates(path, window_hours=48, show=False):
    """Refresh duplicate_group / duplicate_of for the whole CSV.

    A story is a duplicate when another STATION ran a story that matches by headline and summary
    within `window_hours`. The earliest copy is the original (duplicate_of blank); later copies
    point to it. Each copy is compared with the original directly, so look-alike stories cannot
    chain together. Returns (rows, duplicate_rows, groups)."""
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        return 0, 0, 0
    rows = _read_csv(path)
    floor = datetime.max.replace(tzinfo=timezone.utc)      # stories with no usable date sort last
    stamped = []
    for r in rows:
        r["duplicate_group"] = r["duplicate_of"] = ""
        stamped.append((parse_date_fast(r.get("published")) or floor, r.get("url", ""), r))
    stamped.sort(key=lambda t: (t[0], t[1]))

    window = timedelta(hours=window_hours)
    clusters = []                 # every original: [row, when, prepared text, [(copy, score)], matcher]
    active = deque()              # originals still inside the time window (oldest first)
    for when, _, row in stamped:
        prep = _prepare(row.get("headline"), row.get("summary"))
        if when != floor:
            while active and active[0][1] != floor and when - active[0][1] > window:
                active.popleft()
            candidates = active
        else:
            candidates = clusters          # no date to narrow by: check every original
        best, best_score = None, 0.0
        for cluster in candidates:
            if cluster[0].get("station") == row.get("station"):
                continue                   # same station: an update, not a duplicate
            same, score = _compare(cluster[2], prep, cluster[4])
            if same and score > best_score:
                best, best_score = cluster, score
        if best is not None:
            best[3].append((row, best_score))
        else:
            cluster = [row, when, prep, [], SequenceMatcher(None, "", prep[0])]
            clusters.append(cluster)
            active.append(cluster)

    dup_rows = groups = 0
    for original, _, _, copies, _ in clusters:
        if not copies:
            continue
        groups += 1
        group_id = "dup-" + hashlib.sha1(original.get("url", "").encode()).hexdigest()[:7]
        original["duplicate_group"] = group_id
        for row, score in copies:
            row["duplicate_group"], row["duplicate_of"] = group_id, original.get("url", "")
            dup_rows += 1
        if show:
            print(f"{group_id}  {original.get('station')}: {original.get('headline')}")
            for row, score in copies:
                print(f"    = {row.get('station')} (score {score:.2f}): {row.get('headline')}")
    _write_csv(path, rows)
    return len(rows), dup_rows, groups


def coverage_report(path):
    """Print rows per station per week, so gaps in the collected period are easy to see."""
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        print(f"{path} not found or empty")
        return
    rows = _read_csv(path)
    counts, stations, first, last, undated = {}, set(), {}, {}, 0
    for r in rows:
        station = r.get("station") or "?"
        stations.add(station)
        when = parse_date_fast(r.get("published"))
        if when is None:
            undated += 1
            continue
        week = (when - timedelta(days=when.weekday())).date()
        counts[(week, station)] = counts.get((week, station), 0) + 1
        first[station] = min(first.get(station, when), when)
        last[station] = max(last.get(station, when), when)
    if not counts:
        print("No rows with a readable published date.")
        return
    order = [s for s in STATION_ORDER if s in stations] + sorted(stations - set(STATION_ORDER))
    weeks = sorted({w for w, _ in counts})
    week, all_weeks = weeks[0], []
    while week <= weeks[-1]:
        all_weeks.append(week)
        week += timedelta(days=7)
    print("Rows per station per week (by published date; weeks start on Monday)")
    print(f"{'week of':12}" + "".join(f"{name:>7}" for name in order) + f"{'all':>7}")
    for week in all_weeks:
        cells = [counts.get((week, name), 0) for name in order]
        print(f"{week.isoformat():12}" + "".join(f"{n:>7}" for n in cells) + f"{sum(cells):>7}")
    print()
    for name in order:
        n = sum(v for (w, s), v in counts.items() if s == name)
        print(f"{name}: {n} rows, published {first[name]:%Y-%m-%d} to {last[name]:%Y-%m-%d}")
    if undated:
        print(f"{undated} rows have no readable published date and are not counted above.")
    print("A zero can mean 'no crash stories that week' or 'that week was never collected'. A scraper "
          "run prints a WARNING when its sources could not reach back to the start of the window.")


def reclassify_csv(path):
    """Re-apply the current category rules to rows already in the CSV (headline and summary only).

    Fills followup_type and moves stories between new crash / possible crash / follow-up. A
    "not Nebraska" label was decided from the full story text, which is not saved, so it is only
    lifted when the headline, summary or URL section now shows a Nebraska place (for example after
    a place name was added to NE_HINTS). Returns the number of rows changed."""
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        return 0
    rows = _read_csv(path)
    changed = 0
    for r in rows:
        category = r.get("category", "")
        if category not in ("new crash", "possible crash", "follow-up", "not Nebraska"):
            continue
        new_category, reason = classify(r.get("headline", ""), r.get("summary", ""))
        if new_category is None:
            continue
        ftype = reason if new_category == "follow-up" else ""
        before = (category, r.get("followup_type", ""))
        if category != "not Nebraska":
            r["category"] = new_category
        else:
            path_words = urlparse(r.get("url", "")).path.replace("-", " ").replace("/", " ").title()
            if nebraska_ok(f"{r.get('headline', '')} {r.get('summary', '')} {path_words}"):
                r["category"] = new_category          # Nebraska evidence found: lift the label
        r["followup_type"] = ftype
        changed += before != (r["category"], ftype)
    _write_csv(path, rows)
    return changed


# --------------------------------------------------------------------------
# Browser helpers
# --------------------------------------------------------------------------

LINKS_JS = """els => els.map(a => ({
    url: a.href,
    title: (a.innerText || a.textContent || '').trim(),
    in_chrome: !!a.closest('header, nav, footer')
}))"""

FEED_LINKS_JS = """els => els.map(e => ({href: e.href, type: (e.type || '')}))"""

MORE_BUTTONS_JS = """els => els
    .filter(e => /load more|show more|see more|view more|more stories/i.test(e.innerText || ''))
    .slice(0, 8)
    .map(e => ({
        tag: e.tagName.toLowerCase(),
        text: (e.innerText || '').trim().slice(0, 40),
        id: e.id || '',
        cls: (e.className || '').toString().slice(0, 60)
    }))"""

ARTICLE_JS = r"""() => {
    const meta = (...selectors) => {
        for (const s of selectors) {
            const el = document.querySelector(s);
            if (el) {
                const v = el.getAttribute('content') || el.getAttribute('datetime') || (el.innerText || '').trim();
                if (v) return v;
            }
        }
        return '';
    };
    // JSON-LD (most news sites publish headline/date/author here)
    let ld = {};
    for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
        try {
            const data = JSON.parse(s.textContent);
            const items = Array.isArray(data) ? data : (data['@graph'] || [data]);
            for (const it of items) {
                const type = [].concat(it['@type'] || []).join(',');
                if (!ld.found && /Article/i.test(type)) {
                    const a = Array.isArray(it.author) ? it.author[0] : it.author;
                    ld = {
                        found: true,
                        headline: it.headline || '',
                        description: it.description || '',
                        published: it.datePublished || '',
                        author: a ? (typeof a === 'string' ? a : (a.name || '')) : ''
                    };
                }
            }
        } catch (e) {}
    }
    const text = document.body.innerText;
    const m = text.match(/Published(?:\s+on)?:?\s*([^\n|]+)/i);
    let published = '', published_source = '';
    const candidates = [
        ['json-ld', ld.published || ''],
        ['meta article:published_time', meta('meta[property="article:published_time"]')],
        ['meta datePublished', meta('meta[itemprop="datePublished"]')],
        ['meta name=date', meta('meta[name="date"]', 'meta[name="pubdate"]')],
        ['time element', meta('time[datetime]')],
        ['page text', m ? m[1].trim() : '']
    ];
    for (const [label, value] of candidates) {
        if (value) { published = value; published_source = label; break; }
    }
    const h1 = document.querySelector('h1');
    const root = document.querySelector('article') || document.querySelector('main') || document.body;
    const paragraphs = Array.from(root.querySelectorAll('p'))
        .map(p => p.innerText.trim())
        .filter(t => t.length > 30)
        .slice(0, 40);
    return {
        title: (h1 && h1.innerText.trim()) || ld.headline || meta('meta[property="og:title"]'),
        published,
        published_source,
        author: ld.author || meta('meta[name="author"]', 'meta[property="article:author"]'),
        summary: meta('meta[property="og:description"]', 'meta[name="description"]') || ld.description || '',
        has_json_ld: !!ld.found,
        paragraphs
    };
}"""


async def fetch_bytes(context, url, timeout=20000):
    resp = await context.request.get(url, timeout=timeout)
    return resp.status, await resp.body()


def story_links(raw_links, host, pattern, include_nav=False):
    """Yield (url, title) for story-looking links; header/nav/footer links are skipped unless asked."""
    for link in raw_links:
        if link.get("in_chrome") and not include_nav:
            continue
        url = normalize_url(link["url"])
        if is_article_url(url, host, pattern):
            yield url, " ".join(link["title"].split())


async def collect_links(page, host, pattern, known, include_nav=False):
    """Add story links on the page to `known` (in page order); return the new ones."""
    batch = []
    raw = await page.locator("a[href]").evaluate_all(LINKS_JS)
    for url, title in story_links(raw, host, pattern, include_nav):
        if url not in known:
            known[url] = title
            batch.append(url)
        elif title and not known[url]:
            known[url] = title
    return batch


async def discover_feeds(page):
    found = []
    try:
        for e in await page.locator('link[rel="alternate"]').evaluate_all(FEED_LINKS_JS):
            if re.search(r"rss|atom|xml", e["type"], re.I) and e["href"]:
                found.append(normalize_url(e["href"]))
    except Exception:
        pass
    return found


async def advance(page, more_selector):
    """Click 'Load more' if there is one, otherwise scroll to trigger lazy loading."""
    try:
        button = (page.locator(more_selector) if more_selector
                  else page.get_by_role("button", name=MORE_RX)).last
        if await button.is_visible():
            await button.scroll_into_view_if_needed()
            await button.click(timeout=5000)
            await page.wait_for_timeout(1200)
            return
    except Exception:
        pass
    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    await page.wait_for_timeout(1500)


async def make_robots(context, start_url):
    parsed = urlparse(start_url)
    robots = RobotFileParser()
    try:
        status, body = await fetch_bytes(context, f"{parsed.scheme}://{parsed.netloc}/robots.txt")
        if status < 400:
            robots.parse(body.decode("utf-8", "replace").splitlines())
        else:
            robots.allow_all = True
    except Exception:
        print("warning: could not read robots.txt; continuing", file=sys.stderr)
        robots.allow_all = True
    return robots


def maybe_gunzip(data):
    return gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data


def parse_date_fast(value):
    """Sitemap timestamps are ISO-8601; this is ~20x faster than dateutil."""
    if not value:
        return None
    text = value.strip()
    try:
        result = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return parse_date(text)
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def parse_sitemap(xml_bytes, cutoff=None):
    """Stream a sitemap. Returns (kind, entries, total); kind is "index" or "urlset".

    For a urlset, entries older than `cutoff` (by publication date, else lastmod) are
    dropped while reading, so a 40,000-URL archive costs little time or memory."""
    kind, entries, total = "urlset", [], 0
    for _, node in ET.iterparse(io.BytesIO(xml_bytes), events=("end",)):
        tag = strip_ns(node.tag)
        if tag == "url":
            total += 1
            f = {}
            for child in node:
                name = strip_ns(child.tag)
                if name in ("loc", "lastmod"):
                    f[name] = (child.text or "").strip()
                elif name == "news":      # Google News sitemap block
                    for inner in child:
                        f.setdefault(strip_ns(inner.tag), (inner.text or "").strip())
            node.clear()
            if not f.get("loc"):
                continue
            published = parse_date_fast(f.get("publication_date"))   # exact
            lastmod = parse_date_fast(f.get("lastmod"))              # upper bound only
            bound = published or lastmod
            if cutoff is not None and bound is not None and bound < cutoff:
                continue
            entries.append({
                "url": normalize_url(f["loc"]),
                "title": clean_text(f.get("title")),
                "summary": "",
                "published": published,
                "lastmod": lastmod,
            })
        elif tag == "sitemap":
            total += 1
            f = {strip_ns(c.tag): (c.text or "").strip() for c in node}
            node.clear()
            if f.get("loc"):
                entries.append((f["loc"], parse_date_fast(f.get("lastmod"))))
        elif tag == "sitemapindex":
            kind = "index"
    return kind, entries, total


# Sitemaps that list authors, sections, tags, videos... never contain stories.
SKIP_SITEMAP = re.compile(r"(?:^|[-_.])(?:author|section|tag|video|image|topic)s?(?:[-_.]|$)", re.I)


# Sitemaps named for a month, e.g. sitemap-202612.xml. Only the whole file name counts, so a
# creation stamp such as content.2022-02-19T04:23:26.xml.gz is not mistaken for a month.
MONTH_SITEMAP = re.compile(r"^(?:sitemap)?[-_.]?(20\d{2})[-_]?(0[1-9]|1[0-2])\.xml(?:\.gz)?$", re.I)


def sitemap_month(label):
    """year*12+month for a month-named sitemap, else None."""
    m = MONTH_SITEMAP.match(label)
    return int(m.group(1)) * 12 + int(m.group(2)) if m else None


def sitemap_label(url):
    parts = [p for p in urlparse(url).path.split("/") if p]
    return parts[-1] if parts else url


def sitemap_sort_key(item):
    """Newest first. Story numbers grow over time on Hearst sites, which keeps old
    stories with a freshly bumped lastmod from jumping the queue; else use the date."""
    m = re.search(r"/(\d+)/?$", urlparse(item["url"]).path)
    if m:
        return (1, int(m.group(1)))
    stamp = item["published"] or item["lastmod"]
    return (0, stamp.timestamp() if stamp else 0.0)


async def load_sitemap_items(context, sitemap_urls, cutoff, max_sitemaps, budget=90.0, verbose=False):
    """Follow sitemaps (and index files, news first). Returns (items, notes).

    verbose=True prints progress as each file is fetched, so a big download is not silent."""
    items, notes = {}, []
    reached_past = False          # did any sitemap contain entries older than the window?
    queue, visited, fetched = list(sitemap_urls), set(), 0
    started = time.monotonic()

    def note(ok, text):
        notes.append((ok, text))
        if verbose and ok:
            print("  " + text, flush=True)

    while queue and fetched < max_sitemaps:
        url = queue.pop(0)
        if url in visited:
            continue
        visited.add(url)
        label = sitemap_label(url)
        if SKIP_SITEMAP.search(label):
            note(False, f"sitemap {label}: skipped (not a story list)")
            continue
        if time.monotonic() - started > budget:
            note(True, f"sitemap time budget ({budget:.0f}s) used up; skipping the rest")
            break
        if verbose:
            print(f"  fetching {label} ...", flush=True)
        t0 = time.monotonic()
        try:
            status, body = await fetch_bytes(context, url, timeout=60000)
        except Exception as error:
            note(False, f"sitemap {label}: failed ({type(error).__name__})")
            continue
        fetched += 1
        if status >= 400:
            note(False, f"sitemap {label}: HTTP {status}")
            continue
        try:
            kind, entries, total = parse_sitemap(maybe_gunzip(body), cutoff)
        except Exception as error:
            note(False, f"sitemap {label}: unreadable ({type(error).__name__})")
            continue
        took = f"{time.monotonic() - t0:.1f}s, {len(body) / 1e6:.1f} MB"
        if kind == "index":
            ref = (cutoff - timedelta(days=1)) if cutoff is not None else None   # local-date slack
            ref_month = ref.year * 12 + ref.month if ref is not None else None

            def worth_reading(child):
                loc, lastmod = child
                if SKIP_SITEMAP.search(sitemap_label(loc)):
                    return False
                month = sitemap_month(sitemap_label(loc))
                if month is not None and ref_month is not None and month < ref_month:
                    return False          # a month that ended before the window started
                return cutoff is None or lastmod is None or lastmod >= cutoff

            recent = [c for c in entries if worth_reading(c)]
            recent.sort(key=lambda c: ("news" not in c[0].lower(),
                                       -(sitemap_month(sitemap_label(c[0])) or 0),
                                       -(c[1].timestamp() if c[1] else 0)))
            queue = [c[0] for c in recent] + queue
            note(True, f"index {label}: {total} sitemaps, {len(recent)} worth reading ({took})")
        else:
            if cutoff is not None and total > len(entries):
                reached_past = True
            kept = f"{len(entries)} recent" if cutoff is not None else "all kept"
            note(True, f"{label}: {total} URLs, {kept} ({took})")
            for item in entries:
                items.setdefault(item["url"], item)
    return list(items.values()), notes, reached_past


# --------------------------------------------------------------------------
# Probe mode: look at the site and report, change nothing
# --------------------------------------------------------------------------

async def probe(args, context, page, article_page, host, pattern, feed_urls):
    print("=== PROBE (nothing is saved) ===")
    try:
        resp = await page.goto(args.start_url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(2500)
        print(f"Start page: {args.start_url} -> HTTP {resp.status if resp else '?'}, title: {await page.title()!r}")
    except Exception as error:
        print(f"Start page failed to load: {type(error).__name__}")
        return

    links = await page.locator("a[href]").evaluate_all(LINKS_JS)
    same_host = sorted({urlparse(normalize_url(l["url"])).path for l in links
                        if host_key(l["url"]) == host and urlparse(l["url"]).path not in ("", "/")})
    every_match = {normalize_url(l["url"]) for l in links
                   if is_article_url(normalize_url(l["url"]), host, pattern)}
    matches = list(dict.fromkeys(u for u, _ in story_links(links, host, pattern, args.include_nav_links)))
    ignored = len(every_match) - len(matches)
    print(f"Links matching the article pattern {pattern.pattern}  : {len(matches)}"
          + (f"  (+{ignored} more in header/nav/footer, ignored)" if ignored else ""))
    for u in matches[:5]:
        print("   ", u)
    if args.dated_urls:
        all_days = [url_date(u) for u in matches if url_date(u)]
        today = datetime.now(timezone.utc).date()
        days_seen = [x for x in all_days if (today - x).days <= args.evergreen_days]
        if len(all_days) > len(days_seen):
            print(f"      ({len(all_days) - len(days_seen)} links are more than {args.evergreen_days} days old, "
                  "probably permanent/promo links, and are not counted below)")
        if days_seen:
            reach = (max(days_seen) - min(days_seen)).days
            print(f"      story dates in these URLs: {min(days_seen)} to {max(days_seen)} ({reach} days)")
            if reach < args.days:
                print(f"      note: this page reaches back only {reach} day(s); the feed/sitemaps or --page must cover the rest")
    if not matches:
        print("  None matched. Sample same-site paths, to help choose --article-pattern:")
        for p in same_host[:12]:
            print("   ", p)

    buttons = await page.locator("button, a").evaluate_all(MORE_BUTTONS_JS)
    print(f"'Load more'-style controls: {len(buttons)}")
    for b in buttons:
        print(f"    <{b['tag']}> text={b['text']!r} id={b['id']!r} class={b['cls']!r}")
    if buttons:
        print("  (If the default click misses, pass a CSS selector with --more-selector.)")

    discovered = await discover_feeds(page)
    all_feeds = list(dict.fromkeys(feed_urls + discovered))
    print(f"Feeds: {len(all_feeds)} to try ({len(discovered)} auto-detected on the page)")
    feed_sample = []
    for feed in all_feeds:
        try:
            status, body = await fetch_bytes(context, feed)
            items = parse_feed(body) if status < 400 else []
            print(f"  {feed} -> HTTP {status}, {len(items)} items")
            for it in items[:3]:
                print(f"      {it['published'].isoformat() if it['published'] else 'no date'} | {it['title'][:70]}")
            dated = [i["published"] for i in items if i["published"]]
            if dated:
                span = (max(dated) - min(dated)).total_seconds() / 86400
                print(f"      feed spans {min(dated):%Y-%m-%d %H:%M} to {max(dated):%Y-%m-%d %H:%M} UTC ({span:.1f} days)")
                if span < args.days:
                    print(f"      note: this feed reaches back only {span:.1f} day(s); "
                          f"older stories have to come from the section page")
            feed_sample += [i["url"] for i in items[:3]]
        except Exception as error:
            print(f"  {feed} -> failed ({type(error).__name__})")

    robots = await make_robots(context, args.start_url)
    declared = robots.site_maps() or []
    root_url = f"{urlparse(args.start_url).scheme}://{urlparse(args.start_url).netloc}"
    print(f"robots.txt declares {len(declared)} sitemap(s)" + (":" if declared else "; trying common paths"))
    for m in declared[:5]:
        print("   ", m)
    sm_items, notes, _ = await load_sitemap_items(
        context, declared or [root_url + c for c in COMMON_SITEMAPS], None, args.max_sitemaps)
    for ok, text in notes:
        print("  " + text)
    sm_stories = [i for i in sm_items if is_article_url(i["url"], host, pattern)]
    print(f"Sitemap URLs matching the article pattern: {len(sm_stories)} of {len(sm_items)}")
    other = [i for i in sm_items if not is_article_url(i["url"], host, pattern)]
    if other:
        first = lambda item: (urlparse(item["url"]).path.strip("/").split("/")[0] or "(home)")
        folders = Counter(first(i) for i in other)
        print("      not matching, by first folder: "
              + ", ".join(f"/{name} ({n})" for name, n in folders.most_common(8)))
        shown, picked = set(), []
        for item in other:                      # a few examples from different folders
            if first(item) not in shown and len(picked) < 6:
                shown.add(first(item)); picked.append(urlparse(item["url"]).path)
        for path_ in picked:
            print("        e.g.", path_[:100])
        crashy = [i for i in other if CRASH.search(urlparse(i["url"]).path.replace("-", " "))]
        print(f"      {len(crashy)} of those {len(other)} skipped URLs have a crash word in the URL itself"
              + (", by first folder: " + ", ".join(f"/{n} ({c})" for n, c in
                                                   Counter(first(i) for i in crashy).most_common(5))
                 if crashy else ""))
        for item in crashy[:5]:
            print("        e.g.", urlparse(item["url"]).path[:100])
        if crashy:
            print("      These are crash stories the scraper is NOT reading. For KMTV, add --include-videos.")
    stamps = [i["published"] or i["lastmod"] for i in sm_stories if i["published"] or i["lastmod"]]
    if stamps:
        span = (max(stamps) - min(stamps)).total_seconds() / 86400
        print(f"      dates span {min(stamps):%Y-%m-%d %H:%M} to {max(stamps):%Y-%m-%d %H:%M} UTC ({span:.1f} days)")
        print("      (publication dates where the sitemap gives them, otherwise last-modified times,"
              " which can be later than the real publish date)")
        newest = sorted((i for i in sm_stories if i["published"] or i["lastmod"]),
                        key=lambda i: i["published"] or i["lastmod"], reverse=True)
        for i in newest[:3]:
            print(f"      {(i['published'] or i['lastmod']).isoformat()} | {(i['title'] or i['url'])[:70]}")
    sample_urls = list(dict.fromkeys(feed_sample + matches))[:3]
    print("Sample stories (what the scraper can read from them):")
    for url in sample_urls[:3]:
        try:
            resp = await article_page.goto(url, wait_until="domcontentloaded", timeout=30000)
            data = await article_page.evaluate(ARTICLE_JS)
            dt = parse_date(data["published"])
            print(f"  {url}  (HTTP {resp.status if resp else '?'})")
            print(f"      headline : {data['title'][:80]!r}")
            print(f"      published: {data['published']!r} via {data['published_source'] or 'NOTHING FOUND'}"
                  f" -> {dt.isoformat() if dt else 'could not parse'}")
            print(f"      summary  : {len(data['summary'])} chars | author: {data['author']!r} | "
                  f"JSON-LD: {data['has_json_ld']} | paragraphs: {len(data['paragraphs'])}")
        except Exception as error:
            print(f"  {url} -> failed ({type(error).__name__})")
        await article_page.wait_for_timeout(int(args.delay * 1000))
    print("=== end of probe. Send me this output if anything above looks wrong. ===")


# --------------------------------------------------------------------------
# Main run
# --------------------------------------------------------------------------

async def run(args):
    from playwright.async_api import async_playwright

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=args.days)
    # URL dates are local dates, so allow one day of slack before the exact check.
    min_date = (cutoff - timedelta(days=1)).date()
    host = host_key(args.start_url)
    pattern = re.compile(args.article_pattern)
    out = Path(args.out)
    seen_path = out.with_name(out.stem + ".seen.txt")

    feed_urls = ([] if args.no_default_feeds else list(args.default_feeds)) + (args.feed or [])
    stats = Counter()
    past_window = False           # did any source reach stories older than the window?
    oldest = None                 # oldest story date any source showed us

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=not args.headed)
        ctx_opts = {"user_agent": args.user_agent} if args.user_agent else {}
        context = await browser.new_context(**ctx_opts)
        if not args.load_assets:
            async def skip_heavy(route):
                if route.request.resource_type in ("image", "media", "font"):
                    await route.abort()
                else:
                    await route.continue_()
            await context.route("**/*", skip_heavy)

        listing = await context.new_page()
        article_page = await context.new_page()
        listing.set_default_timeout(10000)
        article_page.set_default_timeout(10000)

        try:
            if args.probe:
                await probe(args, context, listing, article_page, host, pattern, feed_urls)
                return

            saved_urls = prepare_csv(out)
            seen, evergreen, old_dates = load_seen(seen_path)
            robots = await make_robots(context, args.start_url)
            handled = set()          # URLs processed during this run
            opened = 0
            stale = 0                # consecutive "too old / already checked" stories

            async def handle(url, listing_title, feed_dt, lastmod=None, hint=""):
                """Process one story. Returns new | old | known | dup | skip."""
                nonlocal opened
                if url in handled:
                    return "dup"
                handled.add(url)
                url_day = url_date(url) if args.dated_urls else None
                if url_day is not None:
                    if url_day < min_date - timedelta(days=args.evergreen_days):
                        stats["ignored (very old URL date)"] += 1
                        return "evergreen"     # neutral: must not trigger the stop rule
                    if url_day < min_date:
                        stats["too old (URL date, not opened)"] += 1
                        return "old"
                if url in old_dates:
                    remembered = old_dates[url]
                    if remembered < cutoff - timedelta(days=args.evergreen_days):
                        stats["ignored (remembered as very old)"] += 1
                        return "evergreen"
                    if remembered < cutoff:
                        stats["too old (remembered date, not opened)"] += 1
                        return "old"
                    # Inside the window now (--days was widened). It was never classified, so open it.
                elif url in evergreen and not args.rescan:
                    stats["ignored (evergreen pages)"] += 1
                    return "evergreen"
                if url in saved_urls or (url in seen and not args.rescan):
                    stats["already checked"] += 1
                    return "known"
                bound = feed_dt or lastmod      # lastmod can only be later than publication
                if bound is not None and bound < cutoff:
                    stats["too old (feed/sitemap date)"] += 1
                    return "old"
                if args.headline_prefilter and listing_title and not CRASH.search(f"{listing_title} {hint}"):
                    stats["skipped by headline prefilter"] += 1
                    return "skip"
                if not robots.can_fetch("*", url):
                    stats["blocked by robots.txt"] += 1
                    return "skip"
                if opened >= args.max_articles:
                    stats["over --max-articles"] += 1
                    return "skip"
                if opened:
                    await article_page.wait_for_timeout(int(args.delay * 1000))
                opened += 1
                if opened % 10 == 0:
                    saved_so_far = sum(v for k, v in stats.items() if k.startswith("saved"))
                    print(f"  ... {opened} stories opened, {saved_so_far} saved so far", flush=True)
                try:
                    resp = await article_page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    if resp and resp.status >= 400:
                        print(f"HTTP {resp.status}: {url}")
                        stats["http error"] += 1
                        return "skip"
                    data = await article_page.evaluate(ARTICLE_JS)
                except Exception as error:
                    print(f"Failed: {url} ({type(error).__name__})")
                    stats["failed to load"] += 1
                    return "skip"

                headline = data["title"] or listing_title
                summary = data["summary"]
                published_dt = parse_date(data["published"]) or feed_dt
                note_oldest(published_dt)
                if published_dt is None and url_day is None and lastmod is not None:
                    stats["no page date (used sitemap lastmod)"] += 1   # approximate: lastmod can be later
                    published_dt = lastmod
                if published_dt is None:
                    if url_day is not None:
                        stats["no page date (used URL date)"] += 1
                        published = url_day.isoformat()
                    else:
                        stats["no date found (kept)"] += 1
                        published = ""
                else:
                    if not cutoff <= published_dt <= now + timedelta(hours=1):
                        # Outside the window: remember the date, NOT "checked", so a later run
                        # with a wider --days opens and classifies it.
                        old_dates[url] = published_dt
                        mark_seen(seen_path, url, old_published=published_dt)
                        if published_dt < cutoff - timedelta(days=args.evergreen_days):
                            # Years-old permanent page: must not trigger the stop rule on a listing.
                            stats["ignored (evergreen pages)"] += 1
                            return "evergreen"
                        stats["too old (article date)"] += 1
                        return "old"
                    published = published_dt.isoformat()

                mark_seen(seen_path, url)
                category, reason = classify(headline, summary)
                if category is None:
                    stats[f"rejected: {reason}"] += 1
                    return "new"
                ftype = reason if category == "follow-up" else ""
                if category == "possible crash" and args.headline_only:
                    stats["rejected: crash word only in summary"] += 1
                    return "new"
                if category == "follow-up" and args.drop_followups:
                    stats["rejected: follow-up"] += 1
                    print(f"skip (follow-up): {headline}")
                    return "new"

                blob = " ".join([headline, summary] + data["paragraphs"])
                # Section names in the URL (/central-omaha/..., /papillion-lavista-ralston-bellevue/...)
                # are region evidence too; title-case them so they match the place names.
                path_words = urlparse(url).path.replace("-", " ").replace("/", " ").title()
                if not args.any_region and not nebraska_ok(blob + " " + path_words):
                    if args.drop_non_nebraska:
                        stats["rejected: not Nebraska"] += 1
                        return "new"
                    category = "not Nebraska"   # kept, but labelled so it is easy to filter out

                append_row(out, {
                    "station": args.station,
                    "headline": headline, "url": url, "published": published,
                    "author": data["author"], "summary": summary, "category": category,
                    "followup_type": ftype,
                    "scraped_at": now.isoformat(timespec="seconds"), **details(blob),
                })
                saved_urls.add(url)
                stats["saved (not Nebraska)" if category == "not Nebraska"
                      else "saved (follow-up)" if category == "follow-up" else "saved"] += 1
                print(f"MATCH ({category}): {headline}")
                return "new"

            handle_inner = handle

            def note_oldest(when):
                nonlocal oldest
                if when is not None and (oldest is None or when < oldest):
                    oldest = when

            async def handle(url, listing_title, feed_dt, lastmod=None, hint=""):
                """handle_inner, plus bookkeeping: has any source reached back past the window?"""
                nonlocal past_window
                status = await handle_inner(url, listing_title, feed_dt, lastmod, hint)
                if status == "old":
                    past_window = True
                note_oldest(feed_dt)
                if args.dated_urls:
                    day = url_date(url)
                    if day is not None:
                        note_oldest(datetime(day.year, day.month, day.day, tzinfo=timezone.utc))
                return status

            # ---- open the section page (also reveals feeds) ----
            print(f"[{args.station}] Looking for car-crash stories from the last {args.days} day(s).")

            async def open_listing(url):
                try:
                    resp = await listing.goto(url, wait_until="domcontentloaded", timeout=60000)
                    await listing.wait_for_timeout(2500)
                    if resp and resp.status >= 400:
                        print(f"warning: {url} returned HTTP {resp.status}; use --start-url/--page, "
                              "or run --probe to see what the site offers.", file=sys.stderr)
                        return False
                    return True
                except Exception as error:
                    print(f"warning: could not open {url} ({type(error).__name__}); skipping that page.",
                          file=sys.stderr)
                    return False

            async def crawl(page_url):
                """Walk the listing page that is open, newest first, until a stale run."""
                nonlocal stale
                stale = 0
                known_links = {}
                clicks = 0
                while True:
                    batch = await collect_links(listing, host, pattern, known_links, args.include_nav_links)
                    if clicks == 0 and not batch:
                        print(f"No story links matched '{args.article_pattern}' on {page_url}. "
                              "Run with --probe to see what the page contains.", file=sys.stderr)
                    for story in batch:
                        status = await handle(story, known_links[story], None)
                        if status == "new":
                            stale = 0
                        elif status == "old":      # "known" stories say nothing about older ones
                            stale += 1
                        if stale >= args.stale_after:
                            print(f"{stale} stories in a row were too old or already checked; "
                                  f"done with {page_url}.")
                            return
                    if opened >= args.max_articles or clicks >= args.max_clicks:
                        return
                    await advance(listing, args.more_selector)
                    clicks += 1
                    if not await _has_new_links(listing, host, pattern, known_links, args.include_nav_links):
                        await listing.wait_for_timeout(2000)
                        if not await _has_new_links(listing, host, pattern, known_links, args.include_nav_links):
                            print(f"No new stories after loading more on {page_url}; done with it.")
                            return

            first_ok = await open_listing(args.start_url)

            # ---- source 1: feeds (dated, so old items are skipped without opening them) ----
            if first_ok:
                feed_urls += await discover_feeds(listing)
            feed_items = []
            for feed in dict.fromkeys(feed_urls):
                try:
                    status, body = await fetch_bytes(context, feed)
                    items = parse_feed(body) if status < 400 else []
                    print(f"feed {'ok' if items else 'empty/failed'}: {feed} (HTTP {status}, {len(items)} items)")
                    feed_items += [i for i in items if host_key(i["url"]) == host]
                except Exception as error:
                    print(f"feed failed: {feed} ({type(error).__name__})")
            for item in feed_items:
                await handle(item["url"], item["title"], item["published"], hint=item["summary"])

            # ---- source 2: sitemaps (declared in robots.txt; often reach back further than the feed) ----
            if not args.no_sitemaps:
                root_url = f"{urlparse(args.start_url).scheme}://{urlparse(args.start_url).netloc}"
                maps = robots.site_maps() or [root_url + c for c in COMMON_SITEMAPS]
                print("Reading sitemaps (big archive files can take a minute)...", flush=True)
                sm_items, _, sm_past = await load_sitemap_items(context, maps, cutoff, args.max_sitemaps,
                                                       budget=args.sitemap_budget, verbose=True)
                if sm_past:
                    past_window = True
                sm_total = len(sm_items)
                sm_items = [i for i in sm_items if is_article_url(i["url"], host, pattern)]
                sm_skipped = sm_total - len(sm_items)
                if sm_skipped:
                    stats["sitemap URLs skipped (not story-like)"] += sm_skipped
                sm_items.sort(key=sitemap_sort_key, reverse=True)
                print(f"sitemaps: {len(sm_items)} recent story URLs to check, newest first "
                      "(each opened page takes about 2 seconds)"
                      + (f"; {sm_skipped} other recent URLs skipped as not story-like" if sm_skipped else ""),
                      flush=True)
                sm_stale = 0
                for item in sm_items:
                    status = await handle(item["url"], item["title"], item["published"], item["lastmod"])
                    if status == "new":
                        sm_stale = 0
                    elif status in ("old", "evergreen"):     # "known" is neutral, see crawl()
                        # Newest-first by story number: a very old page means we are past the window.
                        sm_stale += 1
                    if not args.dated_urls and sm_stale >= args.stale_after:
                        print(f"{sm_stale} sitemap stories in a row were too old or already checked; "
                              "done with sitemaps.", flush=True)
                        break
                    if opened >= args.max_articles:
                        print(f"Reached --max-articles ({args.max_articles}); stopping here. Run the same command again "
                              "(without --rescan) to continue with older stories.", flush=True)
                        break

            # ---- source 3: section page(s), newest first ----
            if first_ok:
                await crawl(args.start_url)
            for extra in args.page or []:
                if await open_listing(extra):
                    await crawl(extra)
        finally:
            await browser.close()

    if args.probe:
        return
    print("\nDone.")
    for key, count in sorted(stats.items(), key=lambda kv: (not kv[0].startswith("saved"), kv[0])):
        print(f"  {key}: {count}")
    if stats.get("no page date (used URL date)"):
        print("  note: some pages had no readable timestamp, so the date in the URL was used.")
    if stats.get("no date found (kept)"):
        print("  note: some stories had no readable date. Run --probe to see how pages expose it.")
    print(f"Saved rows are in {out}")
    if not past_window:
        seen_note = f" The oldest story any source showed was from {oldest:%Y-%m-%d}." if oldest else ""
        cap_note = " The --max-articles cap was also reached." if opened >= args.max_articles else ""
        print(f"\nWARNING [{args.station}]: no source reached back past the start of your {args.days}-day "
              f"window ({cutoff:%Y-%m-%d}), so stories from the earlier part of the window may be missing."
              f"{seen_note}{cap_note} Try a larger --max-clicks, add --page <another section URL>, "
              "or run --probe to see how far the feed and sitemaps reach.")
    try:
        total, dup_rows, groups = mark_duplicates(out)
        if groups:
            print(f"Duplicate stories: {dup_rows} rows repeat a story from another station "
                  f"({groups} stories); see the duplicate_group and duplicate_of columns.")
    except Exception as error:      # never lose a run over bookkeeping
        print(f"warning: could not mark duplicates ({type(error).__name__}: {error})", file=sys.stderr)


async def _has_new_links(page, host, pattern, known, include_nav=False):
    """True if the page now lists story links we have not collected yet."""
    raw = await page.locator("a[href]").evaluate_all(LINKS_JS)
    return any(url not in known for url, _ in story_links(raw, host, pattern, include_nav))


def main(cfg, argv=None):
    ap = argparse.ArgumentParser(description=cfg.doc or f"{cfg.name} crash scraper",
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--probe", action="store_true", help="inspect the site and report; save nothing")
    ap.add_argument("--days", type=int, default=3, help="only stories from the last N days (default 3)")
    ap.add_argument("--out", default=OUTPUT_DEFAULT,
                    help=f"CSV to append to; every station shares it (default {OUTPUT_DEFAULT})")
    ap.add_argument("--start-url", default=cfg.default_start, help="section page to read")
    ap.add_argument("--page", action="append", help="extra section page to read, e.g. a crime/traffic page (repeatable)")
    ap.add_argument("--feed", action="append", help="extra RSS/Atom URL (repeatable)")
    ap.add_argument("--no-sitemaps", action="store_true", help="skip sitemap discovery")
    ap.add_argument("--include-videos", action="store_true",
                    help="also read video pages where the site has them (KMTV /videos/...): slower, and a "
                         "video often repeats a story. Weather videos are still skipped")
    ap.add_argument("--max-sitemaps", type=int, default=6, help="max sitemap files to fetch (default 6)")
    ap.add_argument("--sitemap-budget", type=float, default=90.0,
                    help="stop fetching more sitemap files after this many seconds (default 90)")
    ap.add_argument("--headline-prefilter", action="store_true",
                    help="skip stories whose headline/summary has no crash keyword, without opening them (faster)")
    ap.add_argument("--no-default-feeds", action="store_true", help="skip the guessed default feed")
    ap.add_argument("--article-pattern", default=cfg.article_pattern, help="regex for story URL paths")
    ap.add_argument("--more-selector", help='CSS selector of the "Load more" control')
    ap.add_argument("--include-nav-links", action="store_true",
                    help="also follow story links found in the header, nav or footer")
    ap.add_argument("--evergreen-days", type=int, default=30,
                    help="pages published more than this many days before the cutoff are ignored (default 30)")
    ap.add_argument("--max-clicks", type=int, default=15, help='max "Load more"/scroll steps (default 15)')
    ap.add_argument("--max-articles", type=int, default=None,
                    help="max stories to open per station (default: 60 per day of --days, at least 400)")
    ap.add_argument("--stale-after", type=int, default=8,
                    help="stop after this many consecutive old/already-checked stories (default 8)")
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between stories (default 1.0)")
    ap.add_argument("--drop-non-nebraska", "--nebraska-only", dest="drop_non_nebraska", action="store_true",
                    help='discard stories that never mention Nebraska instead of saving them with category "not Nebraska"')
    ap.add_argument("--any-region", action="store_true",
                    help="skip the Nebraska check: out-of-state stories keep their normal category")
    ap.add_argument("--headline-only", action="store_true",
                    help='drop "possible crash" stories (crash word only in the summary)')
    ap.add_argument("--drop-followups", action="store_true",
                    help='discard court/follow-up stories instead of saving them with category "follow-up"')
    ap.add_argument("--include-followups", action="store_true", help=argparse.SUPPRESS)  # old flag; now the default
    ap.add_argument("--rescan", action="store_true", help="re-check stories listed in <out>.seen.txt")
    ap.add_argument("--load-assets", action="store_true", help="load images/fonts/media (slower)")
    ap.add_argument("--headed", action="store_true", help="show the browser window")
    ap.add_argument("--user-agent", help="override the browser User-Agent")
    args = ap.parse_args(argv)
    if args.max_articles is None:
        args.max_articles = max(400, 60 * args.days)
    if args.include_videos:
        if cfg.video_pattern:
            args.article_pattern = f"(?:{args.article_pattern})|(?:{cfg.video_pattern})"
        else:
            print(f"note: {cfg.name} has no separate video pages to include; --include-videos ignored.")
    args.station = cfg.name
    args.dated_urls = cfg.dated_urls
    args.default_feeds = cfg.default_feeds
    asyncio.run(run(args))
