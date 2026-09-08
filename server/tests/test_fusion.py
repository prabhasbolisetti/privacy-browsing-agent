from __future__ import annotations

from server.app.fusion.matcher import (
    bbox_iou,
    match_score,
    normalize_text,
    normalize_type,
)
from server.app.fusion.schemas import (
    FusedBoundingBox,
    FusedElement,
    UnifiedContext,
)
from server.app.fusion.matcher import fuse_context
from server.app.vision.schemas import (
    VisionBoundingBox,
    VisionContext,
    VisionElement,
)


def test_fused_element_preserves_dom_and_vision_ids() -> None:
    element = FusedElement(
        domId="el_7",
        visionId="vision_1",
        type="button",
        text="Add to Cart",
        bbox=FusedBoundingBox(
            x=700,
            y=500,
            width=150,
            height=50,
        ),
        confidence=0.95,
        matchConfidence=0.98,
    )

    assert element.domId == "el_7"
    assert element.visionId == "vision_1"
    assert element.text == "Add to Cart"
    assert element.matchConfidence == 0.98


def test_unified_context_can_contain_unmatched_dom_element() -> None:
    context = UnifiedContext(
        pageType="product",
        elements=[
            FusedElement(
                domId="el_8",
                visionId=None,
                type="input",
                text="Search",
                confidence=0.0,
            )
        ],
    )

    assert len(context.elements) == 1
    assert context.elements[0].domId == "el_8"
    assert context.elements[0].visionId is None


def test_unified_context_defaults_to_empty_elements() -> None:
    context = UnifiedContext(
        pageType="unknown"
    )

    assert context.elements == []


def test_normalize_text() -> None:
    assert normalize_text(
        "  Add   To   Cart  "
    ) == "add to cart"


def test_normalize_type() -> None:
    assert normalize_type("button") == "button"
    assert normalize_type("a") == "link"
    assert normalize_type("img") == "image"


def test_exact_text_match() -> None:
    score = match_score(
        {
            "id": "el_1",
            "type": "button",
            "text": "Add to Cart",
        },
        {
            "id": "vision_1",
            "type": "button",
            "text": "Add to Cart",
        },
    )

    assert score == 0.8


def test_type_and_text_match() -> None:
    score = match_score(
        {
            "id": "el_1",
            "type": "button",
            "text": "Add to Cart",
        },
        {
            "id": "vision_1",
            "type": "button",
            "text": "Add to Cart",
            "bbox": {
                "x": 100,
                "y": 100,
                "width": 100,
                "height": 40,
            },
        },
    )

    assert score >= 0.8


def test_bbox_iou() -> None:
    score = bbox_iou(
        {
            "x": 100,
            "y": 100,
            "width": 100,
            "height": 50,
        },
        {
            "x": 100,
            "y": 100,
            "width": 100,
            "height": 50,
        },
    )

    assert score == 1.0


def test_bbox_proximity_contributes_to_match() -> None:
    score = match_score(
        {
            "id": "el_1",
            "type": "button",
            "text": "Add to Cart",
            "bbox": {
                "x": 100,
                "y": 100,
                "width": 100,
                "height": 40,
            },
        },
        {
            "id": "vision_1",
            "type": "button",
            "text": "Add to Cart",
            "bbox": {
                "x": 100,
                "y": 100,
                "width": 100,
                "height": 40,
            },
        },
    )

    assert score == 1.0


def test_unmatched_elements_have_no_vision_id() -> None:
    dom_elements = [
        {
            "id": "el_1",
            "type": "button",
            "text": "Checkout",
        }
    ]

    vision = VisionContext(
        pageType="product",
        elements=[
            VisionElement(
                id="vision_1",
                type="button",
                text="Add to Cart",
                confidence=0.95,
            )
        ],
    )

    result = fuse_context(
        dom_elements,
        vision,
    )

    assert len(result.elements) == 1
    assert result.elements[0].domId == "el_1"
    assert result.elements[0].visionId is None


def test_fuse_context_matches_dom_and_vision() -> None:
    dom_elements = [
        {
            "id": "el_7",
            "type": "button",
            "text": "Add to Cart",
            "bbox": {
                "x": 700,
                "y": 500,
                "width": 150,
                "height": 50,
            },
        }
    ]

    vision = VisionContext(
        pageType="product",
        elements=[
            VisionElement(
                id="vision_1",
                type="button",
                text="Add to Cart",
                bbox=VisionBoundingBox(
                    x=700,
                    y=500,
                    width=150,
                    height=50,
                ),
                confidence=0.95,
            )
        ],
    )

    result = fuse_context(
        dom_elements,
        vision,
    )

    assert len(result.elements) == 1

    element = result.elements[0]

    assert element.domId == "el_7"
    assert element.visionId == "vision_1"
    assert element.type == "button"
    assert element.text == "Add to Cart"
    assert element.confidence == 0.95
    assert element.matchConfidence == 1.0


def test_each_vision_element_is_used_only_once() -> None:
    dom_elements = [
        {
            "id": "el_1",
            "type": "button",
            "text": "Add to Cart",
        },
        {
            "id": "el_2",
            "type": "button",
            "text": "Add to Cart",
        },
    ]

    vision = VisionContext(
        pageType="product",
        elements=[
            VisionElement(
                id="vision_1",
                type="button",
                text="Add to Cart",
                confidence=0.95,
            )
        ],
    )

    result = fuse_context(
        dom_elements,
        vision,
    )

    matched = [
        element
        for element in result.elements
        if element.visionId is not None
    ]

    unmatched = [
        element
        for element in result.elements
        if element.visionId is None
    ]

    assert len(matched) == 1
    assert len(unmatched) == 1
