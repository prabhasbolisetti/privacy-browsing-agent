from __future__ import annotations

import re
from typing import Any

from .schemas import (
    FusedBoundingBox,
    FusedElement,
    UnifiedContext,
)
from ..vision.schemas import VisionContext


TEXT_WEIGHT = 0.60
TYPE_WEIGHT = 0.20
BBOX_WEIGHT = 0.20

MIN_MATCH_SCORE = 0.60


def normalize_text(value: Any) -> str:
    """
    Normalize text before comparison.

    Example:
        "  Add   To Cart  "
        ->
        "add to cart"
    """

    if not isinstance(value, str):
        return ""

    return re.sub(
        r"\s+",
        " ",
        value.strip().lower(),
    )


def normalize_type(value: Any) -> str:
    """
    Normalize DOM and vision element types
    into a common vocabulary.
    """

    if not isinstance(value, str):
        return "unknown"

    value = value.strip().lower()

    aliases = {
        "a": "link",
        "anchor": "link",
        "button": "button",
        "input": "input",
        "select": "select",
        "checkbox": "checkbox",
        "img": "image",
        "image": "image",
        "heading": "heading",
        "h1": "heading",
        "h2": "heading",
        "h3": "heading",
    }

    return aliases.get(
        value,
        value,
    )


def text_similarity(
    first: Any,
    second: Any,
) -> float:
    """
    Compare two text values.

    Exact match:
        1.0

    Partial containment:
        0.8

    No useful match:
        0.0
    """

    first_text = normalize_text(first)
    second_text = normalize_text(second)

    if not first_text or not second_text:
        return 0.0

    if first_text == second_text:
        return 1.0

    if (
        first_text in second_text
        or second_text in first_text
    ):
        return 0.8

    return 0.0


def type_similarity(
    first: Any,
    second: Any,
) -> float:
    """
    Compare normalized element types.
    """

    first_type = normalize_type(first)
    second_type = normalize_type(second)

    if (
        first_type == "unknown"
        or second_type == "unknown"
    ):
        return 0.0

    return (
        1.0
        if first_type == second_type
        else 0.0
    )


def extract_bbox(
    element: dict[str, Any],
) -> dict[str, float] | None:
    """
    Extract a bounding box from either:

        {"bbox": {...}}

    or directly from:

        {"x": ..., "y": ..., "width": ..., "height": ...}
    """

    bbox = element.get("bbox")

    if not isinstance(bbox, dict):
        bbox = element

    required = (
        "x",
        "y",
        "width",
        "height",
    )

    if not all(
        key in bbox
        for key in required
    ):
        return None

    try:
        return {
            key: float(bbox[key])
            for key in required
        }
    except (
        TypeError,
        ValueError,
    ):
        return None


def bbox_iou(
    first: dict[str, float] | None,
    second: dict[str, float] | None,
) -> float:
    """
    Calculate Intersection over Union (IoU)
    between two bounding boxes.
    """

    if first is None or second is None:
        return 0.0

    first_x2 = (
        first["x"]
        + first["width"]
    )

    first_y2 = (
        first["y"]
        + first["height"]
    )

    second_x2 = (
        second["x"]
        + second["width"]
    )

    second_y2 = (
        second["y"]
        + second["height"]
    )

    intersection_x1 = max(
        first["x"],
        second["x"],
    )

    intersection_y1 = max(
        first["y"],
        second["y"],
    )

    intersection_x2 = min(
        first_x2,
        second_x2,
    )

    intersection_y2 = min(
        first_y2,
        second_y2,
    )

    intersection_width = max(
        0.0,
        intersection_x2
        - intersection_x1,
    )

    intersection_height = max(
        0.0,
        intersection_y2
        - intersection_y1,
    )

    intersection_area = (
        intersection_width
        * intersection_height
    )

    first_area = (
        max(0.0, first["width"])
        * max(0.0, first["height"])
    )

    second_area = (
        max(0.0, second["width"])
        * max(0.0, second["height"])
    )

    union_area = (
        first_area
        + second_area
        - intersection_area
    )

    if union_area <= 0:
        return 0.0

    return (
        intersection_area
        / union_area
    )


def match_score(
    dom_element: dict[str, Any],
    vision_element: dict[str, Any],
) -> float:
    """
    Calculate the combined DOM <-> vision match score.

    Score:

        text = 60%
        type = 20%
        bbox = 20%
    """

    text_score = text_similarity(
        dom_element.get("text"),
        vision_element.get("text"),
    )

    type_score = type_similarity(
        dom_element.get(
            "type",
            dom_element.get("tag"),
        ),
        vision_element.get("type"),
    )

    bbox_score = bbox_iou(
        extract_bbox(dom_element),
        extract_bbox(vision_element),
    )

    score = (
        TEXT_WEIGHT * text_score
        + TYPE_WEIGHT * type_score
        + BBOX_WEIGHT * bbox_score
    )

    return round(
        min(
            1.0,
            max(
                0.0,
                score,
            ),
        ),
        4,
    )


def fuse_context(
    dom_elements: list[dict[str, Any]],
    vision_context: VisionContext,
) -> UnifiedContext:
    """
    Match sanitized DOM elements against
    vision-local elements.

    Matching is one-to-one:
    a vision element can only be assigned
    to one DOM element.
    """

    fused_elements: list[FusedElement] = []

    used_vision_ids: set[str] = set()

    for dom_element in dom_elements:
        dom_id = dom_element.get("id")

        if not isinstance(
            dom_id,
            str,
        ):
            continue

        best_vision = None
        best_score = 0.0

        for vision_element in (
            vision_context.elements
        ):
            if (
                vision_element.id
                in used_vision_ids
            ):
                continue

            score = match_score(
                dom_element,
                vision_element.model_dump(),
            )

            if score > best_score:
                best_score = score
                best_vision = vision_element

        if (
            best_vision is not None
            and best_score >= MIN_MATCH_SCORE
        ):
            used_vision_ids.add(
                best_vision.id
            )

            bbox = None

            if best_vision.bbox is not None:
                bbox = FusedBoundingBox(
                    x=best_vision.bbox.x,
                    y=best_vision.bbox.y,
                    width=best_vision.bbox.width,
                    height=best_vision.bbox.height,
                )

            confidence = (
                best_vision.confidence
            )

            fused_elements.append(
                FusedElement(
                    domId=dom_id,
                    visionId=best_vision.id,
                    type=(
                        best_vision.type
                        if best_vision.type
                        != "unknown"
                        else normalize_type(
                            dom_element.get(
                                "type",
                                dom_element.get(
                                    "tag",
                                    "unknown",
                                ),
                            )
                        )
                    ),
                    text=(
                        best_vision.text
                        if best_vision.text
                        is not None
                        else dom_element.get(
                            "text"
                        )
                    ),
                    bbox=bbox,
                    confidence=confidence,
                    matchConfidence=best_score,
                )
            )

        else:
            fused_elements.append(
                FusedElement(
                    domId=dom_id,
                    visionId=None,
                    type=normalize_type(
                        dom_element.get(
                            "type",
                            dom_element.get(
                                "tag",
                                "unknown",
                            ),
                        )
                    ),
                    text=dom_element.get(
                        "text"
                    ),
                    bbox=None,
                    confidence=0.0,
                    matchConfidence=None,
                )
            )

    return UnifiedContext(
        pageType=vision_context.pageType,
        elements=fused_elements,
    )