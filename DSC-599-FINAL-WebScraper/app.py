#!/usr/bin/env python3
"""
app.py - Streamlit front end for the four crash-news scrapers.

    pip install -r requirements.txt
    streamlit run app.py

One button runs run_all.py (WOWT, KETV, KOLN and KMTV, one after another) with the settings in
the sidebar, shows the live log, then displays everything in crash_stories.csv with filters.
Keep this file in the same folder as run_all.py and the scraper scripts.
"""
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd
import streamlit as st

HERE = Path(__file__).resolve().parent
RUN_ALL = HERE / "run_all.py"
DEFAULT_CSV = "crash_stories.csv"

# label shown in the app -> name run_all.py understands
STATIONS = {"WOWT": "wowt", "KETV": "ketv", "KOLN": "koln", "KMTV (3 News Now)": "kmtv"}
STATION_HEADER = re.compile(r"^===== (\w+):")
CATEGORY_ORDER = ["new crash", "possible crash", "follow-up", "not Nebraska"]

st.set_page_config(page_title="Nebraska crash news scrapers", page_icon="🚗", layout="wide")

# Newer Streamlit replaced use_container_width=True with width="stretch".
_version = tuple(int(n) for n in re.findall(r"\d+", st.__version__)[:2])
STRETCH = {"width": "stretch"} if _version >= (1, 52) else {"use_container_width": True}


# --------------------------------------------------------------------------
# Running the scrapers
# --------------------------------------------------------------------------

def results_path(name):
    path = Path(name.strip() or DEFAULT_CSV).expanduser()
    return path if path.is_absolute() else HERE / path


def build_command(s):
    """The run_all.py command for a settings dict. Options are passed on to every station."""
    cmd = [sys.executable, "-u", str(RUN_ALL)]
    if len(s["stations"]) < len(STATIONS):
        cmd += ["--only", ",".join(STATIONS[label] for label in s["stations"])]
    cmd += [
        "--days", str(s["days"]),
        "--delay", str(s["delay"]),
        "--stale-after", str(s["stale_after"]),
        "--max-clicks", str(s["max_clicks"]),
        "--sitemap-budget", str(s["sitemap_budget"]),
        "--out", str(s["out"]),
    ]
    if s["max_articles"]:
        cmd += ["--max-articles", str(s["max_articles"])]
    for key, flag in [
        ("drop_followups", "--drop-followups"),
        ("drop_non_nebraska", "--drop-non-nebraska"),
        ("headline_only", "--headline-only"),
        ("prefilter", "--headline-prefilter"),
        ("no_sitemaps", "--no-sitemaps"),
        ("rescan", "--rescan"),
        ("include_videos", "--include-videos"),
    ]:
        if s.get(key):
            cmd.append(flag)
    return cmd


def parse_manual_command(text):
    """Turn the text box into an argument list, or return (None, reason).

    Only this folder's own Python scripts can be run (run_all.py, a station script,
    postprocess_csv.py ...), so the box can't be used to run arbitrary programs. A leading
    "python" or "python3" is replaced by the Python running this app."""
    try:
        parts = shlex.split(text.replace("\\\n", " "))
    except ValueError as err:
        return None, f"Can't read the command: {err}"
    if parts and Path(parts[0]).name.lower().startswith("python"):
        parts = parts[1:]
    if parts and parts[0] == "-u":
        parts = parts[1:]
    if not parts:
        return None, "Start with a script name, for example: python run_all.py --days 3"
    script = Path(parts[0]).expanduser()
    script = script if script.is_absolute() else HERE / script
    script = script.resolve()
    if script.suffix != ".py" or script.parent != HERE or not script.exists():
        return None, f"Only Python scripts in {HERE} can be run here ({parts[0]} is not one)."
    if script == Path(__file__).resolve():
        return None, "app.py can't run itself."
    return [sys.executable, "-u", str(script), *parts[1:]], ""


def stop_process(proc):
    """Stop run_all.py and everything it started (the station scripts and their browsers)."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        else:
            proc.terminate()
        proc.wait(timeout=10)
    except Exception:
        proc.kill()


def run_streaming(cmd, on_line):
    """Run a command, passing each output line to on_line. Returns the exit code.

    If Streamlit interrupts the script (Stop button, or a setting was changed), the finally
    block stops the scrapers instead of leaving them running in the background."""
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    extra = {"start_new_session": True} if os.name == "posix" else {}
    proc = subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, bufsize=1, env=env, **extra)
    try:
        for line in proc.stdout:
            on_line(line.rstrip("\n"))
        proc.wait()
        return proc.returncode
    finally:
        stop_process(proc)


# --------------------------------------------------------------------------
# Reading the results
# --------------------------------------------------------------------------

TEXT_COLUMNS = ["station", "headline", "url", "published", "author", "summary", "category",
                "followup_type", "fatal_mentioned", "injury_mentioned", "roads_mentioned",
                "scraped_at", "duplicate_group", "duplicate_of"]


@st.cache_data(show_spinner=False)
def load_results(path_str, modified):
    df = pd.read_csv(path_str, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    for col in TEXT_COLUMNS:
        if col not in df:
            df[col] = ""
    try:
        when = pd.to_datetime(df["published"], utc=True, errors="coerce", format="ISO8601")
    except (ValueError, TypeError):          # older pandas
        when = pd.to_datetime(df["published"], utc=True, errors="coerce")
    df["published_dt"] = when
    df["day"] = when.dt.strftime("%Y-%m-%d").fillna("")
    df["copy_of_another_station"] = df["duplicate_of"] != ""
    return df.sort_values("published_dt", ascending=False, na_position="last").reset_index(drop=True)


# --------------------------------------------------------------------------
# Sidebar: settings
# --------------------------------------------------------------------------

with st.sidebar:
    st.header("Settings")
    days = st.slider("Days back", 1, 60, 3,
                     help="Only stories published in the last N days. More days means a longer run.")
    stations = st.multiselect("Stations", list(STATIONS), default=list(STATIONS))

    with st.expander("Pace and limits", expanded=True):
        delay = st.slider("Seconds between story pages", 0.0, 3.0, 1.0, 0.25,
                          help="Pause between page loads. Lower is faster but harder on the news sites.")
        max_articles = st.slider("Max stories to open per station (0 = automatic)", 0, 2000, 0, 50,
                                 help="A safety cap on story pages per station. Automatic allows 60 per day "
                                      "of 'Days back' (at least 400). If a run hits the cap, run it again "
                                      "to continue with older stories.")
        stale_after = st.slider("Stop after this many old stories in a row", 3, 20, 8,
                                help="Stories are read newest first. After this many that are too old "
                                     "or already saved in a row, that source is finished.")
        max_clicks = st.slider('Max "Load more" clicks', 1, 50, 15,
                               help='How many times to click "Load more" or scroll on a section page.')
        sitemap_budget = st.slider("Sitemap time limit (seconds)", 10, 300, 90, 10,
                                   help="Stop downloading more sitemap files after this long.")

    with st.expander("What to keep"):
        drop_followups = st.checkbox("Discard follow-up stories", False,
                                     help="Follow-ups are otherwise saved with category 'follow-up'.")
        drop_non_nebraska = st.checkbox("Discard stories outside Nebraska", False,
                                        help="Otherwise they are saved with category 'not Nebraska'.")
        headline_only = st.checkbox("Only stories with a crash word in the headline", False,
                                    help="Drops 'possible crash' stories, where the word is only in the summary.")

    with st.expander("Speed-ups and re-checks"):
        prefilter = st.checkbox("Skip stories whose headline has no crash word", False,
                                help="Faster, but can miss a crash whose headline doesn't say 'crash'.")
        no_sitemaps = st.checkbox("Skip sitemaps", False,
                                  help="Use only the feeds and section pages. Faster, but reaches back less far.")
        rescan = st.checkbox("Re-check stories already seen", False,
                             help="Re-open stories that earlier runs looked at but did not save.")

        include_videos = st.checkbox("Also read video pages (KMTV)", True,
                                     help="3 News Now publishes some crash news only as video pages. Slower, "
                                          "but without it KMTV misses those. Other stations ignore this.")

    out_name = st.text_input("Results file", DEFAULT_CSV,
                             help="CSV that all four stations append to. A relative name is saved next to app.py.")

settings = {
    "days": days, "stations": stations, "delay": delay, "max_articles": max_articles,
    "stale_after": stale_after, "max_clicks": max_clicks, "sitemap_budget": sitemap_budget,
    "drop_followups": drop_followups, "drop_non_nebraska": drop_non_nebraska,
    "headline_only": headline_only, "prefilter": prefilter, "no_sitemaps": no_sitemaps,
    "rescan": rescan, "include_videos": include_videos, "out": results_path(out_name),
}

# --------------------------------------------------------------------------
# Main page: the run button
# --------------------------------------------------------------------------

st.title("🚗 Nebraska crash news scrapers")
st.caption("Collects car-crash stories from WOWT, KETV, KOLN and KMTV into one CSV. "
           "A 3-day run usually takes 5 to 15 minutes, because it opens each recent story page.")

missing = [p.name for p in [RUN_ALL] if not p.exists()]
if missing:
    st.error(f"Can't find {', '.join(missing)} next to app.py. Keep all the scraper files in one folder.")

if not stations:
    st.warning("Pick at least one station in the sidebar (or edit the command by hand below).")

command = build_command(settings)
shown_command = " ".join(shlex.quote(part) for part in command)
manual = st.checkbox("Edit the command by hand", False,
                     help="Type your own options or run a different script from this folder "
                          "(a single station, --probe, --rescan, ...). The sidebar settings are then ignored.")
manual_error = ""
if manual:
    if "manual_cmd" not in st.session_state:
        st.session_state["manual_cmd"] = shown_command
    st.text_area("Command to run", key="manual_cmd", height=110,
                 help="For example:  python three_news_now_scraper.py --days 40 --rescan --include-videos")
    st.button("Reset to the sidebar settings",
              on_click=lambda: st.session_state.update(manual_cmd=shown_command))
    parsed, manual_error = parse_manual_command(st.session_state["manual_cmd"])
    if manual_error:
        st.error(manual_error)
    else:
        command = parsed
else:
    with st.expander("Command that will run"):
        st.code(shown_command, language="bash")

run_clicked = st.button("▶ Run all scrapers" if not manual else "▶ Run this command", type="primary", **STRETCH,
                        disabled=bool(missing) or (bool(manual_error) if manual else not stations))
st.caption("A run stops if you press Stop (top right) or change any setting while it is running.")

if run_clicked:
    if manual:      # progress bar follows run_all.py's --only list when there is one
        only = command[command.index("--only") + 1].split(",") if "--only" in command[:-1] else []
        order = only or list(STATIONS.values())
    else:
        order = [STATIONS[label] for label in stations]
    lines, started = [], time.monotonic()
    progress = st.progress(0.0, text="Starting...")
    with st.status("Running the scrapers...", expanded=True) as status:
        log_box = st.empty()
        paint = {"last": 0.0}

        def on_line(line):
            m = STATION_HEADER.match(line)
            if m and m.group(1).lower() in order:
                index = order.index(m.group(1).lower())
                progress.progress(index / len(order), text=f"{m.group(1)} ({index + 1} of {len(order)})")
            elif line.startswith("===== summary"):
                progress.progress(1.0, text="Finished")
            lines.append(line)
            now = time.monotonic()          # repaint at most ~3 times a second
            if now - paint["last"] > 0.3:
                paint["last"] = now
                log_box.code("\n".join(lines[-40:]), language=None)

        code = run_streaming(command, on_line)
        log_box.code("\n".join(lines[-40:]), language=None)
        elapsed = time.monotonic() - started
        label = f"Finished in {int(elapsed // 60)} min {int(elapsed % 60)} s"
        if code == 0:
            status.update(label=label, state="complete", expanded=False)
        else:
            status.update(label=f"{label}, but a station reported a problem (exit code {code})",
                          state="error", expanded=True)
    progress.progress(1.0, text="Finished")
    st.session_state["last_run"] = {"code": code, "elapsed": elapsed, "log": lines,
                                    "finished": time.strftime("%Y-%m-%d %H:%M")}

last = st.session_state.get("last_run")
if last and not run_clicked:
    kind = "ok" if last["code"] == 0 else "with a problem"
    st.caption(f"Last run in this session: finished {last['finished']} ({kind}, "
               f"{int(last['elapsed'] // 60)} min {int(last['elapsed'] % 60)} s).")
    with st.expander("Log of the last run"):
        st.code("\n".join(last["log"][-200:]), language=None)

# --------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------

st.divider()
st.subheader("Results")
csv_path = settings["out"]
if not csv_path.exists() or csv_path.stat().st_size == 0:
    st.info(f"No results yet in {csv_path.name}. Click **Run all scrapers** to collect some.")
    st.stop()

df = load_results(str(csv_path), csv_path.stat().st_mtime)
unique = ~df["copy_of_another_station"]

cols = st.columns(5)
cols[0].metric("Rows", len(df))
cols[1].metric("Unique stories", int(unique.sum()), help="Rows that are not a copy of another station's story.")
cols[2].metric("New crashes", int(((df["category"] == "new crash") & unique).sum()))
cols[3].metric("Follow-ups", int(((df["category"] == "follow-up") & unique).sum()))
cols[4].metric("Not Nebraska", int(((df["category"] == "not Nebraska") & unique).sum()))

f1, f2, f3, f4 = st.columns([2, 2, 2, 3])
station_options = sorted(s for s in df["station"].unique() if s)
category_options = [c for c in CATEGORY_ORDER if c in set(df["category"])] + \
                   sorted(set(df["category"]) - set(CATEGORY_ORDER) - {""})
chosen_stations = f1.multiselect("Station", station_options, default=station_options)
chosen_categories = f2.multiselect("Category", category_options, default=category_options)
hide_copies = f3.checkbox("Hide copies of the same story", True,
                          help="Keeps only the earliest copy when several stations ran the same story.")
search = f4.text_input("Search headline or summary")

view = df[df["station"].isin(chosen_stations) & df["category"].isin(chosen_categories)]
if hide_copies:
    view = view[~view["copy_of_another_station"]]
if search.strip():
    needle = search.strip().lower()
    view = view[view["headline"].str.lower().str.contains(needle, regex=False)
                | view["summary"].str.lower().str.contains(needle, regex=False)]

st.caption(f"Showing {len(view)} of {len(df)} rows.")
show_all = st.checkbox("Show every column", False)
table_cols = ["published", "station", "category", "followup_type", "headline", "url",
              "fatal_mentioned", "injury_mentioned", "roads_mentioned", "copy_of_another_station"]
if show_all:
    table_cols = TEXT_COLUMNS + ["copy_of_another_station"]
st.dataframe(
    view[table_cols],
    hide_index=True,
    **STRETCH,
    column_config={
        "url": st.column_config.LinkColumn("Link", display_text="open"),
        "copy_of_another_station": st.column_config.CheckboxColumn("Copy?"),
    },
)

st.download_button("Download this view as CSV", data=view[TEXT_COLUMNS].to_csv(index=False).encode("utf-8-sig"),
                   file_name="crash_stories_view.csv", mime="text/csv")

chart_rows = view[view["day"] != ""]
if not chart_rows.empty:
    st.subheader("Stories per day")
    per_day = chart_rows.groupby(["day", "station"]).size().unstack(fill_value=0)
    st.bar_chart(per_day)
