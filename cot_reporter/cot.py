"""Read CFTC Commitments of Traders (COT) annual text files.

Expected files (futures only):
    fut_disagg_txt_<year>_*.txt   Disaggregated report (commodities)
    fut_fin_txt_<year>_*.txt      Traders in Financial Futures (FX, indices, rates)
"""

import csv
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

REPORTS = {"disagg": "fut_disagg_txt", "fin": "fut_fin_txt"}

# Trader groups: friendly name -> (position column prefix, change column prefix)
GROUPS = {
    "disagg": {
        "managed_money": ("M_Money_Positions", "Change_in_M_Money"),
        "producer_merchant": ("Prod_Merc_Positions", "Change_in_Prod_Merc"),
        "swap_dealer": ("Swap_Positions", "Change_in_Swap"),
        "other_reportable": ("Other_Rept_Positions", "Change_in_Other_Rept"),
        "total_reportable": ("Tot_Rept_Positions", "Change_in_Tot_Rept"),
        "non_reportable": ("NonRept_Positions", "Change_in_NonRept"),
    },
    "fin": {
        "leveraged_funds": ("Lev_Money_Positions", "Change_in_Lev_Money"),
        "asset_manager": ("Asset_Mgr_Positions", "Change_in_Asset_Mgr"),
        "dealer": ("Dealer_Positions", "Change_in_Dealer"),
        "other_reportable": ("Other_Rept_Positions", "Change_in_Other_Rept"),
        "total_reportable": ("Tot_Rept_Positions", "Change_in_Tot_Rept"),
        "non_reportable": ("NonRept_Positions", "Change_in_NonRept"),
    },
}
DEFAULT_GROUP = {"disagg": "managed_money", "fin": "leveraged_funds"}

# Symbol -> (report type, CFTC contract market code). Codes survive market renames.
SYMBOLS = {
    # Currencies (USD is the Dollar Index contract)
    "USD": ("fin", "098662"), "EUR": ("fin", "099741"), "GBP": ("fin", "096742"),
    "JPY": ("fin", "097741"), "CHF": ("fin", "092741"), "CAD": ("fin", "090741"),
    "AUD": ("fin", "232741"), "NZD": ("fin", "112741"), "MXN": ("fin", "095741"),
    "BRL": ("fin", "102741"), "ZAR": ("fin", "122741"),
    # Crypto and equity indices
    "BTC": ("fin", "133741"), "ETH": ("fin", "146021"),
    "US500": ("fin", "13874A"), "NAS100": ("fin", "209742"),
    "US30": ("fin", "124603"), "US2000": ("fin", "239742"), "VIX": ("fin", "1170E1"),
    # Metals
    "XAU": ("disagg", "088691"), "XAG": ("disagg", "084691"),
    "COPPER": ("disagg", "085692"), "XPT": ("disagg", "076651"),
    "XPD": ("disagg", "075651"),
    # Energy
    "WTI": ("disagg", "067651"), "BRENT": ("disagg", "06765T"),
    "NATGAS": ("disagg", "023651"),
    # Agriculture
    "WHEAT": ("disagg", "001602"), "CORN": ("disagg", "002602"),
    "SOYBEANS": ("disagg", "005602"), "COFFEE": ("disagg", "083731"),
    "SUGAR": ("disagg", "080732"), "COCOA": ("disagg", "073732"),
    "COTTON": ("disagg", "033661"),
}
ALIASES = {"GOLD": "XAU", "SILVER": "XAG", "USOIL": "WTI", "UKOIL": "BRENT",
           "DXY": "USD", "SPX": "US500", "NDX": "NAS100"}


# ---------------------------------------------------------------- loading

def _to_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.strptime(value, "%Y-%m-%d").date()


@lru_cache(maxsize=32)
def _read_file(path):
    """Parse one annual file into a list of dicts with whitespace stripped."""
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
        reader = csv.reader(f, skipinitialspace=True)
        header = [h.strip() for h in next(reader)]
        rows = []
        for values in reader:
            if not values:
                continue
            row = dict(zip(header, (v.strip() for v in values)))
            row["_date"] = datetime.strptime(
                row["As_of_Date_In_Form_YYMMDD"], "%y%m%d").date()
            rows.append(row)
    return tuple(rows)


def _rows(data_dir, report, year):
    for path in sorted(Path(data_dir).glob(f"{REPORTS[report]}_{year}_*.txt")):
        yield from _read_file(str(path))


# ---------------------------------------------------------------- assets

def get_assets(data_dir=".", year=None, report=None):
    """List the assets in the COT files.

    year   : limit to one year (default: every year found in data_dir)
    report : "disagg", "fin" or None for both
    Returns a list of dicts: name, code, report, symbol, first_date, last_date.
    """
    symbol_by_key = {v: k for k, v in SYMBOLS.items()}
    assets = {}
    for rep in ([report] if report else REPORTS):
        pattern = f"{REPORTS[rep]}_{year or '*'}_*.txt"
        for path in sorted(Path(data_dir).glob(pattern)):
            for row in _read_file(str(path)):
                key = (rep, row["CFTC_Contract_Market_Code"])
                day = row["_date"]
                a = assets.setdefault(key, {
                    "name": row["Market_and_Exchange_Names"], "code": key[1],
                    "report": rep, "symbol": symbol_by_key.get(key),
                    "first_date": day, "last_date": day})
                if day >= a["last_date"]:
                    a["last_date"] = day
                    a["name"] = row["Market_and_Exchange_Names"]  # latest name
                a["first_date"] = min(a["first_date"], day)
    return sorted(assets.values(), key=lambda a: (a["report"], a["name"]))


# ---------------------------------------------------------------- lookup

def _split_pair(pair):
    """'EURUSD' / 'EUR/USD' / 'XAUUSD' -> two symbols; 'GOLD' -> one."""
    text = pair.upper().strip()
    clean = text.replace("/", "").replace("_", "").replace("-", "")
    single = ALIASES.get(clean, clean)
    if single in SYMBOLS:
        return [single]
    for i in range(2, len(clean) - 1):
        base = ALIASES.get(clean[:i], clean[:i])
        quote = ALIASES.get(clean[i:], clean[i:])
        if base in SYMBOLS and quote in SYMBOLS:
            return [base, quote]
    return [text]  # treat as a CFTC code or market name


def _resolve(asset, data_dir, year):
    """Return (report, code) for a symbol, CFTC code or part of a market name."""
    if asset in SYMBOLS:
        return SYMBOLS[asset]
    found = [a for y in (year, year - 1) for a in get_assets(data_dir, y)]
    matches = {(a["report"], a["code"]): a["name"] for a in found
               if a["code"].upper() == asset}
    if not matches:
        matches = {(a["report"], a["code"]): a["name"] for a in found
                   if asset in a["name"].upper()}
    if not matches:
        raise ValueError(f"Unknown asset: {asset!r}")
    if len(matches) > 1:
        options = "; ".join(f"{name} [{code}]" for (_, code), name in matches.items())
        raise ValueError(f"{asset!r} is ambiguous, use a code. Matches: {options}")
    return next(iter(matches))


def _latest_row(data_dir, report, code, cutoff):
    # The previous year is needed for dates in early January.
    for year in (cutoff.year, cutoff.year - 1):
        rows = [r for r in _rows(data_dir, report, year)
                if r["CFTC_Contract_Market_Code"] == code and r["_date"] <= cutoff]
        if rows:
            return max(rows, key=lambda r: r["_date"])
    return None


def get_cot_data(on_date, pair, data_dir=".", as_published=False):
    """Most recent COT data for a pair on a given date.

    on_date      : 'YYYY-MM-DD', date or datetime
    pair         : 'EURUSD', 'XAUUSD', 'GOLD', a CFTC code or a market name
    as_published : if True, only use reports already released by on_date
                   (data is as of Tuesday, normally released Friday).
                   Use this for backtests to avoid look-ahead bias.

    Returns {"pair", "requested_date", "legs": {symbol: {...} or None}}.
    A leg is None when the files hold no data for it.
    """
    on_date = _to_date(on_date)
    cutoff = on_date - timedelta(days=3) if as_published else on_date
    legs = {}
    for asset in _split_pair(pair):
        report, code = _resolve(asset, data_dir, on_date.year)
        row = _latest_row(data_dir, report, code, cutoff)
        legs[asset] = None if row is None else {
            "report": report,
            "report_date": row["_date"],
            "data": {k: v for k, v in row.items() if k != "_date"},
        }
    return {"pair": pair.upper(), "requested_date": on_date, "legs": legs}


# ---------------------------------------------------------------- filtering

def _int(data, column):
    """Integer value of a column; None if blank or '.' (CFTC's missing marker)."""
    value = data.get(column, "").replace(",", "").strip()
    return None if value in ("", ".") else int(float(value))


def _pct(part, whole):
    return None if part is None or not whole else round(100 * part / whole, 2)


def _summarise(leg, group):
    report, data = leg["report"], leg["data"]
    group = group or DEFAULT_GROUP[report]
    if group not in GROUPS[report]:
        raise ValueError(f"Group {group!r} is not in the {report} report. "
                         f"Choose from: {', '.join(GROUPS[report])}")
    position, change = GROUPS[report][group]

    long_ = _int(data, f"{position}_Long_All")
    short = _int(data, f"{position}_Short_All")
    if long_ is None or short is None:
        raise KeyError(f"Missing position columns for {position}")
    d_long = _int(data, f"{change}_Long_All")
    d_short = _int(data, f"{change}_Short_All")
    oi = _int(data, "Open_Interest_All")
    d_oi = _int(data, "Change_in_Open_Interest_All")

    net = long_ - short
    long_pct = _pct(long_, long_ + short)
    d_net = net_change_pct = long_pct_change = None
    if d_long is not None and d_short is not None:
        d_net = d_long - d_short
        prev_long, prev_short = long_ - d_long, short - d_short
        net_change_pct = _pct(d_net, abs(prev_long - prev_short))
        prev_long_pct = _pct(prev_long, prev_long + prev_short)
        if long_pct is not None and prev_long_pct is not None:
            long_pct_change = round(long_pct - prev_long_pct, 2)

    return {
        "market": data["Market_and_Exchange_Names"],
        "report_date": leg["report_date"],
        "group": group,
        "long": long_,
        "short": short,
        "long_change": d_long,
        "short_change": d_short,
        "long_pct": long_pct,
        "short_pct": _pct(short, long_ + short),
        "long_pct_change": long_pct_change,   # percentage points
        "net_position": net,
        "net_change": d_net,                  # contracts
        "net_change_pct": net_change_pct,     # % of previous week's |net|
        "open_interest": oi,
        "open_interest_change": d_oi,
        "open_interest_change_pct": _pct(d_oi, oi - d_oi) if d_oi is not None else None,
    }


def filter_cot_data(cot, group=None):
    """Reduce get_cot_data() output to the key positioning figures.

    group : default is managed_money (commodities) / leveraged_funds (financials).
            See GROUPS for the other choices.
    """
    return {
        "pair": cot["pair"],
        "requested_date": cot["requested_date"],
        "legs": {symbol: None if leg is None else _summarise(leg, group)
                 for symbol, leg in cot["legs"].items()},
    }


if __name__ == "__main__":
    import argparse
    from pprint import pprint

    parser = argparse.ArgumentParser(description="Query CFTC COT files")
    parser.add_argument("date", nargs="?", help="YYYY-MM-DD")
    parser.add_argument("pair", nargs="?", help="e.g. EURUSD, XAUUSD, WHEAT")
    parser.add_argument("--dir", default=".", help="folder holding the txt files")
    parser.add_argument("--group", help="trader group, e.g. asset_manager")
    parser.add_argument("--as-published", action="store_true")
    parser.add_argument("--assets", action="store_true", help="list assets and exit")
    args = parser.parse_args()

    if args.assets:
        for a in get_assets(args.dir):
            print(f"{a['report']:<7}{a['code']:<8}{a['symbol'] or '':<10}{a['name']}")
    elif args.date and args.pair:
        raw = get_cot_data(args.date, args.pair, args.dir, args.as_published)
        pprint(filter_cot_data(raw, args.group), sort_dicts=False)
    else:
        parser.error("give a date and a pair, or use --assets")