#!/usr/bin/env python3
"""Parse the manually downloaded IMF CPIS 2024 Excel file into a flat CSV.

Input:  data/raw/finance/cpis_2024_raw.xlsx
Output: data/processed/finance/cpis_2024_flat.csv

Output columns, in order:
  dataset_id, reference_area, counterpart_area, indicator,
  instrument, frequency, period, value

Mapping rules:
  dataset_id       = "imf_cpis"
  reference_area   = issuer / debtor country code (ISO-2)
  counterpart_area = holder country code (ISO-2)
  indicator        = original IMF indicator code or string
  instrument       = "DEBT_SEC"
  frequency        = "A"
  period           = "2024"
  value            = numeric, non-negative

Country codes are kept as given. There is no aggregation, country
filtering, normalization or imputation. The script exits if a required
column cannot be identified unambiguously.
"""

import csv
import sys
from pathlib import Path

try:
    import openpyxl
except ImportError:
    print("FATAL: openpyxl is not installed. Run: pip install openpyxl", file=sys.stderr)
    sys.exit(1)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_FILE = PROJECT_ROOT / "data" / "raw" / "finance" / "cpis_2024_raw.xlsx"
OUT_DIR = PROJECT_ROOT / "data" / "processed" / "finance"
OUT_FILE = OUT_DIR / "cpis_2024_flat.csv"

# IMF CPIS exports use varying header names. Each required field lists the
# known variants, matched case-insensitively after stripping whitespace.

REFERENCE_AREA_VARIANTS = {
    "country code",
    "country",
    "counterpart country code",       # when sheet is "inward" perspective
    "economy code",
    "economy",
    "ref_area",
    "reference area",
    "reporting economy code",
    "reporting economy",
    "reporter code",
    "reporter",
    "issuer country code",
    "issuer",
    "debtor country code",
    "debtor",
    "destination country code",
    "destination economy code",
    "sector of counterpart area code",  # unlikely but defensive
}

COUNTERPART_AREA_VARIANTS = {
    "counterpart country code",
    "counterpart country",
    "counterpart area code",
    "counterpart area",
    "counterpart economy code",
    "counterpart economy",
    "holder country code",
    "holder country",
    "holder",
    "source country code",
    "source country",
    "source economy code",
    "source economy",
    "partner country code",
    "partner country",
    "partner",
    "investor country code",
    "investor country",
    "creditor country code",
    "creditor country",
}

INDICATOR_VARIANTS = {
    "indicator",
    "indicator code",
    "indicator name",
    "concept",
    "concept code",
    "measure",
    "measure code",
    "variable",
    "variable code",
    "series",
    "series code",
    "attribute",
    "type",
}

VALUE_VARIANTS = {
    "value",
    "obs_value",
    "observation value",
    "amount",
    "usd millions",
    "us dollars (millions)",
    "data value",
    "data",
    "position",
    "stock",
}

PERIOD_VARIANTS = {
    "time_period",
    "time period",
    "period",
    "year",
    "date",
    "time",
    "reference period",
    "observation date",
}

# The IMF bulk export sometimes has separate code and name columns for a
# country. When several headers match a field, find_column prefers the one
# containing "code" and exits if the match is still ambiguous.


def normalise(s):
    """Lowercase, strip whitespace and non-breaking spaces."""
    if s is None:
        return ""
    return str(s).strip().replace("\xa0", " ").lower()


def find_column(headers, variants, field_name):
    """Return the 0-based index of the column whose header is in `variants`.

    Exits if no header matches or the match is ambiguous.
    """
    matches = []
    for idx, h in enumerate(headers):
        hn = normalise(h)
        if hn in variants:
            matches.append((idx, h))

    if len(matches) == 0:
        print(f"FATAL: cannot identify column for '{field_name}'.", file=sys.stderr)
        print(f"  Scanned headers: {headers}", file=sys.stderr)
        print(f"  Expected one of: {sorted(variants)}", file=sys.stderr)
        sys.exit(1)

    if len(matches) == 1:
        idx, h = matches[0]
        print(f"  {field_name} -> column {idx} ('{h}')")
        return idx

    code_matches = [(idx, h) for idx, h in matches if "code" in normalise(h)]
    if len(code_matches) == 1:
        idx, h = code_matches[0]
        print(f"  {field_name} -> column {idx} ('{h}') [preferred 'code' variant]")
        return idx

    print(f"FATAL: ambiguous column match for '{field_name}'.", file=sys.stderr)
    print(f"  Candidates: {matches}", file=sys.stderr)
    sys.exit(1)


def main():
    if not RAW_FILE.exists():
        print(f"FATAL: raw file not found: {RAW_FILE}", file=sys.stderr)
        print("Run ingest_finance_cpis_manual.py first.", file=sys.stderr)
        sys.exit(1)

    try:
        wb = openpyxl.load_workbook(RAW_FILE, read_only=True, data_only=True)
    except Exception as exc:
        print(f"FATAL: cannot read file: {exc}", file=sys.stderr)
        sys.exit(1)

    # Only the first sheet is read; it is expected to hold the bilateral data.
    sheet = wb[wb.sheetnames[0]]
    print(f"Using sheet: '{wb.sheetnames[0]}'")

    rows_raw = []
    for row in sheet.iter_rows(values_only=True):
        rows_raw.append(list(row))
    wb.close()

    if len(rows_raw) < 2:
        print("FATAL: sheet has fewer than 2 rows (need header + data).", file=sys.stderr)
        sys.exit(1)

    # Some IMF exports put title or metadata rows above the header, so the
    # header is the first row with at least 3 non-empty string cells.
    header_idx = None
    for i, row in enumerate(rows_raw):
        non_empty_strings = sum(1 for c in row if isinstance(c, str) and c.strip())
        if non_empty_strings >= 3:
            header_idx = i
            break

    if header_idx is None:
        print("FATAL: cannot identify header row.", file=sys.stderr)
        sys.exit(1)

    headers = rows_raw[header_idx]
    print(f"Header row index: {header_idx}")
    print(f"Headers: {headers}")

    print("Column mapping:")
    col_ref = find_column(headers, REFERENCE_AREA_VARIANTS, "reference_area")
    col_cp = find_column(headers, COUNTERPART_AREA_VARIANTS, "counterpart_area")
    col_ind = find_column(headers, INDICATOR_VARIANTS, "indicator")
    col_val = find_column(headers, VALUE_VARIANTS, "value")

    # The period column is optional; rows default to "2024" without it.
    col_period = None
    for idx, h in enumerate(headers):
        if normalise(h) in PERIOD_VARIANTS:
            col_period = idx
            print(f"  period -> column {idx} ('{h}')")
            break
    if col_period is None:
        print("  period -> not found in headers; defaulting to '2024'")

    data_rows = rows_raw[header_idx + 1 :]
    parsed = []
    skipped_empty = 0
    skipped_negative = 0

    for row_num, row in enumerate(data_rows, start=header_idx + 2):
        while len(row) < len(headers):
            row.append(None)

        ref_area = row[col_ref]
        cp_area = row[col_cp]
        indicator = row[col_ind]
        raw_value = row[col_val]

        if col_period is not None:
            period_raw = row[col_period]
            period = str(period_raw).strip() if period_raw is not None else "2024"
        else:
            period = "2024"

        if ref_area is None or str(ref_area).strip() == "":
            skipped_empty += 1
            continue
        if cp_area is None or str(cp_area).strip() == "":
            skipped_empty += 1
            continue

        ref_area = str(ref_area).strip()
        cp_area = str(cp_area).strip()
        indicator = str(indicator).strip() if indicator is not None else ""

        if raw_value is None or str(raw_value).strip() == "":
            skipped_empty += 1
            continue

        try:
            value = float(raw_value)
        except (ValueError, TypeError):
            # Non-numeric value (e.g., "C" for confidential, "..." for missing)
            skipped_empty += 1
            continue

        if value < 0:
            skipped_negative += 1
            continue

        parsed.append({
            "dataset_id": "imf_cpis",
            "reference_area": ref_area,
            "counterpart_area": cp_area,
            "indicator": indicator,
            "instrument": "DEBT_SEC",
            "frequency": "A",
            "period": period,
            "value": value,
        })

    if len(parsed) == 0:
        print("FATAL: zero rows survived parsing.", file=sys.stderr)
        print(f"  Total data rows scanned: {len(data_rows)}", file=sys.stderr)
        print(f"  Skipped (empty/missing): {skipped_empty}", file=sys.stderr)
        print(f"  Skipped (negative): {skipped_negative}", file=sys.stderr)
        sys.exit(1)

    for rec in parsed:
        if rec["reference_area"] == "" or rec["counterpart_area"] == "":
            print("FATAL: empty country code in parsed output.", file=sys.stderr)
            sys.exit(1)

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    fieldnames = [
        "dataset_id",
        "reference_area",
        "counterpart_area",
        "indicator",
        "instrument",
        "frequency",
        "period",
        "value",
    ]

    with open(OUT_FILE, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(parsed)

    ref_areas = set(r["reference_area"] for r in parsed)
    cp_areas = set(r["counterpart_area"] for r in parsed)

    print()
    print(f"Wrote {len(parsed)} rows to {OUT_FILE}")
    print(f"  Unique reference_area codes: {len(ref_areas)}")
    print(f"  Unique counterpart_area codes: {len(cp_areas)}")
    print(f"  Skipped (empty/missing): {skipped_empty}")
    print(f"  Skipped (negative): {skipped_negative}")


if __name__ == "__main__":
    main()
