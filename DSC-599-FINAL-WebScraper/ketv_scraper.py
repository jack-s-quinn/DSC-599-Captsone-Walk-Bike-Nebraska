#!/usr/bin/env python3
"""
ketv_scraper.py - collect recent car-crash stories from ketv.com (Omaha, NE).

Part of a set of four scrapers (WOWT, KETV, KOLN, KMTV) that all write to the
same CSV, crash_stories.csv, with a "station" column. The shared engine lives
in crash_common.py; keep these files in the same folder.

ketv.com story URLs have no date (/article/slug/NUMBER), so stories are read newest-first
(by feed, sitemap and page order) and the scraper stops after a run of old or
already-checked stories.

Setup:
    pip install -r requirements.txt
    playwright install chromium

Usage:
    python ketv_scraper.py --probe          # check the site structure first; saves nothing
    python ketv_scraper.py                  # last 3 days -> crash_stories.csv
    python ketv_scraper.py --days 7
    python ketv_scraper.py --drop-followups # discard follow-up stories instead of saving them
    python ketv_scraper.py --drop-non-nebraska
    python ketv_scraper.py --feed https://<site>/<feed-you-found>
"""
from crash_common import Station, main

STATION = Station(
    name="KETV",
    default_start="https://www.ketv.com/local-news",
    default_feeds=["https://www.ketv.com/topstories-rss"],
    article_pattern=r"^/article/[^/]+/\d+/?$",
    dated_urls=False,
    doc=__doc__,
)

if __name__ == "__main__":
    main(STATION)
