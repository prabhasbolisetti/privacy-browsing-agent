from fastapi.testclient import TestClient

from server.app.main import app
from server.app.fusion.matcher import (
    bbox_iou,
    match_score,
    normalize_text,
    normalize_type,
    text_similarity,
    type_similarity,
    fuse_context,
)
from server.app.vision.schemas import (
    VisionBoundingBox,
    VisionContext,
    VisionElement,
)


client = TestClient(app)


def test_normalize_text():
    assert normalize_text("  Add   To Cart  ") == "add to cart"


def test_normalize_type():
    assert normalize_type("a") == "link"
    assert normalize_type("img") == "image"
    assert normalize_type("h1") == "heading"
    assert normalize_type("button") == "button"


def test_text_similarity_exact_match():
    assert text_similarity(
        "Add to Cart",
        "Add to Cart",
    ) == 1.0


def test_text_similarity_partial_match():
    assert text_similarity(
        "Add to Cart",
        "Please Add to Cart",
    ) == 0.8


def test_text_similarity_no_match():
    assert text_similarity(
        "Add to Cart",
        "Buy Now",
    ) == 0.0


def test_type_similarity():
    assert type_similarity(
        "button",
        "button",
    ) == 1.0

    assert type_similarity(
        "a",
        "link",
    ) == 1.0

    assert type_similarity(
        "button",
        "input",
    ) == 0.0


def test_bbox_iou_identical_boxes():
    box = {
        "x": 10.0,
        "y": 10.0,
        "width": 100.0,
        "height": 50.0,
    }

    assert bbox_iou(box, box) == 1.0


def test_bbox_iou_no_overlap():
    first = {
        "x": 0.0,
        "y": 0.0,
        "width": 100.0,
        "height": 50.0,
    }

    second = {
        "x": 200.0,
        "y": 200.0,
        "width": 100.0,
        "height": 50.0,
    }

    assert bbox_iou(first, second) == 0.0


def test_match_score_exact_text_and_type():
    dom_element = {
        "id": "el_7",
        "type": "button",
        "text": "Add to Cart",
        "bbox": {
            "x": 100.0,
            "y": 200.0,
            "width": 150.0,
            "height": 50.0,
        },
    }

    vision_element = {
        "id": "vision_1",
        "type": "button",
        "text": "Add to Cart",
        "bbox": {
            "x": 100.0,
            "y": 200.0,
            "width": 150.0,
            "height": 50.0,
        },
        "confidence": 0.95,
    }

    score = match_score(
        dom_element,
        vision_element,
    )

    assert score == 1.0


def test_match_score_partial_text():
    dom_element = {
        "id": "el_7",
        "type": "button",
        "text": "Add to Cart",
    }

    vision_element = {
        "id": "vision_1",
        "type": "button",
        "text": "Please Add to Cart",
        "confidence": 0.95,
    }

    score = match_score(
        dom_element,
        vision_element,
    )

    # 0.60 * 0.8 text
    # + 0.20 * 1.0 type
    # + 0.20 * 0.0 bbox
    # = 0.68
    assert score == 0.68


def test_fusion_matches_dom_and_vision_element():
    vision_context = VisionContext(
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

    result = fuse_context(
        dom_elements=dom_elements,
        vision_context=vision_context,
    )

    assert result.pageType == "product"
    assert len(result.elements) == 1

    element = result.elements[0]

    assert element.domId == "el_7"
    assert element.visionId == "vision_1"
    assert element.type == "button"
    assert element.text == "Add to Cart"
    assert element.confidence == 0.95
    assert element.matchConfidence == 1.0


def test_fusion_keeps_unmatched_dom_element():
    vision_context = VisionContext(
        pageType="product",
        elements=[],
    )

    dom_elements = [
        {
            "id": "el_10",
            "type": "link",
            "text": "Reviews",
        }
    ]

    result = fuse_context(
        dom_elements=dom_elements,
        vision_context=vision_context,
    )

    assert len(result.elements) == 1

    element = result.elements[0]

    assert element.domId == "el_10"
    assert element.visionId is None
    assert element.type == "link"
    assert element.text == "Reviews"
    assert element.confidence == 0.0
    assert element.matchConfidence is None


def test_fusion_api_endpoint():
    payload = {
        "pageType": "product",
        "domElements": [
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
        ],
        "visionContext": {
            "pageType": "product",
            "elements": [
                {
                    "id": "vision_1",
                    "type": "button",
                    "text": "Add to Cart",
                    "bbox": {
                        "x": 700,
                        "y": 500,
                        "width": 150,
                        "height": 50,
                    },
                    "confidence": 0.95,
                }
            ],
        },
    }

    response = client.post(
        "/agent/fusion",
        json=payload,
    )

    assert response.status_code == 200

    data = response.json()

    assert data["pageType"] == "product"
    assert len(data["elements"]) == 1

    assert data["elements"][0]["domId"] == "el_7"
    assert data["elements"][0]["visionId"] == "vision_1"
    assert data["elements"][0]["type"] == "button"
    assert data["elements"][0]["text"] == "Add to Cart"
    assert data["elements"][0]["confidence"] == 0.95
    assert data["elements"][0]["matchConfidence"] == 1.0


def test_fusion_api_endpoint_keeps_unmatched_dom():
    payload = {
        "pageType": "search",
        "domElements": [
            {
                "id": "el_20",
                "type": "link",
                "text": "Privacy Policy",
            }
        ],
        "visionContext": {
            "pageType": "search",
            "elements": [],
        },
    }

    response = client.post(
        "/agent/fusion",
        json=payload,
    )

    assert response.status_code == 200

    data = response.json()

    assert data["pageType"] == "search"
    assert len(data["elements"]) == 1

    assert data["elements"][0]["domId"] == "el_20"
    assert data["elements"][0]["visionId"] is None
    assert data["elements"][0]["type"] == "link"