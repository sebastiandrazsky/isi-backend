#!/usr/bin/env python3
"""ISI v0.1: ingest gate for the manually downloaded SIPRI Trade Register CSV.

Checks that the file exists and has the expected structure. It does not
download or modify data.

Expected raw file:
  data/raw/sipri/sipri_trade_register_2019_2024.csv

Download from https://armstransfers.sipri.org/ (Trade Register):
  Recipients: each EU-27 country, selected individually
  Suppliers: all
  Armament category: all
  Year range: 2019-2024 (deliveries)
  Export to CSV
"""

import csv
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_FILE = PROJECT_ROOT / "data" / "raw" / "sipri" / "sipri_trade_register_2019_2024.csv"

# Column names vary slightly between SIPRI export versions, so required
# fields are matched as lowercase substrings. The patterns fit the 2024 export.
REQUIRED_FIELDS_PATTERNS = [
    "recipient",
    "supplier",
    "description",
    "number delivered",
    "tiv per unit",
    "year(s) of deliver",
]


def main():
    print(f"Checking: {RAW_FILE}")

    if not RAW_FILE.exists():
        print(f"FATAL: raw file not found: {RAW_FILE}", file=sys.stderr)
        print()
        print("To obtain this file:", file=sys.stderr)
        print("  1. Go to https://armstransfers.sipri.org/", file=sys.stderr)
        print("  2. Select 'Trade Register'", file=sys.stderr)
        print("  3. Recipients: all EU-27 countries", file=sys.stderr)
        print("  4. Suppliers: all", file=sys.stderr)
        print("  5. Armament category: all", file=sys.stderr)
        print("  6. Year range: 2019–2024", file=sys.stderr)
        print("  7. Export to CSV", file=sys.stderr)
        print(f"  8. Save as: {RAW_FILE}", file=sys.stderr)
        sys.exit(1)

    # The export is Latin-1, not UTF-8; names such as Wärtsilä and Göteborg
    # fail to decode as UTF-8.
    with open(RAW_FILE, "r", encoding="latin-1", newline="") as f:
        reader = csv.reader(f)
        # The 2024 export has 11 metadata lines before the header.
        for _ in range(11):
            next(reader)
        header = next(reader)
        header_lower = [h.strip().lower() for h in header]

        row_count = 0
        for _ in reader:
            row_count += 1

    print(f"  Header columns ({len(header)}): {header}")
    print(f"  Data rows: {row_count}")

    missing = []
    for pattern in REQUIRED_FIELDS_PATTERNS:
        found = any(pattern in h for h in header_lower)
        if not found:
            missing.append(pattern)

    if missing:
        print(f"FATAL: missing required field patterns: {missing}", file=sys.stderr)
        print(f"  Found headers: {header}", file=sys.stderr)
        sys.exit(1)

    print(f"  All required field patterns found.")

    if row_count == 0:
        print("FATAL: file contains zero data rows.", file=sys.stderr)
        sys.exit(1)

    print()
    print(f"Ingestion gate: PASS")
    print(f"  File: {RAW_FILE}")
    print(f"  Columns: {len(header)}")
    print(f"  Rows: {row_count}")


if __name__ == "__main__":
    main()
