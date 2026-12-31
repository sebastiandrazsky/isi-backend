# isi-backend

Data pipelines and a read-only HTTP API for the International Sovereignty Index (ISI). For each EU-27 country, the index measures how concentrated its foreign partners are on six axes: finance (foreign creditors), energy, technology (semiconductors), defense equipment, critical raw materials and freight logistics. A score near 0 means imports or holdings are spread over many partners. A score of 1 means a single partner accounts for all of them.

The scores for reference year 2024 are committed next to the code. Composites run from 0.236 for France to 0.517 for Malta. The dashboard that reads this API is at [isi.internationalsovereignty.org](https://isi.internationalsovereignty.org). The repository is archived.

## Install

Python 3.11 or newer.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt pytest
```

## Usage

```bash
make dev                              # API on port 8000, docs at /docs
curl localhost:8000/country/DE/axes
```

`make prod` runs the same app under gunicorn. The Docker image binds to `$PORT`, which has no default, so pass it: `docker run -e PORT=8080 -p 8080:8080 <image>`.

The routes serve countries, axes, the composite (`/isi`) and methodology history. `POST /scenario` recomputes one country's composite after scaling its axis scores by up to 20% each, and stores nothing. [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) lists every route, the environment variables, and the rate limits and headers.

## How it works

Each axis score is a Herfindahl-Hirschman index, the sum of squared partner shares. The composite is the unweighted mean of the six. The v0.1 scripts in `_archive/scripts_v01/` computed the 2024 scores. `backend/export_snapshot.py` froze them into `backend/snapshots/v1.0/2024/`, where a manifest records the SHA-256 of each file and an Ed25519 key signs the whole set.

`pipeline/` came later, to take the index beyond the EU. It reads bilateral source files from BIS, IMF CPIS, UN Comtrade, SIPRI and Eurostat, runs 13 validation checks and writes staged and validated data per country. Most raw files are not committed.

[docs/DATA.md](docs/DATA.md) covers the snapshot format, the export command, the pipeline and the repository layout. `docs/ISI_V01_SPECIFICATION.md` specifies the model.

## Tests

```bash
python -m pytest tests/
python -m backend.verify_snapshot --methodology v1.0 --year 2024
```

The suite has 2,826 tests. On a fresh clone 45 of them skip, because they need the SIPRI trade register (not in the repository) or a read-only snapshot as in the Docker image. One is marked as an expected failure: it documents a rounding bug in how failed axes are weighted. `verify_snapshot` recomputes every hash in the committed snapshot and checks the signature.

CI runs the suite and the snapshot checks, ruff limited to syntax errors and undefined names, and bandit.

## License

Proprietary, all rights reserved (Panargus / Burvolapp Architecture).
