"""
Download a remote .xls file into the current working directory.

Usage:
    python download_sentiment.py                 # uses default AAII URL
    python download_sentiment.py <url>           # custom URL
    python download_sentiment.py <url> out.xls   # custom URL + filename
"""
import os
import sys
import urllib.request

DEFAULT_URL = "https://www.aaii.com/files/surveys/sentiment.xls"
DEFAULT_NAME = "aaii.xls"

# Excel/OLE magic bytes: real .xls starts with D0 CF 11 E0.
OLE_MAGIC = b"\xd0\xcf\x11\xe0"
ZIP_MAGIC = b"PK\x03\x04"          # .xlsx (zipped) just in case


def download(url: str = DEFAULT_URL, filename: str = DEFAULT_NAME,
             out_dir: str = ".", timeout: int = 30) -> str:
    out_dir = os.path.abspath(out_dir)
    dest = os.path.join(out_dir, filename)

    req = urllib.request.Request(
        url,
        headers={
            # AAII blocks obvious bots; a normal UA avoids a 403.
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/122.0 Safari/537.36",
            "Accept": "*/*",
        },
    )

    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = resp.headers.get("Content-Type", "")
        data = resp.read()

    # Sanity check: make sure we didn't get an HTML error/login page.
    head = data[:4]
    if head not in (OLE_MAGIC, ZIP_MAGIC):
        raise RuntimeError(
            f"Downloaded content does not look like Excel "
            f"(Content-Type={ctype!r}, first bytes={data[:8]!r}). "
            f"Likely an HTML page — check the URL or add cookies."
        )

    with open(dest, "wb") as f:
        f.write(data)

    print(f"Saved {len(data):,} bytes -> {dest}")
    return dest


if __name__ == "__main__":
    url  = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL
    name = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_NAME
    download(url, name)