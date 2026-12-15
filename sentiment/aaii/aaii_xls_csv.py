"""
Convert the AAII sentiment .xls file to a clean CSV.

Source sheet "SENTIMENT" layout:
    rows 1-3  -> mailing address + 3-row column header groups
    row 4     -> final header row ("Date | Bullish | ... | Close")
    row 5     -> blank
    row 6+    -> data

Usage:
    python sentiment_xls_to_csv.py sentiment.xls sentiment.csv
"""
import os
import sys
import pandas as pd

SHEET = "SENTIMENT"

# Clean names for the 13 real columns (A..M).
# Columns N..P in the sheet are empty and are dropped.
COLUMNS = [
    "Date",
    "Bullish",
    "Neutral",
    "Bearish",
    "Total",
    "Bullish_8wk_MovAvg",
    "BullBear_Spread",
    "Bullish_Avg",
    "Bullish_Avg_Plus_Std",
    "Bullish_Avg_Minus_Std",
    "SP500_Weekly_High",
    "SP500_Weekly_Low",
    "SP500_Weekly_Close",
]


def _read_sheet(path, sheet):
    """Read .xls / .xlsx, tolerating a wrong extension or fake-xls-as-CSV."""
    for engine in (None, "xlrd", "openpyxl", "calamine"):
        try:
            return pd.read_excel(path, sheet_name=sheet, header=None, engine=engine)
        except Exception:
            continue
    # last resort: try every sheet in the workbook
    xls = pd.ExcelFile(path)
    return pd.read_excel(xls, sheet_name=xls.sheet_names[0], header=None)


def convert(src, dst=None):
    dst = dst or os.path.splitext(src)[0] + ".csv"
    raw = _read_sheet(src, SHEET)

    # Locate the final header row: the first row with "Date" in column A.
    header_end = next(
        (i for i in range(min(20, len(raw)))
         if str(raw.iat[i, 0]).strip().lower() == "date"),
        3,
    )

    # Data starts on the next row; blank spacer rows get dropped below.
    data = raw.iloc[header_end + 1:].reset_index(drop=True)

    # Keep only A..M; drop N..P (they're empty).
    n = min(len(COLUMNS), data.shape[1])
    data = data.iloc[:, :n].copy()
    data.columns = COLUMNS[:n]

    # Remove blank rows and rows that have no date.
    data = data.dropna(how="all")
    data = data[data["Date"].notna()].reset_index(drop=True)

    # Normalize dates to YYYY-MM-DD (handles both string and Excel dates).
    data["Date"] = pd.to_datetime(data["Date"], errors="coerce")
    data = data[data["Date"].notna()].reset_index(drop=True)
    data["Date"] = data["Date"].dt.strftime("%Y-%m-%d")

    # Optional: drop the truncated final row (needs the S&P close to be usable).
    # data = data[data["SP500_Weekly_Close"].notna()].reset_index(drop=True)

    data.to_csv(dst, index=False)
    print(f"Wrote {dst}  ({len(data)} rows × {len(data.columns)} cols)")
    print("Columns:", ", ".join(data.columns))
    return dst


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: python sentiment_xls_to_csv.py sentiment.xls [out.csv]")
    convert(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)