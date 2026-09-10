from __future__ import annotations

from pydantic import BaseModel, Field


class FusedBoundingBox(BaseModel):
    x: float
    y: float
    width: float
    height: float


class FusedElement(BaseModel):
    """
    Unified representation of one browser element.

    domId:
        Original sanitized DOM element ID.

    visionId:
        Vision-local ID assigned by the VLM.
        This must never be confused with domId.
    """

    domId: str = Field(
        ...,
        description="Original sanitized DOM element ID.",
    )

    visionId: str | None = Field(
        default=None,
        description="Matched vision-local element ID.",
    )

    type: str = Field(
        ...,
        description="Unified element type.",
    )

    text: str | None = None

    bbox: FusedBoundingBox | None = None

    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Vision confidence.",
    )

    matchConfidence: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description=(
            "Confidence that the DOM element and "
            "vision element represent the same element."
        ),
    )


class UnifiedContext(BaseModel):
    """
    Combined DOM + vision representation.

    This is the output of Dev 2's Context Fusion layer.
    """

    pageType: str

    elements: list[FusedElement] = Field(
        default_factory=list,
    )