"""
MES_macroeconomic_score.py
--------------------------
Usage:
    from MES_macroeconomic_score import get_macroeconomic_score

    get_macroeconomic_score("USD", "2024-04-06")        # one currency
    get_macroeconomic_score("USD,JPY", "2024-04-06")    # several -> {"USD": {...}, "JPY": {...}}

CLI:
    py MES_macroeconomic_score.py USD,JPY 2024-04-06
    py MES_macroeconomic_score.py USD 2024-04-06 -v      (debug logging)

Only ONE date is needed. Everything on or before that date is scanned and, for each
indicator, the most recent released value is used.

Each indicator entry:
    {"direction": "bullish"|"bearish"|"neutral"|None, "Actual", "Forecast",
     "Surprise" (actual - forecast), "Date", "Event", "Benchmark"}
macroeconomic_score = sum of bullish (+1) and bearish (-1) readings.
"""

import argparse
import json
import logging
import os
import sys
from datetime import timedelta

from MES_data import (ensure_cache, fetch_yield_vs_sma, find_latest,
                      load_events, to_date)
from MES_indicators import CATEGORIES

log = logging.getLogger("MES.score")
SCORES = {"bullish": 1, "bearish": -1, "neutral": 0}


# --------------------------------------------------------------------------- #
# Logging
# --------------------------------------------------------------------------- #
def configure_logging(level=logging.INFO, logfile=None):
    """Console (and optional file) logging for everything under the 'MES' logger."""
    root = logging.getLogger("MES")
    root.setLevel(level)
    root.propagate = False
    for h in list(root.handlers):
        root.removeHandler(h)
    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)-9s | %(message)s",
                            datefmt="%H:%M:%S")
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root.addHandler(console)
    if logfile:
        fh = logging.FileHandler(logfile, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    return root


# --------------------------------------------------------------------------- #
# Scoring helpers
# --------------------------------------------------------------------------- #
def _empty_entry(note="no released data found"):
    return {"direction": None, "Actual": None, "Forecast": None,
            "Surprise": None, "Date": None, "Event": None,
            "Benchmark": None, "Note": note}


def _build_entry(match, polarity, tiebreak_previous=False):
    actual, forecast = match["actual"], match.get("forecast")
    benchmark, ref = "forecast", forecast
    if ref is None:                       # no forecast published -> compare to previous
        ref = match.get("previous")
        benchmark = "previous" if ref is not None else None
    if ref is None:
        entry = _empty_entry("no forecast or previous value to compare against")
        entry.update(Actual=actual, Date=match["dt"].date().isoformat(), Event=match["event"])
        return entry

    surprise = round(actual - ref, 6)
    signed = surprise * polarity
    if signed == 0 and tiebreak_previous and match.get("previous") is not None:
        signed = (actual - match["previous"]) * polarity
        benchmark = f"{benchmark} (tie, judged vs previous {match['previous']})"
    direction = "bullish" if signed > 0 else "bearish" if signed < 0 else "neutral"
    return {
        "direction": direction,
        "Actual": actual,
        "Forecast": forecast,
        "Surprise": surprise,
        "Date": match["dt"].date().isoformat(),
        "Event": match["event"],
        "Benchmark": benchmark,
    }


def _score_currency(currency, as_of, events):
    log.info("---- Scoring %s as of %s ----", currency, as_of)
    result = {"currency": currency, "as_of": as_of.isoformat()}
    total, category_scores, found, missing = 0, {}, 0, []

    for category, indicators in CATEGORIES.items():
        block, cat_total = {}, 0
        for ind in indicators:
            if ind.source == "yield":
                match = fetch_yield_vs_sma(currency, as_of, ind.sma_days)
                if match:
                    match["previous"] = None
                note = "yield data unavailable"
            else:
                match = find_latest(events, currency, ind.patterns, as_of)
                note = "no released data found"

            if match:
                entry = _build_entry(match, ind.polarity, ind.tiebreak_previous)
                found += 1
                log.info("%-16s %-24s %-8s actual=%s forecast=%s surprise=%s  [%s, %s]",
                         category, ind.name, entry["direction"], entry["Actual"],
                         entry["Forecast"], entry["Surprise"], entry["Event"], entry["Date"])
            else:
                entry = _empty_entry(note)
                missing.append(ind.name)
                log.warning("%-16s %-24s NOT FOUND (%s)", category, ind.name, note)

            block[ind.name] = entry
            cat_total += SCORES.get(entry["direction"], 0)

        result[category] = block
        category_scores[category] = cat_total
        log.info("%s subtotal: %+d", category, cat_total)
        total += cat_total

    result["category_scores"] = category_scores
    result["macroeconomic_score"] = total
    result["indicators_found"] = found
    result["indicators_missing"] = missing
    log.info("%s macroeconomic score = %+d  (%d found, %d missing)",
             currency, total, found, len(missing))
    if found == 0:
        log.error("%s: NO indicators matched. Check the CSV has this currency and that the "
                  "event names match the patterns in MES_indicators.py.", currency)
    return result


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def get_macroeconomic_score(symbols, date, lookback_days=180,
                            csv_path="forex_factory_cache.csv",
                            scraper_cwd=None, tz="UTC",
                            log_level=logging.INFO, logfile=None):
    """
    symbols       : "USD", "USD,JPY" or a list of currency codes
    date          : the single as-of date ('YYYY-MM-DD', date or datetime).
                    All earlier data is scanned; the latest release per indicator is used.
    lookback_days : how far before `date` to scrape. 180 covers quarterly GDP and
                    monthly releases; raise it if an indicator comes back "not found".
    csv_path      : cache file. Date ranges already scraped are tracked in
                    "<csv_path>.coverage.json"; only missing ranges are downloaded
                    and merged into the cache.
    scraper_cwd   : folder that contains the forexfactory_scraper package, if not the CWD
    log_level     : logging.INFO (default) or logging.DEBUG for pattern-by-pattern detail
    logfile       : optional path to also write the log to a file
    """
    configure_logging(log_level, logfile)
    as_of = to_date(date)
    if isinstance(symbols, str):
        symbols = symbols.split(",")
    currencies = [s.strip().upper() for s in symbols if s.strip()]
    if not currencies:
        raise ValueError("No currency symbols supplied")

    start = as_of - timedelta(days=lookback_days)
    log.info("Currencies=%s | as-of=%s | scanning %s -> %s (%d days)",
             currencies, as_of, start, as_of, lookback_days)

    # The scraper runs with scraper_cwd as its working directory, so a relative
    # --csv path lands there. Resolve it once so we read the same file we wrote.
    base = scraper_cwd or os.getcwd()
    csv_full = csv_path if os.path.isabs(csv_path) else os.path.join(base, csv_path)

    ensure_cache(start, as_of, csv_full, tz=tz, cwd=scraper_cwd)

    events = load_events(csv_full)

    missing_ccy = [c for c in currencies if not any(e["currency"] == c for e in events)]
    for c in missing_ccy:
        log.error("%s: no events at all in the CSV for this currency", c)

    results = {c: _score_currency(c, as_of, events) for c in currencies}
    return results[currencies[0]] if len(currencies) == 1 else results


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Macroeconomic score for one or more currencies")
    ap.add_argument("symbols", help="e.g. USD or USD,JPY")
    ap.add_argument("date", help="as-of date YYYY-MM-DD (everything before it is scanned)")
    ap.add_argument("--lookback", type=int, default=180, help="days to scrape before the date")
    ap.add_argument("--csv", default="forex_factory_cache.csv")
    ap.add_argument("--scraper-cwd", default=None)
    ap.add_argument("--logfile", default=None)
    ap.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    args = ap.parse_args()
    out = get_macroeconomic_score(
        args.symbols, args.date, args.lookback, args.csv,
        scraper_cwd=args.scraper_cwd,
        log_level=logging.DEBUG if args.verbose else logging.INFO, logfile=args.logfile)
    print(json.dumps(out, indent=2))