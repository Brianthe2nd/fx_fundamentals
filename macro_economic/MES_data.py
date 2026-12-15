"""
MES_data.py
-----------
Data layer for the macroeconomic score:
  * run the ForexFactory scraper (output streamed into the log)
  * load / parse the CSV it produces
  * find the latest released event for an indicator
  * fetch the 2Y government bond yield and its SMA (FRED / Stooq)
"""

import csv
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time as _time
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from urllib.request import Request, urlopen

log = logging.getLogger("MES.data")


# --------------------------------------------------------------------------- #
# Dates
# --------------------------------------------------------------------------- #
def to_date(value):
    """Accept 'YYYY-MM-DD', date or datetime and return a date."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.strptime(str(value).strip()[:10], "%Y-%m-%d").date()


def end_of_day_utc(d):
    return datetime.combine(d, time(23, 59, 59), tzinfo=timezone.utc)


# --------------------------------------------------------------------------- #
# Scraper
# --------------------------------------------------------------------------- #
def run_scraper(start, end, csv_path, tz="UTC", cwd=None, timeout=1800):
    """
    Runs: py -m forexfactory_scraper.src.forexfactory.main --start .. --end .. --csv .. --tz ..
    Every line the scraper prints is logged as it happens.
    """
    launcher = "py" if shutil.which("py") else sys.executable  # 'py' on Windows
    cmd = [
        launcher, "-m", "forexfactory_scraper.src.forexfactory.main",
        "--start", str(start), "--end", str(end),
        "--csv", str(csv_path), "--tz", tz,
    ]
    log.info("Running scraper: %s  (cwd=%s)", " ".join(cmd), cwd or os.getcwd())

    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
    began = _time.time()
    tail = []
    try:
        proc = subprocess.Popen(
            cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"Could not launch '{launcher}': {exc}") from exc

    for line in proc.stdout:
        line = line.rstrip()
        if line:
            tail.append(line)
            tail = tail[-30:]
            log.info("[scraper] %s", line)
        if _time.time() - began > timeout:
            proc.kill()
            raise TimeoutError(f"Scraper exceeded {timeout}s and was killed")
    code = proc.wait()
    elapsed = _time.time() - began

    if code != 0:
        raise RuntimeError(
            f"Scraper exited with code {code} after {elapsed:.0f}s. Last output:\n"
            + "\n".join(tail)
        )
    if not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0:
        raise FileNotFoundError(
            f"Scraper finished (exit 0, {elapsed:.0f}s) but '{csv_path}' is missing or empty. "
            f"Check the [scraper] lines above; it may have been written relative to a "
            f"different working directory (try scraper_cwd=...)."
        )
    log.info("Scraper finished in %.0fs; %s is %d bytes",
             elapsed, csv_path, os.path.getsize(csv_path))


# --------------------------------------------------------------------------- #
# Cache management (only download what is missing)
# --------------------------------------------------------------------------- #
# The CSV alone cannot say whether a quiet day was scraped or never fetched, so the
# date ranges already scraped are recorded in "<csv>.coverage.json" beside it.
def _coverage_path(csv_path):
    return f"{csv_path}.coverage.json"


def _merge_ranges(ranges):
    """Merge overlapping / adjacent (start, end) date ranges."""
    out = []
    for s, e in sorted(ranges):
        if out and s <= out[-1][1] + timedelta(days=1):
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def _load_coverage(csv_path):
    path = _coverage_path(csv_path)
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                return _merge_ranges([(to_date(s), to_date(e)) for s, e in json.load(f)])
        except Exception as exc:
            log.warning("Coverage file %s unreadable (%s); rebuilding it", path, exc)

    # Existing cache from before coverage tracking: assume the span of its events was scraped.
    if os.path.exists(csv_path) and os.path.getsize(csv_path) > 0:
        try:
            dts = [e["dt"].date() for e in load_events(csv_path)]
            cov = [(min(dts), max(dts))]
            log.info("No coverage file; assuming existing cache covers %s -> %s", *cov[0])
            _save_coverage(csv_path, cov)
            return cov
        except Exception as exc:
            log.warning("Could not infer coverage from existing CSV: %s", exc)
    return []


def _save_coverage(csv_path, ranges):
    with open(_coverage_path(csv_path), "w", encoding="utf-8") as f:
        json.dump([[s.isoformat(), e.isoformat()] for s, e in _merge_ranges(ranges)], f)


def _missing_ranges(start, end, covered):
    """Sub-ranges of [start, end] not inside any covered range."""
    gaps, cursor = [], start
    for s, e in covered:
        if e < cursor:
            continue
        if s > end:
            break
        if s > cursor:
            gaps.append((cursor, min(s - timedelta(days=1), end)))
        cursor = max(cursor, e + timedelta(days=1))
        if cursor > end:
            break
    if cursor <= end:
        gaps.append((cursor, end))
    return gaps


def _merge_into_cache(csv_path, new_csv):
    """Add rows of new_csv to csv_path; new rows replace older ones with the same key."""
    def read(path):
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            return [], []
        with open(path, newline="", encoding="utf-8-sig") as f:
            r = csv.DictReader(f)
            return list(r.fieldnames or []), list(r)

    old_fields, old_rows = read(csv_path)
    new_fields, new_rows = read(new_csv)
    fields = old_fields + [f for f in new_fields if f not in old_fields]

    def key(row):
        return (row.get("datetime_utc") or row.get("DateTime"),
                (row.get("currency") or row.get("Currency") or "").upper(),
                row.get("event") or row.get("Event"))

    merged = {key(r): r for r in old_rows}
    before = len(merged)
    merged.update({key(r): r for r in new_rows})
    log.info("Cache merge: %d existing + %d fetched rows -> %d total (%d new)",
             before, len(new_rows), len(merged), len(merged) - before)

    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore", restval="")
        w.writeheader()
        w.writerows(merged.values())


def ensure_cache(start, end, csv_path, tz="UTC", cwd=None):
    """
    Make sure the cache holds every date in [start, end], downloading only the gaps.
    Today and future days are never marked as covered (their actuals are not out yet),
    so they are re-fetched next time.
    """
    covered = _load_coverage(csv_path)
    gaps = _missing_ranges(start, end, covered)
    if not gaps:
        log.info("Cache already covers %s -> %s; no download needed", start, end)
        return

    log.info("Cache covers %s; missing %s", covered or "nothing",
             [f"{s}->{e}" for s, e in gaps])
    part = f"{csv_path}.part.csv"
    final_day = date.today() - timedelta(days=1)

    for s, e in gaps:
        log.info("Downloading missing range %s -> %s", s, e)
        if os.path.exists(part):
            os.remove(part)
        try:
            run_scraper(s, e, part, tz=tz, cwd=cwd)
            _merge_into_cache(csv_path, part)
        finally:
            if os.path.exists(part):
                os.remove(part)
        # Only after a successful download+merge is the range recorded as covered.
        if min(e, final_day) >= s:
            covered.append((s, min(e, final_day)))
            _save_coverage(csv_path, covered)
        else:
            log.info("Range %s -> %s is today/future; not marked as cached", s, e)


# --------------------------------------------------------------------------- #
# Value parsing
# --------------------------------------------------------------------------- #
_MULTIPLIERS = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}


def parse_value(text):
    """'-1.8%' -> -1.8, '225K' -> 225000.0, '<0.1%' -> 0.1, '' -> None."""
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    s = s.split("|")[0]                       # e.g. '2.5|1.3' (auctions)
    s = s.replace(",", "").replace("%", "").lstrip("<>≥≤").strip()
    mult = 1.0
    if s and s[-1].upper() in _MULTIPLIERS:
        mult = _MULTIPLIERS[s[-1].upper()]
        s = s[:-1]
    try:
        return float(s) * mult
    except ValueError:
        log.debug("Could not parse value %r", text)
        return None


# --------------------------------------------------------------------------- #
# CSV loading + lookup
# --------------------------------------------------------------------------- #
def load_events(csv_path):
    """Read the scraper CSV into a de-duplicated list of event dicts."""
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"CSV not found: {csv_path}")

    events, seen = [], set()
    total = skipped = dupes = 0
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        log.info("CSV columns: %s", reader.fieldnames)
        for row in reader:
            total += 1
            raw_dt = row.get("datetime_utc") or row.get("DateTime")
            currency = (row.get("currency") or row.get("Currency") or "").strip().upper()
            name = (row.get("event") or row.get("Event") or "").strip()
            if not raw_dt or not currency or not name:
                skipped += 1
                continue
            try:
                dt = datetime.fromisoformat(raw_dt.strip())
            except ValueError:
                log.debug("Bad datetime %r", raw_dt)
                skipped += 1
                continue
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            key = (dt, currency, name)
            if key in seen:
                dupes += 1
                continue
            seen.add(key)
            events.append({
                "dt": dt,
                "currency": currency,
                "event": name,
                "actual": parse_value(row.get("actual") or row.get("Actual")),
                "forecast": parse_value(row.get("forecast") or row.get("Forecast")),
                "previous": parse_value(row.get("previous") or row.get("Previous")),
            })

    log.info("CSV rows read=%d usable=%d skipped=%d duplicates=%d",
             total, len(events), skipped, dupes)
    if not events:
        raise ValueError(f"No usable events in {csv_path} (rows read: {total}).")

    first = min(e["dt"] for e in events).date()
    last = max(e["dt"] for e in events).date()
    with_actual = sum(1 for e in events if e["actual"] is not None)
    log.info("Events span %s -> %s; %d have a released Actual value", first, last, with_actual)
    log.info("Events per currency: %s", dict(Counter(e["currency"] for e in events)))
    return events


def find_latest(events, currency, patterns, as_of):
    """
    Latest event with a released Actual on/before `as_of` (date).
    Every earlier date in `events` is considered; the most recent match wins.
    Patterns are tried in priority order; the first that matches anything wins.
    """
    cutoff = end_of_day_utc(as_of)
    pool = [e for e in events
            if e["currency"] == currency and e["actual"] is not None and e["dt"] <= cutoff]
    log.debug("%s: %d released events on/before %s", currency, len(pool), as_of)
    for include, exclude in patterns:
        hits = [e for e in pool
                if re.search(include, e["event"], re.I)
                and not (exclude and re.search(exclude, e["event"], re.I))]
        log.debug("  pattern %r (exclude %r) -> %d hits", include, exclude, len(hits))
        if hits:
            return max(hits, key=lambda e: e["dt"])
    return None


# --------------------------------------------------------------------------- #
# 2Y yield + SMA
# --------------------------------------------------------------------------- #
# Providers are tried in order for each currency; the first that returns enough
# history wins and every failure is logged.
#   yfinance : "2YY=F" is Yahoo's CBOT 2-Year Yield future (quoted in %). Yahoo has no
#              2Y yield *index*, and nothing for most non-US currencies.
#   fred     : daily US 2Y Treasury constant maturity (DGS2).
#   stooq    : "<tenor><country>y.b" government-bond tickers. Best effort / unverified;
#              Stooq may also require an API key. Fix or replace tickers here as needed.
YIELD_SOURCES = {
    "USD": [("yfinance", "2YY=F"), ("fred", "DGS2")],
    "EUR": [("stooq", "2dey.b")],    # German 2Y
    "GBP": [("stooq", "2uky.b")],
    "JPY": [("stooq", "2jpy.b")],
    "CAD": [("stooq", "2cay.b")],
    "AUD": [("stooq", "2auy.b")],
    "NZD": [("stooq", "2nzy.b")],
    "CHF": [("stooq", "2chy.b")],
}


def _http_get(url, timeout=20):
    req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _fetch_series(source, code, start, end):
    """Return a sorted list of (date, yield) tuples from one provider."""
    rows = []
    if source == "yfinance":
        try:
            import yfinance as yf
        except ImportError as exc:
            raise RuntimeError("yfinance not installed (pip install yfinance)") from exc
        # Yahoo's `end` is exclusive
        df = yf.Ticker(code).history(start=str(start), end=str(end + timedelta(days=1)),
                                     auto_adjust=False)
        if df is None or df.empty:
            raise RuntimeError("yfinance returned no rows")
        for ts, close in df["Close"].dropna().items():
            rows.append((ts.date(), float(close)))
    elif source == "fred":
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={code}&cosd={start}&coed={end}"
        log.debug("GET %s", url)
        for rec in list(csv.reader(_http_get(url).splitlines()))[1:]:
            if len(rec) >= 2 and rec[1] not in ("", "."):
                rows.append((to_date(rec[0]), float(rec[1])))
    elif source == "stooq":
        url = (f"https://stooq.com/q/d/l/?s={code}"
               f"&d1={start:%Y%m%d}&d2={end:%Y%m%d}&i=d")
        log.debug("GET %s", url)
        for rec in csv.DictReader(_http_get(url).splitlines()):
            if rec.get("Close") not in (None, ""):
                rows.append((to_date(rec["Date"]), float(rec["Close"])))
    else:
        raise ValueError(f"unknown yield source {source!r}")
    return sorted(rows)


def fetch_yield_vs_sma(currency, as_of, sma_days=21):
    """
    Latest 2Y yield on/before `as_of` and the simple moving average of the last
    `sma_days` daily observations (including the latest). Returns None (with the
    reason logged for every provider tried) if no provider gives enough data.
    """
    providers = YIELD_SOURCES.get(currency)
    if not providers:
        log.warning("%s: no 2Y yield source configured in YIELD_SOURCES", currency)
        return None

    for source, code in providers:
        try:
            series = _fetch_series(source, code, as_of - timedelta(days=90), as_of)
        except Exception as exc:
            log.warning("%s: 2Y yield via %s:%s failed: %s", currency, source, code, exc)
            continue
        series = [r for r in series if r[0] <= as_of]
        if len(series) < sma_days:
            log.warning("%s: %s:%s gave %d observations, need %d for the SMA",
                        currency, source, code, len(series), sma_days)
            continue
        window = series[-sma_days:]
        sma = sum(v for _, v in window) / sma_days
        log.info("%s: 2Y yield %.3f on %s vs %d-day SMA %.3f (via %s:%s)", currency,
                 window[-1][1], window[-1][0], sma_days, sma, source, code)
        return {
            "event": f"2Y yield ({source}:{code}) vs {sma_days}-day SMA",
            "actual": window[-1][1],
            "forecast": sma,   # SMA acts as the benchmark
            "dt": datetime.combine(window[-1][0], time(0, 0), tzinfo=timezone.utc),
        }
    log.warning("%s: all 2Y yield providers failed", currency)
    return None