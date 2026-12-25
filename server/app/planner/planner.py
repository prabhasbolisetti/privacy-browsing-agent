"""Hybrid planner with one shared grounding, policy and reporting boundary."""

from __future__ import annotations

import time

from app.fusion.matcher import FusionMatcher
from app.fusion.schemas import FusionResult, MatchedElement, UnifiedContext
from app.planner.dom import plan_dom
from app.planner.policy import PrivacyActionPolicy
from app.planner.schemas import AgentStepResponse, PolicyDecision, StageTimingsMs, UICommand
from app.privacy import protected, scrub
from app.vision.ollama_vlm import OllamaVLMClient


def _elapsed(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 2)


class AgentPlanner:
    def __init__(
        self,
        vlm_client: OllamaVLMClient | None = None,
        matcher: FusionMatcher | None = None,
        policy: PrivacyActionPolicy | None = None,
        *,
        use_fast_path: bool = True,
    ) -> None:
        self.vlm_client = vlm_client or OllamaVLMClient()
        self.matcher = matcher or FusionMatcher()
        self.policy = policy or PrivacyActionPolicy()
        self.use_fast_path = use_fast_path

    async def plan_step(self, context: UnifiedContext) -> AgentStepResponse:
        start = time.perf_counter()
        elements = {el.id: el for el in context.elements}
        vlm_ms = fusion_ms = 0.0
        page_summary = ""
        stop_reason = None
        if protected(context.goal):
            stop_reason = "Remove private data from the goal before planning."
            command = UICommand(action="done")
            fusion = FusionResult()
        else:
            command = plan_dom(context) if self.use_fast_path else None

        if command is None:
            vlm_start = time.perf_counter()
            analysis = await self.vlm_client.analyze(context)
            vlm_ms = _elapsed(vlm_start)
            page_summary = scrub(analysis.page_summary)
            fusion_start = time.perf_counter()
            fusion = self.matcher.match(
                analysis, context.elements, context.vision.viewport_width, context.vision.viewport_height
            )
            target_id = fusion.matched_element.element.id if fusion.matched_element else None
            # A known but protected ID must never be silently retargeted to another control.
            if analysis.target_element_id in elements:
                target_id = analysis.target_element_id
            command = UICommand(
                action=analysis.recommended_action,
                target_id=target_id,
                value=analysis.action_value,
                scroll_direction=analysis.scroll_direction,
                key=analysis.key_name,
                reasoning=analysis.reasoning,
                summary=analysis.completion_summary,
                confidence=analysis.confidence,
            )
            if analysis.is_goal_complete != (command.action == "done"):
                stop_reason = (
                    "The model could not confirm completion. Review the page before continuing."
                )
            fusion_ms = _elapsed(fusion_start)
        elif not stop_reason:
            target = elements.get(command.target_id)
            fusion = FusionResult(
                matched_element=(
                    MatchedElement(element=target, score=1.0, match_reasons=["fast_dom_path"])
                    if target
                    else None
                ),
                grounding_confidence=1.0 if target else 0.0,
                notes=["fast_dom_path"],
            )

        command, decision = self.policy.evaluate(command, context, elements.get(command.target_id))
        if stop_reason:
            decision = PolicyDecision(allowed=False, blocked_reason=stop_reason)
        if not decision.allowed:
            status = "blocked"
            description = f"Blocked. {decision.blocked_reason}"
            command = command.model_copy(update={"value": None})
        elif command.action == "done":
            status = "done"
            description = command.summary or command.reasoning
        elif "fast_dom_path" in fusion.notes:
            status = "execute"
            description = command.reasoning
        else:
            status = "execute"
            detail = ""
            if command.value and command.value not in command.reasoning:
                detail = f" '{command.value}'"
            description = f"Next, I will {command.action}{detail}. {command.reasoning}"
        previous = (
            f"After step {context.history[-1].step}, here is the current state. "
            if context.history and page_summary
            else ""
        )
        explanation = previous + " ".join(filter(None, (page_summary, description)))

        total = _elapsed(start)
        client = context.client_timings_ms
        return AgentStepResponse(
            session_id=context.session_id,
            step=context.step,
            status=status,
            command=command,
            explanation=scrub(explanation),
            fusion=fusion,
            policy=decision,
            vlm_summary=page_summary,
            timings_ms=StageTimingsMs(
                dom_ms=client.dom_ms if client else None,
                capture_ms=client.capture_ms if client else None,
                redact_ms=client.redact_ms if client else None,
                vlm_ms=vlm_ms,
                fusion_ms=fusion_ms,
                planner_ms=max(0.0, round(total - vlm_ms - fusion_ms, 2)),
                server_total_ms=total,
            ),
        )
