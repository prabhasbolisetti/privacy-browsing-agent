"""
schemas.py
==========
Pydantic models for every input and output shape in the privacy pipeline.

Field-name constants live at the top of each section so a one-line change
here propagates to all validation, fusion, and redaction code that imports
from this module.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# BBox helper
# ---------------------------------------------------------------------------

BBox = list[float]  # [x1, y1, x2, y2] in screenshot pixel coordinates


def _validate_bbox(v: Any, field_name: str = "bbox") -> Optional[BBox]:
    """
    Validate and normalise a bbox value.
    Returns None (not raises) when the value is absent or malformed so
    callers can decide whether to skip or still process the element.
    """
    if v is None:
        return None
    if not isinstance(v, (list, tuple)) or len(v) != 4:
        logger.warning("Malformed %s (expected 4-element list): %r — skipping bbox", field_name, v)
        return None
    try:
        coords = [float(c) for c in v]
    except (TypeError, ValueError):
        logger.warning("Non-numeric %s: %r — skipping bbox", field_name, v)
        return None
    x1, y1, x2, y2 = coords
    if x2 <= x1 or y2 <= y1:
        logger.warning("Degenerate %s (x2<=x1 or y2<=y1): %r — skipping bbox", field_name, coords)
        return None
    return coords


# ---------------------------------------------------------------------------
# ── INPUT: DOM payload (from UI Dev 1) ──────────────────────────────────────
# ---------------------------------------------------------------------------

class DOMElement(BaseModel):
    dom_id: Optional[str] = Field(None, description="Unique DOM identifier for the element")
    tag: Optional[str] = Field(None, description="HTML tag name, e.g. 'input', 'button'")
    input_type: Optional[str] = Field(None, description="HTML input type attribute; null for non-form elements")
    label: Optional[str] = Field(None, description="Human-readable label text associated with the element")
    value: Optional[str] = Field(None, description="Current value of the element, if any")
    bbox: Optional[BBox] = Field(None, description="[x1, y1, x2, y2] bounding box in screenshot pixels")
    attributes: Optional[dict[str, Any]] = Field(default_factory=dict, description="Additional HTML attributes")

    @field_validator("bbox", mode="before")
    @classmethod
    def validate_bbox(cls, v: Any) -> Optional[BBox]:
        return _validate_bbox(v, "DOMElement.bbox")

    model_config = {"extra": "ignore"}


class DOMPayload(BaseModel):
    elements: list[DOMElement] = Field(default_factory=list)

    model_config = {"extra": "ignore"}


# ---------------------------------------------------------------------------
# ── INPUT: VLM payload (from Dev 1) ─────────────────────────────────────────
# ---------------------------------------------------------------------------

class VLMRegion(BaseModel):
    label: Optional[str] = Field(None, description="Open-ended region label, e.g. 'face', 'button', 'image'")
    bbox: Optional[BBox] = Field(None, description="[x1, y1, x2, y2] bounding box in screenshot pixels")
    confidence: Optional[float] = Field(None, ge=0.0, le=1.0)
    text: Optional[str] = Field(None, description="Text content detected in this region, if any")

    @field_validator("bbox", mode="before")
    @classmethod
    def validate_bbox(cls, v: Any) -> Optional[BBox]:
        return _validate_bbox(v, "VLMRegion.bbox")

    model_config = {"extra": "ignore"}


class VLMPayload(BaseModel):
    screen_description: Optional[str] = Field(None, description="Natural-language description of the whole screen")
    detected_regions: list[VLMRegion] = Field(default_factory=list)

    model_config = {"extra": "ignore"}


# ---------------------------------------------------------------------------
# ── INPUT: OCR/PII payload (from Dev 2) ─────────────────────────────────────
# ---------------------------------------------------------------------------

class OCRBlock(BaseModel):
    text: Optional[str] = Field(None)
    bbox: Optional[BBox] = Field(None, description="[x1, y1, x2, y2] bounding box in screenshot pixels")
    pii_type: Optional[str] = Field(None, description="PII category label, e.g. 'email', 'phone'; null if not sensitive")
    confidence: Optional[float] = Field(None, ge=0.0, le=1.0)

    @field_validator("bbox", mode="before")
    @classmethod
    def validate_bbox(cls, v: Any) -> Optional[BBox]:
        return _validate_bbox(v, "OCRBlock.bbox")

    model_config = {"extra": "ignore"}


class OCRPayload(BaseModel):
    text_blocks: list[OCRBlock] = Field(default_factory=list)

    model_config = {"extra": "ignore"}


# ---------------------------------------------------------------------------
# ── OUTPUT: unified / sanitised element ─────────────────────────────────────
# ---------------------------------------------------------------------------

class UnifiedElement(BaseModel):
    """
    A single screen element after fusion and redaction.
    This is what gets forwarded to the planning/agent layer.
    """
    id: Optional[str] = Field(None, description="Stable element ID, preferring DOM id")
    type: Optional[str] = Field(None, description="Element type: 'input', 'button', 'image_region', etc.")
    subtype: Optional[str] = Field(None, description="More specific type, e.g. HTML input_type or VLM label")
    label: Optional[str] = Field(None)
    value: Optional[str] = Field(None, description="Redacted value if sensitive, otherwise raw value")
    bbox: Optional[BBox] = Field(None)
    interactive: bool = Field(False, description="True if the agent or user can act on this element")
    sensitive: bool = Field(False, description="True if any sensitivity rule fired on this element")
    redaction_applied: Optional[str] = Field(
        None,
        description="'masked', 'blurred', 'blackboxed', or null when no redaction was applied",
    )
    # Internal metadata — stripped before returning to the agent layer
    _pii_type: Optional[str] = None       # resolved pii_type used for redaction
    _source: Optional[str] = None         # 'dom', 'ocr', 'vlm', or combination

    model_config = {"extra": "ignore"}


# ---------------------------------------------------------------------------
# ── OUTPUT: redaction log ────────────────────────────────────────────────────
# ---------------------------------------------------------------------------

class RedactionLog(BaseModel):
    total_elements: int = 0
    redacted_count: int = 0
    by_type: dict[str, int] = Field(default_factory=dict)
    skipped_blocks: list[str] = Field(
        default_factory=list,
        description="Log of blocks skipped due to malformed data or low confidence",
    )


# ---------------------------------------------------------------------------
# ── OUTPUT: full sanitized screen context ───────────────────────────────────
# ---------------------------------------------------------------------------

class SanitizedOutput(BaseModel):
    elements: list[UnifiedElement] = Field(default_factory=list)
    screen_summary: Optional[str] = Field(None)
    redaction_log: RedactionLog = Field(default_factory=RedactionLog)


# ---------------------------------------------------------------------------
# ── API: request / response bodies ──────────────────────────────────────────
# ---------------------------------------------------------------------------

class SanitizeRequest(BaseModel):
    dom: Optional[dict[str, Any]] = Field(None, description="Raw DOM payload dict; parsed into DOMPayload internally")
    vlm: Optional[dict[str, Any]] = Field(None, description="Raw VLM payload dict; parsed into VLMPayload internally")
    ocr: Optional[dict[str, Any]] = Field(None, description="Raw OCR payload dict; parsed into OCRPayload internally")
    screenshot_base64: Optional[str] = Field(None, description="Optional base64-encoded PNG/JPEG screenshot")

    model_config = {"extra": "ignore"}


class SanitizeResponse(BaseModel):
    elements: list[UnifiedElement]
    screen_summary: Optional[str]
    redaction_log: RedactionLog
    redacted_screenshot_base64: Optional[str] = Field(
        None,
        description="Base64-encoded redacted screenshot; present only when screenshot_base64 was provided in the request",
    )
