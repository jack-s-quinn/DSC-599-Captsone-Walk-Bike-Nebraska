#!/usr/bin/env python3
"""
wowt_scraper_merged.py - collect recent car-crash stories from wowt.com (Omaha, NE).

Part of a set of four scrapers (WOWT, KETV, KOLN, KMTV) that all write to the
same CSV, crash_stories.csv, with a "station" column. The shared engine lives
in crash_common.py; keep these files in the same folder.

wowt.com story URLs carry their date (/YYYY/MM/DD/slug/), so old stories are skipped without
being opened. The /news/ page with its "Load more" button is the part your original scraper
used; feeds and sitemaps are extra sources. Run --probe once to confirm the feed and sitemaps.

Setup:
    pip install -r requirements.txt
    playwright install chromium

Usage:
    python wowt_scraper_merged.py --probe          # check the site structure first; saves nothing
    python wowt_scraper_merged.py                  # last 3 days -> crash_stories.csv
    python wowt_scraper_merged.py --days 7
    python wowt_scraper_merged.py --drop-followups # discard follow-up stories instead of saving them
    python wowt_scraper_merged.py --drop-non-nebraska
    python wowt_scraper_merged.py --feed https://<site>/<feed-you-found>
"""
from crash_common import Station, main

STATION = Station(
    name="WOWT",
    default_start="https://www.wowt.com/news/",
    default_feeds=["https://www.wowt.com/arc/outboundfeeds/rss/?outputType=xml"],
    article_pattern=r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$",
    dated_urls=True,
    doc=__doc__,
)

if __name__ == "__main__":
    main(STATION)
