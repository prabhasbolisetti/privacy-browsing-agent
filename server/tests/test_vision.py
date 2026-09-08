from __future__ import annotations

from fastapi.testclient import TestClient

from server.app.main import app
from server.app.vision.ollama_vlm import (
    build_vision_prompt,
    extract_base64_image,
    parse_json_object,
)
from server.app.vision.schemas import (
    VisionContext,
    VisionElement,
)

client = TestClient(app)


def test_health() -> None:
    response = client.get("/health")

    assert response.status_code == 200

    data = response.json()

    assert data["status"] == "ok"
    assert data["service"] == "vision"


def test_vision_context_schema() -> None:
    context = VisionContext(
        pageType="product",
        elements=[
            VisionElement(
                id="vision_1",
                type="button",
                text="Add to Cart",
                confidence=0.97,
            )
        ],
    )

    assert context.pageType == "product"
    assert len(context.elements) == 1
    assert context.elements[0].id == "vision_1"


def test_extract_data_url() -> None:
    data_url = "data:image/png;base64,QUJD"

    result = extract_base64_image(data_url)

    assert result == "QUJD"


def test_parse_json_object() -> None:
    result = parse_json_object(
        '{"pageType":"product","elements":[]}'
    )

    assert result["pageType"] == "product"
    assert result["elements"] == []


def test_parse_json_wrapped_in_text() -> None:
    result = parse_json_object(
        'Here is the result: {"pageType":"search","elements":[]}'
    )

    assert result["pageType"] == "search"


def test_build_vision_prompt_does_not_include_screenshot() -> None:
    prompt = build_vision_prompt(
        user_prompt="Find the product button",
        sanitized_context={
            "url": "https://example.com",
            "title": "Example",
        },
    )

    assert "Find the product button" in prompt
    assert "https://example.com" in prompt


def make_request(visible_text: list[str]) -> dict:
    return {
        "userPrompt": "Find the important button.",
        "pageContext": {
            "url": "https://example.com",
            "title": "Example",
            "viewport": {
                "width": 1000,
                "height": 700,
            },
            "visibleText": visible_text,
            "elements": [],
        },
        "screenshotRedactedDataUrl": (
            "data:image/png;base64,QUJD"
        ),
    }


def test_clean_context_is_allowed() -> None:
    response = client.post(
        "/agent/vision",
        json=make_request(
            [
                "Example Product",
                "Add to Cart",
            ]
        ),
    )

    assert response.status_code == 200


def test_privacy_gate_blocks_email() -> None:
    response = client.post(
        "/agent/vision",
        json=make_request(
            ["user@example.com"]
        ),
    )

    assert response.status_code == 400

    violations = response.json()["detail"]["violations"]

    assert "possible_email" in violations


def test_privacy_gate_blocks_phone() -> None:
    response = client.post(
        "/agent/vision",
        json=make_request(
            ["+91 98765 43210"]
        ),
    )

    assert response.status_code == 400

    violations = response.json()["detail"]["violations"]

    assert "possible_phone" in violations


def test_privacy_gate_blocks_password_reference() -> None:
    response = client.post(
        "/agent/vision",
        json=make_request(
            ["Password"]
        ),
    )

    assert response.status_code == 400

    violations = response.json()["detail"]["violations"]

    assert "password_reference" in violations


def test_privacy_gate_blocks_otp_reference() -> None:
    response = client.post(
        "/agent/vision",
        json=make_request(
            ["Enter OTP"]
        ),
    )

    assert response.status_code == 400

    violations = response.json()["detail"]["violations"]

    assert "otp_reference" in violations


def test_privacy_gate_blocks_payment_reference() -> None:
    response = client.post(
        "/agent/vision",
        json=make_request(
            [
                "Credit Card",
                "CVV",
            ]
        ),
    )

    assert response.status_code == 400

    violations = response.json()["detail"]["violations"]

    assert "payment_reference" in violations


def test_privacy_gate_blocks_secret_reference() -> None:
    response = client.post(
        "/agent/vision",
        json=make_request(
            ["API key"]
        ),
    )

    assert response.status_code == 400

    violations = response.json()["detail"]["violations"]

    assert "secret_reference" in violations
