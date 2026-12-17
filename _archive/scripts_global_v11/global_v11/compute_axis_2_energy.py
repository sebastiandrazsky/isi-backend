#!/usr/bin/env python3
"""ISI v1.1 Axis 2 (energy import dependency) for the global expansion countries.

Norway can appear in Eurostat energy data (EFTA reporting); if it is in the
v1.0 energy output, that score is used as is. AU, CN, GB, JP, KR and US need
UN Comtrade fuel imports, parsed by parse_comtrade.py.

The v1.0 energy pipeline does not filter to EU-27, so any country Eurostat
covers already has a score in energy_dependency_2024.csv.

For country i and fuel f, C_i^f is the HHI of supplier shares and W_i^f the
import volume:
  EnergyDependency_i = SUM_f [C_i^f * W_i^f] / SUM_f W_i^f

Producer inversion applies: US, AU and NO are major energy exporters.

Inputs:
  data/processed/energy/energy_dependency_2024.csv (Eurostat path, if countries present)
  data/processed/global_v11/energy/comtrade_energy_fuels_2022_2024_flat.csv (Comtrade path)

Output:
  data/processed/global_v11/axis_2_energy.json
"""

from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backend.axis_result import AxisResult, make_invalid_axis, validate_axis_result
from backend.constants import ROUND_PRECISION
from backend.scope import (
    PHASE1_EXPANSION_CODES,
    get_scope_sorted,
    is_producer_inverted,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
EUROSTAT_ENERGY_FILE = PROJECT_ROOT / "data" / "processed" / "energy" / "energy_dependency_2024.csv"
COMTRADE_FLAT_DIR = PROJECT_ROOT / "data" / "processed" / "global_v11" / "energy"
OUT_DIR = PROJECT_ROOT / "data" / "processed" / "global_v11"

SCOPE_ID = "PHASE1-7"
METHODOLOGY = "v1.1"
BOUND_TOL = 1e-9


def load_eurostat_energy_scores() -> dict[str, float]:
    """Return {geo: energy_dependency} from the v1.0 output, for the Phase 1
    countries that Eurostat happens to cover."""
    scores: dict[str, float] = {}

    if not EUROSTAT_ENERGY_FILE.is_file():
        return scores

    with open(EUROSTAT_ENERGY_FILE, "r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            geo = row["geo"].strip()
            if geo in PHASE1_EXPANSION_CODES:
                scores[geo] = float(row["energy_dependency"])

    return scores


def compute_energy_from_comtrade(flat_path: Path) -> dict[str, float]:
    """Return {geo: energy_dependency} from the Comtrade flat file.

    Same weighted-HHI method as v1.0, with the HS-4 prefix standing in for
    fuel type.
    """
    if not flat_path.is_file():
        return {}

    triple: defaultdict[tuple[str, str, str], float] = defaultdict(float)

    HS4_TO_FUEL = {
        "2701": "coal",
        "2709": "crude_oil",
        "2710": "petroleum_products",
        "2711": "natural_gas",
        "2716": "electricity",
    }

    with open(flat_path, "r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            reporter = row["reporter"].strip()
            partner = row["partner"].strip()
            code = row["product_code"].strip()
            value = float(row["value"])

            if reporter not in PHASE1_EXPANSION_CODES:
                continue
            if value <= 0:
                continue

            hs4 = code[:4]
            fuel = HS4_TO_FUEL.get(hs4)
            if fuel is None:
                continue

            triple[(reporter, fuel, partner)] += value

    fuel_totals: defaultdict[tuple[str, str], float] = defaultdict(float)
    for (rep, fuel, _partner), val in triple.items():
        fuel_totals[(rep, fuel)] += val

    fuel_hhi: dict[tuple[str, str], float] = {}
    for (rep, fuel), total in fuel_totals.items():
        if total <= 0:
            continue
        hhi = 0.0
        for (r, f, p), val in triple.items():
            if r == rep and f == fuel:
                share = val / total
                hhi += share ** 2
        fuel_hhi[(rep, fuel)] = hhi

    scores: dict[str, float] = {}
    reporters = {rep for (rep, _) in fuel_totals}

    for rep in reporters:
        numerator = 0.0
        denominator = 0.0
        for (r, f), total in fuel_totals.items():
            if r == rep and (r, f) in fuel_hhi:
                numerator += fuel_hhi[(r, f)] * total
                denominator += total
        if denominator > 0:
            scores[rep] = numerator / denominator

    return scores


def compute_axis_2() -> list[AxisResult]:
    # Eurostat takes precedence; Comtrade fills the rest.
    eurostat_scores = load_eurostat_energy_scores()

    comtrade_flat = COMTRADE_FLAT_DIR / "comtrade_energy_fuels_2022_2024_flat.csv"
    comtrade_scores = compute_energy_from_comtrade(comtrade_flat)

    results: list[AxisResult] = []
    countries = get_scope_sorted(SCOPE_ID)

    for country in countries:
        warnings: list[str] = []

        if is_producer_inverted(country, 2):
            warnings.append("W-PRODUCER-INVERSION")

        score = None
        source = ""

        if country in eurostat_scores:
            score = eurostat_scores[country]
            source = "EUROSTAT_ENERGY_2024"
        elif country in comtrade_scores:
            score = comtrade_scores[country]
            source = "COMTRADE_ENERGY_2022_2024"
            warnings.append("W-HS6-GRANULARITY")  # Comtrade = HS6, not full Eurostat detail
        else:
            result = make_invalid_axis(
                country=country,
                axis_id=2,
                source="NONE",
                warnings=tuple(warnings + ["No energy import data available"]),
            )
            validate_axis_result(result)
            results.append(result)
            continue

        if score < -BOUND_TOL or score > 1.0 + BOUND_TOL:
            print(
                f"FATAL: Axis 2 score out of bounds for {country}: {score}",
                file=sys.stderr,
            )
            sys.exit(1)
        score = round(max(0.0, min(1.0, score)), ROUND_PRECISION)

        # Energy has no structural Channel B. basis="BOTH" is reserved for the
        # full fuel-weighted method (Eurostat, all fuel types). Coarser
        # Comtrade scores get A_ONLY so they are not read as comparable.
        if source == "EUROSTAT_ENERGY_2024":
            basis = "BOTH"
            validity = "VALID"
        else:
            basis = "A_ONLY"
            validity = "A_ONLY"
            warnings.append(
                "W-SINGLE-CHANNEL-ENERGY: Comtrade HS-6 fuel mapping "
                "does not replicate full Eurostat fuel-type granularity"
            )

        result = AxisResult(
            country=country,
            axis_id=2,
            axis_slug="energy",
            score=score,
            basis=basis,
            validity=validity,
            coverage=None,
            source=source,
            warnings=tuple(warnings),
            channel_a_concentration=round(score, ROUND_PRECISION),  # single channel = score
            channel_b_concentration=None,
        )
        validate_axis_result(result)
        results.append(result)

    return results


def main() -> None:
    print("=" * 68)
    print("ISI v1.1 — Axis 2: Energy Sovereignty (Global Phase 1)")
    print("=" * 68)
    print()

    results = compute_axis_2()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUT_DIR / "axis_2_energy.json"

    output = {
        "axis_id": 2,
        "axis_slug": "energy",
        "methodology_version": METHODOLOGY,
        "scope": SCOPE_ID,
        "source": "EUROSTAT_ENERGY_2024+COMTRADE_ENERGY_2022_2024",
        "countries": [r.to_dict() for r in results],
    }

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False, sort_keys=True)
        f.write("\n")

    print(f"Results written to {out_path}")
    print()

    for r in results:
        status = f"{r.score:.8f}" if r.score is not None else "INVALID"
        warns = f"  [{', '.join(r.warnings)}]" if r.warnings else ""
        print(f"  {r.country}  score={status}  basis={r.basis}  validity={r.validity}  src={r.source}{warns}")

    valid = sum(1 for r in results if r.validity == "VALID")
    invalid = sum(1 for r in results if r.validity == "INVALID")
    print()
    print(f"Summary: VALID={valid}  INVALID={invalid}")


if __name__ == "__main__":
    main()
