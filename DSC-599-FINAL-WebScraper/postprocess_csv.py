#!/usr/bin/env python3
"""
postprocess_csv.py - refresh the shared CSV after the rules change.

    python postprocess_csv.py                 # re-check categories, then mark duplicates
    python postprocess_csv.py --show          # also print every duplicate group it finds
    python postprocess_csv.py --no-reclassify # only mark duplicates
    python postprocess_csv.py --window 72     # match copies posted up to 72 hours apart

It does two things to crash_stories.csv (or the file you name):

  1. Re-checks each row's category with the current follow-up vocabulary (the lists at the top
     of crash_common.py) and fills the followup_type column. A "not Nebraska" label is lifted only when the headline,
     summary or URL now shows a Nebraska place (the full story text is not saved).
  2. Marks stories that more than one station ran. Rows that match a story from another
     station share a duplicate_group id; every copy after the earliest has duplicate_of set to
     the original's URL. To count unique stories, keep the rows where duplicate_of is blank.

The scrapers already refresh the duplicate columns after every run. Use this file after you
change the follow-up words, or to bring an older CSV up to date. It is safe to run any time.
"""
import argparse
import sys
from pathlib import Path

from crash_common import OUTPUT_DEFAULT, coverage_report, mark_duplicates, prepare_csv, reclassify_csv


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", nargs="?", default=OUTPUT_DEFAULT, help=f"CSV to update (default {OUTPUT_DEFAULT})")
    ap.add_argument("--no-reclassify", action="store_true", help="skip re-checking categories")
    ap.add_argument("--no-duplicates", action="store_true", help="skip marking duplicates")
    ap.add_argument("--window", type=float, default=48, help="hours apart two copies may be posted (default 48)")
    ap.add_argument("--show", action="store_true", help="print each duplicate group with its match scores")
    ap.add_argument("--coverage", action="store_true",
                    help="only print rows per station per week to spot gaps; changes nothing")
    args = ap.parse_args()

    path = Path(args.csv)
    if not path.exists():
        sys.exit(f"{path} not found")
    if args.coverage:
        coverage_report(path)
        return
    prepare_csv(path)          # adds any missing columns to an older file
    if not args.no_reclassify:
        changed = reclassify_csv(path)
        print(f"Categories re-checked: {changed} rows changed.")
    if not args.no_duplicates:
        total, dup_rows, groups = mark_duplicates(path, window_hours=args.window, show=args.show)
        print(f"Duplicates: {dup_rows} of {total} rows repeat a story from another station ({groups} stories).")


if __name__ == "__main__":
    main()
