"""Helpers to wipe derived outputs and check that ingestion is deterministic.

Source-of-truth rules:
    - data/raw/        canonical input, never generated
    - data/staging/    derived from raw by the pipeline
    - data/validated/  staging files that passed validation
    - data/meta/       metadata computed from raw and staging
    - data/audit/      audit logs from pipeline runs
    - _archive/        legacy code, never read

Reading staging, validated or meta as a source rather than as a cache is
a bug.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pipeline.config import (
    DATA_ROOT,
    RAW_DIR,
    STAGING_DIR,
    VALIDATED_DIR,
    META_DIR,
    AUDIT_DIR,
)

logger = logging.getLogger("pipeline.rebuild")


DERIVED_DIRS: tuple[Path, ...] = (
    STAGING_DIR,
    VALIDATED_DIR,
    # META_DIR is not wiped: it holds the canonical SIPRI manifest.
    AUDIT_DIR,
)


def verify_source_of_truth() -> list[str]:
    """Return source-of-truth violations, or an empty list.

    Checks that RAW_DIR and the SIPRI trade register exist, and that no
    ingest module uses STAGING_DIR or VALIDATED_DIR.
    """
    violations: list[str] = []

    if not RAW_DIR.is_dir():
        violations.append(f"RAW_DIR does not exist: {RAW_DIR}")

    sipri_canonical = RAW_DIR / "sipri" / "trade-register.csv"
    if not sipri_canonical.is_file():
        violations.append(f"SIPRI canonical file missing: {sipri_canonical}")

    import ast
    ingest_dir = RAW_DIR.parent.parent / "pipeline" / "ingest"
    for py_file in ingest_dir.glob("*.py"):
        if py_file.name == "__init__.py":
            continue
        source = py_file.read_text(encoding="utf-8")
        if "STAGING_DIR" in source or "VALIDATED_DIR" in source:
            # Only Name nodes are flagged, so an import alone does not count.
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, ast.Name):
                    if node.id in ("STAGING_DIR", "VALIDATED_DIR"):
                        violations.append(
                            f"{py_file.name} references {node.id} — "
                            f"ingestion must read from RAW_DIR only"
                        )

    return violations


def wipe_derived(reporter: str | None = None) -> dict[str, int]:
    """Delete derived outputs before a clean rebuild.

    Args:
        reporter: If set, wipe only this reporter's outputs; if None, wipe
            everything in DERIVED_DIRS.

    Returns:
        {directory: number of files deleted}.
    """
    stats: dict[str, int] = {}
    for derived_dir in DERIVED_DIRS:
        if not derived_dir.is_dir():
            stats[str(derived_dir)] = 0
            continue

        if reporter:
            target = derived_dir / reporter
            if target.is_dir():
                count = sum(1 for _ in target.rglob("*") if _.is_file())
                shutil.rmtree(target)
                stats[str(target)] = count
            else:
                stats[str(target)] = 0
        else:
            count = sum(1 for _ in derived_dir.rglob("*") if _.is_file())
            for child in derived_dir.iterdir():
                if child.is_dir():
                    shutil.rmtree(child)
                elif child.is_file():
                    child.unlink()
            stats[str(derived_dir)] = count

    return stats


@dataclass
class ReproducibilityResult:
    reporter: str
    axis: str
    source: str
    run1_hash: str
    run2_hash: str
    run1_records: int
    run2_records: int
    run1_total: float
    run2_total: float
    deterministic: bool
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "reporter": self.reporter,
            "axis": self.axis,
            "source": self.source,
            "run1_hash": self.run1_hash[:16],
            "run2_hash": self.run2_hash[:16],
            "run1_records": self.run1_records,
            "run2_records": self.run2_records,
            "run1_total": round(self.run1_total, 4),
            "run2_total": round(self.run2_total, 4),
            "deterministic": self.deterministic,
            "details": self.details,
        }


def verify_reproducibility_sipri(
    reporters: list[str],
) -> list[ReproducibilityResult]:
    """Ingest SIPRI twice per reporter and compare hash, record count and total.

    Any mismatch means ingestion is not deterministic.
    """
    from pipeline.ingest.sipri import ingest_sipri

    results: list[ReproducibilityResult] = []
    for cc in reporters:
        ds1, stats1 = ingest_sipri(cc)
        ds2, stats2 = ingest_sipri(cc)

        if ds1 is None and ds2 is None:
            results.append(ReproducibilityResult(
                reporter=cc, axis="defense", source="sipri",
                run1_hash="", run2_hash="",
                run1_records=0, run2_records=0,
                run1_total=0.0, run2_total=0.0,
                deterministic=True,
                details={"note": "Both runs produced no data"},
            ))
            continue

        if ds1 is None or ds2 is None:
            results.append(ReproducibilityResult(
                reporter=cc, axis="defense", source="sipri",
                run1_hash=ds1.data_hash if ds1 else "",
                run2_hash=ds2.data_hash if ds2 else "",
                run1_records=len(ds1.records) if ds1 else 0,
                run2_records=len(ds2.records) if ds2 else 0,
                run1_total=ds1.total_value if ds1 else 0.0,
                run2_total=ds2.total_value if ds2 else 0.0,
                deterministic=False,
                details={"error": "One run produced data, the other did not"},
            ))
            continue

        match = (
            ds1.data_hash == ds2.data_hash
            and len(ds1.records) == len(ds2.records)
            and ds1.total_value == ds2.total_value
        )

        results.append(ReproducibilityResult(
            reporter=cc, axis="defense", source="sipri",
            run1_hash=ds1.data_hash,
            run2_hash=ds2.data_hash,
            run1_records=len(ds1.records),
            run2_records=len(ds2.records),
            run1_total=ds1.total_value,
            run2_total=ds2.total_value,
            deterministic=match,
        ))

    return results


def verify_reproducibility_full(
    reporters: list[str],
) -> dict[str, Any]:
    """Run the source-of-truth check and the SIPRI reproducibility check.

    Nothing is wiped. Returns a report dict with the violations, the
    per-reporter results and summary counts.
    """
    sot_violations = verify_source_of_truth()

    sipri_results = verify_reproducibility_sipri(reporters)

    all_deterministic = all(r.deterministic for r in sipri_results)

    return {
        "source_of_truth_violations": sot_violations,
        "sipri_results": [r.to_dict() for r in sipri_results],
        "all_deterministic": all_deterministic,
        "n_reporters": len(reporters),
        "n_deterministic": sum(1 for r in sipri_results if r.deterministic),
        "n_non_deterministic": sum(1 for r in sipri_results if not r.deterministic),
    }
