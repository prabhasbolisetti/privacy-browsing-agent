"""Second-pass text scrubbing for local model prompts, responses and explanations."""

from __future__ import annotations

import re

_MARKER = re.compile(r"\[redacted(?:_[a-z0-9]+)?\]", re.I)
_PATTERNS = [
    re.compile(pattern, re.I)
    for pattern in (
        r"[\w.%+-]+@[\w.-]+\.[a-z]{2,}",
        r"[\w.+-]+@[a-z][\w-]*",
        r"(?<![a-z0-9])[a-z]{5}\d{4}[a-z](?![a-z0-9])",
        r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)",
        r"(?<!\d)(?:(?:\+?91|0)[\s.-]?)?[6-9]\d{4}[\s.-]?\d{5}(?!\d)",
        r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)",
        r"(?<!\d)\d{3}[-\s]\d{2}[-\s]\d{4}(?!\d)",
        r"(?:\+?\d{1,3}[\s.-])?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)",
    )
]


def scrub(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub("[REDACTED_PII]", text)
    return text


def protected(text: str | None) -> bool:
    return bool(text and (_MARKER.search(text) or scrub(text) != text))
