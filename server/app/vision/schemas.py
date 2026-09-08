from __future__ import annotations

from pydantic import BaseModel, Field


class VisionBoundingBox(BaseModel):
    x: float
    y: float
    width: float
    height: float


class VisionElement(BaseModel):
    """
    An element identified from the screenshot.

    IMPORTANT:
    This ID is vision-local. It is NOT a DOM element ID.
    """

    id: str = Field(
        ...,
        description="Vision-local element ID. Never reuse DOM IDs here.",
    )

    type: str = Field(
        ...,
        description=(
            "Visual element type such as button, link, input, "
            "image, text, checkbox, select, or unknown."
        ),
    )

    text: str | None = None

    bbox: VisionBoundingBox | None = None

    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Model confidence between 0 and 1.",
    )


class VisionContext(BaseModel):
    """
    Structured understanding of the visible browser page.
    """

    pageType: str = Field(
        ...,
        description=(
            "High-level visual page type such as product, search, "
            "login, form, article, dashboard, or unknown."
        ),
    )

    elements: list[VisionElement] = Field(
        default_factory=list,
    )
