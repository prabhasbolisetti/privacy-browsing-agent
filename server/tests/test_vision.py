"""Unit and integration tests for vision schemas, Ollama VLM client, and FastAPI endpoints."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.fusion.schemas import DOMElement, PageMetadata, UnifiedContext
from app.main import create_app
from app.planner.planner import AgentPlanner
from app.vision.ollama_vlm import OllamaVLMClient, _extract_json_object
from app.vision.schemas import (
    BoundingBox,
    RedactedRegion,
    RedactionSummary,
    VLMAnalysis,
    VisionContext,
)


class _StubVLMClient(OllamaVLMClient):
    """Deterministic async stub VLM client for API integration tests."""

    def __init__(self, analysis: VLMAnalysis) -> None:
        super().__init__(model="stub-vl", host="http://127.0.0.1:11434")
        self._analysis = analysis
        self.last_prompt: str = ""

    async def analyze(self, context: UnifiedContext) -> VLMAnalysis:
        self.last_prompt = self.build_prompt(context)
        return self._analysis

    async def health_check(self) -> dict:
        return {
            "reachable": True,
            "host": self.host,
            "configured_model": self.model,
            "model_available": True,
            "installed_models": ["stub-vl"],
        }


def _sample_context_dict() -> dict:
    return {
        "session_id": "sess-api-1",
        "step": 1,
        "goal": "Search for privacy policy updates",
        "allow_sensitive_actions": False,
        "page": {
            "url": "https://example.org/portal",
            "title": "Portal",
            "scroll_x": 0,
            "scroll_y": 0,
            "scroll_height": 1400,
            "viewport_height": 800,
            "text_summary": "Portal Home [REDACTED_PII]",
        },
        "history": [],
        "elements": [
            {
                "id": "agent-1",
                "tag": "input",
                "type": "email",
                "role": "textbox",
                "label": "[REDACTED_INPUT]",
                "text": "",
                "placeholder": "[REDACTED_INPUT]",
                "value_preview": "[REDACTED_INPUT]",
                "bbox": {"x": 40, "y": 140, "width": 260, "height": 38},
                "visible": True,
                "enabled": True,
                "in_shadow_dom": False,
                "in_iframe": False,
                "sensitive": True,
                "pii_reasons": ["input_type:email"],
            },
            {
                "id": "agent-2",
                "tag": "input",
                "type": "search",
                "role": "searchbox",
                "label": "Search Portal",
                "text": "",
                "placeholder": "Search...",
                "value_preview": None,
                "bbox": {"x": 400, "y": 30, "width": 300, "height": 38},
                "visible": True,
                "enabled": True,
                "in_shadow_dom": False,
                "in_iframe": False,
                "sensitive": False,
                "pii_reasons": [],
            },
        ],
        "vision": {
            "image_base64": "data:image/webp;base64,UklGRiQAAABXRUJQVlA4IBgAAAAwAQCdASoBAAEAAwA0JaQAA3AA/vuUAAA=",
            "mime_type": "image/webp",
            "viewport_width": 1280,
            "viewport_height": 800,
            "image_width": 1280,
            "image_height": 800,
            "device_pixel_ratio": 2.0,
            "redacted_regions": [
                {
                    "source": "dom",
                    "reason": "email",
                    "score": 1.0,
                    "element_id": "agent-1",
                    "box": {"x": 40, "y": 140, "width": 260, "height": 38},
                }
            ],
            "redaction_summary": {
                "dom_redactions": 1,
                "vision_redactions": 0,
                "total_redactions": 1,
                "backend": "webgpu",
                "model_id": "Xenova/yolos-tiny",
            },
        },
        "client_timings_ms": {
            "dom_ms": 6.4,
            "capture_ms": 18.2,
            "redact_ms": 24.7,
        },
    }


def test_unified_context_schema_strips_data_url_prefix():
    ctx = UnifiedContext.model_validate(_sample_context_dict())
    assert not ctx.vision.image_base64.startswith("data:")
    assert ctx.elements[0].sensitive is True
    assert ctx.elements[1].id == "agent-2"


def test_extract_json_object_handles_fences():
    fenced = 'Sure, here is the action:\n```json\n{"recommended_action": "scroll", "scroll_direction": "down"}\n```'
    extracted = _extract_json_object(fenced)
    parsed = VLMAnalysis.model_validate_json(extracted)
    assert parsed.recommended_action == "scroll"
    assert parsed.scroll_direction == "down"


def test_shared_contracts_files_are_valid_json():
    contracts_dir = Path(__file__).resolve().parents[2] / "shared" / "contracts"
    vision_contract = json.loads((contracts_dir / "vision_context.schema.json").read_text())
    unified_contract = json.loads((contracts_dir / "unified_context.schema.json").read_text())
    assert vision_contract["title"] == "VisionContext"
    assert unified_contract["title"] == "UnifiedContext"
    assert "vision" in unified_contract["required"]


def test_fastapi_health_and_agent_step_execute():
    stub_vlm = _StubVLMClient(
        VLMAnalysis(
            page_summary="Portal page with redacted email input and active search box.",
            observed_redactions=["email input masked"],
            recommended_action="type",
            target_element_id="agent-2",
            target_description="Search Portal",
            target_bbox=BoundingBox(x=400, y=30, width=300, height=38),
            action_value="privacy policy updates",
            reasoning="Type search query into Search Portal box.",
            confidence=0.94,
            is_goal_complete=False,
        )
    )
    app = create_app(planner=AgentPlanner(vlm_client=stub_vlm, use_fast_path=False))
    client = TestClient(app)

    health_resp = client.get("/health")
    assert health_resp.status_code == 200
    assert health_resp.json()["ollama"]["model_available"] is True

    step_resp = client.post("/agent/step", json=_sample_context_dict())
    assert step_resp.status_code == 200
    body = step_resp.json()
    assert body["status"] == "execute"
    assert "Search Portal" in body["explanation"]
    assert "privacy policy updates" in body["explanation"]
    assert body["command"]["action"] == "type"
    assert body["command"]["target_id"] == "agent-2"
    assert body["command"]["value"] == "privacy policy updates"
    assert body["policy"]["allowed"] is True
    assert body["timings_ms"]["redact_ms"] == pytest.approx(24.7)
    assert "[REDACTED_INPUT]" in stub_vlm.last_prompt


def test_fastapi_blocks_action_targeting_redacted_field():
    stub_vlm = _StubVLMClient(
        VLMAnalysis(
            page_summary="Portal page",
            recommended_action="type",
            target_element_id="agent-1",
            target_description="Email field",
            action_value="alice@example.com",
            reasoning="Fill email",
            confidence=0.88,
        )
    )
    app = create_app(planner=AgentPlanner(vlm_client=stub_vlm, use_fast_path=False))
    client = TestClient(app)

    step_resp = client.post("/agent/step", json=_sample_context_dict())
    assert step_resp.status_code == 200
    body = step_resp.json()
    assert body["status"] == "blocked"
    assert "blocked" in body["explanation"].lower()
    assert body["policy"]["allowed"] is False
    assert "agent-1" in body["policy"]["blocked_reason"]


def test_fastapi_explanation_includes_previous_step_context():
    stub_vlm = _StubVLMClient(
        VLMAnalysis(
            page_summary="Search results updated.",
            recommended_action="click",
            target_element_id="agent-2",
            target_description="Search Portal",
            reasoning="Focus search box again.",
            confidence=0.9,
        )
    )
    app = create_app(planner=AgentPlanner(vlm_client=stub_vlm, use_fast_path=False))
    client = TestClient(app)

    payload = _sample_context_dict()
    payload["step"] = 2
    payload["history"] = [
        {
            "step": 1,
            "action": "type",
            "target_id": "agent-2",
            "value": "privacy",
            "status": "execute",
            "reason": None,
        }
    ]
    step_resp = client.post("/agent/step", json=payload)
    assert step_resp.status_code == 200
    explanation = step_resp.json()["explanation"]
    assert "After step 1" in explanation
    assert "Search results updated." in explanation
    assert "Next, I will click" in explanation
