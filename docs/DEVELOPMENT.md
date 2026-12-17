# Running and testing isi-backend

## Server

`make prod` runs the same app under gunicorn with two workers. Docs are off in prod unless `ENABLE_DOCS=1`. The Dockerfile also uses gunicorn and binds to `$PORT`, which has no default, so pass it: `docker run -e PORT=8080 -p 8080:8080 <image>`. The image holds only `backend/` and the runtime requirements. It runs as a non-root user, and the snapshot files in it are read-only. The deployment target was Railway, which builds the Dockerfile and sets `PORT`.

Routes:

- `GET /` returns the metadata in `backend/v01/meta.json`
- `GET /countries`, `/country/{code}`, `/country/{code}/axes`, `/country/{code}/axis/{axis_id}`
- `GET /axes`, `/axis/{axis_id}`, `/isi`
- `GET /methodology/versions`, `/country/{code}/history`, `/diff/{version_a}/{version_b}`
- `POST /scenario` recomputes one country's composite and rank after scaling its axis scores up or down by at most 20% each, and stores nothing; `GET /scenario/schema` shows the request format
- `GET /health` always returns 200 with a fixed body; `GET /ready` reports whether the data is present and passed its manifest check

`/diff` compares two snapshot years. Only 2024 exists, so it has nothing to compare and returns an error.

`docs/api/isi_api_contract_v01.md` documents `/`, `/health` and the country, axis and `/isi` routes in detail. Its `/health` section is out of date: the data checks it describes moved to `/ready`.

Environment variables:

- `ENV`: `dev` or `prod` (default `prod`); sets docs, the HSTS header and log level
- `ALLOWED_ORIGINS`: comma-separated origins added to the CORS allowlist built into `backend/isi_api_v01.py`
- `ENABLE_DOCS=1`: serve `/docs`, `/redoc` and `/openapi.json` in prod
- `REQUIRE_DATA=1`: exit at startup if `backend/v01/` is missing or fails its `MANIFEST.json` check (without it the API starts and `/ready` returns `"ready": false`)
- `REDIS_URL`: keep rate-limit counters in Redis, shared across workers, instead of in each process's memory
- `SNAPSHOT_STRICT_VALIDATION=1`: validate the latest snapshot at startup and exit if it fails
- `ENABLE_INTERNAL_VERIFY=1`: add `GET /_internal/snapshot/verify`, which returns the integrity report for a snapshot

Every response carries `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` and a Permissions-Policy, plus HSTS in prod. Rate limits are per client address and set per route, from 20 requests a minute on `/diff` to 120 on `/isi`; most data routes allow 30. Request bodies over 4 KB and headers over 16 KB are rejected. Each request is logged as one JSON line with a truncated client IP and a request ID, which is also returned in `X-Request-ID`. Unhandled errors return a generic 500 with no stack trace. `docs/SECURITY_MODEL.md` has the threat model and the mitigations for path traversal, file tampering, error disclosure and denial of service.

## Tests on a fresh clone

On a fresh clone, 45 tests skip and one is an expected failure:

- 44 tests read the SIPRI trade register at `data/raw/sipri/trade-register.csv`, which is not in the repository, and skip without it. `data/meta/sipri_manifest.json` records the export they were written against (downloaded 22 March 2026) and its SHA-256. One test checks the file against that hash and others pin values computed from it, so a newer download from SIPRI fails them.
- `test_committed_snapshot_immutable` expects the snapshot files to be read-only, as they are in the Docker image, and skips while they are writable. Run `chmod -R a-w backend/snapshots/v1.0/2024` first, and `chmod -R u+w` to undo it.
- `test_equal_weights_three_axes_degrade` documents a bug. Six weights of 1/6 add up to slightly less than 1, so three failed axes count as just over half the weight and the composite is suppressed instead of degraded.

## Makefile

Makefile targets:

- `make lint` runs ruff on `backend/`
- `make security` runs bandit on `backend/`
- `make audit` runs pip-audit on `requirements.txt`
- `make ci` runs those three and an import check
- `make smoke` boots the API on port 8099 and checks core routes and headers
- `make manifest` rewrites `backend/v01/MANIFEST.json`
- `make clean` deletes `__pycache__` folders and `.pyc` files

As archived, lint, security, audit and smoke all exit non-zero. Ruff and bandit report findings in `backend/`, pip-audit reports known vulnerabilities in starlette 0.41.3 (the newest version fastapi 0.115.6 allows), and the smoke test still expects `/health` to return the data fields that moved to `/ready`. CI limits ruff to syntax errors and undefined names, skips bandit checks B104 and B110, and does not run pip-audit.
