"""
MES_indicators.py
-----------------
Definitions of every indicator used in the macroeconomic score.

Each indicator has:
  * name      - label used in the output dictionary
  * patterns  - PRIORITY-ORDERED list of (include_regex, exclude_regex) used to
                find the matching ForexFactory event name (case-insensitive).
                The first pattern that finds any released event wins, so
                e.g. "ISM Manufacturing PMI" is preferred over a generic
                "Manufacturing PMI" for USD, while other currencies fall
                through to the generic pattern.
  * polarity  - +1: actual above forecast is bullish for the currency
                -1: actual above forecast is bearish (unemployment, claims)
  * source    - "forexfactory" or "yield" (2Y yield vs its SMA, external data)

Tweak the regexes here if a currency uses a different ForexFactory event name.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Indicator:
    name: str
    patterns: tuple = ()
    polarity: int = 1
    source: str = "forexfactory"
    sma_days: int = 21  # only used by source == "yield"
    # If actual == forecast (typical for rate decisions), judge direction by the change
    # versus the previous value instead: hike = bullish, cut = bearish, hold = neutral.
    tiebreak_previous: bool = False


def P(include, exclude=None):
    return (include, exclude)


_GDP_EXCLUDE = r"price|deflator|capita|expenditure|consumption|private|final sales|core"
_CPI_EXCLUDE = r"core|trimmed|median|common|services|tokyo|hicp"

CATEGORIES = {
    "Economic growth": (
        Indicator("GDP growth QOQ", (
            P(r"\bgdp\b.*\bq/q\b", _GDP_EXCLUDE),
        )),
        Indicator("Manufacturing PMI", (
            P(r"^ism manufacturing pmi"),
            P(r"manufacturing pmi"),
        )),
        Indicator("Services PMI", (
            P(r"^ism services pmi"),
            P(r"(services|non-manufacturing) pmi"),
        )),
        Indicator("Retail Sales MoM", (
            P(r"^retail sales m/m"),
            P(r"^core retail sales m/m"),
            P(r"^retail sales y/y"),          # e.g. JPY has only y/y
        )),
        Indicator("Consumer Confidence", (
            P(r"^cb consumer confidence"),
            P(r"consumer confidence"),
            P(r"consumer sentiment"),
            P(r"consumer climate"),
        )),
    ),
    "Inflation": (
        # Higher-than-expected inflation is treated as bullish (hawkish central bank).
        Indicator("CPI YOY", (
            P(r"\bcpi\b.*\by/y", _CPI_EXCLUDE),
            P(r"\bcore cpi\b.*\by/y", r"tokyo|trimmed|median|common|services"),
        )),
        Indicator("PPI YOY", (
            P(r"\bppi\b.*\by/y", r"core|input"),
            P(r"\bppi\b.*\bm/m", r"core|input"),   # FF lists US PPI as m/m
            P(r"\bcore ppi\b.*\b(y/y|m/m)"),
        )),
        Indicator("PCE YOY", (
            P(r"pce price index.*y/y", r"core"),
            P(r"core pce price index.*y/y"),
            P(r"pce price index.*m/m", r"core"),
            P(r"core pce price index.*m/m"),       # FF lists PCE as m/m only
        )),
        Indicator("2yr Yield (21d SMA)", source="yield", sma_days=21),
    ),
    "Interest Rates": (
        # Central-bank policy rate. FF event names differ per currency:
        # USD Federal Funds Rate, GBP Official Bank Rate, EUR Main Refinancing Rate,
        # JPY BOJ Policy Rate, CAD Overnight Rate, AUD Cash Rate,
        # NZD Official Cash Rate, CHF SNB Policy Rate.
        Indicator("Interest Rate", (
            P(r"^federal funds rate"),
            P(r"^official bank rate"),
            P(r"^main refinancing rate"),
            P(r"^boj policy rate"),
            P(r"^overnight rate"),
            P(r"^official cash rate"),
            P(r"^cash rate"),
            P(r"^snb policy rate"),
            P(r"(policy|interest|bank|funds|refinancing|overnight|cash) rate$",
              r"statement|minutes|speaks|votes?|expectations|unemployment|mortgage|forecast"),
        ), tiebreak_previous=True),
    ),
    "Jobs Market": (
        Indicator("Non Farm Payrolls", (
            P(r"^non-farm employment change", r"adp"),
            P(r"^employment change", r"adp|full-time|part-time"),
        )),
        Indicator("Unemployment Rate", (
            P(r"^unemployment rate"),
        ), polarity=-1),
        Indicator("Weekly Jobless Claims", (
            P(r"^unemployment claims"),
            P(r"jobless claims", r"continuing"),
        ), polarity=-1),
        Indicator("ADP Employment Change", (
            P(r"^adp non-farm employment change"),
            P(r"^adp weekly employment change"),
        )),
        Indicator("JOLTS Job Openings", (
            P(r"jolts job openings"),
        )),
    ),
}