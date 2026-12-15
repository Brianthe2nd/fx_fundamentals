"""Fundamental data for an asset or a pair.

    py fundamentals.py USD
    py fundamentals.py XAUUSD --date 2026-12-11
    py fundamentals.py EUR/USD --out eurusd.json

    from fundamentals import get_fundamentals
    data = get_fundamentals("NZD")

Scoring: +1 bullish, -1 bearish, 0 neutral. A pair is base minus quote.
    macroeconomic score = economic indicators + institutional activity (COT)
    sentiment score     = -1, 0 or +1 (small traders faded, plus AAII on US indices)
    total score         = macroeconomic score + sentiment score
"""
import argparse
import contextlib
import json
import logging
import sys
from datetime import date, datetime, timedelta

import settings
import live_data

settings.add_paths()

try:
    import cot_reporter.cot as cot  # noqa: E402
except ImportError as _exc:      # run `--doctor` to see which path is wrong
    cot, _COT_IMPORT_ERROR = None, _exc

log = logging.getLogger("MES.fundamentals")

SCORES = {"bullish": 1, "bearish": -1, "neutral": 0}
CURRENCIES = {"USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD"}
METALS = {"XAU", "XAG", "XPT", "XPD"}            # macro = inverse of USD
US_INDICES = {"US500", "NAS100", "US30", "US2000"}
SMALL_TRADER_EXTREME = 60.0                      # long % at or beyond which we fade
MAX_COT_AGE, MAX_AAII_AGE = 21, 14               # days

# Exact ForexFactory event names, tried only when the main patterns find nothing.
FALLBACKS = {
    "NZD": {"Manufacturing PMI": ["BusinessNZ Manufacturing Index"],
            "Services PMI": ["BusinessNZ Services Index"],
            "Retail Sales MoM": ["Electronic Card Retail Sales m/m", "Retail Sales q/q"],
            "CPI YOY": ["CPI q/q"],
            "PPI YOY": ["PPI Output q/q"]},
    "AUD": {"Manufacturing PMI": ["Flash Manufacturing PMI"],
            "Services PMI": ["Flash Services PMI"],
            "CPI YOY": ["CPI y/y", "CPI q/q"], "PPI YOY": ["PPI q/q"]},
    "CAD": {"Manufacturing PMI": ["Manufacturing PMI", "Ivey PMI"],
            "CPI YOY": ["CPI m/m"], "PPI YOY": ["IPPI m/m"]},
    "CHF": {"Manufacturing PMI": ["procure.ch Manufacturing PMI"],
            "CPI YOY": ["CPI m/m"], "PPI YOY": ["PPI m/m"]},
    "JPY": {"CPI YOY": ["National Core CPI y/y"], "PPI YOY": ["PPI y/y"]},
    "EUR": {"CPI YOY": ["CPI Flash Estimate y/y"]},
    "GBP": {"PPI YOY": ["PPI Output m/m"]},
}
US_ONLY = {"PCE YOY", "Weekly Jobless Claims", "ADP Employment Change", "JOLTS Job Openings"}


def _direction(value):
    return "bullish" if value > 0 else "bearish" if value < 0 else "neutral"


# ------------------------------------------------------------ economic data
def _number(text):
    text = (text or "").strip().replace(",", "").replace("%", "").lstrip("<>")
    scale = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}.get(text[-1:].upper())
    try:
        return float(text[:-1]) * scale if scale else float(text)
    except ValueError:
        return None


def _find_exact(rows, currency, names, as_of, lookback):
    for name in names:
        best = None
        for r in rows:
            if r.get("currency") != currency or r.get("event") != name:
                continue
            day = datetime.strptime(r["date"], "%Y-%m-%d").date()
            actual = _number(r.get("actual"))
            if actual is None or not as_of - timedelta(days=lookback) <= day <= as_of:
                continue
            if best is None or day > best["dt"].date():
                best = {"actual": actual, "forecast": _number(r.get("forecast")),
                        "previous": _number(r.get("previous")), "event": name,
                        "dt": datetime.combine(day, datetime.min.time())}
        if best:
            return best
    return None


def economic_data(currency, as_of, lookback=180):
    """get_macroeconomic_score() plus fallback event names for missing indicators."""
    import macro_economic.MES_macroeconomic_score as mes
    from macro_economic.MES_indicators import CATEGORIES
    try:
        import macro_economic.MES_data as MES_data
        if hasattr(MES_data, "run_scraper"):     # use the version with a real timeout
            MES_data.run_scraper = live_data.run_scraper
    except ImportError:
        pass

    result = mes.get_macroeconomic_score(
        currency, as_of, lookback_days=lookback, csv_path=str(settings.CALENDAR_CSV),
        scraper_cwd=str(settings.SCRAPER_CWD), log_level=log.getEffectiveLevel())
    rows = live_data._read_csv(settings.CALENDAR_CSV)[1]

    missing, not_published = [], []
    for category, indicators in CATEGORIES.items():
        for ind in indicators:
            entry = result[category][ind.name]
            if entry["Actual"] is None:
                if currency != "USD" and ind.name in US_ONLY:
                    entry["Note"] = f"not published for {currency}"
                    not_published.append(ind.name)
                    continue
                match = _find_exact(rows, currency,
                                    FALLBACKS.get(currency, {}).get(ind.name, []),
                                    as_of, lookback)
                if match:
                    result[category][ind.name] = mes._build_entry(
                        match, ind.polarity, ind.tiebreak_previous)
                else:
                    missing.append(ind.name)
        result["category_scores"][category] = sum(
            SCORES.get(e["direction"], 0) for e in result[category].values())

    return {"indicators": {c: result[c] for c in CATEGORIES},
            "category_scores": result["category_scores"],
            "score": sum(result["category_scores"].values()),
            "missing": missing, "not_published": not_published}


def _invert(economic):
    """Gold and other metals have no calendar: take the inverse of USD."""
    flip = {"bullish": "bearish", "bearish": "bullish"}
    return {
        "indicators": {c: {n: {**e, "direction": flip.get(e["direction"], e["direction"])}
                           for n, e in block.items()}
                       for c, block in economic["indicators"].items()},
        "category_scores": {c: -v for c, v in economic["category_scores"].items()},
        "score": -economic["score"],
        "missing": economic["missing"], "not_published": economic["not_published"],
        "note": "inverse of USD",
    }


# ---------------------------------------------------------------------- COT
def _cot_leg(symbol, as_of, group, warnings):
    if symbol not in cot.SYMBOLS:
        warnings.append(f"{symbol}: not in the COT symbol list")
        return None
    try:
        raw = cot.get_cot_data(as_of, symbol, data_dir=str(settings.COT_DATA),
                               as_published=True)
        leg = cot.filter_cot_data(raw, group)["legs"][symbol]
    except (OSError, ValueError, KeyError) as exc:
        warnings.append(live_data.describe(f"cot-read {symbol}", exc) + f" | data={settings.COT_DATA}")
        return None
    if leg is None:
        warnings.append(f"{symbol}: no COT data")
        return None
    age = (as_of - leg["report_date"]).days
    if age > MAX_COT_AGE:
        warnings.append(f"{symbol}: COT report is {age} days old, not scored")
        return None
    return {**leg, "report_date": leg["report_date"].isoformat()}


def institutional(symbol, as_of, warnings):
    leg = _cot_leg(symbol, as_of, None, warnings)    # leveraged funds / managed money
    if leg is None:
        return {"indicators": {}, "score": 0}
    change = leg["net_change"]
    indicators = {
        "COT Net Positioning": {
            "direction": _direction(leg["net_position"]),
            **{k: leg[k] for k in ("long", "short", "long_pct", "short_pct",
                                   "net_position", "open_interest", "report_date",
                                   "group", "market")}},
        "COT Latest Change": {
            "direction": None if change is None else _direction(change),
            **{k: leg[k] for k in ("long_change", "short_change", "net_change",
                                   "net_change_pct", "long_pct_change", "report_date")}},
    }
    return {"indicators": indicators,
            "score": sum(SCORES.get(i["direction"], 0) for i in indicators.values())}


# ---------------------------------------------------------------- sentiment
def _aaii(as_of, warnings):
    from sentiment.aaii.aaii_csv import get_aaii
    try:
        row = get_aaii(as_of, settings.AAII_CSV)
    except (OSError, ValueError) as exc:
        warnings.append(live_data.describe("aaii-read", exc) + f" | csv={settings.AAII_CSV}")
        return None
    if row is None:
        warnings.append("AAII: no data for this date")
        return None
    age = (as_of - date.fromisoformat(row["Date"])).days
    if age > MAX_AAII_AGE:
        warnings.append(f"AAII survey is {age} days old, not scored")
        return None
    bull = row.get("Bullish")
    high, low = row.get("Bullish_Avg_Plus_Std"), row.get("Bullish_Avg_Minus_Std")
    if None in (bull, high, low):
        direction = None
    else:                                    # contrarian, extremes only
        direction = "bearish" if bull > high else "bullish" if bull < low else "neutral"
    return {"direction": direction,
            **{k: row.get(k) for k in ("Date", "Bullish", "Neutral", "Bearish",
                                       "BullBear_Spread", "Bullish_Avg_Plus_Std",
                                       "Bullish_Avg_Minus_Std")}}


def sentiment(symbol, as_of, survey, warnings):
    indicators = {}
    leg = _cot_leg(symbol, as_of, "non_reportable", warnings)
    if leg and leg["long_pct"] is not None:
        long_pct = leg["long_pct"]
        direction = ("bearish" if long_pct >= SMALL_TRADER_EXTREME else
                     "bullish" if long_pct <= 100 - SMALL_TRADER_EXTREME else "neutral")
        indicators["COT Small Traders (faded)"] = {
            "direction": direction,
            **{k: leg[k] for k in ("long_pct", "short_pct", "net_position",
                                   "net_change", "report_date")}}
    if survey:                               # shown everywhere, scored on US indices
        indicators["AAII Survey"] = {**survey, "scored": symbol in US_INDICES}
    score = sum(SCORES.get(i["direction"], 0) for i in indicators.values()
                if i.get("scored", True))
    return {"direction": _direction(score) if indicators else None,
            "score": (score > 0) - (score < 0), "indicators": indicators}


# --------------------------------------------------------------- public API
def get_fundamentals(symbol, as_of=None, refresh=True, lookback=180, debug=False):
    if cot is None:
        raise ImportError(f"Cannot import cot.py ({_COT_IMPORT_ERROR}). Expected in "
                          f"{settings.COT_DIR}. Run: py fundamentals.py X --doctor")
    as_of = cot._to_date(as_of) if as_of else date.today()
    parts = cot._split_pair(symbol)
    if any(p not in cot.SYMBOLS for p in parts):
        raise ValueError(f"Unknown asset or pair: {symbol!r}")
    warnings = []

    # Keep progress messages off stdout so the JSON stays clean.
    with contextlib.redirect_stdout(sys.stderr):
        if refresh:
            warnings += live_data.refresh_cot(as_of)
            warnings += live_data.refresh_aaii(as_of)
            if any(p in CURRENCIES | METALS for p in parts):
                warnings += live_data.refresh_calendar(as_of)
            cot._read_file.cache_clear()
        survey = _aaii(as_of, warnings)

        cache = {}

        def economic(part):
            code = "USD" if part in METALS else part
            if code not in CURRENCIES:
                warnings.append(f"{part}: no economic calendar, economic score is 0")
                return None
            if code not in cache:
                try:
                    cache[code] = economic_data(code, as_of, lookback)
                except Exception as exc:
                    warnings.append(live_data.describe(f"economic {code}", exc))
                    cache[code] = None
            data = cache[code]
            return _invert(data) if data and part in METALS else data

        legs = {p: {"economic": economic(p),
                    "institutional": institutional(p, as_of, warnings),
                    "sentiment": sentiment(p, as_of, survey, warnings)}
                for p in parts}

    def value(part, section):
        data = legs[part][section]
        return data["score"] if data else 0

    base, quote = parts[0], parts[1] if len(parts) > 1 else None
    econ = value(base, "economic")
    inst = value(base, "institutional")
    sent = value(base, "sentiment")
    if quote:
        # metal/USD: the metal's macro already is the inverse of USD, count it once
        if not (base in METALS and quote == "USD"):
            econ -= value(quote, "economic")
        inst -= value(quote, "institutional")
        sent -= value(quote, "sentiment")
        sent = (sent > 0) - (sent < 0)

    macro, total = econ + inst, econ + inst + sent
    return {
        "symbol": "".join(parts), "as_of": as_of.isoformat(),
        "total_score": total, "bias": _direction(total),
        "macroeconomic": {"score": macro, "direction": _direction(macro),
                          "economic_score": econ, "institutional_score": inst},
        "sentiment": {"score": sent, "direction": _direction(sent)},
        "legs": legs,
        "warnings": list(dict.fromkeys(warnings)),
        **({"diagnostics": {"paths": {k: str(getattr(settings, k)) for k in (
                "ROOT", "SCRAPER_CWD", "COT_DATA", "AAII_CSV", "CALENDAR_CSV")},
            "python": sys.executable, "tracebacks": live_data.TRACES}} if debug else {}),
    }


def main():
    ap = argparse.ArgumentParser(description="Fundamental data for an asset or pair")
    ap.add_argument("symbol", help="USD, NZD, XAUUSD, EUR/USD, US500 ...")
    ap.add_argument("--date", help="as-of date YYYY-MM-DD (default: today)")
    ap.add_argument("--no-refresh", action="store_true", help="skip live downloads")
    ap.add_argument("--lookback", type=int, default=180)
    ap.add_argument("--out", help="write the JSON to this file")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--debug", action="store_true",
                    help="add full tracebacks and paths to the JSON, log at DEBUG")
    ap.add_argument("--doctor", action="store_true", help="check folders/files and exit")
    args = ap.parse_args()

    if args.doctor:
        settings.doctor()
        return
    logging.basicConfig(stream=sys.stderr, format="%(levelname)s %(message)s")
    logging.getLogger("MES").setLevel(
        logging.DEBUG if args.debug else logging.INFO if args.verbose else logging.CRITICAL)
    data = get_fundamentals(args.symbol, args.date, not args.no_refresh, args.lookback, args.debug)
    text = json.dumps(data, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        print(text)


if __name__ == "__main__":
    main()