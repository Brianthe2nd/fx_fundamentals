"""Keep the calendar, COT and AAII files up to date.

Every refresh_* function returns a list of warning strings and never raises on a
network or scraper failure: the cached data is used instead.
"""
import csv
import io
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import settings

log = logging.getLogger("MES.live")

RESCRAPE_DAYS = 7                      # recent days are always scraped again
COOLDOWN = {"calendar": 30 * 60, "cot": 6 * 3600, "aaii": 6 * 3600}
CFTC_URL = "https://www.cftc.gov/files/dea/history/{prefix}_{year}.zip"
COT_PREFIXES = ("fut_disagg_txt", "fut_fin_txt")


TRACES = []     # full tracebacks of every caught failure, for --debug


def describe(step, exc):
    """One-line explanation: step, error, where it was raised, project call chain."""
    frames = traceback.extract_tb(exc.__traceback__)
    root = str(settings.ROOT)
    mine = [f for f in frames if f.filename.startswith(root) and ".venv" not in f.filename]
    last = frames[-1] if frames else None
    where = f"{Path(last.filename).name}:{last.lineno} in {last.name}()" if last else "?"
    chain = " > ".join(f"{Path(f.filename).name}:{f.lineno} {f.name}()" for f in mine)
    TRACES.append(f"[{step}]\n" + "".join(
        traceback.format_exception(type(exc), exc, exc.__traceback__)))
    log.debug("%s failed", step, exc_info=exc)
    return (f"[{step}] {type(exc).__name__}: {exc} | raised at {where}"
            + (f" | call chain: {chain}" if chain else ""))


def _now():
    return datetime.now(timezone.utc)


# ------------------------------------------------------------ retry cooldown
def _state():
    try:
        return json.loads(settings.STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _recently_tried(key, kind):
    return time.time() - _state().get(key, 0) < COOLDOWN[kind]


def _mark_tried(key):
    state = _state()
    state[key] = time.time()
    settings.STATE_FILE.write_text(json.dumps(state))


# ------------------------------------------------------------------ scraper
def run_scraper(start, end, csv_path, tz="UTC", cwd=None, timeout=1800):
    """Run the ForexFactory scraper. The timeout also applies when it prints nothing."""
    launcher = "py" if shutil.which("py") else sys.executable
    cmd = [launcher, "-m", "forexfactory_scraper.src.forexfactory.main",
           "--start", str(start), "--end", str(end),
           "--csv", str(csv_path), "--tz", tz]
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
    if cwd is not None and not (Path(cwd) / "forexfactory_scraper").is_dir():
        raise FileNotFoundError(
            f"forexfactory_scraper/ not found inside scraper cwd '{cwd}'. "
            f"Set SCRAPER_CWD in settings.py to the folder that contains it.")
    log.info("Running scraper: %s  (cwd=%s)", " ".join(cmd), cwd)
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", bufsize=1)
    lines = queue.Queue()

    def pump():
        for line in proc.stdout:
            lines.put(line.rstrip())
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()
    deadline, tail = time.monotonic() + timeout, []
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise queue.Empty
            line = lines.get(timeout=left)
            if line is None:
                break
            if line:
                tail = (tail + [line])[-30:]
                log.info("[scraper] %s", line)
        code = proc.wait(timeout=max(1, deadline - time.monotonic()))
    except (queue.Empty, subprocess.TimeoutExpired):
        if os.name == "nt":            # also stop any browser the scraper started
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True)
        proc.kill()
        raise TimeoutError(f"Scraper exceeded {timeout}s and was killed") from None
    if code != 0:
        raise RuntimeError(f"Scraper exited with code {code}:\n" + "\n".join(tail))
    if not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0:
        raise FileNotFoundError(f"Scraper finished but '{csv_path}' is missing or empty")


# ----------------------------------------------------------------- calendar
def _read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        return list(reader.fieldnames or []), list(reader)


def merge_calendar(cache, fresh):
    """Replace every cached day that appears in `fresh` with the fresh rows."""
    new_fields, new_rows = _read_csv(fresh)
    if not new_rows:
        return 0
    old_fields, old_rows = _read_csv(cache) if os.path.exists(cache) else ([], [])

    def day(row):
        return (row.get("date") or row.get("DateTime") or "")[:10]

    days = {day(r) for r in new_rows}
    rows = [r for r in old_rows if day(r) not in days] + new_rows
    rows.sort(key=lambda r: r.get("DateTime") or "")
    fields = old_fields + [f for f in new_fields if f not in old_fields]
    tmp = f"{cache}.tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, restval="", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, cache)
    return len(new_rows)


def refresh_calendar(as_of):
    """Re-scrape the last few days when `as_of` is today or very recent."""
    today = _now().date()
    if as_of < today - timedelta(days=RESCRAPE_DAYS) or _recently_tried("calendar", "calendar"):
        return []
    _mark_tried("calendar")
    end = min(as_of, today + timedelta(days=1))
    try:
        with tempfile.TemporaryDirectory() as tmp:
            fresh = os.path.join(tmp, "recent.csv")
            run_scraper(end - timedelta(days=RESCRAPE_DAYS), end, fresh,
                        cwd=str(settings.SCRAPER_CWD), timeout=600)
            merge_calendar(str(settings.CALENDAR_CSV), fresh)
    except Exception as exc:
        return [describe("calendar-refresh", exc) + f" | scraper cwd={settings.SCRAPER_CWD}"]
    return []


# ---------------------------------------------------------------------- COT
def expected_cot_date(now=None):
    """Tuesday date of the newest report that should be published by now.

    Release is Friday 15:30 US Eastern; 21:00 UTC covers summer and winter time.
    """
    day = ((now or _now()) - timedelta(hours=21)).date()
    friday = day - timedelta(days=(day.weekday() - 4) % 7)
    return friday - timedelta(days=3)


def newest_cot_date(prefix, year):
    newest = None
    for path in settings.COT_DATA.glob(f"{prefix}_{year}_*.txt"):
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
            reader = csv.reader(f, skipinitialspace=True)
            column = [h.strip() for h in next(reader)].index("As_of_Date_In_Form_YYMMDD")
            for row in reader:
                if row:
                    d = datetime.strptime(row[column].strip(), "%y%m%d").date()
                    newest = d if newest is None or d > newest else newest
    return newest


def _download_cot(prefix, year):
    url = CFTC_URL.format(prefix=prefix, year=year)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        payload = resp.read()
    settings.COT_DATA.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        for name in zf.namelist():
            target = settings.COT_DATA / f"{prefix}_{year}_{Path(name).name}"
            tmp = target.with_suffix(".tmp")
            tmp.write_bytes(zf.read(name))
            os.replace(tmp, target)


def refresh_cot(as_of):
    """Download a yearly file only if it lacks a report that should be out by now."""
    expected = expected_cot_date()
    wanted = min(expected, as_of)
    warnings = []
    # as_of.year - 1 is needed for early-January lookups and the 26-week history
    for year in (wanted.year - 1, wanted.year):
        # a finished year is complete once it holds its last Tuesday
        last_day = date(year, 12, 31)
        last_tuesday = last_day - timedelta(days=(last_day.weekday() - 1) % 7)
        target = expected if year == expected.year else last_tuesday
        for prefix in COT_PREFIXES:
            have = newest_cot_date(prefix, year)
            # holiday weeks are sometimes dated Monday, hence the one-day margin
            if have and have >= target - timedelta(days=1):
                continue
            key = f"cot:{prefix}:{year}"
            if _recently_tried(key, "cot"):
                continue
            _mark_tried(key)
            try:
                _download_cot(prefix, year)
            except Exception as exc:
                warnings.append(describe(f"cot-download {prefix} {year}", exc))
                continue
            have = newest_cot_date(prefix, year)
            if year == expected.year and (not have or have < target - timedelta(days=1)):
                warnings.append(f"COT report for {target} is not published yet "
                                f"({prefix}); newest is {have}")
    return warnings


# --------------------------------------------------------------------- AAII
def newest_aaii_date(path):
    if not os.path.exists(path):
        return None
    _, rows = _read_csv(path)
    return max((datetime.strptime(r["Date"][:10], "%Y-%m-%d").date()
                for r in rows if r.get("Date")), default=None)


def refresh_aaii(as_of):
    day = (_now() - timedelta(hours=12)).date()
    thursday = day - timedelta(days=(day.weekday() - 3) % 7)
    have = newest_aaii_date(settings.AAII_CSV)
    if have and have >= min(thursday, as_of) - timedelta(days=1):
        return []
    if _recently_tried("aaii", "aaii"):
        return []
    _mark_tried("aaii")
    try:
        settings.add_paths()
        from sentiment.aaii.aaii_xls_csv import convert
        from sentiment.aaii.download_aaii import download

        with tempfile.TemporaryDirectory() as tmp:
            xls = download(out_dir=tmp)
            fresh = convert(xls, os.path.join(tmp, "aaii.csv"))
            new = newest_aaii_date(fresh)
            if new is None or (have and new < have):
                raise RuntimeError("downloaded file is older than the cached one")
            settings.AAII_CSV.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(fresh, str(settings.AAII_CSV))
    except Exception as exc:
        return [describe("aaii-refresh", exc) + f" | aaii folder={settings.AAII_DIR}, csv={settings.AAII_CSV}"]
    return []