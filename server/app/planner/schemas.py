"""Pydantic schemas for privacy policy decisions, UI commands, and API responses."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.fusion.schemas import FusionResult


ActionType = Literal["click", "type", "scroll", "select", "press_key", "done"]


class UICommand(BaseModel):
    """Atomic UI command returned to the browser extension action executor."""

    model_config = ConfigDict(extra="forbid")

    action: ActionType
    target_id: Optional[str] = None
    value: Optional[str] = None
    scroll_direction: Optional[Literal["down", "up", "top", "bottom"]] = None
    scroll_amount: Optional[int] = Field(default=None, ge=50, le=3000)
    key: Optional[str] = None
    reasoning: str = ""
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    summary: Optional[str] = None


class PolicyDecision(BaseModel):
    """Privacy & safety policy evaluation outcome."""

    model_config = ConfigDict(extra="forbid")

    allowed: bool
    blocked_reason: Optional[str] = None
    sanitized: bool = False
    warnings: list[str] = Field(default_factory=list)


class StageTimingsMs(BaseModel):
    """End-to-end latency breakdown across client and server stages."""

    model_config = ConfigDict(extra="forbid")

    dom_ms: Optional[float] = None
    capture_ms: Optional[float] = None
    redact_ms: Optional[float] = None
    vlm_ms: float = Field(ge=0.0)
    fusion_ms: float = Field(ge=0.0)
    planner_ms: float = Field(ge=0.0)
    server_total_ms: float = Field(ge=0.0)


class AgentStepResponse(BaseModel):
    """Response payload for POST /agent/step."""

    model_config = ConfigDict(extra="forbid")

    session_id: str
    step: int = Field(ge=1)
    status: Literal["execute", "done", "blocked", "error"]
    explanation: str = ""
    command: UICommand
    policy: PolicyDecision
    fusion: FusionResult
    vlm_summary: str = ""
    timings_ms: StageTimingsMs
