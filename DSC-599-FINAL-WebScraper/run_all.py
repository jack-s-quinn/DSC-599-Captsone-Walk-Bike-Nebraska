#!/usr/bin/env python3
"""
run_all.py - run all four station scrapers one after another into the same CSV.

    python run_all.py                       # last 3 days, every station
    python run_all.py --days 7
    python run_all.py --only wowt,ketv      # just some stations
    python run_all.py --dry-run             # show what would run

Any other option is passed on to every station script (for example --days,
--out, --drop-followups, --delay). Options that only make sense for one site,
such as --start-url, should be given to that station's script directly.
The stations run one at a time so they never write to the CSV at once.
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATIONS = {
    "wowt": "wowt_scraper_merged.py",
    "ketv": "ketv_scraper.py",
    "koln": "koln_scraper.py",
    "kmtv": "three_news_now_scraper.py",
}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="comma-separated stations: " + ", ".join(STATIONS))
    ap.add_argument("--dry-run", action="store_true", help="print the commands without running them")
    args, forward = ap.parse_known_args()

    chosen = [s.strip().lower() for s in args.only.split(",")] if args.only else list(STATIONS)
    unknown = [s for s in chosen if s not in STATIONS]
    if unknown:
        sys.exit(f"Unknown station(s): {', '.join(unknown)}. Choose from: {', '.join(STATIONS)}")

    results = []
    for name in chosen:
        cmd = [sys.executable, str(HERE / STATIONS[name]), *forward]
        print(f"\n===== {name.upper()}: {' '.join(cmd[1:])} =====", flush=True)
        if args.dry_run:
            results.append((name, "dry run", 0.0))
            continue
        started = time.monotonic()
        code = subprocess.call(cmd, cwd=HERE)
        results.append((name, "ok" if code == 0 else f"FAILED (exit {code})", time.monotonic() - started))

    print("\n===== summary =====")
    for name, status, secs in results:
        print(f"  {name.upper():5} {status:22} {secs:6.0f}s")
    sys.exit(0 if all(r[1] in ("ok", "dry run") for r in results) else 1)


if __name__ == "__main__":
    main()
