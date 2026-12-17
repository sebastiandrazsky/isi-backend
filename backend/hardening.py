"""Validation helpers for untrusted input and deterministic JSON output."""

from __future__ import annotations

import hmac
import math
import unicodedata


MAX_PATH_COMPONENT_LENGTH: int = 64
"""Maximum length of any single path component (filename or directory name).
Prevents overlong path attacks and filesystem edge cases."""


def validate_path_length(path_component: str) -> bool:
    """Return True if the component is non-empty and not overlong."""
    return 0 < len(path_component) <= MAX_PATH_COMPONENT_LENGTH


def normalize_text(text: str) -> str:
    """NFC-normalize text so equivalent Unicode sequences compare equal."""
    return unicodedata.normalize("NFC", text)


def is_safe_float(value: float) -> bool:
    """Return True if the float is safe for deterministic serialization.

    Rejects NaN, +Inf, -Inf and -0.0 (negative zero makes JSON output
    non-deterministic).
    """
    if math.isnan(value) or math.isinf(value):
        return False
    # -0.0 == 0.0, so check the sign with copysign.
    if value == 0.0 and math.copysign(1.0, value) < 0:
        return False
    return True


def validate_json_floats(data: object, path: str = "$") -> list[str]:
    """Deep scan a parsed JSON structure for hazardous float values.

    Returns a list of violation descriptions (empty = clean).
    """
    violations: list[str] = []

    if isinstance(data, float):
        if not is_safe_float(data):
            violations.append(f"{path}: hazardous float value {data!r}")
    elif isinstance(data, dict):
        for key, val in data.items():
            violations.extend(validate_json_floats(val, f"{path}.{key}"))
    elif isinstance(data, list):
        for i, val in enumerate(data):
            violations.extend(validate_json_floats(val, f"{path}[{i}]"))

    return violations


def timing_safe_compare(a: str, b: str) -> bool:
    """Compare strings in constant time to avoid timing side channels on
    hash and signature checks.
    """
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
