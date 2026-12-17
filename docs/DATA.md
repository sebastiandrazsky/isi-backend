# Data, snapshots and the pipeline

The EU-27 scores were computed by the v0.1 scripts now kept in `_archive/scripts_v01/`. They wrote one score CSV per axis to `data/processed/`, which is not committed. Each axis score is a Herfindahl-Hirschman index, the sum of squared partner shares. Technology, defense and critical inputs each build two channels from one dataset and take their plain mean. Finance and logistics weight their two channels by volume, and energy weights its gas, oil and solid-fuel scores by import volume. The composite is the unweighted mean of the six axis scores. `docs/ISI_V01_SPECIFICATION.md` specifies the model, and `docs/methodology/` has notes per axis.

Two exporters turn those CSVs into what the API serves. `_archive/export_isi_backend_v01.py` wrote the JSON files in `backend/v01/`, which the country, axis and `/isi` routes read. `backend/export_snapshot.py` writes a frozen snapshot under `backend/snapshots/{methodology}/{year}/`, which the history, diff and methodology routes read. A snapshot holds `isi.json` and one JSON file per country and per axis. `MANIFEST.json` lists the SHA-256 of each data file. `HASH_SUMMARY.json` holds one hash for the whole snapshot, and `SIGNATURE.json` is an Ed25519 signature of that hash.

Only `v1.0/2024` exists, and it has the same composite scores as `backend/v01/`. `backend/snapshots/registry.json` also lists a v1.1 methodology, but no v1.1 snapshot was ever exported. The export command:

```bash
python -m backend.export_snapshot --year 2024 --methodology v1.0
```

The exporter needs the CSVs in `data/processed/` and the private key in `ISI_SIGNING_PRIVATE_KEY` (or `--no-sign`). It refuses to overwrite an existing snapshot without `--force`. The public key that verification uses is in `backend/config/public_keys.json`. The committed snapshot dates from 21 February 2026. Since then the exporter has gained many per-country fields that the committed files lack, such as severity, governance, publishability and the arbiter verdict. About twenty modules in `backend/` exist to compute them, and another 18 are imported only by the tests; `docs/BACKEND_STRUCTURE.md` lists both groups.

`pipeline/` is a later ingestion layer (version 1.1) written to take the index beyond the EU. It reads bilateral source files from `data/raw/` (BIS banking statistics, IMF CPIS, UN Comtrade, SIPRI arms transfers, Eurostat freight), normalizes them, runs the 13 checks in `pipeline/validate.py` and writes `data/staging/`, `data/validated/` and `data/meta/`, with a run manifest in `data/audit/pipeline/`. Run it per country:

```bash
python -m pipeline.orchestrator JP --axes 1 4
```

With no country given it runs the EU-27 plus AU, CN, GB, JP, KR, NO and US. Raw files are not committed apart from one Comext extract in `data/raw/critical_inputs/`, so on a fresh clone the BIS, CPIS, SIPRI and freight sources report file not found. The Comtrade axes fall back to the public Comtrade API, which needs no key. The `JP` folders under `data/` hold a Japan run that covered finance, energy, technology and critical inputs; it recorded defense and logistics as structural limitations.

`python -m ISI_Paper.tools.results_pack` rebuilds the CSV and JSON exports and the LaTeX tables in `ISI_Paper/evidence_pack_results_v1.0_2024/` from the snapshot. Figures need matplotlib, which is not in the requirements, so the committed pack has none.

## Layout

- `backend/`: the API (`isi_api_v01.py`, `security.py`, `scenario.py`), the snapshot code (`export_snapshot.py`, `snapshot_resolver.py`, `snapshot_cache.py`, `snapshot_integrity.py`, `hashing.py`, `signing.py`, `verify_snapshot.py`), the governance modules the exporter runs, and the data in `v01/`, `snapshots/` and `config/`
- `pipeline/`: source modules in `ingest/`, country code normalization, validation and the runner
- `scripts/`: `smoke_test.py` and `generate_manifest.py`
- `tests/`: 2,826 tests in 62 files
- `docs/`: the specification, per-axis methodology notes, the API contract and design notes
- `ISI_Paper/`: the results pack builder and its output
- `_archive/`: the v0.1 axis scripts and exporter, a later per-axis script set in `scripts_global_v11/`, and the final per-axis scores as CSV
- `data/`: the Japan pipeline output, parser and aggregation audit tables, and the one committed raw extract
