#!/usr/bin/env python3
"""
three_news_now_scraper.py - collect recent car-crash stories from 3newsnow.com (KMTV, Omaha, NE).

Part of a set of four scrapers (WOWT, KETV, KOLN, KMTV) that all write to the
same CSV, crash_stories.csv, with a "station" column. The shared engine lives
in crash_common.py; keep these files in the same folder.

3newsnow.com story URLs have no date, so stories are read newest-first and the scraper stops
after a run of old or already-checked stories. Stories live under /news/local-news/... and also
under regional sections such as /council-bluffs/... or /west-omaha/..., so the default URL
pattern accepts one or two path folders followed by a headline-style slug (at least four words).
Video and weather pages are skipped by default. Run with --include-videos to read the video
pages too (weather videos are still skipped): some crash news runs as "SCENE VIDEO: ..." clips.
Video pages carry no article date, so the sitemap's last-modified date is used.
Up to five folders before the slug are accepted (neighborhood stories sit four deep, e.g. /news/local-news/in-your-neighborhood/gretna/slug).
Month-named sitemaps (sitemap-202612.xml) are read newest month first and older months skipped.

Setup:
    pip install -r requirements.txt
    playwright install chromium

Usage:
    python three_news_now_scraper.py --probe          # check the site structure first; saves nothing
    python three_news_now_scraper.py                  # last 3 days -> crash_stories.csv
    python three_news_now_scraper.py --days 7
    python three_news_now_scraper.py --drop-followups # discard follow-up stories instead of saving them
    python three_news_now_scraper.py --drop-non-nebraska
    python three_news_now_scraper.py --feed https://<site>/<feed-you-found>
"""
from crash_common import Station, main

STATION = Station(
    name="KMTV",
    default_start="https://www.3newsnow.com/news/local-news",
    default_feeds=["https://www.3newsnow.com/news/local-news.rss"],
    video_pattern=r"^/videos/(?!weather/)(?:[a-z0-9-]+/){1,5}(?=(?:[^/-]*-){3})[a-z0-9-]{12,}/?$",
    article_pattern=r"^/(?!videos/|weather/)(?:[a-z0-9-]+/){1,5}(?=(?:[^/-]*-){3})[a-z0-9-]{12,}/?$",
    dated_urls=False,
    doc=__doc__,
)

if __name__ == "__main__":
    main(STATION)
