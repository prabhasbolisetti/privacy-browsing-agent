"""Pydantic schemas for client-sanitized visual context and VLM outputs."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class BoundingBox(BaseModel):
    """Axis-aligned bounding box in viewport CSS pixel coordinates."""

    model_config = ConfigDict(extra="forbid")

    x: float
    y: float
    width: float = Field(ge=0.0)
    height: float = Field(ge=0.0)

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.width / 2.0, self.y + self.height / 2.0)

    @property
    def area(self) -> float:
        return max(0.0, self.width) * max(0.0, self.height)


class RedactedRegion(BaseModel):
    """A single region masked or blurred on the client canvas prior to upload."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["dom", "vision", "hybrid"]
    reason: str = Field(min_length=1)
    score: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    element_id: Optional[str] = None
    box: BoundingBox


class RedactionSummary(BaseModel):
    """Telemetry describing client-side redaction counts and inference backend."""

    model_config = ConfigDict(extra="forbid")

    dom_redactions: int = Field(ge=0)
    vision_redactions: int = Field(ge=0)
    total_redactions: int = Field(ge=0)
    backend: Literal["webgpu", "wasm", "dom-only"]
    model_id: Optional[str] = None


class VisionContext(BaseModel):
    """Matches shared/contracts/vision_context.schema.json."""

    model_config = ConfigDict(extra="forbid")

    image_base64: str = Field(min_length=1)
    mime_type: Literal["image/webp", "image/png", "image/jpeg"] = "image/webp"
    viewport_width: float = Field(gt=0.0)
    viewport_height: float = Field(gt=0.0)
    image_width: Optional[float] = Field(default=None, gt=0.0)
    image_height: Optional[float] = Field(default=None, gt=0.0)
    device_pixel_ratio: float = Field(gt=0.0)
    redacted_regions: list[RedactedRegion] = Field(default_factory=list)
    redaction_summary: RedactionSummary

    @field_validator("image_base64")
    @classmethod
    def strip_data_url_prefix(cls, value: str) -> str:
        trimmed = value.strip()
        if trimmed.startswith("data:") and "," in trimmed:
            _, b64_part = trimmed.split(",", 1)
            return b64_part.strip()
        return trimmed


class VLMAnalysis(BaseModel):
    """Structured JSON output expected from the local Ollama VLM."""

    model_config = ConfigDict(extra="ignore")

    page_summary: str = Field(default="")
    observed_redactions: list[str] = Field(default_factory=list)
    recommended_action: Literal[
        "click", "type", "scroll", "select", "press_key", "done"
    ]
    target_element_id: Optional[str] = None
    target_description: Optional[str] = None
    target_bbox: Optional[BoundingBox] = None
    action_value: Optional[str] = None
    scroll_direction: Optional[Literal["down", "up", "top", "bottom"]] = None
    key_name: Optional[str] = None
    reasoning: str = Field(default="")
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    is_goal_complete: bool = False
    completion_summary: Optional[str] = None
