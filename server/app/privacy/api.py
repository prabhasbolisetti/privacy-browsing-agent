"""
api.py
======
FastAPI service exposing POST /sanitize.

Design constraints (per spec section 9 & 10):
  - No external/outbound network calls anywhere in this module.
  - All processing is local and CPU-only.
  - The response is the sanitized JSON + (optionally) a redacted screenshot.

Usage
-----
    uvicorn api:app --host 127.0.0.1 --port 8000

Then POST to http://127.0.0.1:8000/sanitize
"""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse

from pipeline import sanitize_screen_context
from schemas import (
    RedactionLog,
    SanitizeRequest,
    SanitizeResponse,
    UnifiedElement,
)

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s — %(message)s",
)
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# App lifecycle
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):  # type: ignore[type-arg]
    logger.info("Privacy pipeline service starting up (CPU-only, no external calls)")
    yield
    logger.info("Privacy pipeline service shutting down")


app = FastAPI(
    title="Context Fusion + Privacy Module",
    description=(
        "Local-only privacy pipeline: fuses DOM/VLM/OCR data, classifies and "
        "redacts PII, and returns a sanitized screen context safe for the "
        "planning/agent layer. No data leaves this service unredacted."
    ),
    version="1.0.0",
    lifespan=lifespan,
    # Disable automatic OpenAPI redirect that could leak info; keep docs for dev
    docs_url="/docs",
    redoc_url=None,
)


# ---------------------------------------------------------------------------
# Request timing middleware
# ---------------------------------------------------------------------------

@app.middleware("http")
async def add_timing_header(request: Request, call_next):
    t0 = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    response.headers["X-Processing-Time-Ms"] = f"{elapsed_ms:.1f}"
    return response


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------

@app.get("/health", include_in_schema=False)
async def health():
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# POST /sanitize
# ---------------------------------------------------------------------------

@app.post(
    "/sanitize",
    response_model=SanitizeResponse,
    summary="Fuse and sanitize one screen frame",
    response_description="Sanitized screen context, safe to forward to the planning layer",
)
async def sanitize(request: SanitizeRequest) -> SanitizeResponse:
    """
    Accept DOM, VLM, and OCR payloads for a single screen frame, fuse them
    into a unified element list, classify and redact all PII, and return the
    sanitized result.

    - All three source payloads are optional; the pipeline degrades gracefully
      when any are absent.
    - If `screenshot_base64` is provided, returns `redacted_screenshot_base64`
      with sensitive regions blacked out/blurred.
    - **No data is forwarded to any external service.**
    """
    try:
        sanitized, redacted_screenshot_b64 = sanitize_screen_context(
            dom=request.dom,
            vlm=request.vlm,
            ocr=request.ocr,
            screenshot_b64=request.screenshot_base64,
        )
    except Exception as exc:  # noqa: BLE001
        # Pipeline should never raise (it catches internally), but be defensive
        logger.error("Unhandled error in sanitize endpoint: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Pipeline error: {exc}",
        ) from exc

    return SanitizeResponse(
        elements=sanitized.elements,
        screen_summary=sanitized.screen_summary,
        redaction_log=sanitized.redaction_log,
        redacted_screenshot_base64=redacted_screenshot_b64,
    )


# ---------------------------------------------------------------------------
# Global exception handler — ensures we always return valid JSON
# ---------------------------------------------------------------------------

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error("Unhandled exception on %s: %s", request.url.path, exc, exc_info=True)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "An internal error occurred. No data was forwarded externally."},
    )
