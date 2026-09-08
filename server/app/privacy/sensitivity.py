"""
sensitivity.py
==============
Sensitivity classification rules (spec section 5).

An element is sensitive if ANY of the following fire:
  A) DOM input_type is in the sensitive set  (password, email, tel, credit-card)
  B) DOM attribute 'name' or 'id' contains a sensitive keyword as a substring
     (case-insensitive; never applied to display text / button labels)
  C) A matched OCR block carries a non-null pii_type (already stored on the
     UnifiedElement as _pii_type by fusion.py)
  D) VLM label is 'face'

False-positive guard (spec section 5):
  - Keyword matching is ONLY against DOM attribute values (name, id), never
    against display text such as element.label or element.value.
  - pii_type classification uses ONLY the value already set by Dev 2's OCR
    detector — we never re-run keyword matching on raw text ourselves.

Conflict resolution when multiple sources fire (spec section 11):
  - DOM signal wins over OCR; if only OCR/VLM conflict, prefer the
    higher-confidence detection.  In practice, for pii_type we take the
    first non-null value in DOM→OCR→VLM priority order.
"""

from __future__ import annotations

import logging
from typing import Optional

from schemas import DOMElement, UnifiedElement

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configurable keyword / type sets — change here, no logic changes needed
# ---------------------------------------------------------------------------

# DOM input_type values that always indicate sensitive content
SENSITIVE_INPUT_TYPES: frozenset[str] = frozenset(
    {"password", "email", "tel", "credit-card"}
)

# Substrings matched (case-insensitive) against DOM 'name' and 'id' attributes
# ONLY — never against free text.
SENSITIVE_ATTR_KEYWORDS: frozenset[str] = frozenset(
    {"ssn", "card", "phone", "email"}
)

# VLM labels that mark a region as sensitive (image-level, requires blur/blackbox)
SENSITIVE_VLM_LABELS: frozenset[str] = frozenset({"face"})

# Interactive HTML tags — used to guard against labelling interactive elements
# as sensitive purely on the basis of display text.
INTERACTIVE_TAGS: frozenset[str] = frozenset({"input", "button", "select", "a", "textarea"})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _check_input_type(input_type: Optional[str]) -> Optional[str]:
    """
    Rule A: returns the pii_type implied by the DOM input_type, or None.
    Mapping is intentionally minimal — the full strategy lives in the policy.
    """
    if input_type is None:
        return None
    it = input_type.lower().strip()
    if it in SENSITIVE_INPUT_TYPES:
        # Map HTML input types to our canonical pii_type labels
        _map = {
            "password":    "password",
            "email":       "email",
            "tel":         "phone",
            "credit-card": "credit_card",
        }
        return _map.get(it, it)
    return None


def _check_dom_attributes(attributes: Optional[dict]) -> Optional[str]:
    """
    Rule B: returns the first matching keyword found in 'name' or 'id'
    attribute values (case-insensitive substring match), or None.

    Deliberately does NOT inspect 'label', 'value', or any display text.
    """
    if not attributes:
        return None
    # Only these two attribute keys are subject to keyword matching
    attr_candidates = {
        k: str(v)
        for k, v in attributes.items()
        if k.lower() in ("name", "id")
    }
    for attr_value in attr_candidates.values():
        lower_val = attr_value.lower()
        for kw in SENSITIVE_ATTR_KEYWORDS:
            if kw in lower_val:
                # Map keyword to canonical pii_type
                _kw_map = {
                    "ssn":   "ssn",
                    "card":  "credit_card",
                    "phone": "phone",
                    "email": "email",
                }
                return _kw_map.get(kw, kw)
    return None


def _check_vlm_label(subtype: Optional[str]) -> bool:
    """Rule D: True if the VLM label is in the sensitive set."""
    return (subtype or "").lower() in SENSITIVE_VLM_LABELS


# ---------------------------------------------------------------------------
# Main classification entry point
# ---------------------------------------------------------------------------

def classify(
    element: UnifiedElement,
    dom_elem: Optional[DOMElement] = None,
) -> tuple[bool, Optional[str]]:
    """
    Determine whether `element` is sensitive and which pii_type to use for
    redaction.

    Parameters
    ----------
    element  : UnifiedElement produced by fusion.py
    dom_elem : the original DOMElement that anchored this element (if any),
               providing access to the full `attributes` dict.

    Returns
    -------
    (is_sensitive, resolved_pii_type)
      - is_sensitive    : bool
      - resolved_pii_type : canonical pii_type string or None (used by
                            redaction.py to look up the policy table)
    """
    reasons: list[str] = []
    # We collect all firing pii_types in DOM→OCR→VLM priority order and take
    # the first non-null one (highest priority source wins).
    candidate_pii_types: list[Optional[str]] = []

    # ── Rule A: sensitive input_type ────────────────────────────────────────
    input_type = element.subtype if element._source and "dom" in element._source else None
    # Also check via dom_elem directly for robustness
    if dom_elem is not None:
        input_type = dom_elem.input_type

    pii_from_input_type = _check_input_type(input_type)
    if pii_from_input_type:
        reasons.append(f"input_type={input_type!r}")
        candidate_pii_types.append(pii_from_input_type)

    # ── Rule B: sensitive DOM attribute keyword ──────────────────────────────
    dom_attrs: Optional[dict] = None
    if dom_elem is not None:
        dom_attrs = dom_elem.attributes
    elif element._source and "dom" in element._source:
        # Fallback: no original DOMElement reference passed (shouldn't happen in
        # normal pipeline flow, but handle gracefully)
        dom_attrs = None

    pii_from_attr = _check_dom_attributes(dom_attrs)
    if pii_from_attr:
        # False-positive guard: if this is an interactive non-input tag (e.g. a
        # button), attribute-keyword match alone is NOT sufficient — buttons can
        # have name="email-submit-btn" legitimately.
        # We only guard against button/link tags, not input/select/textarea which
        # are the actual data-entry elements we care about.
        elem_type = (element.type or "").lower()
        if elem_type in ("button", "a"):
            logger.debug(
                "Attribute keyword '%s' found on tag '%s' — suppressed (non-input interactive)",
                pii_from_attr, elem_type,
            )
        else:
            reasons.append(f"dom_attr_keyword={pii_from_attr!r}")
            candidate_pii_types.append(pii_from_attr)

    # ── Rule C: OCR pii_type ────────────────────────────────────────────────
    ocr_pii = element._pii_type  # set by fusion.py from OCR block
    if ocr_pii:
        reasons.append(f"ocr_pii_type={ocr_pii!r}")
        candidate_pii_types.append(ocr_pii)

    # ── Rule D: VLM face label ───────────────────────────────────────────────
    if _check_vlm_label(element.subtype):
        reasons.append(f"vlm_label={element.subtype!r}")
        candidate_pii_types.append("face")  # special image-redaction pii_type

    # ── Resolve ──────────────────────────────────────────────────────────────
    is_sensitive = bool(candidate_pii_types)
    # Pick the highest-priority (first in list) resolved pii_type
    resolved_pii_type = next((pt for pt in candidate_pii_types if pt), None)

    if is_sensitive:
        logger.debug(
            "Element '%s' classified sensitive: %s → pii_type='%s'",
            element.id, reasons, resolved_pii_type,
        )

    return is_sensitive, resolved_pii_type
