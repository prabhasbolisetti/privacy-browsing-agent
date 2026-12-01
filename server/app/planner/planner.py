"""Hybrid planner with sub-5ms e-commerce DOM fast path and VLM fallback."""

from __future__ import annotations

import re
import time
from typing import Any, Optional, get_args, get_origin

from pydantic import BaseModel

from app.fusion.matcher import FusionMatcher
from app.fusion.schemas import DOMElement, FusionResult, UnifiedContext
from app.planner.policy import PrivacyActionPolicy
from app.planner.schemas import AgentStepResponse, PolicyDecision, UICommand
from app.vision.ollama_vlm import OllamaVLMClient


def _resolve_timings_model() -> type[BaseModel] | None:
    field = AgentStepResponse.model_fields.get("timings_ms")
    if not field:
        return None
    ann = field.annotation
    if isinstance(ann, type) and issubclass(ann, BaseModel):
        return ann
    for arg in get_args(ann):
        if isinstance(arg, type) and issubclass(arg, BaseModel):
            return arg
    _ = get_origin(ann)
    return None


_TIMINGS_MODEL = _resolve_timings_model()


class AgentPlanner:
    """Plans next browser action using fast DOM heuristics first, then VLM."""

    def __init__(
        self,
        vlm_client: Optional[OllamaVLMClient] = None,
        matcher: Optional[FusionMatcher] = None,
        policy: Optional[PrivacyActionPolicy] = None,
    ) -> None:
        self.vlm_client = vlm_client or OllamaVLMClient()
        self.matcher = matcher or FusionMatcher()
        self.policy = policy or PrivacyActionPolicy()

    @staticmethod
    def _extract_search_query(goal: str) -> Optional[str]:
        match = re.search(
            r"(?:search(?:\s+for)?|find|look\s+up)\s+(.+?)(?:,|\s+(?:and|then|open|click|add)\b|$)",
            goal.strip(),
            flags=re.IGNORECASE,
        )
        if not match:
            return None
        query = match.group(1).strip(" '\"")
        query = re.sub(r"\s+on\s+flipkart\b", "", query, flags=re.IGNORECASE).strip()
        query = re.sub(r"\s+(?:under|below)\s+\d+\b", "", query, flags=re.IGNORECASE).strip()
        return query if len(query) >= 2 else None

    @staticmethod
    def _extract_max_price(goal: str) -> Optional[int]:
        match = re.search(r"\b(?:under|below)\s+(\d+)\b", goal, flags=re.IGNORECASE)
        if not match:
            return None
        try:
            return int(match.group(1))
        except ValueError:
            return None

    @staticmethod
    def _goal_wants_cart(goal: str) -> bool:
        return bool(re.search(r"\b(add\s+to\s+cart|cart)\b", goal, flags=re.IGNORECASE))

    @staticmethod
    def _goal_wants_open_product(goal: str) -> bool:
        return bool(
            re.search(
                r"\b(open|click|select)\b.*\b(product|first|result|item)\b",
                goal,
                flags=re.IGNORECASE,
            )
        )

    def _find_search_input(self, context: UnifiedContext) -> Optional[DOMElement]:
        for el in context.elements:
            if not el.enabled or el.sensitive:
                continue
            tag = el.tag.lower()
            role = (el.role or "").lower()
            blob = f"{el.label} {el.placeholder or ''} {el.text}".lower()
            if (tag in {"input", "textarea"} or role in {"textbox", "searchbox"}) and (
                "search" in blob or role == "searchbox" or (el.type or "") == "search"
            ):
                return el
        return None

    def _find_search_submit(self, context: UnifiedContext) -> Optional[DOMElement]:
        for el in context.elements:
            if not el.enabled or el.sensitive:
                continue
            tag = el.tag.lower()
            blob = f"{el.label} {el.text} {el.placeholder or ''}".lower()
            if tag in {"button", "a", "input"} and (
                "search" in blob or (el.type or "") == "submit"
            ):
                return el
        return None

    def _find_product_link(
        self, context: UnifiedContext, query: Optional[str], max_price: Optional[int] = None
    ) -> Optional[DOMElement]:
        keywords = [w.lower() for w in (query or "").split() if len(w) >= 2]
        candidates: list[tuple[int, DOMElement]] = []
        for el in context.elements:
            if not el.enabled or el.sensitive or el.tag.lower() != "a":
                continue
            text_blob = f"{el.text} {el.label}".strip().lower()
            href_val = str(getattr(el, "href", "") or "").lower()
            if not text_blob or "add to compare" in text_blob or text_blob == "compare":
                continue
            matched_kw = [k for k in keywords if k in text_blob]
            if "/p/" not in href_val and not matched_kw:
                continue
            score = 0
            if "/p/" in href_val:
                score += 5
            score += len(matched_kw) * 2
            if max_price is not None:
                prices = [int(p.replace(",", "")) for p in re.findall(r"₹\s*([\d,]+)", text_blob)]
                if prices and min(prices) > max_price:
                    score -= 4
            candidates.append((score, el))
        if not candidates:
            return None
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        return candidates[0][1]

    def _find_add_to_cart_button(self, context: UnifiedContext) -> Optional[DOMElement]:
        for el in context.elements:
            if not el.enabled or el.sensitive:
                continue
            tag = el.tag.lower()
            role = (el.role or "").lower()
            text_blob = f"{el.text} {el.label}".strip().lower()
            if (tag in {"button", "a"} or role == "button") and (
                "add to cart" in text_blob or text_blob == "cart"
            ):
                return el
        return None

    def _has_recent_search_action(self, context: UnifiedContext) -> bool:
        for h in reversed(context.history[-3:]):
            if h.action in {"press_key", "type"} and h.status in {"executed", "error"}:
                return True
            if h.action == "click" and h.status == "error":
                return True
        return False

    def _try_fast_dom_path(self, context: UnifiedContext) -> Optional[UICommand]:
        goal = context.goal
        url = (context.page.url or "").lower()
        query = self._extract_search_query(goal)
        max_price = self._extract_max_price(goal)
        wants_cart = self._goal_wants_cart(goal)
        wants_open = self._goal_wants_open_product(goal) or wants_cart

        # 1. If already on a product page (/p/), check completion or click Add to Cart
        if wants_cart and "/p/" in url:
            recent_cart_clicks = sum(
                1
                for h in context.history[-2:]
                if h.action == "click" and h.status == "executed"
            )
            page_text = (context.page.text_summary or "").lower()
            if recent_cart_clicks >= 1 and (
                "go to cart" in page_text or "shopping cart" in page_text
            ):
                return UICommand(
                    action="done",
                    reasoning="Product added to cart via fast DOM path.",
                    summary="Added product to cart.",
                )

            cart_btn = self._find_add_to_cart_button(context)
            if cart_btn is not None:
                return UICommand(
                    action="click",
                    target_id=cart_btn.id,
                    reasoning="Fast DOM match for Add to Cart button.",
                )

        # 2. Type and submit search first when search results aren't loaded yet
        search_input = self._find_search_input(context)
        if query and "/search" not in url and "/p/" not in url:
            current_val = (
                (search_input.value_preview or "").strip().lower() if search_input else ""
            )
            if search_input is not None and query.lower() not in current_val:
                return UICommand(
                    action="type",
                    target_id=search_input.id,
                    value=query,
                    reasoning=f"Fast DOM match to type '{query}' into search input.",
                )
            if (
                search_input is not None
                and query.lower() in current_val
                and not self._has_recent_search_action(context)
            ):
                submit_btn = self._find_search_submit(context)
                if submit_btn is not None:
                    return UICommand(
                        action="click",
                        target_id=submit_btn.id,
                        reasoning="Fast DOM match to submit search.",
                    )
                return UICommand(
                    action="press_key",
                    key="Enter",
                    reasoning="Fast DOM fallback to press Enter to submit search.",
                )

        # 3. On search results page (or after search), open matching product link
        if wants_open and ("/search" in url or "flipkart.com" in url) and "/p/" not in url:
            product_link = self._find_product_link(context, query, max_price=max_price)
            if product_link is not None:
                return UICommand(
                    action="click",
                    target_id=product_link.id,
                    reasoning="Fast DOM match for product listing link.",
                )

        return None

    def _build_timings(
        self,
        context: UnifiedContext,
        vlm_ms: float,
        fusion_ms: float,
        planner_ms: float,
        server_total_ms: float,
    ) -> Any:
        client = context.client_timings_ms
        payload = {
            "dom_ms": client.dom_ms if client else None,
            "capture_ms": client.capture_ms if client else None,
            "redact_ms": client.redact_ms if client else None,
            "vlm_ms": vlm_ms,
            "fusion_ms": fusion_ms,
            "planner_ms": planner_ms,
            "server_total_ms": server_total_ms,
        }
        if _TIMINGS_MODEL is not None:
            allowed_keys = set(_TIMINGS_MODEL.model_fields.keys())
            return _TIMINGS_MODEL(**{k: v for k, v in payload.items() if k in allowed_keys})
        return payload

    async def plan_step(self, context: UnifiedContext) -> AgentStepResponse:
        server_t0 = time.perf_counter()
        element_by_id = {el.id: el for el in context.elements}

        fast_cmd = self._try_fast_dom_path(context)
        if fast_cmd is not None:
            plan_t0 = time.perf_counter()
            target_el = element_by_id.get(fast_cmd.target_id) if fast_cmd.target_id else None
            fusion_result = FusionResult(
                matched_element=None,
                candidate_scores=[],
                fallback_used=False,
                grounding_confidence=1.0 if target_el else 0.85,
                notes=["fast_dom_path"],
            )
            final_cmd, decision = self.policy.evaluate(fast_cmd, context, target_el)
            planner_ms = round((time.perf_counter() - plan_t0) * 1000, 2)
            server_total_ms = round((time.perf_counter() - server_t0) * 1000, 2)
            status = (
                "blocked"
                if not decision.allowed
                else ("done" if final_cmd.action == "done" else "execute")
            )
            return AgentStepResponse(
                session_id=context.session_id,
                step=context.step,
                status=status,
                command=final_cmd,
                explanation=final_cmd.reasoning,
                fusion=fusion_result,
                policy=decision,
                timings_ms=self._build_timings(
                    context=context,
                    vlm_ms=0.0,
                    fusion_ms=0.0,
                    planner_ms=planner_ms,
                    server_total_ms=server_total_ms,
                ),
            )

        vlm_t0 = time.perf_counter()
        analysis = await self.vlm_client.analyze(context)
        vlm_ms = round((time.perf_counter() - vlm_t0) * 1000, 2)

        fusion_t0 = time.perf_counter()
        raw_cmd = UICommand(
            action=analysis.recommended_action,
            target_id=(
                str(analysis.target_element_id)
                if analysis.target_element_id is not None
                else None
            ),
            value=analysis.action_value,
            scroll_direction=analysis.scroll_direction,
            key=analysis.key_name,
            reasoning=analysis.reasoning,
            summary=analysis.completion_summary,
        )
        fusion_result: FusionResult = self.matcher.ground(raw_cmd, analysis, context)
        fusion_ms = round((time.perf_counter() - fusion_t0) * 1000, 2)

        plan_t0 = time.perf_counter()
        grounded_id = (
            fusion_result.matched_element.element.id
            if fusion_result.matched_element is not None
            else raw_cmd.target_id
        )
        grounded_cmd = raw_cmd.model_copy(update={"target_id": grounded_id})
        target_el = element_by_id.get(grounded_id) if grounded_id else None

        final_cmd, decision = self.policy.evaluate(grounded_cmd, context, target_el)

        if analysis.is_goal_complete and decision.allowed:
            final_cmd = final_cmd.model_copy(
                update={
                    "action": "done",
                    "summary": analysis.completion_summary or final_cmd.summary or "Goal completed.",
                }
            )
            status = "done"
        elif not decision.allowed:
            status = "blocked"
        elif final_cmd.action == "done":
            status = "done"
        else:
            status = "execute"

        planner_ms = round((time.perf_counter() - plan_t0) * 1000, 2)
        server_total_ms = round((time.perf_counter() - server_t0) * 1000, 2)

        return AgentStepResponse(
            session_id=context.session_id,
            step=context.step,
            status=status,
            command=final_cmd,
            explanation=analysis.reasoning or final_cmd.reasoning,
            fusion=fusion_result,
            policy=decision,
            timings_ms=self._build_timings(
                context=context,
                vlm_ms=vlm_ms,
                fusion_ms=fusion_ms,
                planner_ms=planner_ms,
                server_total_ms=server_total_ms,
            ),
        )