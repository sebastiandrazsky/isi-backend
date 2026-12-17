#!/usr/bin/env python3
"""
Read-only ISI API.

Serves the JSON files written by export_snapshot.py, with no database and
no recomputation. A missing file means the exporter has not been run.
POST /scenario runs a bounded what-if simulation, by default on the same
isi.json that GET /isi serves.

Environment variables:
    ENV                     "dev" or "prod" (default "prod")
    ALLOWED_ORIGINS         extra comma-separated CORS origins
    ENABLE_DOCS             "1" to serve /docs in prod
    REQUIRE_DATA            "1" to exit at startup if backend/v01 is missing or corrupt
    REDIS_URL               optional Redis URL for shared rate-limit counters
    ENABLE_INTERNAL_VERIFY  "1" to register /_internal/snapshot/verify
"""

from __future__ import annotations

import json
import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.exceptions import RequestValidationError
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import JSONResponse
    from starlette.middleware.gzip import GZipMiddleware
except ImportError:
    print(
        "FATAL: FastAPI not installed. Install with:\n"
        "  pip install -r requirements.txt\n",
        file=sys.stderr,
    )
    sys.exit(1)

try:
    from slowapi import Limiter
    from slowapi.errors import RateLimitExceeded
    from slowapi.util import get_remote_address
except ImportError:
    print(
        "FATAL: slowapi not installed. Install with:\n"
        "  pip install -r requirements.txt\n",
        file=sys.stderr,
    )
    sys.exit(1)

from backend.security import (  # noqa: I001
    ETagMiddleware,
    RequestIdMiddleware,
    RequestSizeLimitMiddleware,
    SecurityHeadersMiddleware,
    verify_manifest,
)

from backend.constants import (  # noqa: I001, E402
    CANONICAL_AXIS_KEYS as _CANONICAL_AXIS_KEYS_CHECK,
    COUNTRY_NAMES,
    ISI_AXIS_KEYS,
    NUM_AXES,
    ROUND_PRECISION,
)

from backend.scenario import (  # noqa: I001, E402
    CANONICAL_AXIS_KEYS,
    MAX_ADJUSTMENT,
    SCENARIO_VERSION,
    ScenarioRequest,
    ScenarioResponse,
    simulate,
)

from backend.methodology import (  # noqa: I001, E402
    get_latest_methodology_version,
    get_latest_year,
    get_methodology,
    get_years_available,
)

from backend.snapshot_resolver import (  # noqa: I001, E402
    SnapshotNotFoundError,
    resolve_snapshot,
)

from backend.snapshot_diff import (  # noqa: I001, E402
    compare_snapshots,
    load_snapshot_country,
    _isi_country_map,
)

from backend.snapshot_cache import SnapshotCache  # noqa: I001, E402

from backend.constants import (  # noqa: I001, E402
    EU27_SORTED,
    EU27_CODES,
    NUM_AXES,
    COUNTRY_CODE_RE as _COUNTRY_RE,
)


# Most call sites log a json.dumps(...) payload, so the format is the bare message.
_log_level = logging.DEBUG if os.getenv("ENV", "prod") == "dev" else logging.INFO
logging.basicConfig(
    level=_log_level,
    format="%(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("isi.api")


ENV = os.getenv("ENV", "prod").lower().strip()
ALLOWED_ORIGINS_RAW = os.getenv("ALLOWED_ORIGINS", "").strip()
ENABLE_DOCS = os.getenv("ENABLE_DOCS", "").strip() == "1"
REQUIRE_DATA = os.getenv("REQUIRE_DATA", "").strip() == "1"
REDIS_URL = os.getenv("REDIS_URL", "").strip() or None


BACKEND_ROOT = Path(__file__).resolve().parent / "v01"

EU27 = EU27_SORTED
EU27_SET = EU27_CODES

VALID_AXES = set(range(1, NUM_AXES + 1))


_rate_storage: str | None = REDIS_URL if REDIS_URL else "memory://"

limiter = Limiter(
    key_func=get_remote_address,
    default_limits=["120/minute"],
    storage_uri=_rate_storage,
    strategy="fixed-window",
)


def _build_docs_kwargs() -> dict[str, Any]:
    if ENV == "prod" and not ENABLE_DOCS:
        return {"docs_url": None, "redoc_url": None, "openapi_url": None}
    return {"docs_url": "/docs", "redoc_url": "/redoc"}


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Check backend data and the manifest at startup.

    Exits the process if REQUIRE_DATA=1 and data is missing or fails the
    manifest check, or if SNAPSHOT_STRICT_VALIDATION=1 and the latest
    snapshot is invalid.
    """
    logger.info(json.dumps({
        "event": "startup",
        "env": ENV,
        "require_data": REQUIRE_DATA,
        "cors_origins": len(_CORS_ORIGINS),
        "docs_enabled": ENABLE_DOCS or ENV == "dev",
        "rate_limit_backend": "redis" if REDIS_URL else "memory",
    }))

    data_present = _data_available()

    if BACKEND_ROOT.is_dir():
        result = verify_manifest(BACKEND_ROOT)
        _integrity.update(result)
        if result["manifest_present"]:
            if result["verified"]:
                logger.info(json.dumps({
                    "event": "manifest_verified",
                    "files_checked": result["files_checked"],
                }))
            else:
                for err in result["errors"]:
                    logger.error(json.dumps({
                        "event": "manifest_error",
                        "error": err,
                    }))
                if REQUIRE_DATA:
                    logger.error(json.dumps({
                        "event": "startup_abort",
                        "reason": "Manifest integrity check failed",
                    }))
                    sys.exit(1)

    if not data_present:
        if REQUIRE_DATA:
            logger.error(json.dumps({
                "event": "startup_abort",
                "reason": "REQUIRE_DATA=1 but backend data not found",
            }))
            sys.exit(1)
        else:
            logger.warning(json.dumps({
                "event": "startup_degraded",
                "reason": "Backend data directory not found or incomplete",
            }))

    from backend.snapshot_resolver import STRICT_VALIDATION
    if STRICT_VALIDATION:
        try:
            latest_meth = get_latest_methodology_version()
            latest_yr = get_latest_year()
            ctx = resolve_snapshot(methodology=latest_meth, year=latest_yr)
            logger.info(json.dumps({
                "event": "strict_snapshot_validated",
                "methodology": latest_meth,
                "year": latest_yr,
            }))

            # Immutable means the snapshot files are read-only on disk.
            from backend.immutability import check_snapshot_immutability
            immutability = check_snapshot_immutability(ctx.path)
            if not immutability["immutable"]:
                logger.warning(json.dumps({
                    "event": "immutability_warning",
                    "violations": len(immutability["violations"]),
                }))
            else:
                logger.info(json.dumps({
                    "event": "immutability_verified",
                    "path": str(ctx.path.name),
                }))
        except Exception as exc:
            logger.error(json.dumps({
                "event": "startup_abort",
                "reason": f"Strict snapshot validation failed: {type(exc).__name__}",
            }))
            sys.exit(1)

    yield

    # Read-only API: nothing to clean up on shutdown.
    logger.info(json.dumps({"event": "shutdown"}))


app = FastAPI(
    title="ISI API",
    description="International Sovereignty Index — API v0.2",
    version="0.2.0",
    lifespan=_lifespan,
    **_build_docs_kwargs(),
)

# slowapi looks up the limiter on app.state.
app.state.limiter = limiter


# CORS uses an explicit allow-list, never a wildcard origin. Credentials are
# off, so no cookies or auth headers cross origins. ALLOWED_ORIGINS adds
# origins at deploy time. isi-frontend.vercel.app is the legacy/preview host.
PRODUCTION_ORIGINS: list[str] = [
    "https://isi.internationalsovereignty.org",
    "https://isi-frontend.vercel.app",
]

DEV_ORIGINS: list[str] = [
    "http://localhost:3000",
]

_CORS_ORIGINS: list[str] = PRODUCTION_ORIGINS + DEV_ORIGINS

if ALLOWED_ORIGINS_RAW:
    for _o in ALLOWED_ORIGINS_RAW.split(","):
        _o = _o.strip()
        if _o and _o not in _CORS_ORIGINS:
            _CORS_ORIGINS.append(_o)

# Any subdomain of internationalsovereignty.org, including future ones.
_CORS_ORIGIN_REGEX = r"https:\/\/.*\.internationalsovereignty\.org"

app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_origin_regex=_CORS_ORIGIN_REGEX,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
    max_age=3600,
)

logger.info("CORS configured for: %s (regex: %s)", _CORS_ORIGINS, _CORS_ORIGIN_REGEX)


# Order matters. Starlette makes the last registered middleware the outermost,
# so requests pass through GZip, RequestId, RequestSizeLimit, ETag,
# SecurityHeaders and then CORS.
app.add_middleware(SecurityHeadersMiddleware, enable_hsts=(ENV == "prod"))
app.add_middleware(ETagMiddleware)
app.add_middleware(RequestSizeLimitMiddleware)
app.add_middleware(RequestIdMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=500)


@app.exception_handler(RateLimitExceeded)
async def _rate_limit_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={"detail": "Rate limit exceeded. Try again later."},
        headers={"Retry-After": "60"},
    )


# FastAPI raises RequestValidationError when a `body: dict` route gets a body
# that is not valid JSON (missing Content-Type, truncated, not JSON at all).
# Return a structured 422 VALIDATION_ERROR that echoes the received payload.
@app.exception_handler(RequestValidationError)
async def _validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    request_id: str = getattr(request.state, "request_id", "unknown")

    received_payload: Any = None
    try:
        received_payload = exc.body  # FastAPI attaches raw body to the exception
    except Exception:
        pass

    errors = exc.errors()
    detail_items = []
    for e in errors:
        loc_parts = [str(p) for p in e.get("loc", []) if p != "body"]
        detail_items.append({
            "field": ".".join(loc_parts) if loc_parts else "body",
            "message": e.get("msg", "Validation failed"),
        })

    logger.warning(json.dumps({
        "event": "validation_error",
        "request_id": request_id,
        "path": request.url.path,
        "errors": detail_items,
        "received_payload": received_payload if isinstance(received_payload, (dict, list, str, type(None))) else str(received_payload),
    }))

    return JSONResponse(
        status_code=422,
        content={
            "error": "VALIDATION_ERROR",
            "detail": detail_items[0] if len(detail_items) == 1 else detail_items,
            "received_payload": received_payload if isinstance(received_payload, (dict, list, str, type(None))) else str(received_payload),
            "request_id": request_id,
        },
    )


# Generic 500 so exception details never reach the client.
@app.exception_handler(Exception)
async def _global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    request_id = getattr(request.state, "request_id", "unknown")
    logger.error(json.dumps({
        "event": "unhandled_exception",
        "exception_type": type(exc).__name__,
        "request_id": request_id,
        "path": request.url.path,
    }))
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error."},
    )


# Parsed backend/v01 files, loaded on first request and kept for the process lifetime.
_cache: dict[str, Any] = {}
_integrity: dict[str, Any] = {}  # verify_manifest result, filled at startup

# Keyed by (methodology, year, artifact).
_snapshot_cache = SnapshotCache()


def _load_json(filepath: Path) -> Any:
    """Return the parsed file, or None if it does not exist."""
    if not filepath.is_file():
        return None
    with open(filepath, encoding="utf-8") as fh:
        return json.load(fh)


def _get_or_load(key: str, filepath: Path) -> Any:
    """Load a legacy backend/v01/ file once and cache it. None if missing.

    Snapshot-aware endpoints use _snapshot_artifact() instead.
    """
    if key not in _cache:
        data = _load_json(filepath)
        if data is None:
            return None
        _cache[key] = data
    return _cache[key]


def _snapshot_artifact(
    artifact: str,
    methodology: str | None = None,
    year: int | None = None,
) -> Any:
    """Load a snapshot artifact via resolver + cache.

    Args:
        artifact: Cache artifact key ("isi", "country:SE", "axis:1", etc.)
        methodology: Methodology version. None means latest.
        year: Reference year. None means latest.

    Returns:
        Parsed JSON data.

    Raises:
        SnapshotNotFoundError: if snapshot does not exist.
    """
    ctx = resolve_snapshot(methodology=methodology, year=year)
    return _snapshot_cache.get_artifact(
        methodology_version=ctx.methodology_version,
        year=ctx.year,
        artifact=artifact,
        snapshot_dir=ctx.path,
    )


def _data_available() -> bool:
    return (
        BACKEND_ROOT.is_dir()
        and (BACKEND_ROOT / "meta.json").is_file()
        and (BACKEND_ROOT / "countries.json").is_file()
        and (BACKEND_ROOT / "isi.json").is_file()
    )


def _count_data_files() -> dict[str, int]:
    """Count country and axis files. Returns counts only, never paths."""
    country_dir = BACKEND_ROOT / "country"
    axis_dir = BACKEND_ROOT / "axis"
    return {
        "country_files": len(list(country_dir.glob("*.json"))) if country_dir.is_dir() else 0,
        "axis_files": len(list(axis_dir.glob("*.json"))) if axis_dir.is_dir() else 0,
    }


def _validate_country_code(code: str) -> str:
    """Return the upper-cased code. Raises 404 if it is not an EU-27 code."""
    code = code.strip().upper()
    if not _COUNTRY_RE.match(code):
        raise HTTPException(
            status_code=404,
            detail=f"Country '{code}' not in EU-27 scope.",
        )
    if code not in EU27_SET:
        raise HTTPException(
            status_code=404,
            detail=f"Country '{code}' not in EU-27 scope.",
        )
    return code


def _validate_axis_id(axis_id: int) -> int:
    """Raises 404 if axis_id is not a valid axis number."""
    if axis_id not in VALID_AXES:
        raise HTTPException(
            status_code=404,
            detail=f"Axis {axis_id} not valid. Must be 1-6.",
        )
    return axis_id


# Response schemas of the endpoints below are a frozen contract.

@app.get("/")
@limiter.limit("60/minute")
async def root(request: Request) -> dict:
    """API metadata."""
    data = _get_or_load("meta", BACKEND_ROOT / "meta.json")
    if data is None:
        raise HTTPException(
            status_code=503,
            detail="Backend data not materialized. Run export_snapshot.py.",
        )
    return data


@app.get("/health", include_in_schema=False)
async def health(request: Request) -> JSONResponse:
    """Liveness probe. Always returns 200 with a fixed body.

    Does no I/O and reads no state, so it keeps answering when data is
    missing or broken. Diagnostics are in /ready.
    """
    return JSONResponse(
        status_code=200,
        content={"status": "ok", "version": "v0.4"},
    )


@app.get("/ready")
@limiter.limit("60/minute")
async def ready(request: Request) -> JSONResponse:
    """Readiness probe with data, file-count and integrity diagnostics.

    The HTTP status is always 200 so orchestrator probes do not fail on it;
    the `ready` field in the body carries the result. When
    SNAPSHOT_STRICT_VALIDATION=1, `ready` also requires the latest snapshot
    to have passed validation.
    """
    try:
        data_present = _data_available()
        counts = _count_data_files() if BACKEND_ROOT.is_dir() else {"country_files": 0, "axis_files": 0}
        file_count = counts["country_files"] + counts["axis_files"]
    except Exception:
        data_present = False
        file_count = 0

    integrity_ok = _integrity.get("verified", True)  # True if no manifest

    # resolve_snapshot records each snapshot that passes strict validation.
    snapshot_valid: bool | None = None
    from backend.snapshot_resolver import STRICT_VALIDATION, _validated_snapshots
    if STRICT_VALIDATION:
        try:
            latest_meth = get_latest_methodology_version()
            latest_yr = get_latest_year()
            snapshot_valid = (latest_meth, latest_yr) in _validated_snapshots
        except Exception:
            snapshot_valid = False

    ready_flag = data_present and integrity_ok
    if STRICT_VALIDATION and snapshot_valid is False:
        ready_flag = False

    body: dict[str, Any] = {
        "ready": ready_flag,
        "status": "healthy" if data_present else "degraded",
        "version": "0.1.0",
        "data_present": data_present,
        "data_file_count": file_count,
        "integrity_verified": _integrity.get("verified") if _integrity.get("manifest_present") else None,
        "timestamp": datetime.now(UTC).isoformat(),
    }

    if STRICT_VALIDATION:
        body["snapshot_valid"] = snapshot_valid

    return JSONResponse(status_code=200, content=body)


@app.get("/countries")
@limiter.limit("30/minute")
async def list_countries(request: Request) -> Any:
    """All EU-27 countries with summary scores across all axes."""
    data = _get_or_load("countries", BACKEND_ROOT / "countries.json")
    if data is None:
        raise HTTPException(status_code=503, detail="countries.json not found.")
    return data


@app.get("/country/{code}")
@limiter.limit("30/minute")
async def get_country(code: str, request: Request) -> Any:
    """Full detail for one country: all axes, channels, partners, warnings."""
    code = _validate_country_code(code)

    data = _get_or_load(f"country:{code}", BACKEND_ROOT / "country" / f"{code}.json")
    if data is None:
        raise HTTPException(
            status_code=503,
            detail=f"Country file for '{code}' not materialized.",
        )
    return data


@app.get("/country/{code}/axes")
@limiter.limit("30/minute")
async def get_country_axes(code: str, request: Request) -> Any:
    """All axis scores for one country (extracted from full detail)."""
    code = _validate_country_code(code)

    detail = _get_or_load(f"country:{code}", BACKEND_ROOT / "country" / f"{code}.json")
    if detail is None:
        raise HTTPException(status_code=503, detail=f"Country file for '{code}' not materialized.")

    # Keep data-quality fields and the arbiter verdict in this reshaped view.
    # Score and classification without degradation context invite wrong
    # comparisons, and /axes must not be a way around the arbiter verdict
    # that /country/{code} carries.
    arbiter = detail.get("arbiter_verdict", {})
    return {
        "country": detail["country"],
        "country_name": detail["country_name"],
        "isi_composite": detail["isi_composite"],
        "governance": detail.get("governance"),
        "arbiter_status": arbiter.get("final_epistemic_status"),
        "arbiter_forbidden_claims": arbiter.get("final_forbidden_claims", []),
        "arbiter_required_warnings": arbiter.get("final_required_warnings", []),
        "axes": [
            {
                "axis_id": a["axis_id"],
                "axis_slug": a["axis_slug"],
                "score": a["score"],
                "classification": a.get("classification"),
                "data_quality_flags": a.get("data_quality_flags", []),
                "degradation_severity": a.get("degradation_severity", 0.0),
                "confidence": a.get("confidence"),
                "warnings": a.get("warnings", []),
                "axis_constraints": a.get("axis_constraints"),
            }
            for a in detail["axes"]
        ],
    }


@app.get("/country/{code}/axis/{axis_id}")
@limiter.limit("30/minute")
async def get_country_axis(code: str, axis_id: int, request: Request) -> Any:
    """Single axis detail for one country."""
    code = _validate_country_code(code)
    axis_id = _validate_axis_id(axis_id)

    detail = _get_or_load(f"country:{code}", BACKEND_ROOT / "country" / f"{code}.json")
    if detail is None:
        raise HTTPException(status_code=503, detail=f"Country file for '{code}' not materialized.")

    for a in detail["axes"]:
        if a["axis_id"] == axis_id:
            return {
                "country": detail["country"],
                "country_name": detail["country_name"],
                "axis": a,
            }

    raise HTTPException(status_code=404, detail=f"Axis {axis_id} not found for {code}.")


@app.get("/axes")
@limiter.limit("30/minute")
async def list_axes(request: Request) -> Any:
    """Axis registry: all six axes with metadata, channels, warnings."""
    data = _get_or_load("axes", BACKEND_ROOT / "axes.json")
    if data is None:
        raise HTTPException(status_code=503, detail="axes.json not found.")
    return data


@app.get("/axis/{axis_id}")
@limiter.limit("30/minute")
async def get_axis(axis_id: int, request: Request) -> Any:
    """Full axis detail: scores for all 27 countries, statistics, warnings."""
    axis_id = _validate_axis_id(axis_id)

    data = _get_or_load(f"axis:{axis_id}", BACKEND_ROOT / "axis" / f"{axis_id}.json")
    if data is None:
        raise HTTPException(status_code=503, detail=f"Axis {axis_id} detail not materialized.")
    return data


@app.get("/isi")
@limiter.limit("120/minute")
async def get_isi(request: Request) -> Any:
    """Composite ISI scores for all countries.

    Backs the comparison page and is served from memory after the first load.
    The ranking does not yet carry per-country comparability tiers, so
    countries with severely degraded data appear next to clean ones with no
    marker. Use /country/{code} for severity and comparability metadata.
    """
    data = _get_or_load("isi", BACKEND_ROOT / "isi.json")
    if data is None:
        raise HTTPException(status_code=503, detail="isi.json not found.")
    if isinstance(data, dict) and "_truthfulness_caveat" not in data:
        data["_truthfulness_caveat"] = (
            "INSTITUTIONAL WARNING: This ranking does NOT include per-country "
            "governance tiers, axis confidence levels, or structural limitation "
            "metadata. Countries with degraded data, producer inversions, or "
            "missing logistics appear alongside fully comparable countries "
            "with no differentiation. Comparing countries at different governance "
            "tiers is methodologically unsound. Use /country/{code} for full "
            "governance and comparability context before drawing comparative "
            "conclusions."
        )
    return data


# Scenario simulation (scenario-v1): simulated = clamp(baseline * (1 + adj), 0, 1).
# Without year or methodology in the body it uses the same isi.json as GET /isi.
# Request and response are Pydantic models and the endpoint never returns a
# partial response.
#
# Errors:
#   400 BAD_INPUT           invalid country, unknown axis key, value out of range
#   404 COUNTRY_NOT_FOUND   country not in the baseline data
#   404 SNAPSHOT_NOT_FOUND  no snapshot for the requested year/methodology
#   405 METHOD_NOT_ALLOWED  GET /scenario
#   422 VALIDATION_ERROR    body is not valid JSON
#   500 INTERNAL_ERROR      computation or serialization failed

@app.get("/scenario", include_in_schema=False)
async def scenario_get(request: Request) -> JSONResponse:
    """405 in the same error shape as the other scenario errors."""
    return JSONResponse(
        status_code=405,
        content={"error": "METHOD_NOT_ALLOWED", "message": "Use POST."},
        headers={"Allow": "POST, OPTIONS"},
    )


@app.get("/scenario/schema")
@limiter.limit("60/minute")
async def scenario_schema(request: Request) -> JSONResponse:
    """Scenario contract: axis keys, bounds, and an example request and response."""
    return JSONResponse(
        status_code=200,
        content={
            "axis_keys": list(CANONICAL_AXIS_KEYS),
            "bounds": {"min": -MAX_ADJUSTMENT, "max": MAX_ADJUSTMENT},
            "version": SCENARIO_VERSION,
            "example_request": {
                "country": "SE",
                "adjustments": {
                    "energy_external_supplier_concentration": -0.15,
                    "defense_external_supplier_concentration": 0.10,
                },
            },
            "example_response": {
                "country": "SE",
                "baseline": {
                    "composite": 0.1967,
                    "rank": 15,
                    "classification": "mildly_concentrated",
                    "axes": {k: 0.20 for k in CANONICAL_AXIS_KEYS},
                },
                "simulated": {
                    "composite": 0.1950,
                    "rank": 16,
                    "classification": "mildly_concentrated",
                    "axes": {k: 0.20 for k in CANONICAL_AXIS_KEYS},
                },
                "delta": {
                    "composite": -0.0017,
                    "rank": 1,
                    "axes": {k: 0.0 for k in CANONICAL_AXIS_KEYS},
                },
                "meta": {
                    "version": SCENARIO_VERSION,
                    "timestamp": "2026-02-18T12:00:00+00:00",
                    "bounds": {"min": -0.2, "max": 0.2},
                },
            },
        },
    )


@app.post("/scenario", response_model=ScenarioResponse)
@limiter.limit("60/minute")
async def scenario(request: Request, body: dict) -> JSONResponse:
    """Scenario simulation (scenario-v1). Never returns partial data.

    Input:  {"country": "SE", "adjustments": {"defense_external_supplier_concentration": 0.10}}
    Output: ScenarioResponse with baseline, simulated, delta and meta blocks.

    Optional "year" and "methodology" keys select a snapshot; without them
    the legacy backend/v01 isi.json is used.

    The body arrives as a plain dict, which avoids BaseHTTPMiddleware
    body-stream deadlocks under Gunicorn/Uvicorn workers, and is validated
    with ScenarioRequest here so bad input gets a 400.
    """
    request_id: str = getattr(request.state, "request_id", "unknown")

    try:
        req = ScenarioRequest(**body)
    except Exception as exc:
        message = str(exc)
        # Only a Pydantic ValidationError has .errors().
        details: dict[str, Any] | list[Any] | None = None
        if hasattr(exc, "errors"):
            errors = exc.errors()  # type: ignore[union-attr]
            details = [
                {
                    "field": ".".join(str(p) for p in e.get("loc", [])),
                    "message": e.get("msg", ""),
                }
                for e in errors
            ]
            if len(details) == 1:
                message = details[0]["message"]
                details = details[0]

        logger.warning(json.dumps({
            "event": "scenario_bad_input",
            "request_id": request_id,
            "error": message[:500],
        }))

        return JSONResponse(
            status_code=400,
            content={
                "error": "BAD_INPUT",
                "message": message[:500],
                **({"details": details} if details else {}),
            },
        )

    country_code = req.country
    adjustments = req.adjustments

    req_year = body.get("year")  # Optional[int]
    req_methodology = body.get("methodology")  # Optional[str]

    try:
        if req_year is not None or req_methodology is not None:
            ctx = resolve_snapshot(
                methodology=req_methodology,
                year=int(req_year) if req_year is not None else None,
            )
            isi_data = _snapshot_cache.get_artifact(
                methodology_version=ctx.methodology_version,
                year=ctx.year,
                artifact="isi",
                snapshot_dir=ctx.path,
            )
            scenario_year = ctx.year
            scenario_methodology = ctx.methodology_version
        else:
            # Legacy backend/v01 path, kept for backward compatibility.
            isi_data = _get_or_load("isi", BACKEND_ROOT / "isi.json")
            scenario_year = None
            scenario_methodology = None
    except SnapshotNotFoundError as exc:
        return JSONResponse(
            status_code=404,
            content={
                "error": "SNAPSHOT_NOT_FOUND",
                "message": str(exc),
            },
        )
    except KeyError as exc:
        return JSONResponse(
            status_code=404,
            content={
                "error": "SNAPSHOT_NOT_FOUND",
                "message": str(exc),
            },
        )
    if isi_data is None:
        logger.error(json.dumps({
            "event": "scenario_data_missing",
            "request_id": request_id,
        }))
        return JSONResponse(
            status_code=500,
            content={
                "error": "INTERNAL_ERROR",
                "message": "Scenario computation failed.",
            },
        )

    all_baselines = isi_data.get("countries", [])
    if not all_baselines:
        logger.error(json.dumps({
            "event": "scenario_baselines_empty",
            "request_id": request_id,
        }))
        return JSONResponse(
            status_code=500,
            content={
                "error": "INTERNAL_ERROR",
                "message": "Scenario computation failed.",
            },
        )

    try:
        result: ScenarioResponse = simulate(
            country_code=country_code,
            adjustments=adjustments,
            all_baselines=all_baselines,
        )
    except ValueError as exc:
        logger.warning(json.dumps({
            "event": "scenario_country_not_in_baseline",
            "request_id": request_id,
            "country_code": country_code,
            "error": str(exc),
        }))
        return JSONResponse(
            status_code=404,
            content={
                "error": "COUNTRY_NOT_FOUND",
                "message": str(exc),
                "country": country_code,
            },
        )
    except Exception as exc:
        logger.error(json.dumps({
            "event": "scenario_computation_failed",
            "request_id": request_id,
            "country_code": country_code,
            "error_type": type(exc).__name__,
            "error": str(exc),
        }))
        return JSONResponse(
            status_code=500,
            content={
                "error": "INTERNAL_ERROR",
                "message": "Scenario computation failed.",
            },
        )

    try:
        response_body = result.model_dump(mode="json")
    except Exception as exc:
        logger.error(json.dumps({
            "event": "scenario_serialization_failed",
            "request_id": request_id,
            "error_type": type(exc).__name__,
            "error": str(exc),
        }))
        return JSONResponse(
            status_code=500,
            content={
                "error": "INTERNAL_ERROR",
                "message": "Scenario computation failed.",
            },
        )

    logger.info(json.dumps({
        "event": "scenario_success",
        "request_id": request_id,
        "country": country_code,
        "baseline_composite": response_body["baseline"]["composite"],
        "simulated_composite": response_body["simulated"]["composite"],
        "simulated_rank": response_body["simulated"]["rank"],
    }))

    if scenario_year is not None or scenario_methodology is not None:
        if scenario_year is not None:
            response_body["meta"]["year"] = scenario_year
        if scenario_methodology is not None:
            response_body["meta"]["methodology"] = scenario_methodology

    return JSONResponse(status_code=200, content=response_body)


@app.get("/methodology/versions")
@limiter.limit("60/minute")
async def methodology_versions(request: Request) -> JSONResponse:
    """Registered methodology versions, their years, and the current latest.

    Source of truth: registry.json.
    """
    try:
        latest = get_latest_methodology_version()
        latest_year = get_latest_year()

        versions = []
        from backend.methodology import _load_registry
        reg = _load_registry()

        for key, entry in reg.items():
            if key.startswith("__"):
                continue
            versions.append({
                "methodology_version": entry["methodology_version"],
                "label": entry["label"],
                "frozen_at": entry["frozen_at"],
                "years_available": sorted(entry["years_available"]),
                "latest_year": entry["latest_year"],
                "aggregation_rule": entry["aggregation_rule"],
                "axis_count": entry["axis_count"],
            })

        # Sorted so the response is deterministic.
        versions.sort(key=lambda v: v["methodology_version"])

        return JSONResponse(
            status_code=200,
            content={
                "latest": latest,
                "latest_year": latest_year,
                "versions": versions,
            },
        )
    except Exception as exc:
        logger.error(json.dumps({
            "event": "methodology_versions_error",
            "error_type": type(exc).__name__,
            "error": str(exc),
        }))
        raise HTTPException(status_code=500, detail="Failed to load methodology registry.")


@app.get("/country/{code}/history")
@limiter.limit("30/minute")
async def country_history(
    code: str,
    request: Request,
    methodology: str | None = None,
    from_year: int | None = None,
    to_year: int | None = None,
) -> JSONResponse:
    """Time-series history for a single country across available years.

    Query parameters:
        methodology: Methodology version (default: latest)
        from_year: Start year inclusive (default: earliest available)
        to_year: End year inclusive (default: latest available)

    Returns years ascending with composite, rank, classification,
    all 6 axes, delta_vs_previous, and classification_change.

    Source of truth: snapshot directories. No recomputation.
    """
    code = _validate_country_code(code)
    request_id: str = getattr(request.state, "request_id", "unknown")

    try:
        methodology_version = methodology or get_latest_methodology_version()
        # Raises KeyError for an unknown version.
        get_methodology(methodology_version)
    except KeyError:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown methodology version: '{methodology}'",
        )

    try:
        all_years = get_years_available(methodology_version)
    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Failed to load methodology registry.",
        )

    if from_year is not None:
        all_years = [y for y in all_years if y >= from_year]
    if to_year is not None:
        all_years = [y for y in all_years if y <= to_year]

    all_years.sort()

    if not all_years:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No snapshots available for methodology '{methodology_version}' "
                f"in the requested year range."
            ),
        )

    data_points: list[dict[str, Any]] = []
    prev_composite: float | None = None
    prev_classification: str | None = None

    for yr in all_years:
        try:
            ctx = resolve_snapshot(methodology=methodology_version, year=yr)
        except SnapshotNotFoundError:
            # Listed in the registry but not materialized on disk.
            logger.warning(json.dumps({
                "event": "history_snapshot_missing",
                "request_id": request_id,
                "country": code,
                "methodology": methodology_version,
                "year": yr,
            }))
            continue

        isi_data = _snapshot_cache.get_artifact(
            methodology_version=ctx.methodology_version,
            year=ctx.year,
            artifact="isi",
            snapshot_dir=ctx.path,
        )
        if isi_data is None:
            continue

        # isi.json lists countries in rank order, so rank is the 1-based position.
        countries = isi_data.get("countries", [])
        entry: dict[str, Any] | None = None
        rank: int = 0
        for i, c in enumerate(countries, 1):
            if c.get("country") == code:
                entry = c
                rank = i
                break

        if entry is None:
            continue

        composite = entry.get("isi_composite")
        classification = entry.get("classification")

        axes: dict[str, float | None] = {}
        for ax_key in ISI_AXIS_KEYS:
            axes[ax_key] = entry.get(ax_key)

        # "Previous" is the previous year with data; skipped years do not count.
        delta_vs_previous: float | None = None
        if prev_composite is not None and composite is not None:
            delta_vs_previous = round(composite - prev_composite, ROUND_PRECISION)

        classification_change: str | None = None
        if prev_classification is not None and classification is not None:
            if classification != prev_classification:
                classification_change = f"{prev_classification} → {classification}"

        point: dict[str, Any] = {
            "year": yr,
            "composite": composite,
            "rank": rank,
            "classification": classification,
            "axes": axes,
            "data_window": ctx.data_window,
            "delta_vs_previous": delta_vs_previous,
            "classification_change": classification_change,
        }
        data_points.append(point)

        prev_composite = composite
        prev_classification = classification

    if not data_points:
        raise HTTPException(
            status_code=404,
            detail=f"No data found for country '{code}' in methodology '{methodology_version}'.",
        )

    return JSONResponse(
        status_code=200,
        content={
            "country": code,
            "country_name": COUNTRY_NAMES.get(code, code),
            "methodology_version": methodology_version,
            "years_count": len(data_points),
            "years": data_points,
        },
    )


@app.get("/diff/{version_a}/{version_b}")
@limiter.limit("20/minute")
async def snapshot_diff(
    version_a: str,
    version_b: str,
    request: Request,
    methodology: str | None = None,
) -> JSONResponse:
    """Compare two snapshot years and produce a differential report.

    Path parameters:
        version_a: Earlier year (e.g., 2023).
        version_b: Later year (e.g., 2024).

    Query parameters:
        methodology: Methodology version (default: latest).

    Returns a full diff with per-country composite/rank/governance/usability
    deltas, root cause analysis, and global summary.

    version_a and version_b are years under one methodology. The diff still
    reports a methodology change if the two isi.json files carry different
    methodology_version values.
    """
    request_id: str = getattr(request.state, "request_id", "unknown")

    try:
        year_a = int(version_a)
        year_b = int(version_b)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="version_a and version_b must be integer years.",
        )
    if not (2000 <= year_a <= 2100 and 2000 <= year_b <= 2100):
        raise HTTPException(
            status_code=400,
            detail="Years must be in range 2000-2100.",
        )
    if year_a == year_b:
        raise HTTPException(
            status_code=400,
            detail="version_a and version_b must be different years.",
        )

    try:
        methodology_version = methodology or get_latest_methodology_version()
        get_methodology(methodology_version)  # raises KeyError if unknown
    except KeyError:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown methodology version: '{methodology}'",
        )

    try:
        ctx_a = resolve_snapshot(methodology=methodology_version, year=year_a)
    except SnapshotNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=f"Snapshot not found: {methodology_version}/{year_a}",
        )
    try:
        ctx_b = resolve_snapshot(methodology=methodology_version, year=year_b)
    except SnapshotNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=f"Snapshot not found: {methodology_version}/{year_b}",
        )

    isi_a = _snapshot_cache.get_artifact(
        methodology_version=ctx_a.methodology_version,
        year=ctx_a.year,
        artifact="isi",
        snapshot_dir=ctx_a.path,
    )
    isi_b = _snapshot_cache.get_artifact(
        methodology_version=ctx_b.methodology_version,
        year=ctx_b.year,
        artifact="isi",
        snapshot_dir=ctx_b.path,
    )

    if isi_a is None or isi_b is None:
        raise HTTPException(
            status_code=500,
            detail="Failed to load snapshot ISI data.",
        )

    # Per-country files are optional; they only add axis-level detail.
    countries_a_map = _isi_country_map(isi_a)
    countries_b_map = _isi_country_map(isi_b)
    all_countries = set(countries_a_map.keys()) | set(countries_b_map.keys())

    country_details_a: dict[str, dict[str, Any]] = {}
    country_details_b: dict[str, dict[str, Any]] = {}
    for country in all_countries:
        try:
            detail_a = load_snapshot_country(ctx_a.path, country)
            if detail_a:
                country_details_a[country] = detail_a
        except Exception:
            pass
        try:
            detail_b = load_snapshot_country(ctx_b.path, country)
            if detail_b:
                country_details_b[country] = detail_b
        except Exception:
            pass

    try:
        diff_result = compare_snapshots(
            snapshot_a=isi_a,
            snapshot_b=isi_b,
            country_details_a=country_details_a if country_details_a else None,
            country_details_b=country_details_b if country_details_b else None,
        )
    except Exception as exc:
        logger.error(json.dumps({
            "event": "diff_computation_error",
            "request_id": request_id,
            "error_type": type(exc).__name__,
        }))
        raise HTTPException(
            status_code=500,
            detail="Diff computation failed.",
        )

    return JSONResponse(
        status_code=200,
        content={
            "diff": diff_result,
            "version_a": {"methodology": methodology_version, "year": year_a},
            "version_b": {"methodology": methodology_version, "year": year_b},
        },
    )


# Dev/audit only.
_ENABLE_INTERNAL_VERIFY = os.getenv("ENABLE_INTERNAL_VERIFY", "").strip() == "1"

if _ENABLE_INTERNAL_VERIFY:
    from backend.snapshot_integrity import validate_snapshot as _validate_snapshot
    from backend.constants import METHODOLOGY_RE as _INTERNAL_METHODOLOGY_RE

    @app.get("/_internal/snapshot/verify", include_in_schema=False)
    @limiter.limit("10/minute")
    async def internal_snapshot_verify(
        request: Request,
        methodology: str = "v1.0",
        year: int = 2024,
    ) -> JSONResponse:
        """Full integrity report for one snapshot.

        Hidden from the OpenAPI schema and rate limited. Inputs are checked
        against strict patterns, and the response is bounded JSON with no
        filesystem paths or stack traces.
        """
        # Both values become path segments, so validate them to block traversal.
        if not _INTERNAL_METHODOLOGY_RE.match(methodology):
            return JSONResponse(
                status_code=400,
                content={"error": "INVALID_INPUT", "detail": "Invalid methodology format."},
            )
        if not (2000 <= year <= 2100):
            return JSONResponse(
                status_code=400,
                content={"error": "INVALID_INPUT", "detail": "Year out of valid range."},
            )

        try:
            from backend.snapshot_resolver import SNAPSHOTS_ROOT as _sr

            snapshot_dir = _sr / methodology / str(year)
            report = _validate_snapshot(
                snapshot_dir=snapshot_dir,
                methodology_version=methodology,
                year=year,
            )

            # Strip absolute paths from check details before returning them.
            safe_report = report.to_dict()
            for check in safe_report.get("checks", []):
                detail = check.get("detail", "")
                if isinstance(detail, str):
                    from backend.log_sanitizer import sanitize_path
                    if "/" in detail and ("backend/" in detail or "/Users/" in detail or "/app/" in detail):
                        import re as _re
                        check["detail"] = _re.sub(
                            r"/[^\s,\]]+/backend/",
                            "backend/",
                            detail,
                        )

            status_code = 200 if report.valid else 422
            return JSONResponse(
                status_code=status_code,
                content=safe_report,
            )
        except Exception:
            # Never leak stack traces
            return JSONResponse(
                status_code=500,
                content={"error": "INTERNAL_ERROR", "detail": "Verification failed."},
            )


# Local development only; the Dockerfile runs the app under gunicorn.
if __name__ == "__main__":
    try:
        import uvicorn
    except ImportError:
        print("Install uvicorn: pip install uvicorn", file=sys.stderr)
        sys.exit(1)

    os.environ.setdefault("ENV", "dev")
    print(f"ISI API v0.1 — serving from {BACKEND_ROOT}")
    uvicorn.run(app, host="0.0.0.0", port=8000)  # noqa: S104
