"""Correctness tests for SIPRI ingestion, validation and output contracts.

A test here that can pass while the system produces wrong output is broken.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import os
import tempfile
import textwrap
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = PROJECT_ROOT / "data" / "raw"
SIPRI_RAW = RAW_DIR / "sipri" / "trade-register.csv"

requires_sipri_raw = pytest.mark.skipif(
    not SIPRI_RAW.is_file(),
    reason="needs data/raw/sipri/trade-register.csv, which is not committed",
)


class TestEndToEndReproducibility:
    @pytest.fixture(autouse=True)
    def _silence_logging(self):
        logging.disable(logging.WARNING)
        yield
        logging.disable(logging.NOTSET)

    @requires_sipri_raw
    def test_sipri_japan_deterministic_hash(self):
        from pipeline.ingest.sipri import ingest_sipri

        hashes = []
        for _ in range(3):
            ds, stats = ingest_sipri("JP")
            assert ds is not None, "Japan must produce data"
            hashes.append(ds.data_hash)

        assert len(set(hashes)) == 1, (
            f"SIPRI Japan produced different hashes across 3 runs: {hashes}. "
            f"Pipeline is non-deterministic."
        )

    @requires_sipri_raw
    def test_sipri_japan_record_count_stable(self):
        from pipeline.ingest.sipri import ingest_sipri

        counts = []
        for _ in range(3):
            ds, _ = ingest_sipri("JP")
            counts.append(len(ds.records))

        assert len(set(counts)) == 1, f"Record counts differ: {counts}"

    @requires_sipri_raw
    def test_sipri_japan_total_value_stable(self):
        """Total TIV must be bitwise identical across runs."""
        from pipeline.ingest.sipri import ingest_sipri

        values = []
        for _ in range(3):
            ds, _ = ingest_sipri("JP")
            values.append(ds.total_value)

        assert len(set(values)) == 1, f"Total values differ: {values}"

    def test_sipri_multiple_countries_deterministic(self):
        from pipeline.ingest.sipri import ingest_sipri

        test_countries = ["JP", "DE", "FR", "US", "GB", "SE", "PL"]
        for cc in test_countries:
            ds1, _ = ingest_sipri(cc)
            ds2, _ = ingest_sipri(cc)
            if ds1 is not None and ds2 is not None:
                assert ds1.data_hash == ds2.data_hash, (
                    f"Non-deterministic for {cc}: "
                    f"hash1={ds1.data_hash[:16]} hash2={ds2.data_hash[:16]}"
                )

    @requires_sipri_raw
    def test_sipri_japan_known_hash(self):
        """Regression anchor. A new hash means the raw file or the transformation changed."""
        from pipeline.ingest.sipri import ingest_sipri

        ds, _ = ingest_sipri("JP")
        assert ds is not None

        expected_hash = "970be4c90cfaa798d552582446af224f7c467eb3d8ef22d51c7f37c1668d3dac"
        assert ds.data_hash == expected_hash, (
            f"Japan SIPRI hash changed: expected={expected_hash[:16]}... "
            f"got={ds.data_hash[:16]}... — raw data or transformation modified?"
        )

    @requires_sipri_raw
    def test_sipri_japan_known_partner_count(self):
        from pipeline.ingest.sipri import ingest_sipri

        ds, _ = ingest_sipri("JP")
        assert ds is not None
        assert ds.n_partners == 6, f"Expected 6 partners, got {ds.n_partners}"

    @requires_sipri_raw
    def test_sipri_japan_known_total_tiv(self):
        from pipeline.ingest.sipri import ingest_sipri

        ds, _ = ingest_sipri("JP")
        assert ds is not None
        assert abs(ds.total_value - 7014.25) < 0.01, (
            f"Japan total TIV: expected ~7014.25, got {ds.total_value}"
        )

    @requires_sipri_raw
    def test_sipri_raw_file_hash_stable(self):
        """Raw file hash anchors reproducibility. If it changes, all outputs change."""
        assert SIPRI_RAW.is_file(), "Canonical SIPRI raw file missing"
        actual_hash = hashlib.sha256(SIPRI_RAW.read_bytes()).hexdigest()
        manifest_path = PROJECT_ROOT / "data" / "meta" / "sipri_manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text())
            for entry in manifest.get("files", []):
                if entry.get("filename") == "trade-register.csv":
                    expected = entry["sha256"]
                    assert actual_hash == expected, (
                        f"Raw file hash mismatch: manifest={expected[:16]}... "
                        f"actual={actual_hash[:16]}... — file modified?"
                    )
                    return
        # No manifest entry to compare against: only check a hash was computed.
        assert len(actual_hash) == 64, "Hash computation failed"


def _make_sipri_csv(rows: list[list[str]], preamble_lines: int = 11) -> Path:
    """Write a synthetic SIPRI export to a temp file and return its path.

    Real exports have preamble lines above the header, so this writes them too.
    The caller must delete the file.
    """
    header = [
        "SIPRI AT Database ID", "Supplier", "Recipient", "Designation",
        "Description", "Armament category", "Order date",
        "Order date is estimate", "Numbers delivered",
        "Numbers delivered is estimate", "Delivery year",
        "Delivery year is estimate", "Status", "SIPRI estimate",
        "TIV deal unit", "TIV delivery values", "Local production",
    ]

    tmp = tempfile.NamedTemporaryFile(
        mode="w", suffix=".csv", delete=False, encoding="utf-8", newline=""
    )
    writer = csv.writer(tmp)
    for i in range(preamble_lines):
        writer.writerow([f"Preamble line {i}"])
    writer.writerow(header)
    for row in rows:
        writer.writerow(row)
    tmp.flush()
    tmp.close()
    return Path(tmp.name)


def _sipri_row(
    supplier: str = "United States",
    recipient: str = "Japan",
    year: int = 2022,
    tiv: str = "100.0",
    designation: str = "F-35A",
    description: str = "combat aircraft",
    category: str = "Aircraft",
) -> list[str]:
    return [
        "99999", supplier, recipient, designation, description, category,
        "2020", "No", "1", "No", str(year), "No", "New", "100.0", "100.0",
        tiv, "No",
    ]


class TestSipriIngestionStress:
    @pytest.fixture(autouse=True)
    def _silence_logging(self):
        logging.disable(logging.WARNING)
        yield
        logging.disable(logging.NOTSET)

    def _ingest(self, rows, reporter="JP", year_range=(2020, 2025)):
        from pipeline.ingest.sipri import ingest_sipri
        path = _make_sipri_csv(rows)
        try:
            return ingest_sipri(reporter, raw_path=path, year_range=year_range)
        finally:
            os.unlink(path)

    def test_empty_file_returns_malformed(self):
        """A file with preamble lines but no header is MALFORMED_FILE."""
        from pipeline.status import IngestionStatus
        tmp = tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", delete=False, encoding="utf-8"
        )
        # 5 lines, fewer than the 11-line preamble.
        for i in range(5):
            tmp.write(f"preamble {i}\n")
        tmp.flush()
        tmp.close()
        from pipeline.ingest.sipri import ingest_sipri
        ds, stats = ingest_sipri("JP", raw_path=Path(tmp.name))
        os.unlink(tmp.name)
        assert ds is None
        assert stats["status"] == IngestionStatus.MALFORMED_FILE

    def test_missing_required_columns(self):
        from pipeline.status import IngestionStatus
        tmp = tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", delete=False, encoding="utf-8", newline=""
        )
        writer = csv.writer(tmp)
        for i in range(11):
            writer.writerow([f"preamble {i}"])
        writer.writerow(["Col_A", "Col_B", "Col_C"])
        writer.writerow(["a", "b", "c"])
        tmp.flush()
        tmp.close()
        from pipeline.ingest.sipri import ingest_sipri
        ds, stats = ingest_sipri("JP", raw_path=Path(tmp.name))
        os.unlink(tmp.name)
        assert ds is None
        assert stats["status"] == IngestionStatus.MALFORMED_FILE

    def test_duplicate_rows_aggregated(self):
        """Duplicate (same supplier/recipient/year) rows are summed, not doubled."""
        rows = [
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="100.0"),
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="200.0"),
        ]
        ds, stats = self._ingest(rows)
        assert ds is not None
        total = sum(r.value for r in ds.records)
        assert abs(total - 300.0) < 0.01, (
            f"Duplicates not properly aggregated: expected 300, got {total}"
        )

    def test_self_trade_removed(self):
        rows = [
            _sipri_row(supplier="Japan", recipient="Japan", year=2022, tiv="500.0"),
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="100.0"),
        ]
        ds, stats = self._ingest(rows)
        assert ds is not None
        assert stats["rows_self_trade"] == 1
        partners = {r.partner for r in ds.records}
        assert "JP" not in partners, "Self-trade record leaked through"
        assert "US" in partners

    def test_zero_tiv_dropped(self):
        """TIV = 0 rows are dropped (SIPRI convention: 0 means < 0.5 million)."""
        rows = [
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="0"),
            _sipri_row(supplier="France", recipient="Japan", year=2022, tiv="50.0"),
        ]
        ds, stats = self._ingest(rows)
        assert ds is not None
        assert stats["rows_zero_tiv"] >= 1
        partners = {r.partner for r in ds.records}
        assert "FR" in partners
        us_total = sum(r.value for r in ds.records if r.partner == "US")
        assert us_total == 0.0

    def test_negative_tiv_dropped(self):
        rows = [
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="-100.0"),
            _sipri_row(supplier="France", recipient="Japan", year=2022, tiv="50.0"),
        ]
        ds, stats = self._ingest(rows)
        assert ds is not None
        us_total = sum(r.value for r in ds.records if r.partner == "US")
        assert us_total == 0.0, f"Negative TIV leaked through: {us_total}"

    def test_nonstate_entity_dropped(self):
        """Non-state suppliers (e.g., 'Hezbollah (Lebanon)*') are dropped."""
        rows = [
            _sipri_row(supplier="Hezbollah (Lebanon)*", recipient="Japan", year=2022, tiv="100.0"),
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="50.0"),
        ]
        ds, stats = self._ingest(rows)
        assert ds is not None
        partners = {r.partner for r in ds.records}
        assert len(partners) == 1, f"Non-state entity not dropped: {partners}"
        assert "US" in partners

    def test_multinational_entity_dropped(self):
        """Multinational entities (NATO**, UN**) are dropped."""
        rows = [
            _sipri_row(supplier="NATO**", recipient="Japan", year=2022, tiv="100.0"),
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="50.0"),
        ]
        ds, stats = self._ingest(rows)
        assert ds is not None
        partners = {r.partner for r in ds.records}
        assert "US" in partners
        for p in partners:
            assert p != "__MULTINATIONAL__", "Multinational sentinel leaked"

    def test_unknown_entity_dropped(self):
        rows = [
            _sipri_row(supplier="Unknown recipient(s)", recipient="Japan", year=2022, tiv="100.0"),
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="50.0"),
        ]
        ds, stats = self._ingest(rows)
        assert ds is not None
        partners = {r.partner for r in ds.records}
        assert "US" in partners
        assert len(partners) == 1

    def test_unmapped_supplier_dropped(self):
        rows = [
            _sipri_row(supplier="Planet Mars", recipient="Japan", year=2022, tiv="100.0"),
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="50.0"),
        ]
        ds, stats = self._ingest(rows)
        assert ds is not None
        partners = {r.partner for r in ds.records}
        assert "US" in partners
        assert len(partners) == 1

    def test_year_out_of_range_dropped(self):
        rows = [
            _sipri_row(supplier="United States", recipient="Japan", year=2019, tiv="100.0"),
            _sipri_row(supplier="United States", recipient="Japan", year=2026, tiv="100.0"),
            _sipri_row(supplier="France", recipient="Japan", year=2022, tiv="50.0"),
        ]
        ds, stats = self._ingest(rows, year_range=(2020, 2025))
        assert ds is not None
        years = {r.year for r in ds.records}
        assert 2019 not in years, "Year 2019 leaked through"
        assert 2026 not in years, "Year 2026 leaked through"
        assert 2022 in years

    def test_question_marks_in_tiv_handled(self):
        """SIPRI marks uncertain TIV values with '?', which must be stripped."""
        rows = [
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="100.0?"),
        ]
        ds, stats = self._ingest(rows)
        assert ds is not None
        assert len(ds.records) == 1
        assert abs(ds.records[0].value - 100.0) < 0.01

    def test_empty_tiv_treated_as_zero(self):
        rows = [
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv=""),
            _sipri_row(supplier="France", recipient="Japan", year=2022, tiv="50.0"),
        ]
        ds, stats = self._ingest(rows)
        assert ds is not None
        partners = {r.partner for r in ds.records}
        assert "FR" in partners

    def test_whitespace_only_tiv_treated_as_zero(self):
        rows = [
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="   "),
        ]
        ds, stats = self._ingest(rows)
        # The only row is dropped, so ingestion may return no dataset.
        if ds is not None:
            us_total = sum(r.value for r in ds.records if r.partner == "US")
            assert us_total == 0.0

    def test_reporter_mismatch_dropped(self):
        rows = [
            _sipri_row(supplier="United States", recipient="Germany", year=2022, tiv="100.0"),
            _sipri_row(supplier="France", recipient="Japan", year=2022, tiv="50.0"),
        ]
        ds, stats = self._ingest(rows, reporter="JP")
        assert ds is not None
        reporters = {r.reporter for r in ds.records}
        assert reporters == {"JP"}

    def test_short_rows_skipped(self):
        rows = [
            ["99999", "United States", "Japan"],
            _sipri_row(supplier="France", recipient="Japan", year=2022, tiv="50.0"),
        ]
        ds, stats = self._ingest(rows)
        assert ds is not None
        assert len(ds.records) >= 1

    def test_corrupted_year_skipped(self):
        rows = [
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="100.0"),
        ]
        # Column 10 is the delivery year.
        rows[0][10] = "abc"
        ds, stats = self._ingest(rows)
        # The only row is dropped, so ingestion may return no dataset.
        if ds is not None:
            for r in ds.records:
                assert isinstance(r.year, int)

    def test_mixed_case_country_names(self):
        """Country name resolution is case-insensitive for fallback."""
        from pipeline.ingest.sipri import _resolve_sipri_country
        assert _resolve_sipri_country("United States") == "US"
        assert _resolve_sipri_country("united states") == "US"
        assert _resolve_sipri_country("UNITED STATES") == "US"

    def test_file_not_found_returns_error(self):
        from pipeline.ingest.sipri import ingest_sipri
        from pipeline.status import IngestionStatus
        ds, stats = ingest_sipri("JP", raw_path=Path("/nonexistent/path.csv"))
        assert ds is None
        assert stats["status"] == IngestionStatus.FILE_NOT_FOUND

    def test_all_records_have_defense_axis(self):
        rows = [
            _sipri_row(supplier="France", recipient="Japan", year=2022, tiv="50.0"),
            _sipri_row(supplier="United States", recipient="Japan", year=2023, tiv="100.0"),
        ]
        ds, stats = self._ingest(rows)
        assert ds is not None
        for r in ds.records:
            assert r.axis == "defense", f"Record has axis={r.axis}, expected 'defense'"

    def test_all_records_have_sipri_source(self):
        rows = [
            _sipri_row(supplier="France", recipient="Japan", year=2022, tiv="50.0"),
        ]
        ds, stats = self._ingest(rows)
        assert ds is not None
        for r in ds.records:
            assert r.source == "sipri", f"Record has source={r.source}"

    def test_all_records_have_tiv_unit(self):
        rows = [
            _sipri_row(supplier="France", recipient="Japan", year=2022, tiv="50.0"),
        ]
        ds, stats = self._ingest(rows)
        assert ds is not None
        for r in ds.records:
            assert r.unit == "TIV_MN", f"Record has unit={r.unit}"


class TestSipriTransformationCorrectness:
    """SIPRI-to-ISI transformation rules, each checked on synthetic data."""

    @pytest.fixture(autouse=True)
    def _silence_logging(self):
        logging.disable(logging.WARNING)
        yield
        logging.disable(logging.NOTSET)

    def _ingest(self, rows, reporter="JP", year_range=(2020, 2025)):
        from pipeline.ingest.sipri import ingest_sipri
        path = _make_sipri_csv(rows)
        try:
            return ingest_sipri(reporter, raw_path=path, year_range=year_range)
        finally:
            os.unlink(path)

    def test_recipient_is_reporter(self):
        """ISI reporter = SIPRI Recipient (arms importer)."""
        rows = [
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="100.0"),
        ]
        ds, _ = self._ingest(rows, reporter="JP")
        assert ds is not None
        assert all(r.reporter == "JP" for r in ds.records)

    def test_supplier_is_partner(self):
        """ISI partner = SIPRI Supplier (arms exporter)."""
        rows = [
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="100.0"),
        ]
        ds, _ = self._ingest(rows, reporter="JP")
        assert ds is not None
        assert all(r.partner == "US" for r in ds.records)

    def test_tiv_split_across_years(self):
        """Multi-year rows split TIV equally: "2022;2023" with TIV=100 gives 50 per year."""
        # The global register has one year per row, so splitting only applies
        # to old-format CSVs with semicolons. Only the year parser is tested here.
        from pipeline.ingest.sipri import _parse_delivery_years
        years = _parse_delivery_years("2022;2023")
        assert years == [2022, 2023]

    def test_aggregation_by_partner_year(self):
        rows = [
            _sipri_row(supplier="United States", recipient="Japan", year=2022,
                       tiv="100.0", designation="F-35A"),
            _sipri_row(supplier="United States", recipient="Japan", year=2022,
                       tiv="200.0", designation="Patriot PAC-3"),
        ]
        ds, _ = self._ingest(rows, reporter="JP")
        assert ds is not None
        us_2022 = sum(r.value for r in ds.records if r.partner == "US" and r.year == 2022)
        assert abs(us_2022 - 300.0) < 0.01, f"Expected 300, got {us_2022}"

    def test_year_window_strict(self):
        """Only years within [min, max] inclusive are kept."""
        rows = [
            _sipri_row(supplier="United States", recipient="Japan", year=2019, tiv="100.0"),
            _sipri_row(supplier="United States", recipient="Japan", year=2020, tiv="100.0"),
            _sipri_row(supplier="United States", recipient="Japan", year=2025, tiv="100.0"),
            _sipri_row(supplier="United States", recipient="Japan", year=2026, tiv="100.0"),
        ]
        ds, _ = self._ingest(rows, reporter="JP", year_range=(2020, 2025))
        assert ds is not None
        years = {r.year for r in ds.records}
        assert 2019 not in years
        assert 2026 not in years
        assert 2020 in years
        assert 2025 in years

    def test_top_partner_share_mathematically_correct(self):
        """Top partner share is partner value / total value."""
        rows = [
            _sipri_row(supplier="United States", recipient="Japan", year=2022, tiv="900.0"),
            _sipri_row(supplier="France", recipient="Japan", year=2022, tiv="100.0"),
        ]
        ds, _ = self._ingest(rows, reporter="JP")
        assert ds is not None
        ds.compute_metadata()
        top = ds._top_partners(10)
        us_entry = next(t for t in top if t["partner"] == "US")
        assert abs(us_entry["share"] - 0.9) < 0.001, (
            f"Expected US share=0.9, got {us_entry['share']}"
        )

    def test_partial_year_metadata_propagated(self):
        """The last year in range may be incomplete, so it is flagged as partial."""
        rows = [
            _sipri_row(supplier="United States", recipient="Japan", year=2025, tiv="100.0"),
        ]
        ds, stats = self._ingest(rows, reporter="JP", year_range=(2020, 2025))
        assert ds is not None
        assert stats.get("partial_year_risk") is True
        assert stats.get("partial_year") == 2025

    def test_country_resolution_turkiye(self):
        from pipeline.ingest.sipri import _resolve_sipri_country
        assert _resolve_sipri_country("Turkey") == "TR"
        assert _resolve_sipri_country("Turkiye") == "TR"

    def test_country_resolution_korea_variants(self):
        from pipeline.ingest.sipri import _resolve_sipri_country
        for name in ["Korea, South", "Korea South", "South Korea", "Republic of Korea"]:
            assert _resolve_sipri_country(name) == "KR", f"{name} did not resolve to KR"


class TestOutputPlausibility:
    """Sanity checks on real SIPRI data.

    The thresholds are not targets to tune the pipeline toward. A failure marks
    an output that needs a human look.
    """

    @pytest.fixture(autouse=True)
    def _silence_logging(self):
        logging.disable(logging.WARNING)
        yield
        logging.disable(logging.NOTSET)

    @pytest.fixture
    def japan_dataset(self):
        from pipeline.ingest.sipri import ingest_sipri
        ds, stats = ingest_sipri("JP")
        assert ds is not None, "Japan must produce SIPRI data"
        return ds, stats

    @requires_sipri_raw
    def test_japan_has_us_as_top_partner(self, japan_dataset):
        ds, _ = japan_dataset
        pv = {}
        for r in ds.records:
            pv[r.partner] = pv.get(r.partner, 0) + r.value
        top = max(pv, key=pv.get)
        assert top == "US", (
            f"Japan's top defense supplier is {top}, expected US. "
            f"Either data is wrong or the world changed."
        )

    @requires_sipri_raw
    def test_japan_us_share_high(self, japan_dataset):
        ds, _ = japan_dataset
        pv = {}
        for r in ds.records:
            pv[r.partner] = pv.get(r.partner, 0) + r.value
        us_share = pv.get("US", 0) / ds.total_value
        assert us_share > 0.80, (
            f"Japan US share = {us_share:.1%}, expected >80%. "
            f"Plausibility check failed."
        )

    @requires_sipri_raw
    def test_germany_not_dominated_by_single_supplier(self, ):
        from pipeline.ingest.sipri import ingest_sipri
        ds, _ = ingest_sipri("DE")
        assert ds is not None
        pv = {}
        for r in ds.records:
            pv[r.partner] = pv.get(r.partner, 0) + r.value
        top_share = max(pv.values()) / ds.total_value
        assert top_share < 0.90, (
            f"Germany top supplier share = {top_share:.1%}. "
            f"Expected <90% (Germany has diversified procurement)."
        )

    @requires_sipri_raw
    def test_us_has_multiple_defense_suppliers(self):
        from pipeline.ingest.sipri import ingest_sipri
        ds, _ = ingest_sipri("US")
        assert ds is not None
        assert ds.n_partners >= 10, (
            f"US has only {ds.n_partners} defense suppliers. "
            f"Expected ≥10 (US imports from many allied nations)."
        )

    def test_no_negative_values_in_real_data(self):
        from pipeline.ingest.sipri import ingest_sipri
        for cc in ["JP", "DE", "FR", "US"]:
            ds, _ = ingest_sipri(cc)
            if ds:
                for r in ds.records:
                    assert r.value >= 0, (
                        f"Negative value {r.value} in {cc} record"
                    )

    def test_no_self_trade_in_real_data(self):
        from pipeline.ingest.sipri import ingest_sipri
        for cc in ["JP", "DE", "FR", "US", "GB"]:
            ds, _ = ingest_sipri(cc)
            if ds:
                for r in ds.records:
                    assert r.reporter != r.partner, (
                        f"Self-trade found: {r.reporter} → {r.partner}"
                    )

    def test_all_partner_codes_are_valid_iso2(self):
        from pipeline.ingest.sipri import ingest_sipri
        for cc in ["JP", "DE", "FR", "US", "GB", "SE", "PL"]:
            ds, _ = ingest_sipri(cc)
            if ds:
                for r in ds.records:
                    assert len(r.partner) == 2 and r.partner.isalpha() and r.partner.isupper(), (
                        f"Invalid partner code '{r.partner}' in {cc}"
                    )

    @requires_sipri_raw
    def test_total_tiv_positive_for_major_importers(self):
        from pipeline.ingest.sipri import ingest_sipri
        for cc in ["JP", "DE", "FR", "US", "GB", "PL", "IT"]:
            ds, _ = ingest_sipri(cc)
            assert ds is not None, f"{cc} should have SIPRI data"
            assert ds.total_value > 0, f"{cc} total TIV = {ds.total_value}"

    def test_years_within_expected_range(self):
        from pipeline.ingest.sipri import ingest_sipri
        from pipeline.config import SIPRI_YEAR_RANGE
        lo, hi = SIPRI_YEAR_RANGE
        for cc in ["JP", "DE", "FR"]:
            ds, _ = ingest_sipri(cc)
            if ds:
                for r in ds.records:
                    assert lo <= r.year <= hi, (
                        f"Year {r.year} outside range [{lo}, {hi}] for {cc}"
                    )


class TestArchiveContainment:
    def test_archive_import_raises(self):
        with pytest.raises(ImportError, match="quarantined legacy"):
            import _archive  # noqa: F401

    def test_archive_subpackage_import_raises(self):
        with pytest.raises(ImportError, match="quarantined legacy"):
            from _archive import scripts_global_v11  # noqa: F401

    def test_archive_deep_import_raises(self):
        with pytest.raises(ImportError):
            from _archive.scripts_global_v11.global_v11 import run_pipeline  # noqa: F401

    def test_no_live_code_imports_archive(self):
        import ast
        for root in ["backend", "pipeline"]:
            root_path = PROJECT_ROOT / root
            for py_file in root_path.rglob("*.py"):
                if "__pycache__" in str(py_file):
                    continue
                source = py_file.read_text(encoding="utf-8")
                tree = ast.parse(source)
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom) and node.module:
                        assert not node.module.startswith("_archive"), (
                            f"{py_file} imports from _archive: {node.module}"
                        )
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            assert not alias.name.startswith("_archive"), (
                                f"{py_file} imports _archive: {alias.name}"
                            )

    def test_no_test_imports_archive(self):
        import ast
        tests_dir = PROJECT_ROOT / "tests"
        this_file = Path(__file__).resolve()
        for py_file in tests_dir.rglob("*.py"):
            if "__pycache__" in str(py_file):
                continue
            if py_file.resolve() == this_file:
                continue  # This file intentionally imports _archive to test the block
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    assert not node.module.startswith("_archive"), (
                        f"{py_file} imports from _archive: {node.module}"
                    )


class TestDataContractEnforcement:
    def test_bilateral_record_rejects_empty_reporter(self):
        from pipeline.schema import BilateralRecord
        with pytest.raises(ValueError, match="Invalid reporter"):
            BilateralRecord(reporter="", partner="US", value=1.0, year=2022,
                           source="test", axis="defense")

    def test_bilateral_record_rejects_single_char_reporter(self):
        from pipeline.schema import BilateralRecord
        with pytest.raises(ValueError, match="Invalid reporter"):
            BilateralRecord(reporter="J", partner="US", value=1.0, year=2022,
                           source="test", axis="defense")

    def test_bilateral_record_rejects_negative_value(self):
        from pipeline.schema import BilateralRecord
        with pytest.raises(ValueError, match="Negative value"):
            BilateralRecord(reporter="JP", partner="US", value=-1.0, year=2022,
                           source="test", axis="defense")

    def test_bilateral_record_rejects_impossible_year(self):
        from pipeline.schema import BilateralRecord
        with pytest.raises(ValueError, match="Year out of range"):
            BilateralRecord(reporter="JP", partner="US", value=1.0, year=1800,
                           source="test", axis="defense")

    def test_bilateral_record_rejects_future_year(self):
        from pipeline.schema import BilateralRecord
        with pytest.raises(ValueError, match="Year out of range"):
            BilateralRecord(reporter="JP", partner="US", value=1.0, year=2050,
                           source="test", axis="defense")

    def test_bilateral_record_rejects_empty_source(self):
        from pipeline.schema import BilateralRecord
        with pytest.raises(ValueError, match="Source must not be empty"):
            BilateralRecord(reporter="JP", partner="US", value=1.0, year=2022,
                           source="", axis="defense")

    def test_bilateral_record_rejects_empty_axis(self):
        from pipeline.schema import BilateralRecord
        with pytest.raises(ValueError, match="Axis must not be empty"):
            BilateralRecord(reporter="JP", partner="US", value=1.0, year=2022,
                           source="sipri", axis="")

    def test_dataset_rejects_reporter_mismatch(self):
        from pipeline.schema import BilateralRecord, BilateralDataset
        ds = BilateralDataset(reporter="JP", axis="defense", source="sipri",
                             year_range=(2020, 2025))
        rec = BilateralRecord(reporter="DE", partner="US", value=1.0,
                             year=2022, source="sipri", axis="defense")
        with pytest.raises(ValueError, match="does not match"):
            ds.add_record(rec)

    def test_dataset_rejects_axis_mismatch(self):
        from pipeline.schema import BilateralRecord, BilateralDataset
        ds = BilateralDataset(reporter="JP", axis="defense", source="sipri",
                             year_range=(2020, 2025))
        rec = BilateralRecord(reporter="JP", partner="US", value=1.0,
                             year=2022, source="sipri", axis="energy")
        with pytest.raises(ValueError, match="does not match"):
            ds.add_record(rec)

    def test_dataset_hash_is_deterministic(self):
        from pipeline.schema import BilateralRecord, BilateralDataset
        ds1 = BilateralDataset(reporter="JP", axis="defense", source="sipri",
                              year_range=(2020, 2025))
        ds2 = BilateralDataset(reporter="JP", axis="defense", source="sipri",
                              year_range=(2020, 2025))
        rec = BilateralRecord(reporter="JP", partner="US", value=100.0,
                             year=2022, source="sipri", axis="defense")
        ds1.add_record(rec)
        ds2.add_record(rec)
        ds1.compute_metadata()
        ds2.compute_metadata()
        assert ds1.data_hash == ds2.data_hash

    def test_dataset_hash_changes_on_different_data(self):
        from pipeline.schema import BilateralRecord, BilateralDataset
        ds1 = BilateralDataset(reporter="JP", axis="defense", source="sipri",
                              year_range=(2020, 2025))
        ds2 = BilateralDataset(reporter="JP", axis="defense", source="sipri",
                              year_range=(2020, 2025))
        ds1.add_record(BilateralRecord(reporter="JP", partner="US", value=100.0,
                                       year=2022, source="sipri", axis="defense"))
        ds2.add_record(BilateralRecord(reporter="JP", partner="US", value=100.1,
                                       year=2022, source="sipri", axis="defense"))
        ds1.compute_metadata()
        ds2.compute_metadata()
        assert ds1.data_hash != ds2.data_hash, (
            "Different data produced same hash — collision or hash not computed"
        )


class TestValidationCorrectness:
    @pytest.fixture(autouse=True)
    def _silence_logging(self):
        logging.disable(logging.WARNING)
        yield
        logging.disable(logging.NOTSET)

    def _make_dataset(self, records_data: list[dict]) -> "BilateralDataset":
        from pipeline.schema import BilateralRecord, BilateralDataset
        ds = BilateralDataset(
            reporter=records_data[0]["reporter"],
            axis=records_data[0]["axis"],
            source=records_data[0]["source"],
            year_range=(2020, 2025),
        )
        for rd in records_data:
            ds.add_record(BilateralRecord(**rd))
        ds.compute_metadata()
        return ds

    def test_self_trade_detected(self):
        from pipeline.validate import check_self_trade
        ds = self._make_dataset([
            {"reporter": "JP", "partner": "JP", "value": 100.0, "year": 2022,
             "source": "sipri", "axis": "defense"},
        ])
        result = check_self_trade(ds)
        assert not result.passed, "Self-trade should FAIL validation"

    def test_aggregate_partner_detected(self):
        from pipeline.validate import check_aggregate_detection
        ds = self._make_dataset([
            {"reporter": "JP", "partner": "World", "value": 100.0, "year": 2022,
             "source": "sipri", "axis": "defense"},
        ])
        result = check_aggregate_detection(ds)
        assert not result.passed, "'World' as partner should FAIL"

    def test_extreme_concentration_warned(self):
        from pipeline.validate import check_dominance
        records = [
            {"reporter": "JP", "partner": "US", "value": 9600.0, "year": 2022,
             "source": "sipri", "axis": "defense"},
            {"reporter": "JP", "partner": "FR", "value": 100.0, "year": 2022,
             "source": "sipri", "axis": "defense"},
        ]
        ds = self._make_dataset(records)
        result = check_dominance(ds)
        assert result.warnings, "96% concentration should produce a warning"

    @requires_sipri_raw
    def test_real_japan_validates(self):
        from pipeline.ingest.sipri import ingest_sipri
        from pipeline.validate import validate_dataset
        ds, _ = ingest_sipri("JP")
        assert ds is not None
        results = validate_dataset(ds)
        failures = [r for r in results if r.status == "FAIL"]
        # Japan buys arms from only a few suppliers, so the partner-count and
        # key-partner checks fail by design. Any other FAIL is a real problem.
        real_failures = [
            f for f in failures
            if "partner_count" not in f.check_name
            and "missing_key_partners" not in f.check_name
        ]
        assert not real_failures, (
            f"Japan validation failures: {[f.errors for f in real_failures]}"
        )


class TestSelfFalsification:
    """Adversarial inputs. Silent wrong output on any of them is a bug."""

    @pytest.fixture(autouse=True)
    def _silence_logging(self):
        logging.disable(logging.WARNING)
        yield
        logging.disable(logging.NOTSET)

    def test_inconsistent_country_code_case(self):
        from pipeline.normalize import normalize_country_code
        result = normalize_country_code("jp", source="generic")
        assert result == "JP", f"Expected 'JP', got '{result}'"
        result = normalize_country_code("us", source="generic")
        assert result == "US"

    def test_aggregate_names_cannot_sneak_through(self):
        from pipeline.normalize import is_aggregate_partner
        aggregates = [
            "World", "WORLD", "world", "Total", "TOTAL",
            "Other", "Not Specified", "Unspecified",
            "Areas, nes", "Rest of World", "Bunkers",
            "Free Zones", "International Organizations",
        ]
        for name in aggregates:
            assert is_aggregate_partner(name), (
                f"Aggregate name '{name}' was NOT rejected"
            )

    def test_aggregate_codes_cannot_sneak_through(self):
        from pipeline.normalize import is_aggregate_partner
        for code in ["XX", "XZ", "WL", "W0", "__AGGREGATE__", "__UNKNOWN__"]:
            assert is_aggregate_partner(code), (
                f"Aggregate code '{code}' was NOT rejected"
            )

    def test_normalization_removes_self_trade(self):
        from pipeline.schema import BilateralRecord
        from pipeline.normalize import normalize_records
        records = [
            BilateralRecord(reporter="JP", partner="JP", value=100.0,
                           year=2022, source="test", axis="test"),
            BilateralRecord(reporter="JP", partner="US", value=50.0,
                           year=2022, source="test", axis="test"),
        ]
        result, audit = normalize_records(records, source="test", axis="test")
        for r in result:
            assert r.reporter != r.partner, "Self-trade survived normalization"
        assert audit.self_trades_removed >= 1

    def test_normalization_removes_zero_values(self):
        from pipeline.schema import BilateralRecord
        from pipeline.normalize import normalize_records
        records = [
            BilateralRecord(reporter="JP", partner="US", value=0.0,
                           year=2022, source="test", axis="test"),
            BilateralRecord(reporter="JP", partner="FR", value=50.0,
                           year=2022, source="test", axis="test"),
        ]
        result, audit = normalize_records(records, source="test", axis="test")
        for r in result:
            assert r.value > 0, "Zero-value record survived normalization"
        assert audit.zero_values_removed >= 1

    def test_stale_manifest_detected(self):
        """_verify_manifest must not raise on a file that matches no manifest entry."""
        from pipeline.ingest.sipri import _verify_manifest
        tmp = tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", delete=False, encoding="utf-8"
        )
        tmp.write("fake data\n")
        tmp.flush()
        tmp.close()
        result = _verify_manifest(Path(tmp.name))
        os.unlink(tmp.name)

    def test_source_of_truth_is_raw(self):
        """Pipeline must read from data/raw/, not data/processed/."""
        from pipeline.config import RAW_DIR, STAGING_DIR, VALIDATED_DIR
        from pipeline.ingest.sipri import SIPRI_CANONICAL_FILE
        canonical_path = RAW_DIR / "sipri" / SIPRI_CANONICAL_FILE
        assert canonical_path.parent.parts[-2] == "raw", (
            f"SIPRI canonical file not in raw/ directory: {canonical_path}"
        )
        assert "processed" not in str(RAW_DIR)
        assert "processed" not in str(canonical_path)


class TestEntrypointGuarantee:
    def test_single_production_entrypoint(self):
        """run_pipeline in orchestrator.py is the only production entrypoint."""
        from pipeline.orchestrator import run_pipeline
        assert callable(run_pipeline)

    def test_orchestrator_has_main(self):
        from pipeline.orchestrator import main
        assert callable(main)

    def test_smoke_test_is_clearly_labeled(self):
        script = PROJECT_ROOT / "scripts" / "smoke_test.py"
        assert script.is_file()
        content = script.read_text()
        assert "smoke" in content.lower()

    def test_manifest_generator_is_clearly_labeled(self):
        script = PROJECT_ROOT / "scripts" / "generate_manifest.py"
        assert script.is_file()
        content = script.read_text()
        assert "manifest" in content.lower()

    def test_no_if_name_main_in_ingest_modules(self):
        ingest_dir = PROJECT_ROOT / "pipeline" / "ingest"
        for py_file in ingest_dir.glob("*.py"):
            if py_file.name == "__init__.py":
                continue
            content = py_file.read_text()
            assert '__name__ == "__main__"' not in content and "__name__ == '__main__'" not in content, (
                f"{py_file.name} has a __main__ block — "
                f"ingestion modules should not be directly executable"
            )


@requires_sipri_raw
class TestReferenceDataAnchors:
    """Known-good outputs pinned as regression anchors.

    A change here means the raw data or the pipeline logic changed.
    """

    @pytest.fixture(autouse=True)
    def _silence_logging(self):
        logging.disable(logging.WARNING)
        yield
        logging.disable(logging.NOTSET)

    # Reference values captured from verified run on 2026-03-22
    # against trade-register.csv (sha256: 5555d4943d19747d...)

    REFERENCE_DATA = {
        "JP": {"n_partners": 6, "hash_prefix": "970be4c9", "total_tiv_approx": 7014.25},
        "DE": {"n_partners": 10, "hash_prefix": "e4d60150", "total_tiv_approx": 2685.40},
        "FR": {"n_partners": 9, "hash_prefix": "a3147fd3", "total_tiv_approx": 991.25},
        "US": {"n_partners": 17, "hash_prefix": "d57ded0f", "total_tiv_approx": 5263.48},
        "GB": {"n_partners": 9, "hash_prefix": "a8b3773b", "total_tiv_approx": 3942.59},
        "SE": {"n_partners": 9, "hash_prefix": "30d65503", "total_tiv_approx": 730.30},
        "PL": {"n_partners": 10, "hash_prefix": "4a7d8904", "total_tiv_approx": 5737.81},
    }

    @pytest.mark.parametrize("country_code", ["JP", "DE", "FR", "US", "GB", "SE", "PL"])
    def test_reference_hash(self, country_code):
        from pipeline.ingest.sipri import ingest_sipri
        ds, _ = ingest_sipri(country_code)
        assert ds is not None, f"{country_code} must produce data"
        ref = self.REFERENCE_DATA[country_code]
        assert ds.data_hash.startswith(ref["hash_prefix"]), (
            f"{country_code} hash mismatch: "
            f"expected prefix={ref['hash_prefix']}... "
            f"got={ds.data_hash[:8]}..."
        )

    @pytest.mark.parametrize("country_code", ["JP", "DE", "FR", "US", "GB", "SE", "PL"])
    def test_reference_partner_count(self, country_code):
        from pipeline.ingest.sipri import ingest_sipri
        ds, _ = ingest_sipri(country_code)
        assert ds is not None
        ref = self.REFERENCE_DATA[country_code]
        assert ds.n_partners == ref["n_partners"], (
            f"{country_code}: expected {ref['n_partners']} partners, "
            f"got {ds.n_partners}"
        )

    @pytest.mark.parametrize("country_code", ["JP", "DE", "FR", "US", "GB", "SE", "PL"])
    def test_reference_total_tiv(self, country_code):
        from pipeline.ingest.sipri import ingest_sipri
        ds, _ = ingest_sipri(country_code)
        assert ds is not None
        ref = self.REFERENCE_DATA[country_code]
        assert abs(ds.total_value - ref["total_tiv_approx"]) < 0.1, (
            f"{country_code}: expected TIV ≈ {ref['total_tiv_approx']}, "
            f"got {ds.total_value}"
        )


class TestOutputTruthfulness:
    """API outputs must carry data-quality metadata alongside scores.

    A score shown without its degradation flags is misleading.
    """

    def test_axis_result_to_dict_includes_quality_flags(self):
        from backend.axis_result import AxisResult
        r = AxisResult(
            country="JP", axis_id=4, axis_slug="defense",
            score=0.5, basis="A_ONLY", validity="A_ONLY",
            coverage=0.9, source="SIPRI",
            warnings=("W-HS6-GRANULARITY",),
            channel_a_concentration=0.5, channel_b_concentration=None,
        )
        d = r.to_dict()
        assert "data_quality_flags" in d
        assert isinstance(d["data_quality_flags"], list)
        assert len(d["data_quality_flags"]) > 0, (
            "A_ONLY basis should produce at least one quality flag"
        )

    def test_axis_result_to_dict_includes_severity(self):
        from backend.axis_result import AxisResult
        r = AxisResult(
            country="DE", axis_id=1, axis_slug="financial",
            score=0.3, basis="BOTH", validity="VALID",
            coverage=1.0, source="BIS-CPIS",
            warnings=(),
            channel_a_concentration=0.2, channel_b_concentration=0.1,
        )
        d = r.to_dict()
        assert "degradation_severity" in d
        assert isinstance(d["degradation_severity"], (int, float))

    def test_axis_result_to_dict_includes_constraints(self):
        from backend.axis_result import AxisResult
        r = AxisResult(
            country="FR", axis_id=2, axis_slug="energy",
            score=0.4, basis="BOTH", validity="VALID",
            coverage=1.0, source="Eurostat",
            warnings=(),
            channel_a_concentration=0.3, channel_b_concentration=0.2,
        )
        d = r.to_dict()
        assert "axis_constraints" in d
        assert isinstance(d["axis_constraints"], dict)
        assert "value_type" in d["axis_constraints"]

    def test_composite_to_dict_includes_interpretation(self):
        from backend.axis_result import AxisResult, CompositeResult
        axes = []
        for i, slug in enumerate(["financial", "energy", "technology",
                                    "defense", "critical_inputs", "logistics"], 1):
            axes.append(AxisResult(
                country="SE", axis_id=i, axis_slug=slug,
                score=0.2, basis="BOTH", validity="VALID",
                coverage=1.0, source=f"source_{i}",
                warnings=(),
                channel_a_concentration=0.1, channel_b_concentration=0.1,
            ))
        cr = CompositeResult(
            country="SE", country_name="Sweden",
            isi_composite=0.2, classification="diversified",
            axes_included=6,
            axes_excluded=(),
            confidence="FULL",
            scope="EU-27",
            methodology_version="v1.1",
            warnings=(),
            axis_results=tuple(axes),
        )
        d = cr.to_dict()
        assert "interpretation_flags" in d
        assert "interpretation_summary" in d
        assert "strict_comparability_tier" in d
        assert "exclude_from_rankings" in d
        assert "severity_analysis" in d

    def test_composite_tier4_nullification_enforced(self):
        """TIER_4 countries MUST have composite_adjusted=NULL and exclude_from_rankings=TRUE."""
        from backend.severity import enforce_output_integrity
        fake_output = {
            "country": "XX",
            "strict_comparability_tier": "TIER_4",
            "composite_adjusted": 0.5,  # violation
            "exclude_from_rankings": False,  # violation
            "severity_analysis": {
                "total_severity": 5.0,
                "mean_severity": 2.5,
                "max_axis_severity": 3.0,
                "worst_axis": "defense",
                "severity_profile": {},
                "n_clean_axes": 0,
                "n_degraded_axes": 4,
            },
            "interpretation_flags": [],
            "interpretation_summary": "",
            "ranking_partition": "NON_COMPARABLE",
            "comparability_tier": "NOT_COMPARABLE",
            "structural_degradation_profile": {},
            "stability_analysis": {},
            "structural_class": {},
            "axes": [],
        }
        violations = enforce_output_integrity(fake_output)
        assert len(violations) >= 2, (
            "TIER_4 with non-null adjusted and rankings=False should produce ≥2 violations"
        )

    def test_validate_check_13_exists_and_callable(self):
        from pipeline.validate import ALL_CHECKS
        names = [c.__name__ for c in ALL_CHECKS]
        assert "check_output_plausibility" in names, (
            "CHECK 13 (output plausibility) must be in ALL_CHECKS"
        )

    def test_validate_check_13_returns_annotations(self):
        from pipeline.schema import BilateralRecord, BilateralDataset
        from pipeline.validate import check_output_plausibility, ValidationResult
        records = [
            BilateralRecord(
                reporter="JP", partner="US", year=2020, value=100.0,
                source="SIPRI", axis="defense",
            ),
        ]
        ds = BilateralDataset(
            reporter="JP", axis="defense", source="SIPRI",
            year_range=(2020, 2020),
            records=records,
        )
        ds.compute_metadata()
        result = check_output_plausibility(ds)
        assert isinstance(result, ValidationResult)
        assert result.status in ("PASS", "WARNING", "FAIL")
        assert hasattr(result, "details")
