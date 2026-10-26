#!/usr/bin/env python3
"""
wowt_scraper_merged.py - collect recent car-crash stories from wowt.com (Omaha, NE).

Keeps the approach that is known to work on the live site (a real browser
walks https://www.wowt.com/news/ and its "Load more" button), and adds:

  * Stops clicking "Load more" once a whole batch is older than the cutoff
    (every story URL carries its date: /YYYY/MM/DD/slug/).
  * Skips stories that are too old BEFORE opening them.
  * Appends to the CSV and dedupes across runs (also remembers non-crash
    stories it already checked, in <out>.seen.txt, so reruns are fast).
  * Drops court/follow-up stories (verdicts, bond hearings), video roundups
    and non-car crashes (planes, helicopters, "crash course", ...).
  * Adds roads mentioned and death/injury flags, and an optional
    --nebraska-only filter for Iowa-side (Council Bluffs) stories.
  * Checks robots.txt, waits between stories, skips images/fonts/media.

Setup:
    pip install -r requirements.txt
    playwright install chromium

Usage:
    python wowt_scraper_merged.py                     # last 3 days -> wowt_news.csv
    python wowt_scraper_merged.py --days 7 --nebraska-only
    python wowt_scraper_merged.py --include-followups # keep court stories, labelled
    python wowt_scraper_merged.py --rescan            # re-check stories already seen
"""
import argparse
import asyncio
import csv
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from dateutil import parser as date_parser

START_URL = "https://www.wowt.com/news/"

FIELDS = [
    "headline", "url", "published", "author", "summary",
    "category", "fatal_mentioned", "injury_mentioned", "roads_mentioned",
    "scraped_at",
]

# --------------------------------------------------------------------------
# Classification
# --------------------------------------------------------------------------

# A story must match this in its headline or summary.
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

# Headline-only checks (summaries of real car crashes often mention
# helicopters/airlifts, so we do not exclude on those).
EXCLUDE_TOPIC = re.compile(
    r"\b(plane|airplane|aircraft|helicopter|crash course|crash landing|"
    r"stock market|crypto|bitcoin)\b",
    re.I,
)
ROUNDUP = re.compile(
    r"\b(top \d+ on \d+|things you need to know|newscast|most-watched|week in review)\b",
    re.I,
)
FOLLOWUP = re.compile(
    r"\b(found guilty|guilty|sentenced|sentencing|pleads?|pleaded|bond|arraign\w*|"
    r"indicted|trial|jury|verdict|lawsuit|sues|convicted|judge|court|"
    r"motor vehicle homicide)\b",
    re.I,
)

NE_HINTS = re.compile(
    r"\b(Nebraska|Omaha|Lincoln|Bellevue|Papillion|La Vista|Millard|Elkhorn|"
    r"Fremont|Grand Island|Kearney|Norfolk|Douglas County|Sarpy County|"
    r"Lancaster County|I-80|I-29|I-680|I-480)\b"
)
IOWA_HINTS = re.compile(r"\b(Iowa|Council Bluffs|Pottawattamie|Sioux City)\b")

ROAD = re.compile(
    r"\b(?:I-\d{1,3}|Interstate \d{1,3}|Highway \d{1,3}|US-?\d{1,3}|Nebraska \d{1,3}|"
    r"\d{1,3}(?:st|nd|rd|th) (?:and|&) [A-Z]\w+|\d{1,3}(?:st|nd|rd|th) Street|"
    r"(?:[A-Z][a-z]+ ){1,2}(?:Road|Street|Avenue|Boulevard|Parkway|Drive))\b"
)
FATAL = re.compile(r"\b(dead|died|killed|fatal|fatality|deadly|pronounced)\b", re.I)
INJURY = re.compile(r"\b(injur\w+|hospitali[sz]ed|transported|airlifted|hurt)\b", re.I)


def classify(headline, summary):
    """Return (category, reason). category is None when the story is rejected."""
    if not CRASH.search(f"{headline} {summary}"):
        return None, "no crash keyword"
    if EXCLUDE_TOPIC.search(headline):
        return None, "non-car topic"
    if ROUNDUP.search(headline):
        return None, "roundup/newscast"
    if FOLLOWUP.search(headline):
        return "follow-up", "follow-up"
    return "new crash", ""


def details(blob):
    roads = sorted(set(m.strip() for m in ROAD.findall(blob)))[:8]
    return {
        "roads_mentioned": "; ".join(roads),
        "fatal_mentioned": "yes" if FATAL.search(blob) else "no",
        "injury_mentioned": "yes" if INJURY.search(blob) else "no",
    }


def nebraska_ok(blob):
    """False only when a story looks Iowa-side and has no Nebraska hints."""
    return bool(NE_HINTS.search(blob)) or not IOWA_HINTS.search(blob)


# --------------------------------------------------------------------------
# URL + date helpers
# --------------------------------------------------------------------------

def host_key(url):
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def is_article_url(url, host):
    parsed = urlparse(url)
    return host_key(url) == host and bool(
        re.match(r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$", parsed.path)
    )


def url_date(url):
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
    value = value.strip()
    value = re.sub(r"\bCDT\b", "-0500", value)
    value = re.sub(r"\bCST\b", "-0600", value)
    value = re.sub(r"\bUTC\b", "+0000", value)
    value = value.replace("Published:", "").strip()
    try:
        result = date_parser.parse(value, fuzzy=True)
        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)
        return result.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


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
    return set(path.read_text(encoding="utf-8").split()) if path.exists() else set()


def mark_seen(path, url):
    with path.open("a", encoding="utf-8") as fh:
        fh.write(url + "\n")


# --------------------------------------------------------------------------
# Browser work
# --------------------------------------------------------------------------

LINKS_JS = """els => els.map(a => ({
    url: a.href.split('#')[0],
    title: (a.innerText || a.textContent || '').trim()
}))"""

ARTICLE_JS = r"""() => {
    const pick = (...selectors) => {
        for (const s of selectors) {
            const el = document.querySelector(s);
            if (el) {
                const v = el.content || el.getAttribute('datetime') || (el.innerText || '').trim();
                if (v) return v;
            }
        }
        return '';
    };
    const text = document.body.innerText;
    const m = text.match(/Published:\s*([^\n|]+)/i);
    const h1 = document.querySelector('h1');
    const root = document.querySelector('article') || document.querySelector('main') || document.body;
    const paragraphs = Array.from(root.querySelectorAll('p'))
        .map(p => p.innerText.trim())
        .filter(t => t.length > 30)
        .slice(0, 40);
    return {
        title: h1 ? h1.innerText.trim() : '',
        published: pick('meta[property="article:published_time"]', 'time[datetime]')
                   || (m ? m[1].trim() : ''),
        author: pick('meta[name="author"]', 'meta[property="article:author"]'),
        summary: pick('meta[property="og:description"]', 'meta[name="description"]'),
        paragraphs,
    };
}"""


async def collect_links(page, host, known):
    """Add story links on the page to `known`; return the newly seen URLs."""
    batch = []
    for link in await page.locator("a[href]").evaluate_all(LINKS_JS):
        url = link["url"].split("?")[0]
        title = " ".join(link["title"].split())
        if not is_article_url(url, host):
            continue
        if url not in known:
            known[url] = title
            batch.append(url)
        elif title and not known[url]:
            known[url] = title
    return batch


async def run(args):
    from playwright.async_api import async_playwright

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=args.days)
    # URL dates are local dates, so allow one day of slack before the exact check.
    min_date = (cutoff - timedelta(days=1)).date()
    host = host_key(args.start_url)
    out = Path(args.out)
    seen_path = out.with_name(out.stem + ".seen.txt")

    saved_urls = prepare_csv(out)
    seen = load_seen(seen_path)
    stats = Counter()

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

        page = await context.new_page()
        page.set_default_timeout(10000)

        try:
            # robots.txt
            parsed = urlparse(args.start_url)
            robots = RobotFileParser()
            try:
                resp = await context.request.get(f"{parsed.scheme}://{parsed.netloc}/robots.txt")
                if resp.ok:
                    robots.parse((await resp.text()).splitlines())
                else:
                    robots.allow_all = True
            except Exception:
                print("warning: could not read robots.txt; continuing", file=sys.stderr)
                robots.allow_all = True

            if not robots.can_fetch("*", args.start_url):
                sys.exit(f"robots.txt disallows {args.start_url}")

            print(f"Opening {args.start_url}")
            print(f"Looking for car-crash stories from the last {args.days} day(s).")
            try:
                await page.goto(args.start_url, wait_until="domcontentloaded", timeout=60000)
            except Exception as error:
                sys.exit(f"Could not open {args.start_url} ({type(error).__name__}). "
                         "Check your connection and the URL, then try again.")
            await page.wait_for_timeout(2500)

            # ---- discover: click "Load more" until a whole batch is too old ----
            known = {}
            await collect_links(page, host, known)
            clicks = 0
            while clicks < args.max_clicks:
                button = page.get_by_role("button", name=re.compile("load more", re.I)).last
                try:
                    if not await button.is_visible():
                        break
                    await button.scroll_into_view_if_needed()
                    await button.click(timeout=5000)
                except Exception:
                    print("No more batches available.")
                    break
                clicks += 1
                await page.wait_for_timeout(1000)
                batch = await collect_links(page, host, known)
                if not batch:
                    await page.wait_for_timeout(2000)
                    batch = await collect_links(page, host, known)
                    if not batch:
                        print("No new stories after clicking; stopping.")
                        break
                dates = [d for d in (url_date(u) for u in batch) if d]
                print(f"Loaded batch {clicks} ({len(batch)} stories)")
                if dates and all(d < min_date for d in dates):
                    print(f"Batch {clicks} is entirely older than the cutoff; stopping.")
                    break

            # ---- choose what to open ----
            candidates = []
            for url, title in known.items():
                d = url_date(url)
                if d is None or d < min_date:
                    stats["too old (skipped by URL date)"] += 1
                elif url in saved_urls or (url in seen and not args.rescan):
                    stats["already checked"] += 1
                else:
                    candidates.append((url, title))
            candidates = candidates[: args.max_articles]
            print(f"Found {len(known)} story URLs; opening {len(candidates)} new in-range stories.")

            # ---- visit each story ----
            for i, (url, listing_title) in enumerate(candidates, start=1):
                if i > 1:
                    await page.wait_for_timeout(int(args.delay * 1000))
                if not robots.can_fetch("*", url):
                    stats["blocked by robots.txt"] += 1
                    continue
                try:
                    resp = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    if resp and resp.status >= 400:
                        print(f"[{i}/{len(candidates)}] HTTP {resp.status}: {url}")
                        stats["http error"] += 1
                        continue
                    data = await page.evaluate(ARTICLE_JS)
                except Exception as error:
                    print(f"[{i}/{len(candidates)}] Failed: {url} ({type(error).__name__})")
                    stats["failed to load"] += 1
                    continue

                headline = data["title"] or listing_title
                summary = data["summary"]
                published_dt = parse_date(data["published"])
                if published_dt is None:
                    # No usable timestamp: trust the date in the URL (already range-checked).
                    published = url_date(url).isoformat()
                else:
                    if not cutoff <= published_dt <= now + timedelta(hours=1):
                        stats["outside date range"] += 1
                        continue
                    published = published_dt.isoformat()

                mark_seen(seen_path, url)
                category, reason = classify(headline, summary)
                if category is None:
                    stats[f"rejected: {reason}"] += 1
                    continue
                if category == "follow-up" and not args.include_followups:
                    stats["rejected: follow-up"] += 1
                    print(f"[{i}/{len(candidates)}] skip (follow-up): {headline}")
                    continue

                blob = " ".join([headline, summary] + data["paragraphs"])
                if args.nebraska_only and not nebraska_ok(blob):
                    stats["rejected: Iowa-side"] += 1
                    continue

                row = {
                    "headline": headline,
                    "url": url,
                    "published": published,
                    "author": data["author"],
                    "summary": summary,
                    "category": category,
                    "scraped_at": now.isoformat(timespec="seconds"),
                    **details(blob),
                }
                append_row(out, row)
                saved_urls.add(url)
                stats["saved"] += 1
                print(f"[{i}/{len(candidates)}] MATCH ({category}): {headline}")
        finally:
            await browser.close()

    print("\nDone.")
    for key, count in sorted(stats.items(), key=lambda kv: (kv[0] != "saved", kv[0])):
        print(f"  {key}: {count}")
    print(f"Saved rows are in {out}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=3, help="only stories from the last N days (default 3)")
    ap.add_argument("--out", default="wowt_news.csv", help="CSV to append to (default wowt_news.csv)")
    ap.add_argument("--start-url", default=START_URL)
    ap.add_argument("--max-clicks", type=int, default=50, help='max "Load more" clicks')
    ap.add_argument("--max-articles", type=int, default=1000)
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between stories (default 1.0)")
    ap.add_argument("--nebraska-only", action="store_true", help="drop stories that look Iowa-side")
    ap.add_argument("--include-followups", action="store_true", help="keep court/follow-up stories, labelled")
    ap.add_argument("--rescan", action="store_true", help="re-check stories listed in <out>.seen.txt")
    ap.add_argument("--load-assets", action="store_true", help="load images/fonts/media (slower)")
    ap.add_argument("--headed", action="store_true", help="show the browser window")
    ap.add_argument("--user-agent", help="override the browser User-Agent")
    args = ap.parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
