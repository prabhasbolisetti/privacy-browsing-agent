"""
pipeline.py
===========
Orchestrator: sanitize_screen_context()

Ties together fusion → sensitivity classification → redaction into a single
call.  This is the only entry point that downstream code (api.py, tests, or
Dev 4's planner) should call.

Flow
----
1. Parse and validate each raw payload with Pydantic (tolerates missing/partial input).
2. Load fusion thresholds from the policy config.
3. Fuse DOM + VLM + OCR into a deduplicated list of UnifiedElements.
4. For each element, run sensitivity classification and apply text redaction.
5. If a screenshot was provided, collect sensitive bboxes and apply image redaction.
6. Build and return a SanitizedOutput (elements + screen_summary + redaction_log).
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Optional

from pydantic import ValidationError

from fusion import fuse
from redaction import (
    decode_screenshot,
    encode_screenshot,
    redact_element,
    redact_image_regions,
)
from schemas import (
    DOMElement,
    DOMPayload,
    OCRPayload,
    RedactionLog,
    SanitizedOutput,
    UnifiedElement,
    VLMPayload,
)
from sensitivity import classify

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Load fusion/OCR thresholds from policy config
# ---------------------------------------------------------------------------

_POLICY_PATH = Path(__file__).parent / "config" / "redaction_policy.json"


def _load_fusion_config() -> dict:
    try:
        with open(_POLICY_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh).get("fusion", {})
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        logger.error("Could not load fusion config from policy: %s", exc)
        return {}


_FUSION_CFG: dict = _load_fusion_config()
_IOU_THRESHOLD: float = float(_FUSION_CFG.get("iou_threshold", 0.5))
_OCR_MIN_CONF: float = float(_FUSION_CFG.get("ocr_min_confidence", 0.5))


# ---------------------------------------------------------------------------
# Safe payload parsers — never raise, always return a valid (possibly empty) model
# ---------------------------------------------------------------------------

def _parse_dom(raw: Optional[dict]) -> tuple[DOMPayload, list[str]]:
    """Parse raw DOM dict. Returns (DOMPayload, list_of_skip_messages)."""
    skips: list[str] = []
    if raw is None:
        skips.append("DOM payload absent — treating as empty")
        return DOMPayload(), skips
    try:
        return DOMPayload.model_validate(raw), skips
    except ValidationError as exc:
        skips.append(f"DOM payload validation error: {exc} — treating as empty")
        logger.warning("DOM payload validation failed: %s", exc)
        return DOMPayload(), skips


def _parse_vlm(raw: Optional[dict]) -> tuple[VLMPayload, list[str]]:
    skips: list[str] = []
    if raw is None:
        skips.append("VLM payload absent — treating as empty")
        return VLMPayload(), skips
    try:
        return VLMPayload.model_validate(raw), skips
    except ValidationError as exc:
        skips.append(f"VLM payload validation error: {exc} — treating as empty")
        logger.warning("VLM payload validation failed: %s", exc)
        return VLMPayload(), skips


def _parse_ocr(raw: Optional[dict]) -> tuple[OCRPayload, list[str]]:
    skips: list[str] = []
    if raw is None:
        skips.append("OCR payload absent — treating as empty")
        return OCRPayload(), skips
    try:
        return OCRPayload.model_validate(raw), skips
    except ValidationError as exc:
        skips.append(f"OCR payload validation error: {exc} — treating as empty")
        logger.warning("OCR payload validation failed: %s", exc)
        return OCRPayload(), skips


# ---------------------------------------------------------------------------
# DOM element lookup — needed to pass original DOMElement to classify()
# ---------------------------------------------------------------------------

def _build_dom_index(dom: DOMPayload) -> dict[str, DOMElement]:
    """Map dom_id → DOMElement for O(1) lookup during classification."""
    index: dict[str, DOMElement] = {}
    for elem in dom.elements:
        if elem.dom_id:
            index[elem.dom_id] = elem
    return index


# ---------------------------------------------------------------------------
# Sensitivity signals that come from image-level VLM labels
# ---------------------------------------------------------------------------

_IMAGE_REDACTION_LABELS: frozenset[str] = frozenset({"face"})

# pii_type values whose redaction strategy is image-level (blur/blackbox)
_IMAGE_PII_TYPES: frozenset[str] = frozenset({"face"})


# ---------------------------------------------------------------------------
# Main orchestrator
# ---------------------------------------------------------------------------

def sanitize_screen_context(
    dom: Optional[dict] = None,
    vlm: Optional[dict] = None,
    ocr: Optional[dict] = None,
    screenshot_b64: Optional[str] = None,
) -> tuple[SanitizedOutput, Optional[str]]:
    """
    End-to-end privacy pipeline for one screen frame.

    Parameters
    ----------
    dom            : raw DOM payload dict (from UI Dev 1)
    vlm            : raw VLM payload dict (from Dev 1)
    ocr            : raw OCR/PII payload dict (from Dev 2)
    screenshot_b64 : optional base64-encoded PNG/JPEG screenshot

    Returns
    -------
    (SanitizedOutput, redacted_screenshot_b64)
      - SanitizedOutput contains elements, screen_summary, and redaction_log
      - redacted_screenshot_b64 is a base64 PNG string if input was provided,
        otherwise None
    """
    t_start = time.perf_counter()

    # ── 1. Parse payloads ────────────────────────────────────────────────────
    dom_payload, dom_skips = _parse_dom(dom)
    vlm_payload, vlm_skips = _parse_vlm(vlm)
    ocr_payload, ocr_skips = _parse_ocr(ocr)

    all_skips: list[str] = dom_skips + vlm_skips + ocr_skips

    # ── 2. Fuse ──────────────────────────────────────────────────────────────
    try:
        elements: list[UnifiedElement] = fuse(
            dom_payload,
            vlm_payload,
            ocr_payload,
            iou_threshold=_IOU_THRESHOLD,
            ocr_min_conf=_OCR_MIN_CONF,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("Fusion stage failed unexpectedly: %s", exc, exc_info=True)
        elements = []
        all_skips.append(f"Fusion failed: {exc}")

    # Build a lookup so classify() can access the original DOMElement's attributes
    dom_index = _build_dom_index(dom_payload)

    # ── 3. Classify & redact (JSON level) ────────────────────────────────────
    redacted_count = 0
    by_type: dict[str, int] = {}
    sensitive_bboxes: list = []  # for image redaction

    for elem in elements:
        try:
            dom_elem = dom_index.get(elem.id)  # may be None for VLM/OCR-only elements
            is_sensitive, pii_type = classify(elem, dom_elem=dom_elem)

            if is_sensitive and pii_type:
                # Apply JSON-level redaction
                redact_element(elem, pii_type)
                redacted_count += 1
                by_type[pii_type] = by_type.get(pii_type, 0) + 1

                # Collect bbox for image redaction if it's an image-level type
                if pii_type in _IMAGE_PII_TYPES and elem.bbox is not None:
                    sensitive_bboxes.append(elem.bbox)

            elif is_sensitive and pii_type is None:
                # Sensitive but no pii_type resolved — apply full redaction as safe default
                logger.warning(
                    "Element '%s' classified sensitive but pii_type is None — "
                    "applying full redaction",
                    elem.id,
                )
                elem.value = "[REDACTED:UNKNOWN]"
                elem.redaction_applied = "masked"
                elem.sensitive = True
                redacted_count += 1
                by_type["unknown"] = by_type.get("unknown", 0) + 1

        except Exception as exc:  # noqa: BLE001
            logger.error(
                "Classification/redaction failed for element '%s': %s",
                elem.id, exc, exc_info=True,
            )
            all_skips.append(f"Element '{elem.id}' skipped during classification: {exc}")

    # ── 4. Image redaction ───────────────────────────────────────────────────
    redacted_screenshot_b64: Optional[str] = None

    if screenshot_b64:
        try:
            t_img_start = time.perf_counter()
            img = decode_screenshot(screenshot_b64)
            if img is not None:
                if sensitive_bboxes:
                    img = redact_image_regions(img, sensitive_bboxes)
                redacted_screenshot_b64 = encode_screenshot(img)
                t_img_ms = (time.perf_counter() - t_img_start) * 1000
                logger.info(
                    "Image redaction completed in %.1f ms (%d region(s))",
                    t_img_ms, len(sensitive_bboxes),
                )
            else:
                all_skips.append("Screenshot could not be decoded — image redaction skipped")
        except Exception as exc:  # noqa: BLE001
            logger.error("Image redaction failed: %s", exc, exc_info=True)
            all_skips.append(f"Image redaction failed: {exc}")

    # ── 5. Build output ──────────────────────────────────────────────────────
    log = RedactionLog(
        total_elements=len(elements),
        redacted_count=redacted_count,
        by_type=by_type,
        skipped_blocks=all_skips,
    )

    output = SanitizedOutput(
        elements=elements,
        screen_summary=vlm_payload.screen_description,
        redaction_log=log,
    )

    t_elapsed_ms = (time.perf_counter() - t_start) * 1000
    logger.info(
        "Pipeline complete: %d elements, %d redacted, %.1f ms (JSON path)",
        len(elements), redacted_count, t_elapsed_ms,
    )

    return output, redacted_screenshot_b64
