# Nebraska crash news scrapers

Collects car-crash stories from four Omaha and Lincoln TV station websites into **one CSV**, with a Streamlit front end to run everything from a single button.

| Station | Site | Story URLs |
|---|---|---|
| WOWT | wowt.com | contain the date (`/2026/12/03/slug/`) |
| KETV | ketv.com | no date (`/article/slug/12345678`) |
| KOLN | 1011now.com | contain the date |
| KMTV (3 News Now) | 3newsnow.com | no date (`/news/local-news/slug`, `/council-bluffs/slug`) |

It saves headlines, short summaries, dates and links. It does not save full article text.

---

## What is in this folder

| File | What it does |
|---|---|
| `app.py` | Streamlit front end: one button, sliders for the settings, live log, results table |
| `run_all.py` | Runs the four scrapers one after another into the same CSV |
| `wowt_scraper_merged.py` | WOWT scraper |
| `ketv_scraper.py` | KETV scraper |
| `koln_scraper.py` | KOLN scraper |
| `three_news_now_scraper.py` | KMTV (3 News Now) scraper |
| `crash_common.py` | The shared engine all four scrapers use (keep it in the same folder) |
| `merge_csvs.py` | Folds older per-station CSVs into the shared CSV |
| `postprocess_csv.py` | Re-checks categories, marks duplicate stories, and (with `--coverage`) shows rows per station per week |
| `requirements.txt` | Python packages to install |

Files created when you run it:

| File | What it is |
|---|---|
| `crash_stories.csv` | The results. All four stations append to this one file |
| `crash_stories.seen.txt` | A memory of stories already checked, so reruns skip them |

---

## Setup

You need Python 3.9 or newer. In Terminal, from this folder:

```
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
python -m pip install -r requirements.txt
python -m playwright install chromium    # one-time download of the browser the scrapers drive
```

Using `python -m pip` makes sure the packages go into the same Python that runs the scrapers.

---

## Running it

**The front end (easiest):**

```
streamlit run app.py
```

Pick the settings in the sidebar, then click **Run all scrapers**. The log streams while it runs, and the results appear underneath with filters, a chart, and a CSV download.

To run something the sidebar doesn't cover (one station, `--probe`, `--rescan`, a custom `--article-pattern`), tick **Edit the command by hand**. The box starts with the command the sidebar settings produce; edit it, then click **Run this command**. Only Python scripts in this folder can be run from the box, and **Reset to the sidebar settings** restores the generated command.

**All four stations from the command line:**

```
python run_all.py --days 3
python run_all.py --days 7 --only wowt,ketv      # just some stations
python run_all.py --dry-run                      # show what would run
```

Any other option you give `run_all.py` is passed on to every station. The stations run one at a time so they never write to the CSV at once. A 3-day run takes roughly 5 to 15 minutes, because it opens each recent story page.

**One station:**

```
python ketv_scraper.py --days 3
```

**Check a site before trusting it** (prints what it finds, saves nothing):

```
python koln_scraper.py --probe
```

Run `--probe` first for a new site, or whenever a site seems to have changed. It reports how many story links it found, whether the feed and sitemaps load, how far back each reaches, and whether story dates can be read.

---

## The results file

One row per story. Columns:

| Column | Meaning |
|---|---|
| `station` | WOWT, KETV, KOLN or KMTV |
| `headline`, `summary`, `url`, `author` | From the story page |
| `published` | Publication time (UTC). Falls back to the date in the URL or the sitemap's last-modified time when the page has none |
| `category` | See below |
| `followup_type` | For follow-ups: `legal`, `identified`, `remembrance` or `update` |
| `fatal_mentioned`, `injury_mentioned` | `yes`/`no`, from words in the story. These are guesses from wording |
| `roads_mentioned` | Roads and intersections found in the text |
| `scraped_at` | When the row was saved |
| `duplicate_group`, `duplicate_of` | Same story on more than one station (see below) |

### Categories

| Category | Meaning |
|---|---|
| `new crash` | A crash story with a crash word in the headline |
| `possible crash` | Crash word only in the summary (a weaker signal) |
| `follow-up` | Coverage of what happened *after* a crash: who was charged or sentenced, who the victim was, vigils and remembrances, updates |
| `not Nebraska` | Never mentions a Nebraska place, road or the "Neb." dateline. Kept but labelled. This label wins over the others |

Always dropped, never saved: plane, jet, helicopter and drone crashes; roundups such as "Travel guide for the Omaha area"; stories with no crash word at all.

### Duplicates

WOWT and KOLN share content, and other stations sometimes run the same story. Rows that match a story from **another** station (by headline and summary, posted within 48 hours) share a `duplicate_group`. The earliest copy is the original, and later copies have `duplicate_of` set to the original's URL.

To count unique stories, keep the rows where `duplicate_of` is blank. The columns refresh after every run.

This matches the *same story*, not the same *incident*. Two stations covering one crash with different headlines are not flagged.

---

## Common options

All station scripts and `run_all.py` accept these (the Streamlit sliders set the same options):

| Option | Default | What it does |
|---|---|---|
| `--days N` | 3 | Only stories from the last N days |
| `--delay S` | 1.0 | Seconds to wait between story pages |
| `--max-articles N` | automatic | Safety cap on stories opened per station. Automatic is 60 per day of `--days` (at least 400). If a run reaches the cap, run the same command again (without `--rescan`) and it continues with older stories |
| `--stale-after N` | 8 | Stop a source after N old or already-checked stories in a row |
| `--max-clicks N` | 15 | Max "Load more" clicks or scrolls per section page |
| `--sitemap-budget S` | 90 | Stop fetching more sitemap files after S seconds |
| `--no-sitemaps` | off | Use only feeds and section pages (faster, reaches back less far) |
| `--drop-followups` | off | Discard follow-ups instead of saving them |
| `--drop-non-nebraska` | off | Discard out-of-state stories instead of labelling them |
| `--headline-only` | off | Drop `possible crash` stories |
| `--headline-prefilter` | off | Skip stories whose headline has no crash word without opening them (faster, may miss some) |
| `--rescan` | off | Re-check stories that earlier runs looked at but didn't save |
| `--include-videos` | off | Also read video pages where a site has them. Needed for KMTV (3 News Now), which publishes some crash news only as `/videos/...` pages. Slower; other stations ignore it |
| `--out FILE` | `crash_stories.csv` | Which CSV to append to |
| `--probe` | off | Inspect the site and report, save nothing |

Site-specific options for when a site changes: `--start-url`, `--feed`, `--page`, `--article-pattern`, `--more-selector`. Run any script with `--help` for the full list.

---

## How it works

For each station:

1. **Find stories** from up to three sources: RSS feeds, the site's sitemaps (found through `robots.txt`), and the section page (clicking "Load more" or scrolling).
2. **Skip cheaply, without opening the page:** stories that are too old, already checked, blocked by `robots.txt`, or over the cap. Sites with dated URLs (WOWT, KOLN) skip old stories from the URL alone. The others read newest-first and stop after a run of old or already-checked stories.
3. **Open each remaining story** in a headless browser and read its headline, summary, author and publication time.
4. **Classify** it (crash words, exclusions, follow-up wording), then check the region.
5. **Save a row** to the CSV, remember the story in the `.seen.txt` file, and refresh the duplicate columns.

---

## Maintenance

**Start fresh:**
```
rm crash_stories.csv crash_stories.seen.txt
```

**Bring in older per-station CSVs** (adds the `station` column and the new columns, skips duplicates, copies the matching `.seen.txt` files; your originals are untouched):
```
python merge_csvs.py wowt_news.csv ketv_news.csv koln_news.csv three_news_now_accidents.csv
```

**After changing the rules** (for example adding a place name to `NE_HINTS`), re-check existing rows and refresh duplicates. A `not Nebraska` label is lifted when the headline, summary or URL now shows a Nebraska place:
```
python postprocess_csv.py --show
```

**Spotting gaps:** print how many rows each station has per week. A zero can mean no crash stories that week or a week that was never collected:
```
python postprocess_csv.py --coverage
```
At the end of every run the scraper also prints a `WARNING` if none of its sources reached back to the start of your `--days` window. If you see it, raise `--max-clicks`, add `--page <another section URL>`, or run `--probe`.

**Changing what counts as a follow-up, a crash, or Nebraska:** the word lists are at the top of `crash_common.py` (`FOLLOWUP_TERMS`, `CRASH`, `EXCLUDE_TOPIC`, `NE_HINTS`). Edit them, then run `postprocess_csv.py`. Because the four stations share this one file, a change applies to all of them.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `No module named crash_common` | The scripts must be in the same folder as `crash_common.py` |
| `No module named playwright` (or `streamlit`) | Activate your virtual environment, then `python -m pip install -r requirements.txt` |
| Chromium / browser not found | `python -m playwright install chromium` |
| A run seems stuck | It prints progress while loading sitemaps and every 10 stories. Try `--no-sitemaps` or a smaller `--sitemap-budget` |
| "No new stories" but you expect some | Everything recent is already in the `.seen.txt` memory. Use `--rescan`, or start fresh |
| KMTV has far fewer stories than the other stations | Run `python three_news_now_scraper.py --days 40 --rescan --include-videos`. A `--probe` that says crash stories are being skipped under `/videos` means the same thing |
| A station finds nothing, or errors | Run its script with `--probe` and check the story-link count, feed and dates. A site redesign may need a new `--article-pattern` or `--start-url` |
| Excel shows odd characters | The CSV is UTF-8 with a BOM. Excel and Numbers handle it; for other tools open it as UTF-8 |

---

## Limits to know about

- **The filters are word-based guesses.** A crash story without a crash word in the headline or summary can be missed, and a local story that never names a Nebraska place can be labelled `not Nebraska`. Skim the `not Nebraska` and `possible crash` rows when accuracy matters.
- **`fatal_mentioned` and `injury_mentioned` come from wording**, not from a verified record.
- **Dates are approximate for a few pages.** When a page has no timestamp, the date comes from the URL or the sitemap's last-modified time, which can be slightly later than the real publish time.
- **Sites change.** Layout, feed and sitemap changes can break a scraper. `--probe` shows what changed.
- **Cloud servers may be blocked.** The scrapers were built to run from your own computer; news sites sometimes block cloud IP addresses.

## Being a good citizen

The scrapers read `robots.txt`, pause between pages, skip images and media, and never save full article text. Keep the delay at 1 second or more, check each site's terms of service, and link back to the original stories instead of republishing them.
