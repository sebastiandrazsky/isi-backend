"""SIPRI Arms Transfers ingestion for the defense axis.

Source: data/raw/sipri/trade-register.csv, the global SIPRI Trade Register
export (all suppliers and recipients, generated 22 Mar 2026, deliveries
2020-2025). The older sipri_trade_register_2019_2024.csv (EU-27 recipients
only, 16-column schema) is deprecated.

The export has 11 preamble lines before the CSV header. Columns used:
    Supplier             partner (arms exporter)
    Recipient            reporter (arms importer)
    Delivery year        one year per row
    TIV delivery values  realized TIV for the delivery, used as the value
    Designation          kept as product_desc
    Armament category    kept as sub_category

Rows are dropped when either party does not resolve to a state through
SIPRI_TO_ISO2, on self-trade, when TIV is zero or unparseable, or when the
delivery year is outside SIPRI_YEAR_RANGE (2020-2025). The last year may be
partial because SIPRI updates the register continuously.

data/meta/sipri_manifest.json holds the file hash, checked on every run.
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
from pathlib import Path

from pipeline.config import (
    RAW_DIR,
    META_DIR,
    SIPRI_YEAR_RANGE,
    SIPRI_TO_ISO2,
)
from pipeline.schema import BilateralRecord, BilateralDataset
from pipeline.normalize import normalize_records, NormalizationAudit
from pipeline.status import IngestionStatus

logger = logging.getLogger("pipeline.ingest.sipri")

SIPRI_PREAMBLE_LINES = 11

# Backward-compat alias used by some tests
SIPRI_METADATA_LINES = SIPRI_PREAMBLE_LINES

# Global register covering all countries.
SIPRI_CANONICAL_FILE = "trade-register.csv"

# Old EU-only file, kept so ingest_sipri can warn if it is passed in.
_SIPRI_DEPRECATED_FILE = "sipri_trade_register_2019_2024.csv"

SIPRI_MANIFEST_PATH = META_DIR / "sipri_manifest.json"

# Header names in the global register; older names are matched as aliases.
SIPRI_REQUIRED_COLUMNS: tuple[str, ...] = (
    "Supplier",
    "Recipient",
    "Delivery year",
    "TIV delivery values",
)

# The last year in the range may be incomplete. SIPRI updates the register
# continuously, so 2025 rows may not be full-year totals.
SIPRI_LATEST_YEAR_PARTIAL: bool = True


def _verify_manifest(raw_path: Path) -> dict | None:
    """Check raw_path's SHA-256 against the manifest.

    Returns the manifest entry for the file, or None if there is no manifest
    or no entry. A hash mismatch logs a warning but does not block ingestion.
    """
    if not SIPRI_MANIFEST_PATH.is_file():
        logger.debug("No SIPRI manifest at %s — skipping verification", SIPRI_MANIFEST_PATH)
        return None

    try:
        with open(SIPRI_MANIFEST_PATH, "r", encoding="utf-8") as f:
            manifest = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        logger.warning("Cannot read SIPRI manifest: %s", e)
        return None

    filename = raw_path.name
    for entry in manifest.get("files", []):
        if entry.get("filename") == filename:
            expected_hash = entry.get("sha256", "")
            if expected_hash and raw_path.is_file():
                actual_hash = hashlib.sha256(raw_path.read_bytes()).hexdigest()
                if actual_hash != expected_hash:
                    logger.warning(
                        "SIPRI manifest hash mismatch for %s: "
                        "expected=%s actual=%s — file may have been modified",
                        filename, expected_hash[:16], actual_hash[:16],
                    )
                else:
                    logger.info("SIPRI manifest verified: %s hash OK", filename)
            return entry

    logger.debug("File %s not found in SIPRI manifest", filename)
    return None


def _parse_tiv(val: str) -> float:
    """Parse a SIPRI TIV value.

    Strips "?" markers. Empty or unparseable values give 0.0.
    """
    val = val.strip().replace("?", "").strip()
    if not val:
        return 0.0
    try:
        return float(val)
    except (ValueError, TypeError):
        return 0.0


def _parse_delivery_year(val: str) -> int | None:
    """Parse one delivery year.

    Returns None if unparseable or outside 1990-2030.
    """
    val = val.strip().replace("?", "").strip()
    try:
        y = int(val)
        if 1990 <= y <= 2030:
            return y
    except (ValueError, TypeError):
        pass
    return None


def _parse_delivery_years(year_str: str) -> list[int]:
    """Parse one delivery year or a semicolon- or comma-separated list.

    The global register has one year per row. The list form is for the old
    format and synthetic test CSVs.
    """
    years = []
    for part in year_str.replace(",", ";").split(";"):
        y = _parse_delivery_year(part)
        if y is not None:
            years.append(y)
    return years


def _resolve_sipri_country(name: str) -> str | None:
    """Resolve a SIPRI country name to an ISO-2 code.

    Returns None for unknown, aggregate, multinational or non-state entries.
    Codes starting with "__" are sentinels:
        __UNKNOWN__        unresolvable entity
        __NONSTATE__       armed non-state actor or sub-national faction
        __MULTINATIONAL__  intergovernmental organization (NATO, AU, UN)

    All are dropped from the ISI; the caller counts each category for the audit.
    """
    name = name.strip()
    if not name:
        return None

    if name in SIPRI_TO_ISO2:
        code = SIPRI_TO_ISO2[name]
        if code.startswith("__"):
            return None  # aggregate / unknown / non-state / multinational
        return code

    name_lower = name.lower()
    for sipri_name, code in SIPRI_TO_ISO2.items():
        if sipri_name.lower() == name_lower:
            if code.startswith("__"):
                return None
            return code

    return None


def _classify_sipri_entity(name: str) -> str:
    """Classify a SIPRI entity name into a category for audit tracking.

    Returns one of:
        "STATE"          resolved to a sovereign ISO-2 code
        "MULTINATIONAL"  intergovernmental organization (NATO, AU, UN)
        "NONSTATE"       armed non-state actor or sub-national faction
        "UNKNOWN"        explicit __UNKNOWN__ sentinel
        "UNMAPPED"       not in SIPRI_TO_ISO2
    """
    name = name.strip()
    if not name:
        return "UNMAPPED"

    if name in SIPRI_TO_ISO2:
        code = SIPRI_TO_ISO2[name]
        if code == "__MULTINATIONAL__":
            return "MULTINATIONAL"
        if code == "__NONSTATE__":
            return "NONSTATE"
        if code == "__UNKNOWN__":
            return "UNKNOWN"
        return "STATE"

    name_lower = name.lower()
    for sipri_name, code in SIPRI_TO_ISO2.items():
        if sipri_name.lower() == name_lower:
            if code == "__MULTINATIONAL__":
                return "MULTINATIONAL"
            if code == "__NONSTATE__":
                return "NONSTATE"
            if code == "__UNKNOWN__":
                return "UNKNOWN"
            return "STATE"

    return "UNMAPPED"


def ingest_sipri(
    reporter_iso2: str,
    raw_path: Path | None = None,
    year_range: tuple[int, int] | None = None,
) -> tuple[BilateralDataset | None, dict]:
    """Ingest SIPRI Trade Register data for a single ISI reporter.

    The global register covers all countries, so any reporter that appears
    as a Recipient produces results.

    Args:
        reporter_iso2: ISO-2 code of the ISI reporter (Recipient / arms importer).
        raw_path: Override path to raw SIPRI CSV. If None, uses canonical file.
        year_range: (min_year, max_year) inclusive filter for delivery years.

    Returns:
        (BilateralDataset or None, stats_dict)
    """
    user_supplied_path = raw_path is not None
    if raw_path is None:
        raw_path = RAW_DIR / "sipri" / SIPRI_CANONICAL_FILE
    if year_range is None:
        year_range = SIPRI_YEAR_RANGE

    stats: dict = {
        "source": "sipri",
        "reporter": reporter_iso2,
        "raw_file": str(raw_path),
        "year_range": list(year_range),
        "canonical_file": SIPRI_CANONICAL_FILE,
        "latest_year_partial": SIPRI_LATEST_YEAR_PARTIAL,
        "rows_read": 0,
        "rows_unmapped_recipient": 0,
        "rows_unmapped_supplier": 0,
        "rows_nonstate_recipient": 0,
        "rows_nonstate_supplier": 0,
        "rows_multinational_recipient": 0,
        "rows_multinational_supplier": 0,
        "rows_unknown_recipient": 0,
        "rows_unknown_supplier": 0,
        "rows_reporter_mismatch": 0,
        "rows_zero_tiv": 0,
        "rows_no_delivery_year": 0,
        "rows_year_out_of_range": 0,
        "rows_self_trade": 0,
        "raw_records_extracted": 0,
        "final_records": 0,
        "entity_classification": {
            "recipients_state": 0,
            "recipients_multinational": 0,
            "recipients_nonstate": 0,
            "recipients_unknown": 0,
            "recipients_unmapped": 0,
            "suppliers_state": 0,
            "suppliers_multinational": 0,
            "suppliers_nonstate": 0,
            "suppliers_unknown": 0,
            "suppliers_unmapped": 0,
        },
        "status": IngestionStatus.PENDING,
    }

    if user_supplied_path and raw_path.name == _SIPRI_DEPRECATED_FILE:
        logger.warning(
            "SIPRI: using DEPRECATED file '%s' — switch to '%s'",
            _SIPRI_DEPRECATED_FILE, SIPRI_CANONICAL_FILE,
        )

    if not raw_path.is_file():
        stats["status"] = IngestionStatus.FILE_NOT_FOUND
        logger.error("SIPRI raw file not found: %s", raw_path)
        return None, stats

    manifest_entry = _verify_manifest(raw_path)
    if manifest_entry:
        stats["manifest_verified"] = True
        stats["manifest_sha256"] = manifest_entry.get("sha256", "")[:16]
    else:
        stats["manifest_verified"] = False

    logger.info("Ingesting SIPRI for %s from %s, years=%s",
                reporter_iso2, raw_path.name, year_range)

    raw_records: list[BilateralRecord] = []

    # The global register is UTF-8; older exports may need Latin-1.
    encoding = "utf-8"
    try:
        raw_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        encoding = "latin-1"

    with open(raw_path, "r", encoding=encoding, newline="") as f:
        reader = csv.reader(f)

        for _ in range(SIPRI_PREAMBLE_LINES):
            try:
                next(reader)
            except StopIteration:
                stats["status"] = IngestionStatus.MALFORMED_FILE
                logger.error("SIPRI file has fewer than %d preamble lines",
                             SIPRI_PREAMBLE_LINES)
                return None, stats

        try:
            header = next(reader)
        except StopIteration:
            stats["status"] = IngestionStatus.MALFORMED_FILE
            logger.error("SIPRI file has no column header after preamble")
            return None, stats

        header_stripped = [h.strip() for h in header]
        header_map: dict[str, int] = {h: i for i, h in enumerate(header_stripped)}

        # Accept the global register's exact headers and the older names
        # used by the EU-only file and synthetic test CSVs.
        _COL_ALIASES: dict[str, list[str]] = {
            "Supplier": ["supplier"],
            "Recipient": ["recipient"],
            "Delivery year": ["year(s) of delivery", "year(s) of deliver",
                              "delivery year"],
            "TIV delivery values": ["tiv delivery values",
                                    "sipri tiv of delivered weapons",
                                    "tiv of delivered"],
        }

        def _find_col(canonical: str) -> int | None:
            """Find column index by canonical name or known aliases."""
            if canonical in header_map:
                return header_map[canonical]
            # Try aliases (case-insensitive substring against headers)
            aliases = _COL_ALIASES.get(canonical, [canonical.lower()])
            headers_lower = [h.lower() for h in header_stripped]
            for alias in aliases:
                for i, hl in enumerate(headers_lower):
                    if alias in hl:
                        return i
            return None

        resolved: dict[str, int | None] = {
            col: _find_col(col) for col in SIPRI_REQUIRED_COLUMNS
        }
        still_missing = [col for col, idx in resolved.items() if idx is None]

        if still_missing:
            stats["status"] = IngestionStatus.MALFORMED_FILE
            logger.error(
                "SIPRI: missing required columns %s. Found: %s",
                still_missing, header_stripped,
            )
            return None, stats

        idx_recipient = resolved["Recipient"]
        idx_supplier = resolved["Supplier"]
        idx_tiv = resolved["TIV delivery values"]
        idx_delivery_year = resolved["Delivery year"]

        idx_designation = header_map.get("Designation")
        if idx_designation is None:
            # Old schema: "Weapon designation"
            for h, i in header_map.items():
                if "designation" in h.lower():
                    idx_designation = i
                    break
        idx_description = header_map.get("Description")
        if idx_description is None:
            for h, i in header_map.items():
                if "description" in h.lower():
                    idx_description = i
                    break
        idx_category = header_map.get("Armament category")
        if idx_category is None:
            for h, i in header_map.items():
                if "category" in h.lower() or "description" in h.lower():
                    if i != idx_designation and i != idx_description:
                        idx_category = i
                        break

        for row in reader:
            stats["rows_read"] += 1

            min_len = max(idx_recipient, idx_supplier, idx_tiv)
            if idx_delivery_year is not None:
                min_len = max(min_len, idx_delivery_year)
            if len(row) <= min_len:
                continue

            # Recipient is the ISI reporter (arms importer).
            recipient_name = row[idx_recipient].strip()
            recipient_class = _classify_sipri_entity(recipient_name)
            stats["entity_classification"][f"recipients_{recipient_class.lower()}"] += 1
            recipient_iso2 = _resolve_sipri_country(recipient_name)

            if recipient_iso2 is None:
                if recipient_class == "NONSTATE":
                    stats["rows_nonstate_recipient"] += 1
                elif recipient_class == "MULTINATIONAL":
                    stats["rows_multinational_recipient"] += 1
                elif recipient_class == "UNKNOWN":
                    stats["rows_unknown_recipient"] += 1
                else:
                    stats["rows_unmapped_recipient"] += 1
                continue

            if recipient_iso2 != reporter_iso2:
                stats["rows_reporter_mismatch"] += 1
                continue

            # Supplier is the ISI partner (arms exporter).
            supplier_name = row[idx_supplier].strip()
            supplier_class = _classify_sipri_entity(supplier_name)
            stats["entity_classification"][f"suppliers_{supplier_class.lower()}"] += 1
            supplier_iso2 = _resolve_sipri_country(supplier_name)

            if supplier_iso2 is None:
                if supplier_class == "NONSTATE":
                    stats["rows_nonstate_supplier"] += 1
                elif supplier_class == "MULTINATIONAL":
                    stats["rows_multinational_supplier"] += 1
                elif supplier_class == "UNKNOWN":
                    stats["rows_unknown_supplier"] += 1
                else:
                    stats["rows_unmapped_supplier"] += 1
                continue

            if recipient_iso2 == supplier_iso2:
                stats["rows_self_trade"] += 1
                continue

            if idx_delivery_year is not None:
                year_str = row[idx_delivery_year].strip()
            else:
                stats["rows_no_delivery_year"] += 1
                continue

            # The global register has one year per row.
            # Old-format files may have semicolon-separated years.
            delivery_years = _parse_delivery_years(year_str)

            if not delivery_years:
                stats["rows_no_delivery_year"] += 1
                continue

            relevant_years = [
                y for y in delivery_years
                if year_range[0] <= y <= year_range[1]
            ]

            if not relevant_years:
                stats["rows_year_out_of_range"] += 1
                continue

            tiv = _parse_tiv(row[idx_tiv])
            if tiv <= 0:
                stats["rows_zero_tiv"] += 1
                continue

            designation = ""
            if idx_designation is not None and len(row) > idx_designation:
                designation = row[idx_designation].strip()
            category = ""
            if idx_category is not None and len(row) > idx_category:
                category = row[idx_category].strip()

            # Old-format rows can span several years; split TIV evenly across them.
            tiv_per_year = tiv / len(relevant_years)

            for year in relevant_years:
                raw_records.append(BilateralRecord(
                    reporter=recipient_iso2,
                    partner=supplier_iso2,
                    value=round(tiv_per_year, 8),
                    year=year,
                    source="sipri",
                    axis="defense",
                    product_desc=designation[:100] if designation else None,
                    unit="TIV_MN",
                    sub_category=category[:80] if category else None,
                ))

    stats["raw_records_extracted"] = len(raw_records)

    if not raw_records:
        stats["status"] = IngestionStatus.NO_DATA
        logger.warning("SIPRI: no records for %s in years %s", reporter_iso2, year_range)
        return None, stats

    if SIPRI_LATEST_YEAR_PARTIAL:
        years_in_data = set(r.year for r in raw_records)
        max_year = max(years_in_data) if years_in_data else year_range[1]
        if max_year == year_range[1]:
            stats["partial_year"] = max_year
            stats["partial_year_note"] = (
                f"Year {max_year} may have incomplete deliveries "
                f"(SIPRI data is updated continuously). "
                f"Do not treat {max_year} totals as equivalent to prior years."
            )
            stats["partial_year_risk"] = True

    normalized, norm_audit = normalize_records(
        raw_records,
        source="sipri",
        axis="defense",
        reporter_filter=reporter_iso2,
    )

    dataset = BilateralDataset(
        reporter=reporter_iso2,
        axis="defense",
        source="sipri",
        year_range=year_range,
    )
    for rec in normalized:
        dataset.add_record(rec)

    dataset.compute_metadata()
    stats["final_records"] = len(dataset.records)
    stats["n_partners"] = dataset.n_partners
    stats["total_value"] = dataset.total_value
    stats["normalization"] = norm_audit.to_dict()
    stats["status"] = IngestionStatus.OK if dataset.records else IngestionStatus.NO_DATA

    logger.info(
        "SIPRI %s: %d records, %d partners, total=%.2f TIV mn",
        reporter_iso2, len(dataset.records), dataset.n_partners, dataset.total_value,
    )

    return dataset, stats
