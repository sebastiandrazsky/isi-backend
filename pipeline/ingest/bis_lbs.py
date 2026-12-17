"""BIS Locational Banking Statistics ingestion for the financial axis.

Input: data/raw/finance/bis_lbs_2024_raw.csv, an SDMX CSV already filtered
to the values in EXPECTED_FILTERS.

    L_REP_CTY     reporting (creditor) country, ISO-2
    L_CP_COUNTRY  counterparty (debtor) country, ISO-2
    OBS_VALUE     claims in USD millions

The ISI takes the inward view (methodology Section 6): the reporter is the
debtor (L_CP_COUNTRY) and its partners are the creditor countries
(L_REP_CTY) that hold claims on it.
"""

from __future__ import annotations

import csv
import math
import logging
from pathlib import Path

from pipeline.config import (
    RAW_DIR,
    BIS_QUARTER,
    BIS_TO_ISO2,
)
from pipeline.schema import BilateralRecord, BilateralDataset
from pipeline.normalize import normalize_records, NormalizationAudit, is_aggregate_partner
from pipeline.status import IngestionStatus

logger = logging.getLogger("pipeline.ingest.bis_lbs")

COL_FREQ = "FREQ"
COL_MEASURE = "L_MEASURE"
COL_POSITION = "L_POSITION"
COL_INSTR = "L_INSTR"
COL_DENOM = "L_DENOM"
COL_CURR_TYPE = "L_CURR_TYPE"
COL_CP_SECTOR = "L_CP_SECTOR"
COL_REP_CTY = "L_REP_CTY"
COL_CP_COUNTRY = "L_CP_COUNTRY"
COL_TIME_PERIOD = "TIME_PERIOD"
COL_OBS_VALUE = "OBS_VALUE"

EXPECTED_FILTERS = {
    COL_FREQ: "Q",
    COL_MEASURE: "S",
    COL_POSITION: "C",
    COL_INSTR: "A",
    COL_DENOM: "TO1",
    COL_CURR_TYPE: "A",
    COL_CP_SECTOR: "A",
}


def _is_country_code(code: str) -> bool:
    return len(code) == 2 and code.isalpha()


def _is_aggregate(code: str) -> bool:
    if code in BIS_TO_ISO2:
        return BIS_TO_ISO2[code] == "__AGGREGATE__"
    if is_aggregate_partner(code):
        return True
    if not _is_country_code(code):
        return True
    return False


def ingest_bis_lbs(
    reporter_iso2: str,
    raw_path: Path | None = None,
    period: str | None = None,
) -> tuple[BilateralDataset | None, dict]:
    """Ingest BIS LBS data for a single ISI reporter.

    Args:
        reporter_iso2: ISO-2 code of the ISI reporter country.
        raw_path: Override path to raw BIS CSV. Default: data/raw/finance/bis_lbs_2024_raw.csv
        period: Override period filter. Default: config.BIS_QUARTER

    Returns:
        (BilateralDataset or None, stats_dict)
        None if no valid data found for this reporter.

    Uses the inward view: keeps rows where L_CP_COUNTRY == reporter_iso2
    and treats each L_REP_CTY as a creditor partner.
    """
    if raw_path is None:
        raw_path = RAW_DIR / "finance" / "bis_lbs_2024_raw.csv"
    if period is None:
        period = BIS_QUARTER

    stats = {
        "source": "bis_lbs",
        "reporter": reporter_iso2,
        "raw_file": str(raw_path),
        "period": period,
        "rows_read": 0,
        "rows_integrity_fail": 0,
        "rows_period_mismatch": 0,
        "rows_aggregate_excluded": 0,
        "rows_self_pair": 0,
        "rows_missing_value": 0,
        "rows_negative": 0,
        "rows_zero": 0,
        "rows_reporter_mismatch": 0,
        "raw_records_extracted": 0,
        "final_records": 0,
        "status": IngestionStatus.PENDING,
    }

    if not raw_path.is_file():
        stats["status"] = IngestionStatus.FILE_NOT_FOUND
        logger.error("BIS LBS raw file not found: %s", raw_path)
        return None, stats

    # period looks like "2024-Q4".
    try:
        year = int(period.split("-")[0])
    except (ValueError, IndexError):
        year = 2024

    logger.info("Ingesting BIS LBS for %s, period=%s", reporter_iso2, period)

    raw_records: list[BilateralRecord] = []

    try:
        f = open(raw_path, "r", encoding="utf-8", newline="")
    except (UnicodeDecodeError, OSError) as exc:
        stats["status"] = IngestionStatus.MALFORMED_FILE
        stats["error"] = str(exc)
        logger.error("BIS LBS: cannot open %s: %s", raw_path, exc)
        return None, stats

    try:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or []

        required_cols = {COL_REP_CTY, COL_CP_COUNTRY, COL_TIME_PERIOD, COL_OBS_VALUE}
        missing_cols = required_cols - set(fieldnames)
        if missing_cols:
            stats["status"] = IngestionStatus.MALFORMED_FILE
            stats["error"] = f"Missing required columns: {sorted(missing_cols)}"
            logger.error(
                "BIS LBS: malformed CSV — missing columns %s. Found: %s",
                sorted(missing_cols), fieldnames[:15],
            )
            return None, stats

        for row in reader:
            stats["rows_read"] += 1

            # The file is pre-filtered, so a mismatch here is an integrity failure.
            integrity_ok = True
            for col, expected in EXPECTED_FILTERS.items():
                if row.get(col, "").strip() != expected:
                    integrity_ok = False
                    break
            if not integrity_ok:
                stats["rows_integrity_fail"] += 1
                continue

            row_period = row.get(COL_TIME_PERIOD, "").strip()
            if row_period != period:
                stats["rows_period_mismatch"] += 1
                continue

            rep_cty = row.get(COL_REP_CTY, "").strip()  # creditor
            cp_country = row.get(COL_CP_COUNTRY, "").strip()  # debtor

            if _is_aggregate(rep_cty) or _is_aggregate(cp_country):
                stats["rows_aggregate_excluded"] += 1
                continue

            if not _is_country_code(rep_cty) or not _is_country_code(cp_country):
                stats["rows_aggregate_excluded"] += 1
                continue

            if rep_cty == cp_country:
                stats["rows_self_pair"] += 1
                continue

            # The ISI reporter is the debtor, cp_country.
            if cp_country != reporter_iso2:
                stats["rows_reporter_mismatch"] += 1
                continue

            raw_val = row.get(COL_OBS_VALUE, "").strip()
            if not raw_val:
                stats["rows_missing_value"] += 1
                continue

            try:
                value = float(raw_val)
            except (ValueError, TypeError):
                stats["rows_missing_value"] += 1
                continue

            if math.isnan(value) or math.isinf(value):
                stats["rows_missing_value"] += 1
                continue

            if value < 0:
                stats["rows_negative"] += 1
                continue

            if value == 0:
                stats["rows_zero"] += 1
                continue

            raw_records.append(BilateralRecord(
                reporter=cp_country,   # the debtor (ISI reporter)
                partner=rep_cty,       # the creditor (ISI partner)
                value=value,
                year=year,
                source="bis_lbs",
                axis="financial",
                unit="USD_MN",
            ))
    except (csv.Error, UnicodeDecodeError) as exc:
        stats["status"] = IngestionStatus.MALFORMED_FILE
        stats["error"] = f"CSV parse error at row {stats['rows_read']}: {exc}"
        logger.error("BIS LBS: CSV parse error in %s: %s", raw_path, exc)
        return None, stats
    finally:
        f.close()

    stats["raw_records_extracted"] = len(raw_records)

    if not raw_records:
        stats["status"] = IngestionStatus.NO_DATA
        logger.warning(
            "BIS LBS: no records found for reporter %s in period %s",
            reporter_iso2, period,
        )
        return None, stats

    normalized, norm_audit = normalize_records(
        raw_records,
        source="bis_lbs",
        axis="financial",
        reporter_filter=reporter_iso2,
    )

    dataset = BilateralDataset(
        reporter=reporter_iso2,
        axis="financial",
        source="bis_lbs",
        year_range=(year, year),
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
        "BIS LBS %s: %d records, %d partners, total=%.2f USD mn",
        reporter_iso2, len(dataset.records), dataset.n_partners, dataset.total_value,
    )

    return dataset, stats


def ingest_bis_lbs_all_reporters(
    raw_path: Path | None = None,
    period: str | None = None,
) -> dict[str, list[BilateralRecord]]:
    """Parse bilateral records for every reporter in one pass over the file.

    Returns {counterparty_iso2: [BilateralRecord, ...]}, keyed by the debtor
    (the ISI reporter), so batch runs read the file only once.
    """
    if raw_path is None:
        raw_path = RAW_DIR / "finance" / "bis_lbs_2024_raw.csv"
    if period is None:
        period = BIS_QUARTER

    if not raw_path.is_file():
        logger.error("BIS LBS raw file not found: %s", raw_path)
        return {}

    try:
        year = int(period.split("-")[0])
    except (ValueError, IndexError):
        year = 2024

    by_reporter: dict[str, list[BilateralRecord]] = {}

    try:
        with open(raw_path, "r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)

            for row in reader:
                # Lighter than ingest_bis_lbs: only FREQ and period are checked.
                if row.get(COL_FREQ, "").strip() != "Q":
                    continue
                if row.get(COL_TIME_PERIOD, "").strip() != period:
                    continue

                rep_cty = row.get(COL_REP_CTY, "").strip()
                cp_country = row.get(COL_CP_COUNTRY, "").strip()

                if _is_aggregate(rep_cty) or _is_aggregate(cp_country):
                    continue
                if not _is_country_code(rep_cty) or not _is_country_code(cp_country):
                    continue
                if rep_cty == cp_country:
                    continue

                raw_val = row.get(COL_OBS_VALUE, "").strip()
                if not raw_val:
                    continue
                try:
                    value = float(raw_val)
                except (ValueError, TypeError):
                    continue
                if math.isnan(value) or math.isinf(value) or value <= 0:
                    continue

                rec = BilateralRecord(
                    reporter=cp_country,
                    partner=rep_cty,
                    value=value,
                    year=year,
                    source="bis_lbs",
                    axis="financial",
                    unit="USD_MN",
                )
                by_reporter.setdefault(cp_country, []).append(rec)
    except (csv.Error, UnicodeDecodeError, OSError) as exc:
        logger.error("BIS LBS batch: CSV parse error in %s: %s", raw_path, exc)
        return by_reporter  # return whatever was parsed before the error

    logger.info(
        "BIS LBS batch: %d reporters, %d total records",
        len(by_reporter),
        sum(len(v) for v in by_reporter.values()),
    )

    return by_reporter
