"""FastAPI application entrypoint for the Privacy-Preserving Hybrid Vision Browser Agent."""

from __future__ import annotations

import logging
import os

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware

from app.fusion.schemas import UnifiedContext
from app.planner.planner import AgentPlanner
from app.planner.schemas import AgentStepResponse
from app.vision.ollama_vlm import OllamaVLMClient, OllamaVLMError

load_dotenv()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("privacy-browser-agent")


def create_app(planner: AgentPlanner | None = None) -> FastAPI:
    """Create and configure the FastAPI instance."""
    app = FastAPI(
        title="Privacy-Preserving Hybrid Vision Browser Agent API",
        version="1.0.0",
        description="Local FastAPI + Ollama VLM planner operating exclusively on client-redacted browser context.",
    )

    cors_origins_env = os.getenv("CORS_ALLOW_ORIGINS", "*")
    allow_origins = [origin.strip() for origin in cors_origins_env.split(",") if origin.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins or ["*"],
        allow_origin_regex=r"^(chrome-extension://.*|moz-extension://.*|http://localhost(:\d+)?|http://127\.0\.0\.1(:\d+)?)$",
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.state.vlm_client = planner.vlm_client if planner else OllamaVLMClient()
    app.state.planner = planner or AgentPlanner(vlm_client=app.state.vlm_client)

    @app.get("/health")
    async def health(request: Request) -> dict:
        vlm_client: OllamaVLMClient = request.app.state.vlm_client
        ollama_status = await vlm_client.health_check()
        return {
            "status": "ok",
            "service": "privacy-browser-agent-server",
            "ollama": ollama_status,
        }

    @app.post("/agent/step", response_model=AgentStepResponse)
    async def agent_step(
        context: UnifiedContext,
        request: Request,
    ) -> AgentStepResponse:
        active_planner: AgentPlanner = request.app.state.planner
        try:
            response = await active_planner.plan_step(context)
        except OllamaVLMError as exc:
            logger.error("VLM failure at step=%s session=%s: %s", context.step, context.session_id, exc)
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:  # pragma: no cover - defensive top-level guard
            logger.exception("Unhandled error at step=%s session=%s", context.step, context.session_id)
            raise HTTPException(status_code=500, detail=f"Internal planner error: {exc}") from exc

        t = response.timings_ms
        get_t = (lambda k, d=0.0: getattr(t, k, d) if not isinstance(t, dict) else t.get(k, d))
        logger.info(
            "session=%s step=%s status=%s action=%s target=%s redactions=%d "
            "timings_ms(dom=%s,redact=%s,vlm=%.1f,fusion=%.1f,planner=%.1f,server=%.1f)",
            response.session_id,
            response.step,
            response.status,
            response.command.action,
            response.command.target_id,
            context.vision.redaction_summary.total_redactions,
            get_t("dom_ms", None),
            get_t("redact_ms", None),
            float(get_t("vlm_ms", 0.0) or 0.0),
            float(get_t("fusion_ms", 0.0) or 0.0),
            float(get_t("planner_ms", 0.0) or 0.0),
            float(get_t("server_total_ms", 0.0) or 0.0),
        )
        return response

    return app


app = create_app()