#!/usr/bin/env python3
"""
koln_scraper.py - collect recent car-crash stories from 1011now.com (KOLN, Lincoln, NE).

Part of a set of four scrapers (WOWT, KETV, KOLN, KMTV) that all write to the
same CSV, crash_stories.csv, with a "station" column. The shared engine lives
in crash_common.py; keep these files in the same folder.

1011now.com story URLs carry their date (/YYYY/MM/DD/slug/), so old stories are skipped without
being opened. Links to sister stations (wowt.com, ...) are ignored.

Setup:
    pip install -r requirements.txt
    playwright install chromium

Usage:
    python koln_scraper.py --probe          # check the site structure first; saves nothing
    python koln_scraper.py                  # last 3 days -> crash_stories.csv
    python koln_scraper.py --days 7
    python koln_scraper.py --drop-followups # discard follow-up stories instead of saving them
    python koln_scraper.py --drop-non-nebraska
    python koln_scraper.py --feed https://<site>/<feed-you-found>
"""
from crash_common import Station, main

STATION = Station(
    name="KOLN",
    default_start="https://www.1011now.com/news/",
    default_feeds=["https://www.1011now.com/arc/outboundfeeds/rss/?outputType=xml"],
    article_pattern=r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$",
    dated_urls=True,
    doc=__doc__,
)

if __name__ == "__main__":
    main(STATION)
