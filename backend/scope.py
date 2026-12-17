"""
Country scopes for ISI computation.

Global-capable pipeline paths take their country list from here instead of
hardcoding EU-27; the frozen v1.0 scripts keep their own EU-27 logic. Each
scope in SCOPE_REGISTRY is a frozenset of ISO-2 codes, and the validate_*
functions raise on any violation.

See Section 6.1 (Scope Abstraction) of docs/ISI_CONSTRAINT_SPECIFICATION.md.
"""

from __future__ import annotations

from typing import Any

from backend.constants import EU27_CODES  # noqa: F401 (re-exported)

PHASE1_EXPANSION_CODES: frozenset[str] = frozenset([
    "AU", "CN", "GB", "JP", "KR", "NO", "US",
])

# EU-27 names are in backend.constants.COUNTRY_NAMES.
EXPANSION_COUNTRY_NAMES: dict[str, str] = {
    "AU": "Australia",
    "CN": "China",
    "GB": "United Kingdom",
    "JP": "Japan",
    "KR": "South Korea",
    "NO": "Norway",
    "US": "United States",
}

SCOPE_REGISTRY: dict[str, frozenset[str]] = {
    "EU-27": EU27_CODES,
    "PHASE1-7": PHASE1_EXPANSION_CODES,
    "GLOBAL-34": EU27_CODES | PHASE1_EXPANSION_CODES,
}

# BIS uses standard ISO-2 codes for every expansion country, so there is
# no GR/EL-style mismatch to correct.
BIS_TO_CANONICAL_EXPANSION: dict[str, str] = {
    "AU": "AU",
    "CN": "CN",
    "GB": "GB",
    "JP": "JP",
    "KR": "KR",
    "NO": "NO",
    "US": "US",
}

CPIS_TO_CANONICAL_EXPANSION: dict[str, str] = {
    "AUS": "AU",
    "CHN": "CN",
    "GBR": "GB",
    "JPN": "JP",
    "KOR": "KR",
    "NOR": "NO",
    "USA": "US",
}

# CPIS non-participants (constraint spec LIM-005)
CPIS_NON_PARTICIPANTS: frozenset[str] = frozenset(["CN"])

# SIPRI recipient names, extending SIPRI_TO_EUROSTAT in
# parse_defense_sipri_raw.py. The supplier map already has all 7 countries.
SIPRI_TO_CANONICAL_EXPANSION: dict[str, str] = {
    "Australia": "AU",
    "China": "CN",
    "United Kingdom": "GB",
    "Japan": "JP",
    "South Korea": "KR",
    "Korea South": "KR",
    "Republic of Korea": "KR",
    "Norway": "NO",
    "United States": "US",
}

# Top-5 global exporters per axis, for W-PRODUCER-INVERSION flagging.
# Source: latest SIPRI, IEA, USGS and UN Comtrade rankings. Used only for
# labels (axis validity and the structural class in backend.severity),
# never to change scores.
PRODUCER_INVERSION_FLAGS: dict[int, frozenset[str]] = {
    # Axis 2: energy
    2: frozenset(["US", "RU", "SA", "AU", "NO"]),
    # Axis 4: defence (arms exporters)
    4: frozenset(["US", "RU", "FR", "CN", "DE"]),
    # Axis 5: critical inputs (mineral and material exporters)
    5: frozenset(["CN", "AU", "ZA", "BR", "RU"]),
}


def get_scope(scope_id: str) -> frozenset[str]:
    """Return the frozen country code set for a scope identifier.

    Raises KeyError if scope_id is not registered.
    """
    if scope_id not in SCOPE_REGISTRY:
        raise KeyError(
            f"Unknown scope '{scope_id}'. "
            f"Registered scopes: {sorted(SCOPE_REGISTRY.keys())}"
        )
    return SCOPE_REGISTRY[scope_id]


def get_scope_sorted(scope_id: str) -> list[str]:
    return sorted(get_scope(scope_id))


def get_country_name(code: str) -> str:
    """Return the country name for an ISI code, or the code itself if unknown."""
    if code in EXPANSION_COUNTRY_NAMES:
        return EXPANSION_COUNTRY_NAMES[code]
    from backend.constants import COUNTRY_NAMES
    return COUNTRY_NAMES.get(code, code)


def validate_scope_coverage(
    countries: set[str] | frozenset[str],
    scope_id: str,
    context: str,
) -> None:
    """Raise ValueError unless countries match the scope exactly.

    Args:
        countries: Actual country codes found in data.
        scope_id: Expected scope identifier.
        context: Human-readable context for error messages.
    """
    expected = get_scope(scope_id)
    missing = expected - countries
    extra = countries - expected
    if missing or extra:
        parts = [f"Scope validation failed for '{context}' (scope={scope_id})."]
        if missing:
            parts.append(f"Missing: {sorted(missing)}")
        if extra:
            parts.append(f"Unexpected: {sorted(extra)}")
        raise ValueError(" ".join(parts))


def validate_scope_minimum(
    countries: set[str] | frozenset[str],
    scope_id: str,
    context: str,
) -> set[str]:
    """Validate that countries are a subset of expected scope.

    Returns the set of missing countries (may be empty).
    Raises ValueError if any country is outside the scope.

    Used for axes where not all countries may have data,
    but no country outside scope should appear.
    """
    expected = get_scope(scope_id)
    extra = countries - expected
    if extra:
        raise ValueError(
            f"Scope violation in '{context}' (scope={scope_id}): "
            f"unexpected countries {sorted(extra)}"
        )
    return expected - countries


def is_producer_inverted(country: str, axis_num: int) -> bool:
    """Return True if the country is a top exporter on the axis.

    Such countries get a W-PRODUCER-INVERSION warning. Scores are unchanged.
    """
    return country in PRODUCER_INVERSION_FLAGS.get(axis_num, frozenset())


def scope_id_for_methodology(methodology_version: str) -> str:
    """Map a methodology version to its scope. Raises KeyError if unknown."""
    mapping = {
        "v1.0": "EU-27",
        "v1.1": "PHASE1-7",
    }
    if methodology_version not in mapping:
        raise KeyError(
            f"No scope defined for methodology '{methodology_version}'. "
            f"Known: {sorted(mapping.keys())}"
        )
    return mapping[methodology_version]
