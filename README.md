# FX_fundamentals: fundamental analysis bot

A Python data layer that returns a fundamental-analysis score for a currency, metal, index or pair (`USD`, `NZD`, `XAUUSD`, `EUR/USD`, `US500`, ...). A single call returns one JSON document, ready for a future HTML dashboard.

```
py fundamentals.py XAUUSD
```

Each asset gets three kinds of evidence, which are combined into one bias (`bullish`, `bearish` or `neutral`):

| Section | Source | What it measures |
|---|---|---|
| **Economic** | ForexFactory calendar (scraped) | Latest actual vs forecast for growth, inflation, rates and jobs indicators |
| **Institutional activity** | CFTC Commitments of Traders (COT) | Net positioning and last-week change of large speculators |
| **Sentiment** | COT small traders + AAII survey | Contrarian read of retail positioning and US stock sentiment |

Institutional activity is added to the economic score, which gives the **macroeconomic score**. Sentiment is added on top to give the **total score**.

## Project layout

```
edge_finder/
├── fundamentals.py          # entry point: get_fundamentals(), CLI
├── live_data.py             # refresh calendar / COT / AAII, retry and cooldown logic
├── settings.py              # all folder paths, --doctor path check
├── forex_factory_cache.csv  # calendar cache (generated)
├── refresh_state.json       # last-attempt timestamps (generated)
├── macro_economic/          # MES_macroeconomic_score.py, MES_data.py, MES_indicators.py
├── forexfactory_scraper/    # scraper package, run as `py -m forexfactory_scraper.src.forexfactory.main`
├── cot-reporter/            # cot.py and data/ (stage/ holds the yearly CFTC .txt files)
└── aaii/                    # aaii_csv.py, aaii_xls_csv.py, download_aaii.py, aaii.csv
```

Folder names are set in `settings.py`. Change them there, not in the other files.

## Setup

```
python -m venv .venv
.venv\Scripts\activate
pip install pandas xlrd beautifulsoup4
# plus whatever forexfactory_scraper itself requires
py fundamentals.py X --doctor      # lists every expected folder and file as OK or MISSING
```

## Usage

```
py fundamentals.py NZD                          # one currency, as of today
py fundamentals.py XAUUSD --date 2026-12-11     # as of a past date
py fundamentals.py EUR/USD --out eurusd.json    # write to a file
py fundamentals.py USD --no-refresh             # use cached data only
py fundamentals.py USD -v                       # progress log on stderr
py fundamentals.py USD --debug                  # full tracebacks and paths in the JSON
```

```python
from fundamentals import get_fundamentals
data = get_fundamentals("NZD", as_of="2026-12-14", refresh=True, lookback=180, debug=False)
```

Progress output goes to stderr, so stdout is always clean JSON.

## Output

```jsonc
{
  "symbol": "XAUUSD", "as_of": "2026-12-14",
  "total_score": 2, "bias": "bullish",
  "macroeconomic": {"score": 2, "direction": "bullish", "economic_score": 0, "institutional_score": 2},
  "sentiment": {"score": 0, "direction": "neutral"},
  "legs": {                       // one entry per asset in the symbol (XAU, USD)
    "XAU": {"economic": {...}, "institutional": {...}, "sentiment": {...}}
  },
  "warnings": ["[step] Error: message | raised at file.py:42 in function() | call chain: ..."]
}
```

Anything that could not be fetched or scored appears in `warnings` and counts as 0. `warnings` never replaces an error: if data is missing, the score is computed from what exists.

## Scoring rules

Each indicator is +1 (bullish), -1 (bearish) or 0 (neutral).

- **Economic:** `get_macroeconomic_score()` compares each indicator's latest actual with its forecast (or previous value if there is no forecast), with the sign flipped for indicators where lower is better (such as unemployment). Currencies use fallback event names (for example `CPI q/q` for NZD) when the main patterns find nothing. US-only indicators are marked "not published" for other currencies.
- **Institutional:** COT leveraged funds for currencies, indices and crypto, and managed money for commodities. `COT Net Positioning` is bullish if net long. `COT Latest Change` is bullish if net positioning rose last week.
- **Sentiment:** small (non-reportable) COT traders are faded, meaning the signal is the opposite of theirs. It triggers only at 60% or more long (bearish) or short (bullish). The AAII survey is a contrarian signal, bearish when bulls are above the historical average plus one standard deviation and bullish below average minus one. It is scored for US indices only (`US500`, `NAS100`, `US30`, `US2000`) and shown as context elsewhere.
- **Pairs:** base score minus quote score, for each section. Sentiment is clamped to -1, 0 or +1.
- **Metals:** gold and other metals have no calendar, so their economic score is the inverse of USD's. For `XAUUSD` the USD economic score is not subtracted again.
- **Staleness:** a COT report older than 21 days, or an AAII survey older than 14 days, is not scored and produces a warning.

## Data sources and refresh logic

All refresh functions live in `live_data.py`. They never raise on network failures: they add a warning and use cached data. Each is limited by a cooldown stored in `refresh_state.json`, so repeated calls do not hammer the sources.

| Function | Source | Behaviour |
|---|---|---|
| `refresh_calendar(as_of)` | ForexFactory via the scraper | Only when `as_of` is within 7 days of today. Always re-scrapes the last 7 days, replaces those days in the cache, at most every 30 minutes. |
| `refresh_cot(as_of)` | `https://www.cftc.gov/files/dea/history/{fut_fin_txt\|fut_disagg_txt}_{year}.zip` | `expected_cot_date()` works out which Tuesday report should be out (CFTC publishes Fridays 15:30 US Eastern). A yearly file is downloaded only if it lacks that report. The previous year is also checked, so a year-end report is not left missing. |
| `refresh_aaii(as_of)` | `https://www.aaii.com/files/surveys/sentiment.xls` | Downloaded only if the CSV lacks the latest Thursday survey, then converted to `aaii.csv`. |

`run_scraper()` enforces its timeout even when the scraper prints nothing.

## Main APIs

- `fundamentals.get_fundamentals(symbol, as_of=None, refresh=True, lookback=180, debug=False)` returns the dict shown above.
- `macro_economic.MES_macroeconomic_score.get_macroeconomic_score(symbols, date, lookback_days=180, csv_path=..., scraper_cwd=None)` returns per-indicator readings, category scores and `macroeconomic_score`.
- `cot.get_cot_data(on_date, pair, data_dir, as_published=False)` returns raw COT rows; `cot.filter_cot_data(raw, group=None)` reduces them to positioning figures. Use `as_published=True` for backtests to avoid look-ahead. Trader groups are listed in `cot.GROUPS`, symbols in `cot.SYMBOLS`, and `cot.get_assets()` lists what the files contain.
- `aaii_csv.get_aaii(as_of, csv_path)` returns the newest AAII row on or before the date.
- `live_data.describe(step, exc)` formats a caught error with its file, line and call chain.

## Troubleshooting

1. Run `py fundamentals.py X --doctor` and fix anything marked `MISSING`.
2. Read the `warnings`. Each one names the step, the file and line where it failed and the paths used.
3. Run with `--debug` for full tracebacks.


## Known limits

- The 2-year yield indicator is usually unavailable.
- US indices are often net short by leveraged funds for hedging, which can bias the institutional read bearish.
- ForexFactory event names change. If an indicator comes back missing, add the exact event name to `FALLBACKS` in `fundamentals.py`.
- `cot-reporter/main.py`, `geturls.py`, `extract.py`, `archive.py` and `writemaster.py` are an older COT pipeline. `archive.py` moves files out of `data/stage`, so do not run it alongside the current code.

## Roadmap

- Fix the 2-year yield indicator.
- Build a pipeline for pulling historical and real-time broker sentiment data.
- Create an ML model to map the indicator weights indvidualy for each asset.
- Add framework to connect the asset scorecard API to CPP so we can use it on MQL5.
- Build an interactive HTML dashboard on top of the JSON output + plot 1st and 2nd derivatives of the data. Basically migrate the entire    project away from using cmd to an actual UI.
