# Install walkthrough: Nebraska crash news scrapers

This gets the scrapers running from nothing. It takes about 10 minutes the first time. The full reference (every option, the results columns, how it works) is in `README.md`.

What you are installing: four scrapers (WOWT, KETV, KOLN, KMTV/3 News Now) that collect car-crash stories in Nebraska into one CSV file, plus a Streamlit app with a Run button. They read only public pages. No logins, and only the headline, a short summary and the link are saved.

---

## 0. What you need

- A Mac, Windows or Linux computer with **Python 3.9 or newer**. Check with `python --version` (or `python3 --version`).
- An internet connection and about 500 MB of free disk space (most of it is the Chromium browser the scrapers drive).

---

## 1. Put the files in one folder

Unzip `crash-scrapers.zip`. You should have a folder with these 12 files, all in the same place:

```
README.md                    crash_common.py            wowt_scraper_merged.py
INSTALL_WALKTHROUGH_READ_ME.md   ketv_scraper.py        koln_scraper.py
requirements.txt             three_news_now_scraper.py  run_all.py
app.py                       merge_csvs.py              postprocess_csv.py
```

Keep them together. Every station script needs `crash_common.py` next to it.

Open a terminal and go into that folder:

```
cd path/to/crash-scrapers
```

(On a Mac you can type `cd ` and drag the folder into the Terminal window.)

---

## 2. Make a virtual environment (recommended)

This keeps the packages for this project separate from everything else.

**Mac / Linux**
```
python3 -m venv venv
source venv/bin/activate
```

**Windows (PowerShell)**
```
python -m venv venv
venv\Scripts\Activate.ps1
```

Your prompt should now start with `(venv)`. Each time you open a new terminal for this project, run the `activate` line again.

---

## 3. Install the packages

```
python -m pip install -r requirements.txt
python -m playwright install chromium
```

The second command downloads the browser the scrapers use. It is a one-time download and can take a few minutes.

---

## 4. Check that a site works (nothing is saved)

```
python three_news_now_scraper.py --probe
```

You should see the story links it found, the news feed loading, the sitemaps, and sample headlines with dates. If this looks sensible, the install is good. Try `ketv_scraper.py --probe`, `koln_scraper.py --probe` and `wowt_scraper_merged.py --probe` the same way if you like.

---

## 5. First run

**Option A: the app (easiest)**
```
streamlit run app.py
```
A browser tab opens. Choose **Days back** in the sidebar (3 is a good first try) and click **Run all scrapers**. The log streams while it works and the results table appears underneath. A 3-day run takes roughly 5 to 15 minutes, because each recent story page is opened.

Tick **Edit the command by hand** if you want to run something the sidebar doesn't cover, such as one station or a `--probe`. The box starts with the command the sidebar settings produce. Only Python scripts in this folder can be run from it.

**Option B: the command line**
```
python run_all.py --days 3
```

Both write to the same file, `crash_stories.csv`, in this folder. Open it in Excel, Numbers or any spreadsheet program.

---

## 6. Running it again, later

- Run it as often as you like. A file called `crash_stories.seen.txt` remembers stories already checked, so reruns skip them and only add new ones.
- To look further back, raise `--days` (or the slider). The scrapers stop at the older end of the window, and they print a `WARNING` at the end of a run if none of their sources reached back that far.
- **KMTV (3 News Now) needs `--include-videos`** for complete coverage. It publishes some crash news only as video pages. The app has this switched on by default. On the command line:
  ```
  python three_news_now_scraper.py --days 40 --rescan --include-videos --delay 0.5
  ```
  (`--rescan` re-checks stories that earlier runs looked at but did not save. Use it once after upgrading, or after changing the rules.)
- To see whether any station has gaps, print the rows per station per week:
  ```
  python postprocess_csv.py --coverage
  ```

---

## 7. What the results mean

The `category` column sorts every saved story:

| Category | Meaning |
|---|---|
| `new crash` | A report of a crash in Nebraska |
| `possible crash` | A crash word appears only in the summary, not the headline |
| `follow-up` | Charges, court, victim named, vigil, update (the `followup_type` column says which) |
| `not Nebraska` | Looks like a crash, but no Nebraska place appears. Saved separately, not thrown away |

The `duplicate_group` and `duplicate_of` columns mark the same story appearing on more than one station.

---

## 8. If something goes wrong

| What you see | What to do |
|---|---|
| `No module named playwright` or `streamlit` | The virtual environment isn't active. Run the `activate` line from step 2, then step 3 again |
| `No module named crash_common` | The scripts must be in the same folder as `crash_common.py` |
| Chromium or browser not found | `python -m playwright install chromium` |
| `unrecognized arguments: --include-videos` | Your `crash_common.py` is an old copy. Replace it with the one in this zip |
| A run seems stuck | It prints progress while loading sitemaps and every 10 stories. Try `--no-sitemaps` or a smaller `--sitemap-budget` |
| "No new stories" but you expect some | Everything recent is already in `crash_stories.seen.txt`. Use `--rescan` |
| A station finds nothing or errors | Run its script with `--probe`. A site redesign may need a new `--article-pattern` or `--start-url` |
| To start completely fresh | Delete `crash_stories.csv` and `crash_stories.seen.txt` |

---

## 9. Be a good citizen

- Keep `--delay` at 1 second or more for normal use. The scrapers are slow on purpose.
- They respect each site's `robots.txt` and read only public pages. Don't point them at Google or other search engines, which block automated scraping.
- Stories are the stations' own content. The CSV keeps only a headline, a short summary and a link. Use it for your project, and link back rather than republishing the text.
- Sites change. If a scraper stops finding stories, `--probe` shows what changed.
