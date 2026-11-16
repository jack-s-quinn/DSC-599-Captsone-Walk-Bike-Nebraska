#!/usr/bin/env python3
"""
koln_scraper.py - collect recent car-crash stories from 1011now.com (KOLN, Lincoln, NE).

Same filtering and CSV layout as wowt_scraper_merged.py and ketv_scraper.py,
so the three CSVs can be combined. 1011now.com is a Gray Media site like
WOWT, so story URLs carry their date (/YYYY/MM/DD/slug/). This version uses
that date to skip old stories WITHOUT opening them, and to stop reading a
listing as soon as it runs past the cutoff.

Discovery uses three sources: RSS feeds, the site's sitemaps (found through
robots.txt), and the section page(s) with "Load more" / scrolling. Links to
other Gray stations (wowt.com, knopnews2.com, ...) are ignored.

IMPORTANT: the story-URL pattern is confirmed from real 1011now.com stories
(and the "Published: ..." line on their pages). The default section page and
feed URL are guesses based on how Gray sites are usually built. Run  --probe
first; it prints what it finds and changes nothing.

Setup:
    pip install -r requirements.txt
    playwright install chromium

Usage:
    python koln_scraper.py --probe                   # check the site structure first
    python koln_scraper.py                           # last 3 days -> koln_news.csv
    python koln_scraper.py --days 7
    python koln_scraper.py --drop-non-nebraska      # discard out-of-state stories (default: keep them, category "not Nebraska")
    python koln_scraper.py --feed https://www.1011now.com/<feed-you-found>
    python koln_scraper.py --page https://www.1011now.com/<another-section>/
"""
import argparse
import asyncio
import csv
import gzip
import html
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urljoin, urlencode, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

from dateutil import parser as date_parser

# ---- guesses for a Gray Media (Arc XP) site: confirm with --probe ----
DEFAULT_START = "https://www.1011now.com/news/"
DEFAULT_FEEDS = ["https://www.1011now.com/arc/outboundfeeds/rss/?outputType=xml"]
DEFAULT_PATTERN = r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$"

FIELDS = [
    "headline", "url", "published", "author", "summary",
    "category", "fatal_mentioned", "injury_mentioned", "roads_mentioned",
    "scraped_at",
]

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
FOLLOWUP = re.compile(
    r"\b(found guilty|guilty|sentenced|sentencing|pleads?|pleaded|bond|arraign\w*|"
    r"indicted|trial|jury|verdict|lawsuit|sues|convicted|judge|court|"
    r"motor vehicle homicide|in connection (?:to|with)|wanted)\b",
    re.I,
)
NE_HINTS = re.compile(
    r"\b(?:Nebraska|Omaha|Lincoln|Bellevue|Papillion|La Vista|Millard|Elkhorn|Gretna|"
    r"Plattsmouth|Wahoo|Fremont|Grand Island|Kearney|North Platte|Scottsbluff|Norfolk|"
    r"Douglas County|Sarpy County|Lancaster County|Cass County|Saunders County|"
    r"Gage County|I-480|I-680|I-180)\b|\bNeb\."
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
    if FOLLOWUP.search(headline):
        return "follow-up", "follow-up"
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
    """Return (all checked URLs, the subset flagged as evergreen pages)."""
    seen, evergreen = set(), set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.strip().split("\t")
            if parts[0]:
                seen.add(parts[0])
                if len(parts) > 1 and parts[1] == "evergreen":
                    evergreen.add(parts[0])
    return seen, evergreen


def mark_seen(path, url, evergreen=False):
    with path.open("a", encoding="utf-8") as fh:
        fh.write(url + ("\tevergreen" if evergreen else "") + "\n")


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


async def fetch_bytes(context, url):
    resp = await context.request.get(url, timeout=20000)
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


def parse_sitemap(xml_bytes):
    """Return ("index", [(url, lastmod)]) or ("urlset", [item dicts])."""
    root = ET.fromstring(xml_bytes)
    if strip_ns(root.tag) == "sitemapindex":
        children = []
        for node in root:
            if strip_ns(node.tag) != "sitemap":
                continue
            f = {strip_ns(c.tag): (c.text or "").strip() for c in node}
            if f.get("loc"):
                children.append((f["loc"], parse_date(f.get("lastmod"))))
        return "index", children
    items = []
    for node in root:
        if strip_ns(node.tag) != "url":
            continue
        f = {}
        for child in node:
            name = strip_ns(child.tag)
            if name in ("loc", "lastmod"):
                f[name] = (child.text or "").strip()
            elif name == "news":  # Google News sitemap block
                for inner in child:
                    f.setdefault(strip_ns(inner.tag), (inner.text or "").strip())
        if f.get("loc"):
            items.append({
                "url": normalize_url(f["loc"]),
                "title": clean_text(f.get("title")),
                "summary": "",
                "published": parse_date(f.get("publication_date")),   # exact
                "lastmod": parse_date(f.get("lastmod")),              # upper bound only
            })
    return "urlset", items


async def load_sitemap_items(context, sitemap_urls, cutoff, max_sitemaps):
    """Follow sitemaps (and index files, newest/news first). Returns (items, notes)."""
    items, notes = {}, []
    queue, visited, fetched = list(sitemap_urls), set(), 0
    while queue and fetched < max_sitemaps:
        url = queue.pop(0)
        if url in visited:
            continue
        visited.add(url)
        try:
            status, body = await fetch_bytes(context, url)
        except Exception as error:
            notes.append((False, f"sitemap {url}: failed ({type(error).__name__})"))
            continue
        fetched += 1
        if status >= 400:
            notes.append((False, f"sitemap {url}: HTTP {status}"))
            continue
        try:
            kind, entries = parse_sitemap(maybe_gunzip(body))
        except Exception as error:
            notes.append((False, f"sitemap {url}: unreadable ({type(error).__name__})"))
            continue
        if kind == "index":
            recent = [c for c in entries if cutoff is None or c[1] is None or c[1] >= cutoff]
            recent.sort(key=lambda c: ("news" not in c[0].lower(), -(c[1].timestamp() if c[1] else 0)))
            queue = [c[0] for c in recent] + queue
            notes.append((True, f"sitemap index {url}: {len(entries)} sitemaps, {len(recent)} recent"))
        else:
            notes.append((True, f"sitemap {url}: {len(entries)} URLs"))
            for item in entries:
                items.setdefault(item["url"], item)
    return list(items.values()), notes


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
    sm_items, notes = await load_sitemap_items(
        context, declared or [root_url + c for c in COMMON_SITEMAPS], None, args.max_sitemaps)
    for ok, text in notes:
        print("  " + text)
    sm_stories = [i for i in sm_items if is_article_url(i["url"], host, pattern)]
    print(f"Sitemap URLs matching the article pattern: {len(sm_stories)} of {len(sm_items)}")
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

    feed_urls = ([] if args.no_default_feeds else list(DEFAULT_FEEDS)) + (args.feed or [])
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

        listing = await context.new_page()
        article_page = await context.new_page()
        listing.set_default_timeout(10000)
        article_page.set_default_timeout(10000)

        try:
            if args.probe:
                await probe(args, context, listing, article_page, host, pattern, feed_urls)
                return

            saved_urls = prepare_csv(out)
            seen, evergreen = load_seen(seen_path)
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
                url_day = url_date(url)
                if url_day is not None:
                    if url_day < min_date - timedelta(days=args.evergreen_days):
                        stats["ignored (very old URL date)"] += 1
                        return "evergreen"     # neutral: must not trigger the stop rule
                    if url_day < min_date:
                        stats["too old (URL date, not opened)"] += 1
                        return "old"
                if url in evergreen and not args.rescan:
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
                if published_dt is None:
                    stats["no page date (used URL date)"] += 1
                    published = url_day.isoformat() if url_day else ""
                else:
                    if not cutoff <= published_dt <= now + timedelta(hours=1):
                        if published_dt < cutoff - timedelta(days=args.evergreen_days):
                            # Years-old permanent page (policy, contact, spotlight...): not part
                            # of the newest-first listing, so it must not trigger the stop rule.
                            mark_seen(seen_path, url, evergreen=True)
                            evergreen.add(url)
                            stats["ignored (evergreen pages)"] += 1
                            return "evergreen"
                        mark_seen(seen_path, url)
                        stats["too old (article date)"] += 1
                        return "old"
                    published = published_dt.isoformat()

                mark_seen(seen_path, url)
                category, reason = classify(headline, summary)
                if category is None:
                    stats[f"rejected: {reason}"] += 1
                    return "new"
                if category == "possible crash" and args.headline_only:
                    stats["rejected: crash word only in summary"] += 1
                    return "new"
                if category == "follow-up" and not args.include_followups:
                    stats["rejected: follow-up"] += 1
                    print(f"skip (follow-up): {headline}")
                    return "new"

                blob = " ".join([headline, summary] + data["paragraphs"])
                if not args.any_region and not nebraska_ok(blob):
                    if args.drop_non_nebraska:
                        stats["rejected: not Nebraska"] += 1
                        return "new"
                    category = "not Nebraska"   # kept, but labelled so it is easy to filter out

                append_row(out, {
                    "headline": headline, "url": url, "published": published,
                    "author": data["author"], "summary": summary, "category": category,
                    "scraped_at": now.isoformat(timespec="seconds"), **details(blob),
                })
                saved_urls.add(url)
                stats["saved (not Nebraska)" if category == "not Nebraska" else "saved"] += 1
                print(f"MATCH ({category}): {headline}")
                return "new"

            # ---- open the section page (also reveals feeds) ----
            print(f"Looking for car-crash stories from the last {args.days} day(s).")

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
                        elif status in ("old", "known"):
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
                sm_items, notes = await load_sitemap_items(context, maps, cutoff, args.max_sitemaps)
                for ok, text in notes:
                    if ok:
                        print(text)
                sm_items = [i for i in sm_items if is_article_url(i["url"], host, pattern)]
                floor = datetime.min.replace(tzinfo=timezone.utc)
                sm_items.sort(key=lambda i: i["published"] or i["lastmod"] or floor, reverse=True)
                if sm_items:
                    print(f"sitemaps: {len(sm_items)} story URLs")
                for item in sm_items:
                    await handle(item["url"], item["title"], item["published"], item["lastmod"])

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
    print(f"Saved rows are in {out}")


async def _has_new_links(page, host, pattern, known, include_nav=False):
    """True if the page now lists story links we have not collected yet."""
    raw = await page.locator("a[href]").evaluate_all(LINKS_JS)
    return any(url not in known for url, _ in story_links(raw, host, pattern, include_nav))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--probe", action="store_true", help="inspect the site and report; save nothing")
    ap.add_argument("--days", type=int, default=3, help="only stories from the last N days (default 3)")
    ap.add_argument("--out", default="koln_news.csv", help="CSV to append to (default koln_news.csv)")
    ap.add_argument("--start-url", default=DEFAULT_START, help="section page to read")
    ap.add_argument("--page", action="append", help="extra section page to read, e.g. a crime/traffic page (repeatable)")
    ap.add_argument("--feed", action="append", help="extra RSS/Atom URL (repeatable)")
    ap.add_argument("--no-sitemaps", action="store_true", help="skip sitemap discovery")
    ap.add_argument("--max-sitemaps", type=int, default=6, help="max sitemap files to fetch (default 6)")
    ap.add_argument("--headline-prefilter", action="store_true",
                    help="skip stories whose headline/summary has no crash keyword, without opening them (faster)")
    ap.add_argument("--no-default-feeds", action="store_true", help="skip the guessed default feed")
    ap.add_argument("--article-pattern", default=DEFAULT_PATTERN, help="regex for story URL paths")
    ap.add_argument("--more-selector", help='CSS selector of the "Load more" control')
    ap.add_argument("--include-nav-links", action="store_true",
                    help="also follow story links found in the header, nav or footer")
    ap.add_argument("--evergreen-days", type=int, default=30,
                    help="pages published more than this many days before the cutoff are ignored (default 30)")
    ap.add_argument("--max-clicks", type=int, default=15, help='max "Load more"/scroll steps (default 15)')
    ap.add_argument("--max-articles", type=int, default=400, help="max stories to open per run (default 400)")
    ap.add_argument("--stale-after", type=int, default=8,
                    help="stop after this many consecutive old/already-checked stories (default 8)")
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between stories (default 1.0)")
    ap.add_argument("--drop-non-nebraska", "--nebraska-only", dest="drop_non_nebraska", action="store_true",
                    help='discard stories that never mention Nebraska instead of saving them with category "not Nebraska"')
    ap.add_argument("--any-region", action="store_true",
                    help="skip the Nebraska check: out-of-state stories keep their normal category")
    ap.add_argument("--headline-only", action="store_true",
                    help='drop "possible crash" stories (crash word only in the summary)')
    ap.add_argument("--include-followups", action="store_true", help="keep court/follow-up stories, labelled")
    ap.add_argument("--rescan", action="store_true", help="re-check stories listed in <out>.seen.txt")
    ap.add_argument("--load-assets", action="store_true", help="load images/fonts/media (slower)")
    ap.add_argument("--headed", action="store_true", help="show the browser window")
    ap.add_argument("--user-agent", help="override the browser User-Agent")
    args = ap.parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
