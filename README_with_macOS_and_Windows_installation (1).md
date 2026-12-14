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

Run `--probe` first for a new site, or whenever a site seems to have changed. It reports how many story links it found, whether the feed and sitemaps load, how far back each reaches, whether story dates can be read, and how many skipped URLs still contain a crash word.

**KMTV (3 News Now) needs `--include-videos` for complete coverage.** It publishes some crash news only as `/videos/...` pages, which are skipped otherwise. The Streamlit app has this switched on by default. On the command line:

```
python three_news_now_scraper.py --days 40 --rescan --include-videos --delay 0.5
```

(`--rescan` re-checks stories that earlier runs looked at but did not save. Use it once after upgrading or after changing the rules.)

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

Normally dropped, not saved: plane, jet, helicopter and drone crashes; roundups such as "Travel guide for the Omaha area"; stories with no crash word at all. A few national aircraft stories can still slip through, labelled `not Nebraska`, because the exclusion checks the headline and summary only.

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
| `--include-videos` | off | Also read video pages where a site has them. Needed for KMTV, which publishes some crash news only as `/videos/...` pages. Slower; other stations ignore it |
| `--out FILE` | `crash_stories.csv` | Which CSV to append to |
| `--probe` | off | Inspect the site and report, save nothing |

Site-specific options for when a site changes: `--start-url`, `--feed`, `--page`, `--article-pattern`, `--more-selector`. Run any script with `--help` for the full list.

---

## How it works

For each station:

1. **Find stories** from up to three sources: RSS feeds, the site's sitemaps (found through `robots.txt`), and the section page (clicking "Load more" or scrolling). At the end of a run a `WARNING` is printed if none of the sources reached back to the start of your `--days` window.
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

**After changing the rules**, re-check existing rows and refresh duplicates:
```
python postprocess_csv.py --show
```

**Spotting gaps:** print how many rows each station has per week. A zero can mean no crash stories that week or a week that was never collected:
```
python postprocess_csv.py --coverage
```
If a run printed the `WARNING` described above, raise `--max-clicks`, add `--page <another section URL>`, or run `--probe`.

**Changing what counts as a follow-up, a crash, or Nebraska:** the word lists are at the top of `crash_common.py` (`FOLLOWUP_TERMS`, `CRASH`, `EXCLUDE_TOPIC`, `NE_HINTS`). Edit them, then run `postprocess_csv.py`. Because the four stations share this one file, a change applies to all of them.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `No module named crash_common` | The scripts must be in the same folder as `crash_common.py` |
| `unrecognized arguments: --include-videos` | Your `crash_common.py` is an old copy. Replace it with the one from the latest zip |
| KMTV has far fewer stories than the other stations | Run `python three_news_now_scraper.py --days 40 --rescan --include-videos`. A `--probe` that reports crash words in skipped `/videos` URLs means the same thing |
| `No module named playwright` (or `streamlit`) | Activate your virtual environment, then `python -m pip install -r requirements.txt` |
| Chromium / browser not found | `python -m playwright install chromium` |
| A run seems stuck | It prints progress while loading sitemaps and every 10 stories. Try `--no-sitemaps` or a smaller `--sitemap-budget` |
| "No new stories" but you expect some | Everything recent is already in the `.seen.txt` memory. Use `--rescan`, or start fresh |
| A station finds nothing, or errors | Run its script with `--probe` and check the story-link count, feed and dates. A site redesign may need a new `--article-pattern` or `--start-url` |
| Excel shows odd characters | The CSV is UTF-8 with a BOM. Excel and Numbers handle it; for other tools open it as UTF-8 |

---

## Limits to know about

- **The filters are word-based guesses.** A crash story without a crash word in the headline or summary can be missed, and a local story that never names a Nebraska place can be labelled `not Nebraska`. Skim the `not Nebraska` and `possible crash` rows when accuracy matters.
- **`fatal_mentioned` and `injury_mentioned` come from wording**, not from a verified record.
- **Dates are approximate for a few pages.** When a page has no timestamp, the date comes from the URL or the sitemap's last-modified time, which can be slightly later than the real publish time.
- **Sites change.** Layout, feed and sitemap changes can break a scraper. `--probe` shows what changed.
- **Some crash news may still be missed.** A follow-up whose headline never says "crash" (for example "City makes changes at intersection where two boys were killed") is not caught. Skim the site's own search for gaps when accuracy matters.
- **Cloud servers may be blocked.** The scrapers were built to run from your own computer; news sites sometimes block cloud IP addresses.

## Being a good citizen

The scrapers read `robots.txt`, pause between pages, skip images and media, and never save full article text. Keep the delay at 1 second or more, check each site's terms of service, and link back to the original stories instead of republishing them.


---

# Full installation walkthrough (macOS)

This section expands the short setup instructions above into a step-by-step installation guide for a Mac. It assumes the project files have already been downloaded or copied onto your computer.

## Step 1: Locate the project folder

Find the folder containing the project files. It should include at least:

- `app.py`
- `run_all.py`
- `crash_common.py`
- `requirements.txt`
- `wowt_scraper_merged.py`
- `ketv_scraper.py`
- `koln_scraper.py`
- `three_news_now_scraper.py`

Keep the Python files together in the same folder. The shared engine, `crash_common.py`, must remain alongside the station scrapers.

## Step 2: Open Terminal in the project folder

You can open Terminal first and navigate to the folder:

1. Open Terminal.
2. Type `cd ` (include the space, but do not press Enter yet).
3. Drag the project folder from Finder into the Terminal window.
4. Press Enter.

Alternatively, if your Mac offers **New Terminal at Folder** in Finder's Services menu, you can use that option.

Verify that Terminal is in the correct folder:

```bash
pwd
```

Then list the files:

```bash
ls
```

Make sure `requirements.txt`, `app.py`, and `crash_common.py` appear in the output.

## Step 3: Check your Python version

The project requires Python 3.9 or newer. Run:

```bash
python3 --version
```

The output should report Python 3.9 or a newer version, such as `Python 3.11.5`.

If your version is older than 3.9, install a newer Python version before continuing.

## Step 4: Create a virtual environment

From the project folder, run:

```bash
python3 -m venv venv
```

This creates a `venv` folder containing an isolated Python environment for this project. You normally only need to create it once.

## Step 5: Activate the virtual environment

On macOS, run:

```bash
source venv/bin/activate
```

When activation succeeds, `(venv)` should appear at the beginning of your Terminal prompt.

For example:

```text
(venv) username@MacBook-Pro project-folder %
```

Activate the environment again whenever you open a new Terminal session to work on this project.

## Step 6: Install the Python packages

With the virtual environment active and Terminal still in the project folder, run:

```bash
python -m pip install -r requirements.txt
```

This reads `requirements.txt` and installs the Python packages listed there into the active environment. Wait for the command to finish and return to the prompt.

If Terminal reports that `requirements.txt` cannot be found, check that you are in the project folder. If a package is missing later, activate the environment and repeat this installation command.

## Step 7: Install the Playwright Chromium browser

The scrapers use Playwright to open news article pages in a browser. Installing the Playwright Python package does not, by itself, install the browser.

Run:

```bash
python -m playwright install chromium
```

This downloads Chromium for Playwright. Wait for the installation to finish. This is normally a one-time setup step for the environment.

## Step 8: Verify the installation

Check the Python version:

```bash
python --version
```

Check that Streamlit is installed:

```bash
python -m pip show streamlit
```

Check that Playwright is installed:

```bash
python -m pip show playwright
```

Check which Playwright browsers are installed:

```bash
python -m playwright install --list
```

The package commands should display information about the installed packages, and the browser list should include Chromium.

## Step 9: Launch the Streamlit application

Confirm that:

- Terminal is in the project folder.
- The virtual environment is active (the prompt begins with `(venv)`).
- The package and Chromium installation steps completed.

Start the application:

```bash
streamlit run app.py
```

Streamlit should display a local address, usually:

```text
http://localhost:8501
```

Open that address in your web browser if it does not open automatically. Keep the Terminal window running while you use the application; closing it or stopping the process will stop the local app.

## Step 10: Run the scrapers from Streamlit

In the browser:

1. Find the scraper settings in the sidebar.
2. Choose the number of days to search (up to 60) and adjust any other settings. Leave **Also read video pages (KMTV)** ticked for full KMTV coverage.
3. Click **Run all scrapers**.
4. Follow the live log while the stations are processed.
5. Review the results table and use its filters, chart, or CSV download as needed.

The four station scrapers run one after another. A three-day run may take approximately 5–15 minutes because the scrapers open recent article pages. A 40-day run with video pages can take much longer.

To run only one station, or something the sidebar doesn't offer, tick **Edit the command by hand**, edit the command, and click **Run this command**.

## Step 11: Find the output files

The output files are saved in the project folder:

- `crash_stories.csv` — the collected story records.
- `crash_stories.seen.txt` — URLs or other identifiers for stories already checked, so later runs can skip them.

The CSV contains the article information and classification fields described in **The results file** above.

## Step 12: Optionally test a scraper from Terminal

You can run an individual station without using Streamlit. For example:

```bash
python ketv_scraper.py --days 3
```

Run all four stations from the command line:

```bash
python run_all.py --days 3
```

Run only WOWT and KETV:

```bash
python run_all.py --days 7 --only wowt,ketv
```

Check a site without saving results:

```bash
python koln_scraper.py --probe
```

The `--probe` option is useful when a site appears to have changed or a scraper is not finding articles.

## Step 13: Stop the application

When you are finished using Streamlit:

1. Return to the Terminal window where Streamlit is running.
2. Press **Control + C**.
3. Wait for the process to stop.

## Starting the application next time

You do not need to recreate the virtual environment or reinstall the packages every time. Open Terminal, navigate to the project folder, activate the existing environment, and start Streamlit:

```bash
cd /path/to/your/project
source venv/bin/activate
streamlit run app.py
```

Replace `/path/to/your/project` with the actual path to your project folder.

If you open a new Terminal session, remember to activate `venv` before running the project commands.

## Installation checklist

- [ ] Locate the project folder and confirm that the required files are present.
- [ ] Open Terminal in the project folder.
- [ ] Confirm Python 3.9 or newer is installed.
- [ ] Create the virtual environment.
- [ ] Activate the virtual environment.
- [ ] Install packages from `requirements.txt`.
- [ ] Install Playwright Chromium.
- [ ] Verify Streamlit, Playwright, and Chromium.
- [ ] Start the app with `streamlit run app.py`.
- [ ] Run the scrapers and confirm that the results appear.


---

# Full installation walkthrough (Windows)

This section is for Windows 10 and Windows 11. Follow **this Windows section** if you are installing the project on a Windows computer. Do not use the macOS commands in the previous installation section; the commands for creating and activating the virtual environment are different.

The project files and Python requirements are the same on both operating systems. The main differences are the Terminal commands and how the virtual environment is activated.

## Step 1: Locate the project folder

Find the folder containing the project files. It should include at least:

- `app.py`
- `run_all.py`
- `crash_common.py`
- `requirements.txt`
- `wowt_scraper_merged.py`
- `ketv_scraper.py`
- `koln_scraper.py`
- `three_news_now_scraper.py`

Keep the Python files together in the same folder. The shared engine, `crash_common.py`, must remain alongside the station scrapers.

## Step 2: Open a terminal in the project folder

You can use **Windows Terminal**, **PowerShell**, or **Command Prompt**.

One straightforward method:

1. Open File Explorer and navigate to the project folder.
2. Click the folder's address bar.
3. Type `powershell` and press Enter. This opens PowerShell in that folder.

To confirm that you are in the project folder, run:

```powershell
Get-Location
```

List the files:

```powershell
Get-ChildItem
```

Make sure `requirements.txt`, `app.py`, and `crash_common.py` appear.

The commands in this section use **PowerShell** unless a Command Prompt alternative is shown.

## Step 3: Check your Python installation

The project requires Python 3.9 or newer. In PowerShell, run:

```powershell
py -3 --version
```

If the Python launcher is unavailable, try:

```powershell
python --version
```

The output should report Python 3.9 or newer. If Python is not installed, or the installed version is older than 3.9, install a current Python 3 release and reopen your terminal before continuing.

## Step 4: Create a virtual environment

From the project folder, run:

```powershell
py -3 -m venv venv
```

If you used `python --version` because the `py` launcher was unavailable, use:

```powershell
python -m venv venv
```

This creates a `venv` folder containing an isolated Python environment for this project. You normally only need to create it once.

## Step 5: Activate the virtual environment

In **PowerShell**, run:

```powershell
.\venv\Scripts\Activate.ps1
```

When activation succeeds, `(venv)` should appear at the beginning of your prompt.

For example:

```text
(venv) PS C:\Projects\Nebraska-Crash-Scrapers>
```

### If PowerShell blocks activation

On some Windows computers, PowerShell's execution policy prevents activation scripts from running. If you see an error saying that scripts are disabled, run this command for your current Windows user:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
```

Confirm the change if PowerShell asks, then try activation again:

```powershell
.\venv\Scripts\Activate.ps1
```

This changes the policy for the current user, not for every user on the computer.

### If you use Command Prompt instead

Open Command Prompt in the project folder and activate the environment with:

```cmd
venv\Scripts\activate.bat
```

The remaining commands in this guide work in either PowerShell or Command Prompt once the environment is activated.

Activate the environment again whenever you open a new terminal session to work on this project.

## Step 6: Install the Python packages

With the virtual environment active and the terminal still in the project folder, run:

```powershell
python -m pip install -r requirements.txt
```

This reads `requirements.txt` and installs the listed Python packages into the active environment. Wait for the command to finish and return to the prompt.

If the file cannot be found, check that you are in the project folder. If a package is missing later, activate the environment and repeat this installation command.

## Step 7: Install the Playwright Chromium browser

The scrapers use Playwright to open news article pages in a browser. Installing the Playwright Python package does not, by itself, install the browser.

Run:

```powershell
python -m playwright install chromium
```

This downloads Chromium for Playwright. Wait for the installation to finish. This is normally a one-time setup step for the environment.

## Step 8: Verify the installation

Check the Python version:

```powershell
python --version
```

Check that Streamlit is installed:

```powershell
python -m pip show streamlit
```

Check that Playwright is installed:

```powershell
python -m pip show playwright
```

Check which Playwright browsers are installed:

```powershell
python -m playwright install --list
```

The package commands should display information about the installed packages, and the browser list should include Chromium.

## Step 9: Launch the Streamlit application

Confirm that:

- The terminal is in the project folder.
- The virtual environment is active (the prompt begins with `(venv)`).
- The package and Chromium installation steps completed.

Start the application:

```powershell
streamlit run app.py
```

Streamlit should display a local address, usually:

```text
http://localhost:8501
```

Open that address in your web browser if it does not open automatically. Keep the terminal window running while you use the application; closing it or stopping the process will stop the local app.

## Step 10: Run the scrapers from Streamlit

In the browser:

1. Find the scraper settings in the sidebar.
2. Choose the number of days to search (up to 60) and adjust any other settings. Leave **Also read video pages (KMTV)** ticked for full KMTV coverage.
3. Click **Run all scrapers**.
4. Follow the live log while the stations are processed.
5. Review the results table and use its filters, chart, or CSV download as needed.

The four station scrapers run one after another. A three-day run may take approximately 5–15 minutes because the scrapers open recent article pages. A 40-day run with video pages can take much longer.

To run only one station, or something the sidebar doesn't offer, tick **Edit the command by hand**, edit the command, and click **Run this command**.

## Step 11: Find the output files

The output files are saved in the project folder:

- `crash_stories.csv` — the collected story records.
- `crash_stories.seen.txt` — records of stories already checked, so later runs can skip them.

The CSV contains the article information and classification fields described in **The results file** above.

## Step 12: Optionally test a scraper from the terminal

You can run an individual station without using Streamlit. For example:

```powershell
python ketv_scraper.py --days 3
```

Run all four stations from the command line:

```powershell
python run_all.py --days 3
```

Run only WOWT and KETV:

```powershell
python run_all.py --days 7 --only wowt,ketv
```

Check a site without saving results:

```powershell
python koln_scraper.py --probe
```

The `--probe` option is useful when a site appears to have changed or a scraper is not finding articles.

## Step 13: Stop the application

When you are finished using Streamlit:

1. Return to the terminal window where Streamlit is running.
2. Press **Ctrl + C**.
3. Wait for the process to stop.

## Starting the application next time

You do not need to recreate the virtual environment or reinstall the packages every time. Open PowerShell, navigate to the project folder, activate the existing environment, and start Streamlit:

```powershell
cd "C:\path\to\your\project"
.\venv\Scripts\Activate.ps1
streamlit run app.py
```

Replace `C:\path\to\your\project` with the actual path to your project folder.

If you use Command Prompt instead, activate the environment with:

```cmd
venv\Scripts\activate.bat
```

Then start the app:

```cmd
streamlit run app.py
```

If you open a new terminal session, remember to activate `venv` before running project commands.

## Windows installation checklist

- [ ] Locate the project folder and confirm that the required files are present.
- [ ] Open PowerShell or Command Prompt in the project folder.
- [ ] Confirm Python 3.9 or newer is installed.
- [ ] Create the virtual environment.
- [ ] Activate the virtual environment.
- [ ] If needed, resolve the PowerShell script execution-policy restriction.
- [ ] Install packages from `requirements.txt`.
- [ ] Install Playwright Chromium.
- [ ] Verify Streamlit, Playwright, and Chromium.
- [ ] Start the app with `streamlit run app.py`.
- [ ] Run the scrapers and confirm that the results appear.

## macOS vs. Windows: command differences

Use the commands for your operating system. The package installation and application commands are otherwise the same once the virtual environment is active.

| Task | macOS (Terminal) | Windows (PowerShell) |
|---|---|---|
| Check Python | `python3 --version` | `py -3 --version` |
| Create environment | `python3 -m venv venv` | `py -3 -m venv venv` |
| Activate environment | `source venv/bin/activate` | `.\venv\Scripts\Activate.ps1` |
| Install packages | `python -m pip install -r requirements.txt` | `python -m pip install -r requirements.txt` |
| Install Chromium | `python -m playwright install chromium` | `python -m playwright install chromium` |
| Launch app | `streamlit run app.py` | `streamlit run app.py` |
| Stop app | `Control + C` | `Ctrl + C` |

**Important:** Do not mix the macOS and Windows virtual-environment activation commands. On Windows Command Prompt, use `venv\Scripts\activate.bat` instead of the PowerShell activation command.
