"""Visual-DOM fusion matcher for grounding VLM predictions onto live DOM elements."""

from __future__ import annotations

import math
import re
from typing import Iterable

from app.fusion.schemas import DOMElement, FusionResult, MatchedElement
from app.vision.schemas import BoundingBox, VLMAnalysis

_REDACTED_TOKEN_RE = re.compile(r"\[redacted(?:_[a-z0-9]+)?\]", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z0-9]+")

_CLICKABLE_TAGS = {"a", "button", "summary", "label", "option"}
_CLICKABLE_ROLES = {"button", "link", "menuitem", "tab", "checkbox", "radio", "switch"}
_TYPEABLE_TAGS = {"input", "textarea"}
_TYPEABLE_INPUT_TYPES = {
    None,
    "",
    "text",
    "search",
    "url",
    "number",
    "email",
    "tel",
    "password",
}
_SELECTABLE_TAGS = {"select"}
_SELECTABLE_ROLES = {"combobox", "listbox"}


def _tokenize(text: str | None) -> set[str]:
    if not text:
        return set()
    cleaned = _REDACTED_TOKEN_RE.sub(" ", text.lower())
    return set(_WORD_RE.findall(cleaned))


def compute_iou(a: BoundingBox, b: BoundingBox) -> float:
    """Compute Intersection-over-Union of two axis-aligned bounding boxes."""
    x1 = max(a.x, b.x)
    y1 = max(a.y, b.y)
    x2 = min(a.x + a.width, b.x + b.width)
    y2 = min(a.y + a.height, b.y + b.height)
    inter_w = max(0.0, x2 - x1)
    inter_h = max(0.0, y2 - y1)
    inter_area = inter_w * inter_h
    if inter_area <= 0.0:
        return 0.0
    union = a.area + b.area - inter_area
    if union <= 0.0:
        return 0.0
    return min(1.0, inter_area / union)


def _normalize_target_bbox(
    bbox: BoundingBox,
    viewport_width: float,
    viewport_height: float,
) -> BoundingBox:
    """Convert normalized [0..1] or [0..1000] VLM boxes into viewport CSS pixels if needed."""
    max_coord = max(bbox.x, bbox.y, bbox.x + bbox.width, bbox.y + bbox.height)
    if max_coord <= 1.05 and (viewport_width > 20 and viewport_height > 20):
        return BoundingBox(
            x=bbox.x * viewport_width,
            y=bbox.y * viewport_height,
            width=bbox.width * viewport_width,
            height=bbox.height * viewport_height,
        )
    if (
        bbox.x <= 1000
        and bbox.y <= 1000
        and (bbox.x + bbox.width) <= 1000
        and (bbox.y + bbox.height) <= 1000
        and (viewport_width > 1050 or viewport_height > 1050)
    ):
        return BoundingBox(
            x=(bbox.x / 1000.0) * viewport_width,
            y=(bbox.y / 1000.0) * viewport_height,
            width=(bbox.width / 1000.0) * viewport_width,
            height=(bbox.height / 1000.0) * viewport_height,
        )
    return bbox


def _action_compatibility_score(action: str, element: DOMElement) -> tuple[float, str | None]:
    tag = element.tag.lower()
    role = (element.role or "").lower()
    input_type = (element.type or "").lower() if element.type is not None else None

    if action == "type":
        if tag == "textarea" or (
            tag == "input" and (input_type in _TYPEABLE_INPUT_TYPES)
        ):
            return 0.15, "action_compatible:typeable"
        if role in {"textbox", "searchbox"}:
            return 0.15, "action_compatible:textbox_role"
        return -0.25, None

    if action == "select":
        if tag in _SELECTABLE_TAGS or role in _SELECTABLE_ROLES:
            return 0.18, "action_compatible:selectable"
        return -0.20, None

    if action == "click":
        if (
            tag in _CLICKABLE_TAGS
            or role in _CLICKABLE_ROLES
            or (tag == "input" and input_type in {"submit", "button", "checkbox", "radio", "reset"})
        ):
            return 0.12, "action_compatible:clickable"
        return 0.0, None

    return 0.0, None


class FusionMatcher:
    """Fuses VLM intent (ID, description, bbox) with live DOM metadata."""

    def ground(
        self,
        raw_cmd: str,
        analysis: VLMAnalysis,
        context: object,
    ) -> FusionResult:
        """Bridge planner VLM grounding calls onto `match(...)`."""
        elements = getattr(context, "elements", None)
        if elements is None and isinstance(context, dict):
            elements = context.get("elements") or context.get("dom_elements") or []
        element_list = list(elements or [])

        viewport = getattr(context, "viewport", None)
        if viewport is None and isinstance(context, dict):
            viewport = context.get("viewport")

        if isinstance(viewport, dict):
            vw = float(viewport.get("width") or viewport.get("viewport_width") or 1280.0)
            vh = float(viewport.get("height") or viewport.get("viewport_height") or 800.0)
        else:
            vw = float(
                getattr(viewport, "width", None)
                or getattr(context, "viewport_width", None)
                or 1280.0
            )
            vh = float(
                getattr(viewport, "height", None)
                or getattr(context, "viewport_height", None)
                or 800.0
            )

        effective_analysis = analysis
        if raw_cmd and not analysis.target_description and hasattr(analysis, "model_copy"):
            effective_analysis = analysis.model_copy(
                update={"target_description": raw_cmd}
            )

        return self.match(
            analysis=effective_analysis,
            elements=element_list,
            viewport_width=vw,
            viewport_height=vh,
        )

    def match(
        self,
        analysis: VLMAnalysis,
        elements: Iterable[DOMElement],
        viewport_width: float = 1280.0,
        viewport_height: float = 800.0,
    ) -> FusionResult:
        element_list = list(elements)
        action = analysis.recommended_action

        if action in {"scroll", "press_key", "done"} and not analysis.target_element_id and not analysis.target_description:
            return FusionResult(
                matched_element=None,
                candidate_scores=[],
                fallback_used=False,
                grounding_confidence=analysis.confidence,
                notes=[f"Global action '{action}' does not require DOM element grounding."],
            )

        if not element_list:
            return FusionResult(
                matched_element=None,
                candidate_scores=[],
                fallback_used=False,
                grounding_confidence=0.0,
                notes=["No DOM elements available for fusion grounding."],
            )

        target_tokens = _tokenize(analysis.target_description)
        normalized_bbox = (
            _normalize_target_bbox(analysis.target_bbox, viewport_width, viewport_height)
            if analysis.target_bbox is not None
            else None
        )
        diag = math.hypot(max(1.0, viewport_width), max(1.0, viewport_height))

        scored: list[MatchedElement] = []
        for el in element_list:
            score = 0.0
            reasons: list[str] = []

            if analysis.target_element_id and el.id == analysis.target_element_id:
                score += 0.55
                reasons.append("exact_id_match")

            if target_tokens:
                el_text_blob = " ".join(
                    filter(None, [el.label, el.text, el.placeholder or "", el.role or "", el.tag])
                )
                el_tokens = _tokenize(el_text_blob)
                if el_tokens:
                    overlap = len(target_tokens & el_tokens) / max(1, len(target_tokens))
                    if overlap > 0:
                        text_pts = min(0.30, overlap * 0.30)
                        score += text_pts
                        reasons.append(f"text_overlap:{overlap:.2f}")
                desc_clean = _REDACTED_TOKEN_RE.sub("", (analysis.target_description or "")).strip().lower()
                label_clean = (el.label or el.text or "").strip().lower()
                if desc_clean and label_clean and (desc_clean in label_clean or label_clean in desc_clean):
                    score += 0.12
                    reasons.append("substring_match")

            if normalized_bbox is not None:
                iou = compute_iou(normalized_bbox, el.bbox)
                if iou > 0.05:
                    iou_pts = min(0.28, iou * 0.28)
                    score += iou_pts
                    reasons.append(f"bbox_iou:{iou:.2f}")
                else:
                    cx1, cy1 = normalized_bbox.center
                    cx2, cy2 = el.bbox.center
                    dist_norm = math.hypot(cx1 - cx2, cy1 - cy2) / diag
                    if dist_norm < 0.15:
                        prox_pts = (1.0 - dist_norm / 0.15) * 0.15
                        score += prox_pts
                        reasons.append(f"center_proximity:{1.0 - dist_norm:.2f}")

            compat_pts, compat_reason = _action_compatibility_score(action, el)
            score += compat_pts
            if compat_reason:
                reasons.append(compat_reason)

            if not el.visible:
                score -= 0.35
                reasons.append("penalty:hidden")
            if not el.enabled:
                score -= 0.20
                reasons.append("penalty:disabled")

            clamped = max(0.0, min(1.0, round(score, 4)))
            if clamped > 0.0:
                scored.append(MatchedElement(element=el, score=clamped, match_reasons=reasons))

        scored.sort(key=lambda item: item.score, reverse=True)
        top_candidates = scored[:5]

        if not top_candidates or top_candidates[0].score < 0.20:
            return FusionResult(
                matched_element=None,
                candidate_scores=top_candidates,
                fallback_used=False,
                grounding_confidence=0.0,
                notes=["No candidate exceeded minimum fusion confidence threshold (0.20)."],
            )

        best = top_candidates[0]
        exact_matched = bool(
            analysis.target_element_id and best.element.id == analysis.target_element_id
        )
        fallback_used = bool(analysis.target_element_id and not exact_matched)

        notes: list[str] = []
        if fallback_used:
            notes.append(
                f"Recovered from missing/shifted ID '{analysis.target_element_id}' -> '{best.element.id}'."
            )

        return FusionResult(
            matched_element=best,
            candidate_scores=top_candidates,
            fallback_used=fallback_used,
            grounding_confidence=best.score,
            notes=notes,
        )