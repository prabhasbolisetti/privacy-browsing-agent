"""
conftest.py
===========
Shared pytest fixtures for the privacy pipeline test suite.
"""

from __future__ import annotations

import base64
import io

import pytest
from PIL import Image


# ---------------------------------------------------------------------------
# Tiny blank screenshot fixture (100×100 white PNG, base64-encoded)
# ---------------------------------------------------------------------------

@pytest.fixture()
def blank_screenshot_b64() -> str:
    """100×100 white PNG as a base64 string — used for image-redaction tests."""
    img = Image.new("RGB", (100, 100), color=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("utf-8")


# ---------------------------------------------------------------------------
# Canonical example inputs from spec section 3
# ---------------------------------------------------------------------------

@pytest.fixture()
def spec_dom_payload() -> dict:
    return {
        "elements": [
            {
                "dom_id": "email-input-1",
                "tag": "input",
                "input_type": "email",
                "label": "Email Address",
                "value": "john.doe@gmail.com",
                "bbox": [120, 340, 300, 370],
                "attributes": {"name": "email", "autocomplete": "email"},
            },
            {
                "dom_id": "password-input-1",
                "tag": "input",
                "input_type": "password",
                "label": "Password",
                "value": "hunter2",
                "bbox": [120, 380, 300, 410],
                "attributes": {"name": "password"},
            },
            {
                "dom_id": "submit-btn-1",
                "tag": "button",
                "input_type": None,
                "label": "Submit",
                "value": "Submit",
                "bbox": [200, 420, 280, 450],
                "attributes": {"name": "submit"},
            },
        ]
    }


@pytest.fixture()
def spec_vlm_payload() -> dict:
    return {
        "screen_description": "A login form with two fields and a photo top-right.",
        "detected_regions": [
            {"label": "face", "bbox": [500, 20, 580, 100], "confidence": 0.92, "text": None},
            {"label": "button", "bbox": [200, 420, 280, 450], "confidence": 0.98, "text": "Submit"},
        ],
    }


@pytest.fixture()
def spec_ocr_payload() -> dict:
    return {
        "text_blocks": [
            {
                "text": "john.doe@gmail.com",
                "bbox": [120, 340, 300, 370],
                "pii_type": "email",
                "confidence": 0.95,
            },
            {
                "text": "********",
                "bbox": [120, 380, 300, 410],
                "pii_type": "password_mask",
                "confidence": 0.99,
            },
            {
                "text": "Submit",
                "bbox": [200, 420, 280, 450],
                "pii_type": None,
                "confidence": 0.0,
            },
        ]
    }
