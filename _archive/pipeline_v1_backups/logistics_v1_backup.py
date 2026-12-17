"""
pipeline.ingest.logistics: Eurostat freight data ingestion.

Reads Eurostat SDMX-format CSVs from data/raw/logistics/:
    mar_go_am_XX.csv     maritime goods, one file per reporter
    rail_go_intgong.csv  rail international goods by partner
    road_go_ia_lgtt.csv  road international goods (loaded)
    road_go_ia_ugtt.csv  road international goods (unloaded)
    iww_go_atygo.csv     inland waterway goods

Mode-specific columns:
    Maritime: rep_mar = reporter (ISO-2), seaship = ship type code,
              unit = PC_TOT (share) or THS_T (tonnes)
    Rail:     geo = reporter, c_unload = unloading/partner country (ISO-2),
              unit = MIO_TKM (million tonne-km) or THS_T
    Road:     geo = reporter, c_unload = partner (ISO-2),
              nst07 = commodity group, tra_type = HIRE/OWN
    IWW:      geo = reporter, tra_cov = INTL (international) / NAT (national)

Output is a BilateralDataset per reporter with axis="logistics", giving the
reporter's bilateral freight partners.
"""

from __future__ import annotations

import csv
import math
import logging
from pathlib import Path
from typing import Literal

from pipeline.config import (
    RAW_DIR,
    DEFAULT_YEAR_RANGE,
    AGGREGATE_PARTNER_ISO2,
)
from pipeline.schema import BilateralRecord, BilateralDataset
from pipeline.normalize import normalize_records, NormalizationAudit

logger = logging.getLogger("pipeline.ingest.logistics")

LOGISTICS_RAW_DIR = RAW_DIR / "logistics"

# One maritime file per reporter; {reporter} is the lowercase ISO-2 code.
MARITIME_PATTERN = "mar_go_am_{reporter}.csv"

EUROSTAT_AGGREGATES = frozenset({
    "EU27_2020", "EU28", "TOTAL", "EXT_EU27_2020", "EXT_EU28",
    "NSP", "UNK", "EFTA",
})


def _is_valid_partner(code: str) -> bool:
    """True for a two-letter country code that is not an aggregate."""
    if not code:
        return False
    code = code.strip().upper()
    if code in EUROSTAT_AGGREGATES:
        return False
    if code in AGGREGATE_PARTNER_ISO2:
        return False
    if len(code) == 2 and code.isalpha():
        return True
    return False


def _parse_eurostat_value(val_str: str) -> float | None:
    """Parse an Eurostat OBS_VALUE, handling flags and special values."""
    val_str = val_str.strip()
    if not val_str or val_str in (":", "c", "n", "u", "d"):
        return None
    # Remove trailing flags (e.g., "56 p" for provisional)
    val_str = val_str.split()[0] if " " in val_str else val_str
    try:
        val = float(val_str)
        if math.isnan(val) or math.isinf(val):
            return None
        return val
    except (ValueError, TypeError):
        return None


def _ingest_maritime(
    reporter_iso2: str,
    year_range: tuple[int, int],
) -> tuple[list[BilateralRecord], dict]:
    """Ingest maritime freight data from Eurostat.

    Maritime files are per reporter (mar_go_am_XX.csv) and hold mode shares,
    not bilateral partner data.
    """
    reporter_lower = reporter_iso2.lower()
    raw_path = LOGISTICS_RAW_DIR / MARITIME_PATTERN.format(reporter=reporter_lower)

    stats = {
        "mode": "maritime",
        "raw_file": str(raw_path),
        "rows_read": 0,
        "rows_extracted": 0,
    }

    records: list[BilateralRecord] = []

    if not raw_path.is_file():
        stats["status"] = "FILE_NOT_FOUND"
        return records, stats

    with open(raw_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)

        for row in reader:
            stats["rows_read"] += 1

            year_str = row.get("TIME_PERIOD", "").strip()
            try:
                year = int(year_str)
            except (ValueError, TypeError):
                continue
            if year < year_range[0] or year > year_range[1]:
                continue

            unit = row.get("unit", "").strip()
            value = _parse_eurostat_value(row.get("OBS_VALUE", ""))

            if value is None or value <= 0:
                continue

            # No partner column, so maritime feeds the mode-share structure
            # and contributes no bilateral records.

    stats["rows_extracted"] = len(records)
    stats["status"] = "OK" if records else "NO_BILATERAL_DATA"
    return records, stats


def _ingest_rail(
    reporter_iso2: str,
    year_range: tuple[int, int],
) -> tuple[list[BilateralRecord], dict]:
    """Ingest rail freight data from Eurostat rail_go_intgong.csv.

    Schema: freq, unit, c_unload (partner), geo (reporter), TIME_PERIOD, OBS_VALUE
    """
    raw_path = LOGISTICS_RAW_DIR / "rail_go_intgong.csv"

    stats = {
        "mode": "rail",
        "raw_file": str(raw_path),
        "rows_read": 0,
        "rows_extracted": 0,
    }

    records: list[BilateralRecord] = []

    if not raw_path.is_file():
        stats["status"] = "FILE_NOT_FOUND"
        return records, stats

    with open(raw_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)

        for row in reader:
            stats["rows_read"] += 1

            geo = row.get("geo", "").strip().upper()
            if geo != reporter_iso2:
                continue

            year_str = row.get("TIME_PERIOD", "").strip()
            try:
                year = int(year_str)
            except (ValueError, TypeError):
                continue
            if year < year_range[0] or year > year_range[1]:
                continue

            partner = row.get("c_unload", "").strip().upper()
            if not _is_valid_partner(partner):
                continue
            if partner == reporter_iso2:
                continue

            unit = row.get("unit", "").strip()

            value = _parse_eurostat_value(row.get("OBS_VALUE", ""))
            if value is None or value <= 0:
                continue

            records.append(BilateralRecord(
                reporter=reporter_iso2,
                partner=partner,
                value=value,
                year=year,
                source="eurostat_rail",
                axis="logistics",
                unit=unit,
                sub_category="rail",
            ))

    stats["rows_extracted"] = len(records)
    stats["status"] = "OK" if records else "NO_DATA"
    return records, stats


def _ingest_road(
    reporter_iso2: str,
    year_range: tuple[int, int],
) -> tuple[list[BilateralRecord], dict]:
    """Ingest road freight data from Eurostat road_go_ia_lgtt.csv and road_go_ia_ugtt.csv.

    Schema: freq, tra_type, c_unload, nst07, unit, geo, TIME_PERIOD, OBS_VALUE
    """
    stats = {
        "mode": "road",
        "rows_read": 0,
        "rows_extracted": 0,
    }

    records: list[BilateralRecord] = []

    # Loaded (lgtt) and unloaded (ugtt) goods.
    for filename in ("road_go_ia_lgtt.csv", "road_go_ia_ugtt.csv"):
        raw_path = LOGISTICS_RAW_DIR / filename

        if not raw_path.is_file():
            continue

        with open(raw_path, "r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)

            for row in reader:
                stats["rows_read"] += 1

                geo = row.get("geo", "").strip().upper()
                if geo != reporter_iso2:
                    continue

                year_str = row.get("TIME_PERIOD", "").strip()
                try:
                    year = int(year_str)
                except (ValueError, TypeError):
                    continue
                if year < year_range[0] or year > year_range[1]:
                    continue

                partner = row.get("c_unload", "").strip().upper()
                if not _is_valid_partner(partner):
                    continue
                if partner == reporter_iso2:
                    continue

                unit = row.get("unit", "").strip()
                value = _parse_eurostat_value(row.get("OBS_VALUE", ""))
                if value is None or value <= 0:
                    continue

                # nst07 is the NST 2007 commodity group.
                nst07 = row.get("nst07", "").strip()

                records.append(BilateralRecord(
                    reporter=reporter_iso2,
                    partner=partner,
                    value=value,
                    year=year,
                    source="eurostat_road",
                    axis="logistics",
                    product_code=nst07 if nst07 else None,
                    unit=unit,
                    sub_category="road",
                ))

    stats["rows_extracted"] = len(records)
    stats["status"] = "OK" if records else "NO_DATA"
    return records, stats


def _ingest_iww(
    reporter_iso2: str,
    year_range: tuple[int, int],
) -> tuple[list[BilateralRecord], dict]:
    """Ingest inland waterway freight data from Eurostat iww_go_atygo.csv.

    Schema: freq, tra_cov, nst07, typpack, unit, geo, TIME_PERIOD, OBS_VALUE
    Only international traffic (tra_cov=INTL).
    """
    raw_path = LOGISTICS_RAW_DIR / "iww_go_atygo.csv"

    stats = {
        "mode": "iww",
        "raw_file": str(raw_path),
        "rows_read": 0,
        "rows_extracted": 0,
    }

    records: list[BilateralRecord] = []

    if not raw_path.is_file():
        stats["status"] = "FILE_NOT_FOUND"
        return records, stats

    with open(raw_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)

        for row in reader:
            stats["rows_read"] += 1

            geo = row.get("geo", "").strip().upper()
            if geo != reporter_iso2:
                continue

            tra_cov = row.get("tra_cov", "").strip()
            if tra_cov != "INTL":
                continue

            year_str = row.get("TIME_PERIOD", "").strip()
            try:
                year = int(year_str)
            except (ValueError, TypeError):
                continue
            if year < year_range[0] or year > year_range[1]:
                continue

            unit = row.get("unit", "").strip()
            value = _parse_eurostat_value(row.get("OBS_VALUE", ""))
            if value is None or value <= 0:
                continue

            nst07 = row.get("nst07", "").strip()

            # IWW rows often lack a partner country; they feed the mode-share
            # structure rather than bilateral records.

    stats["rows_extracted"] = len(records)
    stats["status"] = "OK" if records else "NO_BILATERAL_DATA"
    return records, stats


def ingest_logistics(
    reporter_iso2: str,
    year_range: tuple[int, int] | None = None,
) -> tuple[BilateralDataset | None, dict]:
    """Ingest logistics data for a single ISI reporter.

    Combines data from all available transport modes:
    - Maritime (Eurostat mar_go_am)
    - Rail (Eurostat rail_go_intgong)
    - Road (Eurostat road_go_ia)
    - Inland waterway (Eurostat iww_go_atygo)

    Args:
        reporter_iso2: ISO-2 code of the ISI reporter.
        year_range: (min_year, max_year) inclusive.

    Returns:
        (BilateralDataset or None, stats_dict)
    """
    if year_range is None:
        year_range = DEFAULT_YEAR_RANGE

    stats = {
        "source": "eurostat_logistics",
        "reporter": reporter_iso2,
        "year_range": list(year_range),
        "modes": {},
        "raw_records_extracted": 0,
        "final_records": 0,
        "status": "PENDING",
    }

    logger.info("Ingesting logistics for %s, years=%s", reporter_iso2, year_range)

    all_records: list[BilateralRecord] = []

    for mode_name, ingest_fn in [
        ("maritime", _ingest_maritime),
        ("rail", _ingest_rail),
        ("road", _ingest_road),
        ("iww", _ingest_iww),
    ]:
        mode_records, mode_stats = ingest_fn(reporter_iso2, year_range)
        stats["modes"][mode_name] = mode_stats
        all_records.extend(mode_records)
        logger.info(
            "  %s: %d records (status=%s)",
            mode_name, len(mode_records), mode_stats.get("status", "?"),
        )

    stats["raw_records_extracted"] = len(all_records)

    if not all_records:
        stats["status"] = "NO_DATA"
        logger.warning("Logistics: no bilateral records for %s", reporter_iso2)
        return None, stats

    normalized, norm_audit = normalize_records(
        all_records,
        source="eurostat_logistics",
        axis="logistics",
        reporter_filter=reporter_iso2,
    )

    dataset = BilateralDataset(
        reporter=reporter_iso2,
        axis="logistics",
        source="eurostat_logistics",
        year_range=year_range,
    )
    for rec in normalized:
        dataset.add_record(rec)

    dataset.compute_metadata()
    stats["final_records"] = len(dataset.records)
    stats["n_partners"] = dataset.n_partners
    stats["total_value"] = dataset.total_value
    stats["normalization"] = norm_audit.to_dict()
    stats["status"] = "OK" if dataset.records else "EMPTY"

    logger.info(
        "Logistics %s: %d records, %d partners",
        reporter_iso2, len(dataset.records), dataset.n_partners,
    )

    return dataset, stats
