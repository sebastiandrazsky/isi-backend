# Backend structure

A map of the Python code in `backend/`, `pipeline/`, `scripts/` and `ISI_Paper/tools/`, grouped by what runs it. Where this file and the code disagree, the code is right.

## Entry points

```bash
make dev                                                   # API, backend/isi_api_v01.py
python -m backend.export_snapshot --year 2024 --methodology v1.0
python -m backend.verify_snapshot --methodology v1.0 --year 2024
python -m backend.reproduce_snapshot --methodology v1.0 --year 2024   # re-exports and compares; needs data/processed/
python -m pipeline.orchestrator JP --axes 1 4
python -m ISI_Paper.tools.results_pack
python scripts/generate_manifest.py
python scripts/smoke_test.py
```

## API process

These modules are loaded when the API starts or when a route needs them.

| Module | Role |
|---|---|
| `isi_api_v01.py` | FastAPI app, routes, CORS, rate limits, startup checks |
| `security.py` | Middleware for security headers, request size limits, request IDs and ETags; JSON request logging; the `MANIFEST.json` check for `backend/v01/` |
| `scenario.py` | `POST /scenario`: scales axis scores by at most 20% and recomputes composite and rank |
| `snapshot_resolver.py` | Maps a (methodology, year) pair to a snapshot directory |
| `snapshot_cache.py` | Thread-safe, bounded LRU cache of snapshot files, with mtime tamper checks |
| `snapshot_diff.py` | Per-country diff of two snapshots, used by `/diff`, with two helper modules that track which outputs depend on which axes |
| `snapshot_integrity.py` | Validates a snapshot directory: file list, manifest, hashes, invariants, signature |
| `methodology.py` | Reads `backend/snapshots/registry.json`; classification bands and the composite formula |
| `hashing.py` | Deterministic hashes of snapshot computations |
| `immutability.py` | Checks that snapshot files are read-only on disk |
| `log_sanitizer.py` | Strips absolute paths and connection URLs from log text |
| `constants.py` | Shared constants: EU-27 codes, axis count, rounding precision, scenario bounds |

The country, axis and `/isi` routes read the JSON in `backend/v01/`. The history, diff and methodology routes read `backend/snapshots/`. `POST /scenario` reads `backend/v01/isi.json` unless the request names a year or methodology.

## Snapshot export

`export_snapshot.py` reads one score CSV per axis from `data/processed/` and writes `isi.json`, 27 country files and 6 axis files to a temp directory. It then writes `MANIFEST.json`, `HASH_SUMMARY.json` and, unless `--no-sign` is given, `SIGNATURE.json` (signed with the key in `ISI_SIGNING_PRIVATE_KEY`). It verifies the result, moves it into `backend/snapshots/{methodology}/{year}/` and makes the files read-only.

For each country the exporter runs these steps in order, and the result of each becomes a field in the country file:

1. `governance.py`: axis confidence, then `severity.py` for per-axis and country severity and a comparability tier, then the country's governance tier
2. `falsification.py`: checks the governance output against known facts about the country
3. `eligibility.py`: decision usability
4. `external_validation.py` with `benchmark_registry.py`: compares axis scores with 11 external benchmarks
5. `construct_enforcement.py`, `benchmark_mapping_audit.py`, `alignment_sensitivity.py`
6. `invariants.py`: structural invariant checks
7. `failure_visibility.py`: one block listing the country's limitations
8. `reality_conflicts.py`: conflicts between the internal classification and external evidence
9. `enforcement_matrix.py`, then `truth_resolver.py`: a consequence for each detected problem, then one value per exported field
10. `publishability.py`, then `epistemic_arbiter.py` (with `epistemic_bounds.py`, `causal_graph.py` and `calibration_config.py`): a final verdict, which can hide the country's rank

The committed `v1.0/2024` snapshot was exported on 21 February 2026, before steps 1 to 10 were added, so its country files have none of these fields.

`signing.py` holds the Ed25519 code. The public key is in `backend/config/public_keys.json`.

## Governance tiers

`governance.py` assigns each country one of four tiers. `_determine_governance_tier` has the exact rules.

| Tier | Main conditions | Effect |
|---|---|---|
| `FULLY_COMPARABLE` | all 6 axes, no producer inversions, primary logistics data, TIER_1 severity | ranked and compared |
| `PARTIALLY_COMPARABLE` | 4 or 5 axes, one inversion, missing or proxy logistics, or TIER_2 severity | ranked if eligible, with a caveat |
| `LOW_CONFIDENCE` | 2 or more inversions, TIER_3 severity or weak axis confidence | composite computed, not ranked |
| `NON_COMPARABLE` | fewer than 4 axes, 3 or more inversions, or TIER_4 severity | composite suppressed |

Constants in `governance.py`: 6 per-axis confidence baselines, 9 confidence penalty types, `MIN_AXES_FOR_COMPOSITE = 4`, `MIN_AXES_FOR_RANKING = 5`, `MIN_MEAN_CONFIDENCE_FOR_RANKING = 0.45`, `LOGISTICS_PROXY_CONFIDENCE_CAP = 0.40`, `MAX_INVERTED_AXES_FOR_COMPARABLE = 2`, and `PRODUCER_INVERSION_REGISTRY` with 8 countries.

`eligibility.py` answers four questions per country with `can_compile`, `can_rate`, `can_rank` and `can_compare`, and `classify_country` combines them. The first builds an axis readiness matrix from source coverage sets (`BIS_REPORTERS`, `CPIS_PARTICIPANTS`, `COMTRADE_REPORTERS`, `SIPRI_LIKELY_IMPORTERS`, `EUROSTAT_LOGISTICS_COUNTRIES`, `SANCTIONS_DISTORTED`). The other three simulate governance. `calibration.py` has an older `EligibilityClass` and `get_country_eligibility_registry()`; `eligibility.py` replaced them.

## Modules only the tests import

Nothing outside `tests/` imports these 18 modules, so neither the API nor the exporter runs them.

`audit_replay.py`, `authority_conflicts.py`, `authority_precedence.py`, `cache.py`, `calibration.py`, `complexity_budget.py`, `epistemic_hierarchy.py`, `epistemic_invariants.py`, `epistemic_override.py`, `external_authority_registry.py`, `failure_severity.py`, `hardening.py`, `layer_pipeline.py`, `layer_result.py`, `observability.py`, `permitted_scope.py`, `provenance.py`, `threshold_registry.py`

`axis_result.py` and `scope.py` are used by the archived scripts in `_archive/scripts_global_v11/`, and `scope.py` also by `severity.py` and `pipeline/config.py`.

## Pipeline

| Module | Role |
|---|---|
| `config.py` | Paths, the axis registry, source list, thresholds and country code mappings |
| `schema.py` | `BilateralRecord` and `BilateralDataset`, the shape every source is converted to |
| `status.py` | Status enums for ingestion, validation and axis results |
| `normalize.py` | Country code normalization, aggregate-partner filtering, HS code to category mapping |
| `validate.py` | 13 structural and economic checks on a dataset |
| `orchestrator.py` | Runs ingest, validate and export per reporter and axis, and writes a run manifest |
| `rebuild.py` | Wipes derived outputs and checks that ingestion is deterministic |
| `ingest/bis_lbs.py`, `ingest/imf_cpis.py` | Financial axis |
| `ingest/comtrade.py` | Energy, technology and critical inputs, from a local CSV or the public Comtrade API |
| `ingest/sipri.py` | Defense axis |
| `ingest/logistics.py` | Logistics axis from Eurostat, EU-27 reporters only |

Pipeline output lands in `data/staging/`, `data/validated/` and `data/meta/`, one folder per reporter and axis. The EU-27 scores the API serves did not come from this pipeline. They came from the v0.1 scripts in `_archive/scripts_v01/`.

## Scripts and results pack

`scripts/generate_manifest.py` writes `backend/v01/MANIFEST.json`. `scripts/smoke_test.py` starts the API on port 8099 and checks core routes and headers.

`ISI_Paper/tools/results_pack/` builds `ISI_Paper/evidence_pack_results_v1.0_2024/` from the snapshot. `derive.py` computes rankings, summary statistics, correlations and axis drivers. `render.py` writes the LaTeX tables, plus figures when matplotlib is installed, and `io_utils.py` loads and hashes files.
