"""Unit tests for visual-DOM fusion grounding and privacy policy enforcement."""

from __future__ import annotations

import pytest

from app.fusion.matcher import FusionMatcher, compute_iou
from app.fusion.schemas import (
    ActionHistoryItem,
    DOMElement,
    PageMetadata,
    UnifiedContext,
)
from app.planner.policy import PrivacyActionPolicy
from app.planner.schemas import UICommand
from app.vision.schemas import (
    BoundingBox,
    RedactedRegion,
    RedactionSummary,
    VLMAnalysis,
    VisionContext,
)


def _make_element(
    el_id: str,
    tag: str = "button",
    label: str = "",
    text: str = "",
    bbox: tuple[float, float, float, float] = (100, 100, 120, 40),
    *,
    el_type: str | None = None,
    role: str | None = None,
    visible: bool = True,
    enabled: bool = True,
    sensitive: bool = False,
    pii_reasons: list[str] | None = None,
) -> DOMElement:
    x, y, w, h = bbox
    return DOMElement(
        id=el_id,
        tag=tag,
        type=el_type,
        role=role,
        label=label,
        text=text,
        bbox=BoundingBox(x=x, y=y, width=w, height=h),
        visible=visible,
        enabled=enabled,
        sensitive=sensitive,
        pii_reasons=pii_reasons or [],
    )


def _make_context(
    elements: list[DOMElement],
    *,
    redacted_regions: list[RedactedRegion] | None = None,
    history: list[ActionHistoryItem] | None = None,
    allow_sensitive_actions: bool = False,
) -> UnifiedContext:
    regions = redacted_regions or []
    return UnifiedContext(
        session_id="sess-test-1",
        step=1,
        goal="Search for quarterly revenue",
        allow_sensitive_actions=allow_sensitive_actions,
        page=PageMetadata(
            url="https://example.com/dashboard",
            title="Dashboard",
            scroll_x=0,
            scroll_y=0,
            scroll_height=1600,
            viewport_height=800,
        ),
        history=history or [],
        elements=elements,
        vision=VisionContext(
            image_base64="UklGRiQAAABXRUJQVlA4IBgAAAAwAQCdASoBAAEAAwA0JaQAA3AA/vuUAAA=",
            mime_type="image/webp",
            viewport_width=1280,
            viewport_height=800,
            device_pixel_ratio=2.0,
            redacted_regions=regions,
            redaction_summary=RedactionSummary(
                dom_redactions=len(regions),
                vision_redactions=0,
                total_redactions=len(regions),
                backend="webgpu",
                model_id="Xenova/yolos-tiny",
            ),
        ),
    )


def test_fusion_exact_id_match():
    matcher = FusionMatcher()
    elements = [
        _make_element("agent-1", tag="input", el_type="search", label="Search site", bbox=(20, 20, 240, 36)),
        _make_element("agent-2", tag="button", label="Submit Search", text="Go", bbox=(270, 20, 80, 36)),
    ]
    analysis = VLMAnalysis(
        recommended_action="click",
        target_element_id="agent-2",
        target_description="Submit Search button",
        target_bbox=BoundingBox(x=270, y=20, width=80, height=36),
        confidence=0.92,
    )
    result = matcher.match(analysis, elements, viewport_width=1280, viewport_height=800)
    assert result.matched_element is not None
    assert result.matched_element.element.id == "agent-2"
    assert not result.fallback_used
    assert result.grounding_confidence >= 0.85


def test_fusion_recovers_on_shifted_id_using_bbox_and_text():
    matcher = FusionMatcher()
    elements = [
        _make_element("agent-10", tag="button", label="Cancel", text="Cancel", bbox=(40, 400, 90, 36)),
        _make_element("agent-11", tag="button", label="Apply Filters", text="Apply Filters", bbox=(160, 405, 130, 36)),
    ]
    # Simulate stale/shifted ID ("agent-99") while layout shifted slightly by 5px
    analysis = VLMAnalysis(
        recommended_action="click",
        target_element_id="agent-99",
        target_description="Apply Filters button",
        target_bbox=BoundingBox(x=158, y=400, width=130, height=36),
        confidence=0.85,
    )
    result = matcher.match(analysis, elements, viewport_width=1280, viewport_height=800)
    assert result.matched_element is not None
    assert result.matched_element.element.id == "agent-11"
    assert result.fallback_used is True


def test_fusion_handles_normalized_unit_bbox():
    matcher = FusionMatcher()
    elements = [
        _make_element("agent-5", tag="input", el_type="text", label="Filter table", bbox=(640, 200, 320, 40)),
    ]
    analysis = VLMAnalysis(
        recommended_action="type",
        target_element_id=None,
        target_description="Filter table",
        target_bbox=BoundingBox(x=0.5, y=0.25, width=0.25, height=0.05),
        action_value="Q4",
        confidence=0.8,
    )
    result = matcher.match(analysis, elements, viewport_width=1280, viewport_height=800)
    assert result.matched_element is not None
    assert result.matched_element.element.id == "agent-5"


def test_compute_iou_edge_cases():
    a = BoundingBox(x=0, y=0, width=100, height=100)
    b = BoundingBox(x=50, y=0, width=100, height=100)
    assert compute_iou(a, b) == pytest.approx(5000 / 15000, rel=1e-4)
    c = BoundingBox(x=300, y=300, width=50, height=50)
    assert compute_iou(a, c) == 0.0


def test_policy_blocks_sensitive_and_redacted_targets():
    policy = PrivacyActionPolicy()
    pw_field = _make_element(
        "agent-pw",
        tag="input",
        el_type="password",
        label="[REDACTED_INPUT]",
        bbox=(100, 200, 240, 40),
        sensitive=True,
        pii_reasons=["input_type:password"],
    )
    ctx = _make_context(
        [pw_field],
        redacted_regions=[
            RedactedRegion(
                source="dom",
                reason="password",
                element_id="agent-pw",
                box=BoundingBox(x=100, y=200, width=240, height=40),
            )
        ],
    )
    cmd = UICommand(
        action="type",
        target_id="agent-pw",
        value="secret123",
        reasoning="Type password",
    )
    _, decision = policy.evaluate(cmd, ctx, pw_field)
    assert decision.allowed is False
    assert decision.blocked_reason is not None
    assert "sensitive" in decision.blocked_reason.lower()


def test_policy_blocks_overlapping_vision_redacted_region():
    policy = PrivacyActionPolicy()
    unflagged_el = _make_element(
        "agent-7",
        tag="button",
        label="Profile Card",
        bbox=(300, 120, 120, 120),
        sensitive=False,
    )
    ctx = _make_context(
        [unflagged_el],
        redacted_regions=[
            RedactedRegion(
                source="vision",
                reason="person",
                score=0.95,
                box=BoundingBox(x=305, y=125, width=110, height=110),
            )
        ],
    )
    cmd = UICommand(action="click", target_id="agent-7", reasoning="Click avatar")
    _, decision = policy.evaluate(cmd, ctx, unflagged_el)
    assert decision.allowed is False


def test_policy_scrubs_accidental_pii_patterns_and_prevents_loops():
    policy = PrivacyActionPolicy()
    btn = _make_element("agent-next", tag="button", label="Next Page")
    history = [
        ActionHistoryItem(step=1, action="click", target_id="agent-next", status="ok"),
        ActionHistoryItem(step=2, action="click", target_id="agent-next", status="ok"),
        ActionHistoryItem(step=3, action="click", target_id="agent-next", status="ok"),
    ]
    ctx = _make_context([btn], history=history)
    cmd = UICommand(
        action="click",
        target_id="agent-next",
        reasoning="User SSN 123-45-6789 not needed; click Next.",
    )
    updated_cmd, decision = policy.evaluate(cmd, ctx, btn)
    assert "123-45-6789" not in updated_cmd.reasoning
    assert decision.sanitized is True
    assert decision.allowed is False
    assert "loop guard" in (decision.blocked_reason or "").lower()
