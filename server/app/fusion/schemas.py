from __future__ import annotations

from pydantic import BaseModel, Field


class FusedBoundingBox(BaseModel):
    """
    Visual bounding box inherited from VisionContext.
    """

    x: float
    y: float
    width: float
    height: float


class FusedElement(BaseModel):
    """
    A browser element after DOM + vision fusion.

    domId:
        Identifier supplied by the browser/DOM layer.

    visionId:
        Identifier supplied by the vision layer.

    These identifiers must remain distinct.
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
        description="Confidence that DOM and vision elements match.",
    )


class UnifiedContext(BaseModel):
    """
    Combined understanding of the browser page.

    This is the output of Dev 2 Context Fusion.
    """

    pageType: str

    elements: list[FusedElement] = Field(
        default_factory=list
    )
