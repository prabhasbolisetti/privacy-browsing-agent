"""
test_pipeline.py
================
Pytest suite covering all 6 required scenarios (spec section 12) plus a full
acceptance-criteria check (spec section 15).

Scenario map
------------
  1. Login form — password + email redacted, Submit untouched
  2. Profile page — face region (no DOM) → image_region flagged for blur
  3. Checkout page — credit card via DOM attribute keyword only
  4. Conflicting detections — DOM=plain text, OCR flags SSN
  5. Malformed input — missing bbox on one OCR block
  6. False-positive guard — button "Email us" must NOT be redacted
  7. Acceptance criteria (spec section 15) — canonical example inputs end-to-end
  8. Image redaction — measurable pixel change in flagged region, no change elsewhere
"""

from __future__ import annotations

import base64
import io

import pytest
from PIL import Image

from pipeline import sanitize_screen_context


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _find(elements, elem_id: str):
    """Return the first element whose id matches, or None."""
    return next((e for e in elements if e.id == elem_id), None)


def _find_by_type(elements, elem_type: str):
    """Return all elements of a given type."""
    return [e for e in elements if e.type == elem_type]


# ---------------------------------------------------------------------------
# Scenario 1 — Login form
# ---------------------------------------------------------------------------

class TestLoginForm:
    """
    A login page with email + password fields and a Submit button.
    Email → partial redaction, Password → full redaction, Submit → untouched.
    """

    def _run(self, spec_dom_payload, spec_vlm_payload, spec_ocr_payload):
        # Remove the face region from VLM so it doesn't interfere with this scenario
        vlm = {
            "screen_description": "Login form.",
            "detected_regions": [
                {"label": "button", "bbox": [200, 420, 280, 450], "confidence": 0.98, "text": "Submit"},
            ],
        }
        output, _ = sanitize_screen_context(
            dom=spec_dom_payload, vlm=vlm, ocr=spec_ocr_payload
        )
        return output

    def test_email_partially_redacted(self, spec_dom_payload, spec_vlm_payload, spec_ocr_payload):
        output = self._run(spec_dom_payload, spec_vlm_payload, spec_ocr_payload)
        email_elem = _find(output.elements, "email-input-1")
        assert email_elem is not None, "email-input-1 element missing from output"
        assert email_elem.sensitive is True
        # Partial: first char of local + *** + @ + first char of domain + ***
        assert email_elem.value is not None
        assert "@" in email_elem.value
        assert "john.doe@gmail.com" not in email_elem.value, "Raw email leaked into output"
        assert email_elem.redaction_applied == "masked"

    def test_email_partial_format(self, spec_dom_payload, spec_vlm_payload, spec_ocr_payload):
        output = self._run(spec_dom_payload, spec_vlm_payload, spec_ocr_payload)
        email_elem = _find(output.elements, "email-input-1")
        # Expect "j***@g***.com" pattern
        assert email_elem.value.startswith("j"), f"Unexpected masked email: {email_elem.value}"
        assert "***" in email_elem.value

    def test_password_fully_redacted(self, spec_dom_payload, spec_vlm_payload, spec_ocr_payload):
        output = self._run(spec_dom_payload, spec_vlm_payload, spec_ocr_payload)
        pw_elem = _find(output.elements, "password-input-1")
        assert pw_elem is not None
        assert pw_elem.sensitive is True
        assert pw_elem.value == "[REDACTED:PASSWORD]"
        assert "hunter2" not in (pw_elem.value or ""), "Raw password leaked into output"
        assert pw_elem.redaction_applied == "masked"

    def test_submit_untouched(self, spec_dom_payload, spec_vlm_payload, spec_ocr_payload):
        output = self._run(spec_dom_payload, spec_vlm_payload, spec_ocr_payload)
        btn = _find(output.elements, "submit-btn-1")
        assert btn is not None
        assert btn.sensitive is False
        assert btn.redaction_applied is None
        # The value should still contain "Submit" (or None if never set)
        assert btn.value in ("Submit", None)

    def test_no_duplicate_elements(self, spec_dom_payload, spec_vlm_payload, spec_ocr_payload):
        output = self._run(spec_dom_payload, spec_vlm_payload, spec_ocr_payload)
        ids = [e.id for e in output.elements]
        assert len(ids) == len(set(ids)), f"Duplicate element ids found: {ids}"

    def test_redaction_log_counts(self, spec_dom_payload, spec_vlm_payload, spec_ocr_payload):
        output = self._run(spec_dom_payload, spec_vlm_payload, spec_ocr_payload)
        assert output.redaction_log.redacted_count == 2  # email + password
        assert output.redaction_log.total_elements >= 3


# ---------------------------------------------------------------------------
# Scenario 2 — Profile page: face region with no DOM equivalent
# ---------------------------------------------------------------------------

class TestFaceRegionNoDom:
    """
    A VLM-detected face with no matching DOM element should be added as an
    image_region element and flagged sensitive for image-level redaction.
    """

    DOM = {"elements": []}  # no DOM nodes
    VLM = {
        "screen_description": "A profile page with a user photo.",
        "detected_regions": [
            {"label": "face", "bbox": [50, 50, 150, 150], "confidence": 0.91, "text": None},
        ],
    }
    OCR = {"text_blocks": []}

    def test_face_element_present(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        face_elems = [e for e in output.elements if (e.subtype or "").lower() == "face"]
        assert len(face_elems) == 1, "Expected exactly one face element"

    def test_face_element_classified_sensitive(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        face_elems = [e for e in output.elements if (e.subtype or "").lower() == "face"]
        face = face_elems[0]
        assert face.sensitive is True
        assert face.type == "image_region"

    def test_face_element_redaction_applied(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        face_elems = [e for e in output.elements if (e.subtype or "").lower() == "face"]
        face = face_elems[0]
        # Image-level redaction: value nulled out, redaction_applied is blackboxed/blurred
        assert face.value is None
        assert face.redaction_applied in ("blackboxed", "blurred")

    def test_face_in_redaction_log(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        assert output.redaction_log.by_type.get("face", 0) >= 1


# ---------------------------------------------------------------------------
# Scenario 3 — Checkout: credit card via DOM attribute keyword only
# ---------------------------------------------------------------------------

class TestCreditCardAttributeKeyword:
    """
    A credit card field identified only by its DOM 'name' attribute keyword
    (no explicit input_type="credit-card") must still be classified sensitive.
    """

    DOM = {
        "elements": [
            {
                "dom_id": "cc-number",
                "tag": "input",
                "input_type": "text",      # generic — not "credit-card"
                "label": "Card Number",
                "value": "4111111111111111",
                "bbox": [100, 200, 400, 230],
                "attributes": {"name": "card_number", "placeholder": "Card Number"},
            }
        ]
    }
    VLM = {"screen_description": "Checkout form.", "detected_regions": []}
    OCR = {"text_blocks": []}

    def test_cc_classified_sensitive(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        cc = _find(output.elements, "cc-number")
        assert cc is not None
        assert cc.sensitive is True

    def test_cc_value_redacted(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        cc = _find(output.elements, "cc-number")
        assert "4111111111111111" not in (cc.value or ""), "Raw card number leaked"
        assert cc.redaction_applied == "masked"

    def test_cc_redaction_log(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        assert output.redaction_log.redacted_count >= 1


# ---------------------------------------------------------------------------
# Scenario 4 — Conflicting detection: DOM=text, OCR=SSN
# ---------------------------------------------------------------------------

class TestConflictingDetection:
    """
    DOM reports a plain text input; OCR flags the same bbox as SSN.
    OCR signal should still trigger redaction (spec: OCR signal wins over VLM;
    DOM plain text does not override a positive OCR pii_type).
    """

    DOM = {
        "elements": [
            {
                "dom_id": "field-ssn",
                "tag": "input",
                "input_type": "text",   # DOM says plain text
                "label": "Social Security Number",
                "value": "123-45-6789",
                "bbox": [100, 100, 300, 130],
                "attributes": {"name": "social_security"},
            }
        ]
    }
    VLM = {"screen_description": "Government form.", "detected_regions": []}
    OCR = {
        "text_blocks": [
            {
                "text": "123-45-6789",
                "bbox": [100, 100, 300, 130],
                "pii_type": "ssn",
                "confidence": 0.97,
            }
        ]
    }

    def test_ssn_classified_sensitive(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        elem = _find(output.elements, "field-ssn")
        assert elem is not None
        assert elem.sensitive is True

    def test_ssn_value_fully_redacted(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        elem = _find(output.elements, "field-ssn")
        assert "123-45-6789" not in (elem.value or ""), "Raw SSN leaked"
        assert elem.value == "[REDACTED:SSN]"

    def test_no_duplicate_from_conflict(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        # Should produce exactly 1 element for that bbox, not 2
        ids = [e.id for e in output.elements]
        assert len(ids) == len(set(ids))


# ---------------------------------------------------------------------------
# Scenario 5 — Malformed input: missing bbox on one OCR block
# ---------------------------------------------------------------------------

class TestMalformedBbox:
    """
    One OCR block has no bbox. The pipeline must complete without raising,
    log the problematic block, and correctly handle all other elements.
    """

    DOM = {
        "elements": [
            {
                "dom_id": "username",
                "tag": "input",
                "input_type": "text",
                "label": "Username",
                "value": "alice",
                "bbox": [50, 50, 200, 80],
                "attributes": {"name": "username"},
            }
        ]
    }
    VLM = {"screen_description": "Login page.", "detected_regions": []}
    OCR = {
        "text_blocks": [
            {
                "text": "alice",
                "bbox": [50, 50, 200, 80],
                "pii_type": None,
                "confidence": 0.9,
            },
            {
                "text": "some orphan text",
                "bbox": None,          # ← malformed / missing bbox
                "pii_type": None,
                "confidence": 0.8,
            },
        ]
    }

    def test_pipeline_does_not_crash(self):
        """Pipeline must return a valid result despite the malformed bbox."""
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        assert output is not None
        assert isinstance(output.elements, list)

    def test_good_elements_still_present(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        # username element must still be in output
        assert _find(output.elements, "username") is not None

    def test_redaction_log_present(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        assert output.redaction_log is not None
        assert output.redaction_log.total_elements >= 1

    def test_username_not_redacted(self):
        """A plain username field with no pii_type should not be redacted."""
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        u = _find(output.elements, "username")
        assert u.sensitive is False
        assert u.redaction_applied is None


# ---------------------------------------------------------------------------
# Scenario 6 — False-positive guard: "Email us" button
# ---------------------------------------------------------------------------

class TestEmailButtonFalsePositive:
    """
    A button labelled "Email us" must NOT be classified sensitive.
    Keyword matching only applies to DOM attribute values (name, id), and
    buttons are explicitly excluded from attribute-keyword sensitivity.
    """

    DOM = {
        "elements": [
            {
                "dom_id": "email-us-btn",
                "tag": "button",
                "input_type": None,
                "label": "Email us",
                "value": "Email us",
                "bbox": [10, 10, 120, 40],
                "attributes": {"name": "email-us-button"},
            }
        ]
    }
    VLM = {"screen_description": "Contact page.", "detected_regions": []}
    OCR = {
        "text_blocks": [
            {
                "text": "Email us",
                "bbox": [10, 10, 120, 40],
                "pii_type": None,          # OCR correctly says not sensitive
                "confidence": 0.88,
            }
        ]
    }

    def test_button_not_sensitive(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        btn = _find(output.elements, "email-us-btn")
        assert btn is not None
        assert btn.sensitive is False, (
            f"'Email us' button was incorrectly marked sensitive. "
            f"value={btn.value!r}, redaction={btn.redaction_applied!r}"
        )

    def test_button_value_unchanged(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        btn = _find(output.elements, "email-us-btn")
        assert btn.redaction_applied is None
        # Value should be "Email us" or None (if never set), but not a redaction placeholder
        assert (btn.value or "").startswith("[REDACTED") is False

    def test_redaction_log_zero(self):
        output, _ = sanitize_screen_context(dom=self.DOM, vlm=self.VLM, ocr=self.OCR)
        assert output.redaction_log.redacted_count == 0


# ---------------------------------------------------------------------------
# Scenario 7 — Acceptance criteria: canonical spec section 3 inputs
# ---------------------------------------------------------------------------

class TestAcceptanceCriteria:
    """
    Using the exact example payloads from spec section 3:
      - Email partially redacted
      - Password fully redacted
      - Submit button untouched
      - Face region added as separate blurred/blackboxed element
    """

    def test_all_four_criteria(
        self, spec_dom_payload, spec_vlm_payload, spec_ocr_payload
    ):
        output, _ = sanitize_screen_context(
            dom=spec_dom_payload, vlm=spec_vlm_payload, ocr=spec_ocr_payload
        )
        elements = output.elements

        # Email partially redacted
        email = _find(elements, "email-input-1")
        assert email is not None and email.sensitive
        assert "john.doe@gmail.com" not in (email.value or "")
        assert "@" in (email.value or "")

        # Password fully redacted
        pw = _find(elements, "password-input-1")
        assert pw is not None and pw.sensitive
        assert pw.value == "[REDACTED:PASSWORD]"

        # Submit button untouched
        btn = _find(elements, "submit-btn-1")
        assert btn is not None and not btn.sensitive
        assert btn.redaction_applied is None

        # Face region present and marked for image redaction
        face_elems = [e for e in elements if (e.subtype or "").lower() == "face"]
        assert len(face_elems) >= 1
        face = face_elems[0]
        assert face.sensitive
        assert face.redaction_applied in ("blackboxed", "blurred")
        assert face.value is None

    def test_screen_summary_preserved(self, spec_dom_payload, spec_vlm_payload, spec_ocr_payload):
        output, _ = sanitize_screen_context(
            dom=spec_dom_payload, vlm=spec_vlm_payload, ocr=spec_ocr_payload
        )
        assert output.screen_summary == "A login form with two fields and a photo top-right."

    def test_redaction_log_correct(self, spec_dom_payload, spec_vlm_payload, spec_ocr_payload):
        output, _ = sanitize_screen_context(
            dom=spec_dom_payload, vlm=spec_vlm_payload, ocr=spec_ocr_payload
        )
        log = output.redaction_log
        # At minimum: email + password + face = 3 redacted elements
        assert log.redacted_count >= 3
        assert log.by_type.get("email", 0) >= 1
        assert log.by_type.get("password", 0) + log.by_type.get("password_mask", 0) >= 1
        assert log.by_type.get("face", 0) >= 1


# ---------------------------------------------------------------------------
# Scenario 8 — Image redaction: pixel change in flagged region
# ---------------------------------------------------------------------------

class TestImageRedaction:
    """
    A redacted screenshot must show measurable pixel changes inside the
    flagged bbox and no changes outside it (acceptance criterion, section 15).
    """

    DOM = {"elements": []}
    VLM = {
        "screen_description": "Page with a face photo.",
        "detected_regions": [
            {"label": "face", "bbox": [10, 10, 40, 40], "confidence": 0.95, "text": None},
        ],
    }
    OCR = {"text_blocks": []}

    def test_pixel_change_inside_bbox(self, blank_screenshot_b64):
        _, redacted_b64 = sanitize_screen_context(
            dom=self.DOM,
            vlm=self.VLM,
            ocr=self.OCR,
            screenshot_b64=blank_screenshot_b64,
        )
        assert redacted_b64 is not None, "Expected a redacted screenshot but got None"

        # Decode result
        raw = base64.b64decode(redacted_b64)
        redacted_img = Image.open(io.BytesIO(raw)).convert("RGB")

        # Pixel inside the face bbox (10,10)→(40,40) should be black (blackbox default)
        pixel_inside = redacted_img.getpixel((20, 20))
        assert pixel_inside == (0, 0, 0), (
            f"Pixel inside redacted bbox should be black, got {pixel_inside}"
        )

    def test_no_pixel_change_outside_bbox(self, blank_screenshot_b64):
        _, redacted_b64 = sanitize_screen_context(
            dom=self.DOM,
            vlm=self.VLM,
            ocr=self.OCR,
            screenshot_b64=blank_screenshot_b64,
        )
        assert redacted_b64 is not None

        raw = base64.b64decode(redacted_b64)
        redacted_img = Image.open(io.BytesIO(raw)).convert("RGB")

        # Pixel well outside the face bbox should still be white (255,255,255)
        pixel_outside = redacted_img.getpixel((80, 80))
        assert pixel_outside == (255, 255, 255), (
            f"Pixel outside redacted bbox should be unchanged (white), got {pixel_outside}"
        )

    def test_no_screenshot_input_returns_none(self):
        _, redacted_b64 = sanitize_screen_context(
            dom=self.DOM, vlm=self.VLM, ocr=self.OCR, screenshot_b64=None
        )
        assert redacted_b64 is None


# ---------------------------------------------------------------------------
# Edge-case extras
# ---------------------------------------------------------------------------

class TestEdgeCases:

    def test_all_payloads_absent(self):
        """Pipeline must return a valid empty result when all inputs are None."""
        output, screenshot = sanitize_screen_context()
        assert output is not None
        assert isinstance(output.elements, list)
        assert len(output.elements) == 0
        assert screenshot is None

    def test_element_not_redacted_twice(self):
        """An element matching multiple rules must appear only once, redacted once."""
        dom = {
            "elements": [
                {
                    "dom_id": "double-flag",
                    "tag": "input",
                    "input_type": "email",
                    "label": "Email",
                    "value": "test@example.com",
                    "bbox": [0, 0, 100, 30],
                    "attributes": {"name": "email"},
                }
            ]
        }
        ocr = {
            "text_blocks": [
                {
                    "text": "test@example.com",
                    "bbox": [0, 0, 100, 30],
                    "pii_type": "email",
                    "confidence": 0.99,
                }
            ]
        }
        vlm = {"screen_description": "Form.", "detected_regions": []}

        output, _ = sanitize_screen_context(dom=dom, vlm=vlm, ocr=ocr)
        elems = [e for e in output.elements if e.id == "double-flag"]
        assert len(elems) == 1, "Element appeared more than once"
        assert elems[0].redaction_applied is not None
        # Value must not contain the original (would indicate double-processing failure)
        assert "test@example.com" not in (elems[0].value or "")

    def test_low_confidence_ocr_pii_not_used(self):
        """OCR blocks below the confidence threshold must not trigger redaction."""
        dom = {
            "elements": [
                {
                    "dom_id": "plain-field",
                    "tag": "input",
                    "input_type": "text",
                    "label": "Search",
                    "value": "hello world",
                    "bbox": [0, 0, 200, 30],
                    "attributes": {"name": "search"},
                }
            ]
        }
        ocr = {
            "text_blocks": [
                {
                    "text": "hello world",
                    "bbox": [0, 0, 200, 30],
                    "pii_type": "name",
                    "confidence": 0.1,   # below default 0.5 threshold
                }
            ]
        }
        vlm = {"screen_description": "Search page.", "detected_regions": []}

        output, _ = sanitize_screen_context(dom=dom, vlm=vlm, ocr=ocr)
        elem = _find(output.elements, "plain-field")
        assert elem is not None
        # Confidence was below threshold → pii_type from OCR should be ignored
        # The field has no other sensitivity signals, so it should NOT be redacted
        assert elem.sensitive is False
        assert elem.redaction_applied is None
