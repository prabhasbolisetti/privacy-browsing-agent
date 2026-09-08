"""
fusion.py
=========
IoU-based matching and merge/dedup logic.

Processing order (per spec section 4):
  1. Start from DOM elements. For each, find the best-matching OCR block
     (IoU > threshold) and the best-matching VLM region (IoU > threshold).
  2. Add VLM regions that have NO overlapping DOM element.
  3. Add any remaining OCR blocks not consumed in step 1.

Source priority when merging: DOM > OCR > VLM.

Every OCR block / VLM region is consumed by exactly one output element.
"""

from __future__ import annotations

import logging
import uuid
from typing import Optional

from schemas import (
    BBox,
    DOMElement,
    DOMPayload,
    OCRBlock,
    OCRPayload,
    UnifiedElement,
    VLMPayload,
    VLMRegion,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants — change field names here if teammates' schemas differ
# ---------------------------------------------------------------------------
# DOM interactive tags: elements a user or agent can act on
INTERACTIVE_TAGS: frozenset[str] = frozenset({"input", "button", "select", "a", "textarea"})


# ---------------------------------------------------------------------------
# IoU helpers
# ---------------------------------------------------------------------------

def _bbox_area(bbox: BBox) -> float:
    """Return the area of a bounding box [x1, y1, x2, y2]."""
    return max(0.0, bbox[2] - bbox[0]) * max(0.0, bbox[3] - bbox[1])


def compute_iou(a: BBox, b: BBox) -> float:
    """
    Compute Intersection-over-Union for two bboxes.
    Returns 0.0 if either bbox is invalid or there is no overlap.
    """
    # Intersection
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])

    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter == 0.0:
        return 0.0

    area_a = _bbox_area(a)
    area_b = _bbox_area(b)
    union = area_a + area_b - inter
    if union <= 0.0:
        return 0.0

    return inter / union


def _best_match(
    target_bbox: BBox,
    candidates: list[tuple[int, BBox]],
    threshold: float,
) -> Optional[int]:
    """
    Find the index into `candidates` with the highest IoU against `target_bbox`,
    provided that IoU exceeds `threshold`. Returns None if no match qualifies.

    `candidates` is a list of (original_index, bbox) tuples so the caller can
    remove the winner from whatever pool it tracks.
    """
    best_idx: Optional[int] = None
    best_iou: float = threshold  # must strictly exceed threshold to match

    for orig_idx, cand_bbox in candidates:
        iou = compute_iou(target_bbox, cand_bbox)
        if iou > best_iou:
            best_iou = iou
            best_idx = orig_idx

    return best_idx


# ---------------------------------------------------------------------------
# Merge helpers
# ---------------------------------------------------------------------------

def _dom_to_unified(elem: DOMElement) -> UnifiedElement:
    """Convert a DOMElement into a UnifiedElement (no OCR/VLM data yet)."""
    tag = (elem.tag or "").lower()
    return UnifiedElement(
        id=elem.dom_id or f"dom-{uuid.uuid4().hex[:8]}",
        type=tag or "unknown",
        subtype=elem.input_type,
        label=elem.label,
        value=elem.value,
        bbox=elem.bbox,
        interactive=(tag in INTERACTIVE_TAGS),
        sensitive=False,
        redaction_applied=None,
        _source="dom",
    )


def _ocr_to_unified(block: OCRBlock, block_idx: int) -> UnifiedElement:
    """Convert a standalone OCR block into a UnifiedElement."""
    return UnifiedElement(
        id=f"ocr-{block_idx}",
        type="text_block",
        subtype=None,
        label=None,
        value=block.text,
        bbox=block.bbox,
        interactive=False,
        sensitive=False,
        redaction_applied=None,
        _source="ocr",
        _pii_type=block.pii_type,
    )


def _vlm_to_unified(region: VLMRegion, region_idx: int) -> UnifiedElement:
    """Convert a standalone VLM region into a UnifiedElement."""
    label = (region.label or "unknown").lower()
    return UnifiedElement(
        id=f"vlm-{region_idx}",
        type="image_region",
        subtype=label,
        label=label,
        value=region.text,
        bbox=region.bbox,
        interactive=False,
        sensitive=False,
        redaction_applied=None,
        _source="vlm",
    )


def _merge_ocr_into(unified: UnifiedElement, block: OCRBlock, ocr_min_conf: float) -> None:
    """
    Enrich a DOM-derived UnifiedElement with data from a matching OCR block.

    Rules:
    - OCR text value fills in if the DOM value is absent.
    - pii_type is taken from the OCR block only if confidence >= ocr_min_conf.
    - Low-confidence blocks are logged but their pii_type is ignored.
    """
    conf = block.confidence if block.confidence is not None else 0.0

    if conf < ocr_min_conf:
        logger.info(
            "OCR block '%s' (pii_type=%s) below min confidence %.2f — pii_type ignored",
            block.text, block.pii_type, ocr_min_conf,
        )
        # Still fill in text value if DOM has none, but don't set pii_type
        if unified.value is None and block.text:
            unified.value = block.text
        return

    # Fill in value from OCR if DOM didn't provide one
    if unified.value is None and block.text:
        unified.value = block.text

    # Inherit pii_type from OCR (DOM signal takes priority — only set if not already set
    # by DOM-level logic; sensitivity.py will resolve conflicts later using priority rules)
    if block.pii_type:
        # Store on the private field; sensitivity.py reads this
        unified._pii_type = block.pii_type

    # Widen source tag
    unified._source = "dom+ocr"


def _merge_vlm_into(unified: UnifiedElement, region: VLMRegion) -> None:
    """
    Enrich a DOM-derived UnifiedElement with a matching VLM region.
    VLM is lowest priority — only fills gaps.
    """
    if unified.subtype is None and region.label:
        unified.subtype = region.label.lower()
    if unified.value is None and region.text:
        unified.value = region.text
    # Widen source tag
    if unified._source == "dom":
        unified._source = "dom+vlm"
    elif unified._source == "dom+ocr":
        unified._source = "dom+ocr+vlm"


# ---------------------------------------------------------------------------
# Main fusion entry point
# ---------------------------------------------------------------------------

def fuse(
    dom: DOMPayload,
    vlm: VLMPayload,
    ocr: OCRPayload,
    iou_threshold: float = 0.5,
    ocr_min_conf: float = 0.5,
) -> list[UnifiedElement]:
    """
    Merge DOM, VLM, and OCR data into a single deduplicated list of
    UnifiedElement objects.

    Parameters
    ----------
    dom            : validated DOMPayload (may have zero elements)
    vlm            : validated VLMPayload (may have zero regions)
    ocr            : validated OCRPayload (may have zero blocks)
    iou_threshold  : minimum IoU to consider two bboxes the same element
    ocr_min_conf   : OCR blocks below this confidence are logged but their
                     pii_type is NOT used for redaction decisions

    Returns
    -------
    List of UnifiedElement, ordered: DOM-anchored first, then VLM-only,
    then OCR-only orphans.
    """
    # Build mutable pools keyed by original index so we can mark items consumed.
    # Only elements with a valid bbox can participate in IoU matching.
    ocr_pool: dict[int, OCRBlock] = {}
    for i, blk in enumerate(ocr.text_blocks):
        if blk.bbox is None:
            logger.warning(
                "OCR block index %d has missing/malformed bbox ('%s') — "
                "excluded from IoU matching but logged",
                i, blk.text,
            )
        ocr_pool[i] = blk  # keep even bbox-less blocks; they'll become orphan elements

    vlm_pool: dict[int, VLMRegion] = {}
    for i, reg in enumerate(vlm.detected_regions):
        if reg.bbox is None:
            logger.warning(
                "VLM region index %d (label='%s') has missing/malformed bbox — "
                "excluded from IoU matching",
                i, reg.label,
            )
        vlm_pool[i] = reg

    unified_elements: list[UnifiedElement] = []

    # ── STEP 1: Anchor on DOM elements ──────────────────────────────────────
    for dom_elem in dom.elements:
        ue = _dom_to_unified(dom_elem)

        if dom_elem.bbox is not None:
            # Build candidate lists from remaining pool entries that have bboxes
            ocr_candidates = [
                (idx, blk.bbox)
                for idx, blk in ocr_pool.items()
                if blk.bbox is not None
            ]
            vlm_candidates = [
                (idx, reg.bbox)
                for idx, reg in vlm_pool.items()
                if reg.bbox is not None
            ]

            # Best-matching OCR block
            best_ocr_idx = _best_match(dom_elem.bbox, ocr_candidates, iou_threshold)
            if best_ocr_idx is not None:
                _merge_ocr_into(ue, ocr_pool[best_ocr_idx], ocr_min_conf)
                del ocr_pool[best_ocr_idx]  # consume

            # Best-matching VLM region
            best_vlm_idx = _best_match(dom_elem.bbox, vlm_candidates, iou_threshold)
            if best_vlm_idx is not None:
                _merge_vlm_into(ue, vlm_pool[best_vlm_idx])
                del vlm_pool[best_vlm_idx]  # consume

        unified_elements.append(ue)

    # ── STEP 2: Remaining VLM regions (no DOM overlap) ─────────────────────
    for idx, reg in list(vlm_pool.items()):
        # Check if this VLM region overlaps any remaining OCR block
        ocr_candidates = [
            (oidx, blk.bbox)
            for oidx, blk in ocr_pool.items()
            if blk.bbox is not None and reg.bbox is not None
        ]
        ue = _vlm_to_unified(reg, idx)

        if reg.bbox is not None:
            best_ocr_idx = _best_match(reg.bbox, ocr_candidates, iou_threshold)
            if best_ocr_idx is not None:
                blk = ocr_pool[best_ocr_idx]
                conf = blk.confidence if blk.confidence is not None else 0.0
                if conf >= ocr_min_conf and blk.pii_type:
                    ue._pii_type = blk.pii_type
                if ue.value is None and blk.text:
                    ue.value = blk.text
                ue._source = "vlm+ocr"
                del ocr_pool[best_ocr_idx]  # consume

        unified_elements.append(ue)

    # ── STEP 3: Remaining OCR-only orphan blocks ─────────────────────────────
    for idx, blk in ocr_pool.items():
        ue = _ocr_to_unified(blk, idx)
        unified_elements.append(ue)

    logger.debug(
        "Fusion complete: %d DOM + %d VLM-only + %d OCR-only = %d total elements",
        len(dom.elements),
        len(vlm_pool),
        len(ocr_pool),  # size after DOM+VLM consumption
        len(unified_elements),
    )

    return unified_elements
