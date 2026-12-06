#!/usr/bin/env python3
"""
merge_csvs.py - fold your existing per-station CSVs into the shared CSV.

    python merge_csvs.py wowt_news.csv ketv_news.csv koln_news.csv three_news_now_accidents.csv
    python merge_csvs.py old1.csv old2.csv --out crash_stories.csv

For every input it
  * adds the "station" column, worked out from each story's web address,
  * keeps one row per URL (a URL already in the output is not added twice),
  * marks stories that appear on more than one station (duplicate_group / duplicate_of),
  * copies the matching <name>.seen.txt memory files (if they sit next to the
    CSVs) into crash_stories.seen.txt, so already-checked stories are not
    opened again.
Your original files are not changed. Existing follow-up rows keep their category.
"""
import argparse
import csv
import sys
from pathlib import Path

from crash_common import FIELDS, OUTPUT_DEFAULT, mark_duplicates, station_from_url


def read_rows(path):
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", help="CSV files to merge")
    ap.add_argument("--out", default=OUTPUT_DEFAULT, help=f"shared CSV (default {OUTPUT_DEFAULT})")
    args = ap.parse_args()

    out = Path(args.out)
    rows = read_rows(out) if out.exists() and out.stat().st_size else []
    known = {r.get("url", "") for r in rows}
    for r in rows:
        r.setdefault("station", "")
        if not r["station"]:
            r["station"] = station_from_url(r.get("url", ""))

    added = skipped = 0
    seen_lines = []
    for name in args.inputs:
        path = Path(name)
        if not path.exists():
            print(f"  missing: {path}", file=sys.stderr)
            continue
        new = 0
        for r in read_rows(path):
            url = r.get("url", "")
            if not url or url in known:
                skipped += 1
                continue
            r["station"] = r.get("station") or station_from_url(url)
            rows.append(r)
            known.add(url)
            new += 1
        added += new
        print(f"  {path.name}: {new} rows added")
        seen = path.with_name(path.stem + ".seen.txt")
        if seen.exists():
            seen_lines += [l for l in seen.read_text(encoding="utf-8").splitlines() if l.strip()]

    rows.sort(key=lambda r: r.get("published") or "", reverse=True)
    with out.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS, restval="", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    if seen_lines:
        seen_out = out.with_name(out.stem + ".seen.txt")
        have = set(seen_out.read_text(encoding="utf-8").splitlines()) if seen_out.exists() else set()
        fresh = [l for l in dict.fromkeys(seen_lines) if l not in have]
        with seen_out.open("a", encoding="utf-8") as fh:
            fh.write("".join(l + "\n" for l in fresh))
        print(f"  {len(fresh)} checked-story entries copied to {seen_out.name}")
    print(f"Done: {added} rows added, {skipped} duplicates/blank skipped, {len(rows)} rows in {out}")
    total, dup_rows, groups = mark_duplicates(out)
    if groups:
        print(f"Same story on several stations: {dup_rows} rows ({groups} stories); see duplicate_group.")


if __name__ == "__main__":
    main()
