"""Pydantic schemas for DOM elements, unified client context, and fusion output."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.vision.schemas import BoundingBox, VisionContext


class DOMElement(BaseModel):
    """Interactive or semantic DOM node extracted and sanitized on the client."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    tag: str = Field(min_length=1)
    type: Optional[str] = None
    role: Optional[str] = None
    label: str = ""
    text: str = ""
    placeholder: Optional[str] = None
    value_preview: Optional[str] = None
    href: Optional[str] = None
    form_id: Optional[str] = None
    options: list[str] = Field(default_factory=list)
    is_result: bool = False
    rel: Optional[Literal["next", "prev"]] = None
    bbox: BoundingBox
    visible: bool
    enabled: bool = True
    in_shadow_dom: bool = False
    in_iframe: bool = False
    sensitive: bool = False
    pii_reasons: list[str] = Field(default_factory=list)


class PageMetadata(BaseModel):
    """Viewport and page state metadata."""

    model_config = ConfigDict(extra="forbid")

    url: str
    title: str
    scroll_x: float
    scroll_y: float
    scroll_height: float = Field(ge=0.0)
    viewport_height: float = Field(gt=0.0)
    text_summary: Optional[str] = None


class ActionHistoryItem(BaseModel):
    """Summary of a previously executed agent step."""

    model_config = ConfigDict(extra="forbid")

    step: int = Field(ge=1)
    action: str
    target_id: Optional[str] = None
    value: Optional[str] = None
    status: str
    reason: Optional[str] = None


class ClientTimingsMs(BaseModel):
    """Client-side per-stage latency measurements in milliseconds."""

    model_config = ConfigDict(extra="forbid")

    dom_ms: Optional[float] = Field(default=None, ge=0.0)
    capture_ms: Optional[float] = Field(default=None, ge=0.0)
    redact_ms: Optional[float] = Field(default=None, ge=0.0)


class UnifiedContext(BaseModel):
    """Matches shared/contracts/unified_context.schema.json."""

    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(min_length=1)
    step: int = Field(ge=1)
    goal: str = Field(min_length=1)
    allow_sensitive_actions: bool = False
    page: PageMetadata
    history: list[ActionHistoryItem] = Field(default_factory=list)
    elements: list[DOMElement] = Field(default_factory=list)
    vision: VisionContext
    client_timings_ms: Optional[ClientTimingsMs] = None


class MatchedElement(BaseModel):
    """Ranked candidate element produced by visual-DOM fusion."""

    model_config = ConfigDict(extra="forbid")

    element: DOMElement
    score: float = Field(ge=0.0, le=1.0)
    match_reasons: list[str] = Field(default_factory=list)


class FusionResult(BaseModel):
    """Result of grounding VLM output against live DOM elements."""

    model_config = ConfigDict(extra="forbid")

    matched_element: Optional[MatchedElement] = None
    candidate_scores: list[MatchedElement] = Field(default_factory=list)
    fallback_used: bool = False
    grounding_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    notes: list[str] = Field(default_factory=list)