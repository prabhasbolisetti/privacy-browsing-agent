from __future__ import annotations

import os
import re
import time
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .fusion.matcher import fuse_context
from .fusion.schemas import UnifiedContext
from .vision.ollama_vlm import OllamaVisionModel
from .vision.schemas import VisionContext


app = FastAPI(
    title="Privacy Browser Agent - Dev 1",
    version="0.1.0",
)


app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv(
        "CORS_ALLOW_ORIGINS",
        "*",
    ).split(","),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


vision_model = OllamaVisionModel()


class SanitizedPageContext(BaseModel):
    """
    Browser information that has already passed through
    the extension privacy boundary.
    """

    url: str
    title: str | None = None
    viewport: dict[str, int] = Field(
        default_factory=dict,
    )
    visibleText: list[str] = Field(
        default_factory=list,
    )
    elements: list[dict[str, Any]] = Field(
        default_factory=list,
    )


class VisionRequest(BaseModel):
    requestId: str | None = None

    userPrompt: str

    pageContext: SanitizedPageContext

    screenshotRedactedDataUrl: str


class FusionRequest(BaseModel):
    """
    Input to the Context Fusion layer.

    domElements:
        Sanitized DOM elements from the browser extension.

    visionContext:
        VisionContext produced by Dev 1's VLM layer.
    """

    pageType: str

    domElements: list[dict[str, Any]] = Field(
        default_factory=list,
    )

    visionContext: VisionContext


@app.get("/health")
async def health() -> dict[str, str]:
    return {
        "status": "ok",
        "service": "vision",
        "model": vision_model.model,
    }


@app.post(
    "/agent/vision",
    response_model=VisionContext,
)
async def analyze_page(
    request: VisionRequest,
) -> VisionContext:
    started = time.perf_counter()

    violations = find_privacy_violations(request)

    if violations:
        raise HTTPException(
            status_code=400,
            detail={
                "message": (
                    "Potential raw sensitive data reached the "
                    "vision service. Redact it in the browser "
                    "extension first."
                ),
                "violations": violations,
            },
        )

    sanitized_context = request.pageContext.model_dump()

    # Never pass the screenshot through as part of the text context.
    # It is supplied separately as the image input.
    result = await vision_model.analyze(
        user_prompt=request.userPrompt,
        sanitized_context=sanitized_context,
        screenshot_data_url=request.screenshotRedactedDataUrl,
    )

    elapsed_ms = int(
        (time.perf_counter() - started) * 1000
    )

    # Log only non-sensitive operational information.
    print(
        f"[vision] request={request.requestId or 'none'} "
        f"model={vision_model.model} "
        f"latency_ms={elapsed_ms}"
    )

    return result


@app.post(
    "/agent/fusion",
    response_model=UnifiedContext,
)
async def fuse_page_context(
    request: FusionRequest,
) -> UnifiedContext:
    """
    Combine sanitized DOM information with VisionContext.

    The matcher performs one-to-one DOM <-> vision matching.
    """

    return fuse_context(
        dom_elements=request.domElements,
        vision_context=request.visionContext,
    )


def find_privacy_violations(
    request: VisionRequest,
) -> list[str]:
    """
    Lightweight server-side safety gate.

    The extension remains the primary privacy boundary.
    The server gate is defense in depth.
    """

    violations: list[str] = []

    context_text = str(
        request.pageContext.model_dump()
    )

    # Email
    if re.search(
        r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
        context_text,
    ):
        violations.append("possible_email")

    # Phone numbers
    if re.search(
        r"(?<!\d)(?:\+?\d[\d\s().-]{8,}\d)(?!\d)",
        context_text,
    ):
        violations.append("possible_phone")

    # OTP-like values
    if re.search(
        r"\b(?:otp|one[- ]time password)\b",
        context_text,
        re.IGNORECASE,
    ):
        violations.append("otp_reference")

    # Password fields / values
    if re.search(
        r"\bpassword\b",
        context_text,
        re.IGNORECASE,
    ):
        violations.append("password_reference")

    # Payment information
    if re.search(
        r"\b(?:cvv|cvc|credit card|debit card|card number)\b",
        context_text,
        re.IGNORECASE,
    ):
        violations.append("payment_reference")

    # Authentication secrets
    if re.search(
        r"\b(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|secret)\b",
        context_text,
        re.IGNORECASE,
    ):
        violations.append("secret_reference")

    return sorted(set(violations))