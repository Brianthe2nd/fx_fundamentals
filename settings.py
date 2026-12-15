"""Folder locations. Edit these if your layout differs."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent          # e.g. C:/Users/Brayo/Desktop/edge_finder

MACRO_DIR = ROOT / "macro_economic"             # MES_*.py
COT_DIR = ROOT / "cot_reporter"                 # cot.py
AAII_DIR = ROOT / "sentiment/aaii"                        # aaii_csv.py, aaii_xls_csv.py, download_aaii.py



def _find_scraper_parent():
    """Folder that CONTAINS the forexfactory_scraper package (needed for `py -m`)."""
    for base in (MACRO_DIR, ROOT):
        if (base / "forexfactory_scraper").is_dir():
            return base
    skip = {".venv", "venv", "node_modules", ".git", "__pycache__"}
    stack = [(ROOT, 0)]
    while stack:
        folder, depth = stack.pop()
        try:
            for child in folder.iterdir():
                if not child.is_dir() or child.name in skip:
                    continue
                if child.name == "forexfactory_scraper":
                    return folder
                if depth < 3:
                    stack.append((child, depth + 1))
        except OSError:
            pass
    return MACRO_DIR


SCRAPER_CWD = _find_scraper_parent()
CALENDAR_CSV = ROOT / "forex_factory_cache.csv"
COT_DATA = COT_DIR / "data" / "stage"
AAII_CSV = AAII_DIR / "aaii.csv"
STATE_FILE = ROOT / "refresh_state.json"


def add_paths():
    for folder in (ROOT, MACRO_DIR, COT_DIR, AAII_DIR):
        if str(folder) not in sys.path:
            sys.path.append(str(folder))


def doctor():
    """Print which folders/files exist, so path errors are obvious."""
    checks = [
        ("ROOT (this folder)", ROOT, True),
        ("MACRO_DIR  MES_*.py", MACRO_DIR / "MES_macroeconomic_score.py", False),
        ("MES_data.py", MACRO_DIR / "MES_data.py", False),
        ("MES_indicators.py", MACRO_DIR / "MES_indicators.py", False),
        ("SCRAPER_CWD (must contain forexfactory_scraper/)", SCRAPER_CWD / "forexfactory_scraper", True),
        ("scraper main.py", SCRAPER_CWD / "forexfactory_scraper/src/forexfactory/main.py", False),
        ("COT cot.py", COT_DIR / "cot.py", False),
        ("COT_DATA (stage folder)", COT_DATA, True),
        ("AAII folder", AAII_DIR, True),
        ("aaii_csv.py", AAII_DIR / "aaii_csv.py", False),
        ("aaii_xls_csv.py", AAII_DIR / "aaii_xls_csv.py", False),
        ("download_aaii.py", AAII_DIR / "download_aaii.py", False),
        ("AAII_CSV (data)", AAII_CSV, False),
        ("CALENDAR_CSV (data)", CALENDAR_CSV, False),
    ]
    for label, path, _ in checks:
        print(f"{'OK     ' if path.exists() else 'MISSING'}  {label:<50} {path}")