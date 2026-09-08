"""
redaction.py
============
Text redaction (JSON values) and image-level redaction (screenshot pixels).

Policy is loaded from config/redaction_policy.json at import time.
The policy dict is the single source of truth — no redaction strategy is
hardcoded in logic.

Text strategies
---------------
  "full"    → replace entire value with placeholder string
  "partial" → domain-specific partial masking (currently: email)

Image strategies (applied to a PIL image in-place)
-------------------
  "blackbox" → fill region with solid black rectangle
  "blur"     → apply Gaussian blur to the region
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
from pathlib import Path
from typing import Optional

from PIL import Image, ImageFilter

from schemas import BBox, UnifiedElement

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Load redaction policy from config file
# ---------------------------------------------------------------------------

_POLICY_PATH = Path(__file__).parent / "config" / "redaction_policy.json"


def _load_policy() -> dict:
    try:
        with open(_POLICY_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        logger.error("Failed to load redaction policy from %s: %s", _POLICY_PATH, exc)
        return {}


_POLICY: dict = _load_policy()

# Convenience sub-dicts (fall back to empty dict so code never KeyErrors)
_PII_POLICY: dict = _POLICY.get("pii_types", {})
_VLM_POLICY: dict = _POLICY.get("vlm_labels", {})
_DOM_INPUT_POLICY: dict = _POLICY.get("dom_input_types", {})
_IMAGE_POLICY: dict = _POLICY.get("image_redaction", {})
_BLUR_RADIUS: int = int(_IMAGE_POLICY.get("blur_radius", 15))
_DEFAULT_IMAGE_METHOD: str = _IMAGE_POLICY.get("default_method", "blackbox")


# ---------------------------------------------------------------------------
# Partial-masking helpers
# ---------------------------------------------------------------------------

def _mask_email(email: str) -> str:
    """
    Partially mask an email address:
      john.doe@gmail.com  →  j***@g***.com
    Falls back to full redaction placeholder if the string isn't a valid email.
    """
    match = re.fullmatch(r"([^@]+)@([^@]+)", email.strip())
    if not match:
        return _PII_POLICY.get("email", {}).get("placeholder", "[REDACTED:EMAIL]") or "[REDACTED:EMAIL]"
    local, domain = match.group(1), match.group(2)
    # Mask local part: keep first char, replace rest with ***
    masked_local = local[0] + "***" if local else "***"
    # Mask domain: keep first char of each label, replace rest with ***
    domain_parts = domain.split(".")
    masked_parts = [(p[0] + "***" if p else "***") for p in domain_parts]
    masked_domain = ".".join(masked_parts)
    return f"{masked_local}@{masked_domain}"


# ---------------------------------------------------------------------------
# Text redaction
# ---------------------------------------------------------------------------

def redact_text(value: Optional[str], pii_type: str) -> tuple[Optional[str], str]:
    """
    Redact `value` according to the policy for `pii_type`.

    Returns
    -------
    (redacted_value, redaction_applied)
      redaction_applied is "masked" for all text-level redactions.
    """
    if value is None:
        return None, "masked"

    # Look up policy: check pii_types first, then vlm_labels, then dom_input_types
    rule = (
        _PII_POLICY.get(pii_type)
        or _DOM_INPUT_POLICY.get(pii_type)
        or _VLM_POLICY.get(pii_type)
    )

    if rule is None:
        # Unknown pii_type — apply full redaction as a safe default
        logger.warning("No policy rule for pii_type='%s' — applying full redaction", pii_type)
        return f"[REDACTED:{pii_type.upper()}]", "masked"

    strategy = rule.get("strategy", "full")

    if strategy == "full":
        placeholder = rule.get("placeholder") or f"[REDACTED:{pii_type.upper()}]"
        return placeholder, "masked"

    if strategy == "partial":
        # Currently only email supports partial masking; extend here as needed
        if pii_type == "email":
            return _mask_email(value), "masked"
        # Other partial strategies: fall back to full
        logger.warning(
            "Partial strategy not implemented for pii_type='%s' — falling back to full", pii_type
        )
        placeholder = rule.get("placeholder") or f"[REDACTED:{pii_type.upper()}]"
        return placeholder, "masked"

    # strategy == "blur" / "blackbox" → these are image strategies, not text.
    # If somehow applied to a text value, fall back to full redaction.
    logger.warning(
        "Image strategy '%s' encountered for text value (pii_type='%s') — applying full redaction",
        strategy, pii_type,
    )
    return f"[REDACTED:{pii_type.upper()}]", "masked"


# ---------------------------------------------------------------------------
# JSON-level element redaction
# ---------------------------------------------------------------------------

def redact_element(element: UnifiedElement, pii_type: str) -> UnifiedElement:
    """
    Apply text redaction to the element's `value` field in-place.

    For image regions (face, etc.) the JSON value is set to None rather than
    a placeholder string — the actual pixel redaction happens separately in
    redact_image_regions().

    Idempotent: calling twice on the same element is safe (second call detects
    that redaction was already applied and skips).
    """
    if element.redaction_applied is not None:
        logger.debug("Element '%s' already redacted — skipping", element.id)
        return element

    # Check whether this is an image-level redaction (blackbox/blur)
    rule = (
        _PII_POLICY.get(pii_type)
        or _VLM_POLICY.get(pii_type)
        or _DOM_INPUT_POLICY.get(pii_type)
    )
    strategy = (rule or {}).get("strategy", "full")

    if strategy in ("blackbox", "blur"):
        # Image region: null out JSON value; pixel redaction is separate
        element.value = None
        element.redaction_applied = "blackboxed" if strategy == "blackbox" else "blurred"
    else:
        element.value, element.redaction_applied = redact_text(element.value, pii_type)

    element.sensitive = True
    element._pii_type = pii_type
    return element


# ---------------------------------------------------------------------------
# Image-level redaction (Pillow)
# ---------------------------------------------------------------------------

def redact_image_regions(
    image: Image.Image,
    sensitive_bboxes: list[BBox],
    method: Optional[str] = None,
    blur_radius: Optional[int] = None,
) -> Image.Image:
    """
    Apply pixel-level redaction to `image` for each bbox in `sensitive_bboxes`.

    This function MUST run before any screenshot leaves the local machine,
    independently of JSON redaction.

    Parameters
    ----------
    image           : PIL Image (modified in-place on a copy)
    sensitive_bboxes: list of [x1, y1, x2, y2] regions to redact
    method          : "blackbox" or "blur"; defaults to policy default_method
    blur_radius     : Gaussian blur radius (pixels); defaults to policy value

    Returns
    -------
    A new PIL Image with the specified regions redacted.
    """
    method = method or _DEFAULT_IMAGE_METHOD
    blur_radius = blur_radius if blur_radius is not None else _BLUR_RADIUS

    # Work on a copy — never mutate the caller's image
    result = image.copy()

    for bbox in sensitive_bboxes:
        try:
            x1, y1, x2, y2 = (int(round(c)) for c in bbox)
        except (TypeError, ValueError) as exc:
            logger.warning("Cannot redact invalid bbox %r: %s", bbox, exc)
            continue

        # Clamp to image dimensions
        w, h = result.size
        x1, x2 = max(0, x1), min(w, x2)
        y1, y2 = max(0, y1), min(h, y2)

        if x2 <= x1 or y2 <= y1:
            logger.warning("Bbox %r is outside image bounds after clamping — skipped", bbox)
            continue

        if method == "blackbox":
            # Fill region with solid black
            region = Image.new("RGB", (x2 - x1, y2 - y1), color=(0, 0, 0))
            result.paste(region, (x1, y1))

        elif method == "blur":
            # Crop → blur → paste back
            region = result.crop((x1, y1, x2, y2))
            blurred = region.filter(ImageFilter.GaussianBlur(radius=blur_radius))
            result.paste(blurred, (x1, y1))

        else:
            logger.warning("Unknown image redaction method '%s' — defaulting to blackbox", method)
            region = Image.new("RGB", (x2 - x1, y2 - y1), color=(0, 0, 0))
            result.paste(region, (x1, y1))

    return result


# ---------------------------------------------------------------------------
# Screenshot helpers (base64 ↔ PIL)
# ---------------------------------------------------------------------------

def decode_screenshot(b64_string: str) -> Optional[Image.Image]:
    """
    Decode a base64-encoded screenshot string to a PIL Image.
    Returns None and logs a warning on any decode failure.
    """
    try:
        raw = base64.b64decode(b64_string)
        return Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to decode screenshot: %s", exc)
        return None


def encode_screenshot(image: Image.Image) -> str:
    """Encode a PIL Image to a base64 PNG string."""
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("utf-8")
