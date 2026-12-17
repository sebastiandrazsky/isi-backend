"""Strip absolute paths and connection URLs from text before logging it.

Use these helpers for any log line that could carry a filesystem path,
an exception message, or a value read from the environment.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

_PROJECT_ROOT: str = str(Path(__file__).resolve().parent.parent)
_PROJECT_ROOT_SLASH: str = _PROJECT_ROOT + "/"

# Connection URLs can embed credentials.
_SECRET_PATTERNS: re.Pattern[str] = re.compile(
    r"(redis://|postgresql://|mysql://|amqp://|mongodb://)[^\s]+",
    re.IGNORECASE,
)

logger = logging.getLogger("isi.sanitizer")


def sanitize_path(path: str | Path) -> str:
    """Strip absolute project root from a path for safe logging.

    Examples:
        /Users/user/project/backend/snapshots/v1.0 → backend/snapshots/v1.0
        /etc/passwd → <external>
        backend/snapshots/v1.0 → backend/snapshots/v1.0 (unchanged)
    """
    s = str(path)
    if s.startswith(_PROJECT_ROOT_SLASH):
        return s[len(_PROJECT_ROOT_SLASH):]
    if s.startswith(_PROJECT_ROOT):
        return s[len(_PROJECT_ROOT):].lstrip("/") or "."
    if os.path.isabs(s):
        return "<external>"
    return s


def sanitize_error(exc: BaseException) -> str:
    """Return "TypeName: message" with no traceback.

    Removes the project root and connection URLs from the message.
    """
    msg = str(exc)
    msg = msg.replace(_PROJECT_ROOT_SLASH, "")
    msg = msg.replace(_PROJECT_ROOT, "")
    msg = _SECRET_PATTERNS.sub("[REDACTED_URL]", msg)
    return f"{type(exc).__name__}: {msg}"


def sanitize_value(value: str) -> str:
    """Redact known secret patterns from a string value."""
    return _SECRET_PATTERNS.sub("[REDACTED_URL]", str(value))
