#!/usr/bin/env python3
"""Return the latest AAII sentiment row on or before a given date.

Command line:
    python aaii.py 1987-08-01
    python aaii.py 1987-08-01 --csv path/to/data.csv

From Python:
    from aaii import get_aaii
    row = get_aaii("1987-08-01")
    print(row["Bullish"], row["Bearish"])
"""

import argparse
import csv
import json
import sys
from datetime import date, datetime
from pathlib import Path

DEFAULT_CSV = Path(__file__).with_name("aaii.csv")


def _parse_date(text):
    return datetime.strptime(text.strip(), "%Y-%m-%d").date()


def get_aaii(as_of, csv_path=DEFAULT_CSV):
    """Return the newest row dated on or before `as_of`, or None if there is none.

    `as_of` is a "YYYY-MM-DD" string, a date or a datetime. Blank cells are
    returned as None and numeric cells as floats. The "latest" key is True when
    the CSV has no row dated after `as_of`, otherwise False.
    """
    if isinstance(as_of, datetime):
        as_of = as_of.date()
    elif not isinstance(as_of, date):
        as_of = _parse_date(as_of)

    best_date, best_row = None, None
    latest = True
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            if not (row.get("Date") or "").strip():
                continue
            row_date = _parse_date(row["Date"][:10])
            if row_date > as_of:
                latest = False
            elif best_date is None or row_date > best_date:
                best_date, best_row = row_date, row

    if best_row is None:
        return None

    result = {"Date": best_date.isoformat()}
    for key, value in best_row.items():
        if key != "Date":
            result[key] = float(value) if value and value.strip() else None
    result["latest"] = latest
    return result


def main():
    parser = argparse.ArgumentParser(
        description="Latest AAII data on or before a date."
    )
    parser.add_argument("date", help="as-of date, YYYY-MM-DD")
    parser.add_argument("--csv", default=DEFAULT_CSV, help="path to the CSV file")
    args = parser.parse_args()

    try:
        row = get_aaii(args.date, args.csv)
    except (ValueError, OSError) as error:
        sys.exit(f"Error: {error}")

    if row is None:
        sys.exit(f"No data on or before {args.date}")

    print(json.dumps(row, indent=2))


if __name__ == "__main__":
    main()