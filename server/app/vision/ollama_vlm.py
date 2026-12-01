"""Ollama Vision-Language Model client for privacy-preserving browser reasoning."""

from __future__ import annotations

import base64
import json
import os
import re
from typing import Any, Optional

import ollama

from app.fusion.schemas import UnifiedContext
from app.vision.schemas import VLMAnalysis

SYSTEM_PROMPT = """You are a Privacy-Preserving Hybrid Vision Browser Agent.
You receive:
1. A client-sanitized screenshot of the active webpage where sensitive DOM inputs, PII text, and faces/people have ALREADY been masked with solid black boxes or blurred overlays.
2. A compact list of extracted DOM elements with temporary `id`s, roles, labels, bounding boxes (CSS pixels), and `sensitive` flags.

STRICT PRIVACY RULES:
- Black boxes, blurred patches, `[REDACTED_INPUT]`, and `[REDACTED_PII]` represent protected PII or secrets.
- NEVER guess, reconstruct, infer, or mention the contents behind redacted regions.
- NEVER recommend typing into, clicking, or selecting an element marked `sensitive: true` or labeled `[REDACTED_INPUT]` / `[REDACTED_PII]` unless the goal explicitly asks and `allow_sensitive_actions` is true. If the goal requires user credentials or PII that are redacted, stop with `recommended_action: "done"` and explain that user intervention is required.

ACTION RULES:
- Choose ONE atomic next action from: `click`, `type`, `scroll`, `select`, `press_key`, `done`.
- For `click`, `type`, or `select`, `target_element_id` MUST be one of the exact integer `id` numbers from the visible DOM elements list below. Do NOT invent IDs or omit `target_element_id` when a matching interactive element is listed.
- Also provide `target_description` and `target_bbox` (in CSS viewport pixels) matching the chosen element so fusion can verify or recover if layout shifted.
- For `type`, provide the exact string in `action_value`.
- For `select`, provide the option label or value in `action_value`.
- For `scroll`, set `scroll_direction` to one of `down`, `up`, `top`, `bottom`.
- For `press_key`, set `key_name` (e.g. `Enter`, `Tab`, `Escape`).
- Set `is_goal_complete: true` and `recommended_action: "done"` with a concise `completion_summary` once the user's goal has been satisfied or cannot proceed safely.
- Output ONLY valid JSON matching the requested schema.
"""


def _extract_json_object(raw_text: str) -> str:
    """Extract a JSON object from raw model output, stripping markdown code fences if present."""
    stripped = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", stripped, flags=re.DOTALL)
    if fence_match:
        return fence_match.group(1).strip()
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end != -1 and end > start:
        return stripped[start : end + 1]
    return stripped


def compute_dynamic_num_ctx(
    system_prompt: str,
    user_prompt: str,
    has_image: bool = True,
    min_ctx: int = 8192,
    max_ctx: int = 24576,
    buckets: tuple[int, ...] = (8192, 16384, 24576),
) -> int:
    """Compute a laptop-safe discrete num_ctx bucket based on estimated prompt & image tokens."""
    total_chars = len(system_prompt) + len(user_prompt)
    estimated_text_tokens = max(1, total_chars // 4)
    image_tokens = 1400 if has_image else 0
    completion_headroom = 600
    needed_tokens = int((estimated_text_tokens + image_tokens) * 1.25) + completion_headroom

    safe_min = max(2048, min_ctx)
    safe_max = max(safe_min, max_ctx)

    for bucket in buckets:
        if bucket >= safe_min and needed_tokens <= bucket:
            return min(bucket, safe_max)

    return safe_max


class OllamaVLMError(RuntimeError):
    """Raised when Ollama inference fails or returns invalid structured output."""


class OllamaVLMClient:
    """Async client wrapping local Ollama multimodal chat with JSON schema enforcement."""

    def __init__(
        self,
        model: Optional[str] = None,
        host: Optional[str] = None,
        temperature: float = 0.1,
        timeout_seconds: Optional[float] = None,
        num_ctx: Optional[int] = None,
        max_ctx: Optional[int] = None,
    ) -> None:
        self.model = model or os.getenv("OLLAMA_MODEL", "qwen3-vl:8b")
        self.host = host or os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
        self.temperature = float(os.getenv("OLLAMA_TEMPERATURE", str(temperature)))
        self.timeout_seconds = float(
            timeout_seconds
            if timeout_seconds is not None
            else os.getenv("OLLAMA_TIMEOUT_SECONDS", "90")
        )
        # Explicit OLLAMA_NUM_CTX sets minimum floor; dynamic sizing scales up to OLLAMA_MAX_CTX
        self.min_ctx = int(
            num_ctx if num_ctx is not None else os.getenv("OLLAMA_NUM_CTX", "8192")
        )
        self.max_ctx = int(
            max_ctx if max_ctx is not None else os.getenv("OLLAMA_MAX_CTX", "24576")
        )
        self.num_ctx = self.min_ctx
        self._client = ollama.AsyncClient(host=self.host, timeout=self.timeout_seconds)

    def resolve_num_ctx(self, user_prompt: str, has_image: bool = True) -> int:
        """Resolve and cache the active dynamic num_ctx value for the current request."""
        resolved = compute_dynamic_num_ctx(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=user_prompt,
            has_image=has_image,
            min_ctx=self.min_ctx,
            max_ctx=self.max_ctx,
        )
        self.num_ctx = resolved
        return resolved

    def build_prompt(self, context: UnifiedContext) -> str:
        """Build a compact, privacy-aware prompt combining goal, history, and visible DOM elements."""
        compact_elements: list[dict[str, Any]] = []
        formatted_lines: list[str] = []
        for el in context.elements:
            if not el.visible:
                continue
            if len(compact_elements) >= 60:
                break
            placeholder_clean = (el.placeholder or "").replace('"', "'")[:50]
            text_clean = (el.text or "").replace('"', "'")[:80]
            formatted_lines.append(
                f'[id={el.id}] {el.tag} role={el.role or "none"} '
                f'placeholder="{placeholder_clean}" text="{text_clean}"'
            )
            compact_elements.append(
                {
                    "id": el.id,
                    "tag": el.tag,
                    "type": el.type,
                    "role": el.role,
                    "label": (el.label or "")[:80],
                    "text": text_clean,
                    "placeholder": placeholder_clean or None,
                    "bbox": {
                        "x": round(el.bbox.x, 1),
                        "y": round(el.bbox.y, 1),
                        "width": round(el.bbox.width, 1),
                        "height": round(el.bbox.height, 1),
                    },
                    "enabled": el.enabled,
                    "sensitive": el.sensitive,
                }
            )

        history_lines = [
            {
                "step": item.step,
                "action": item.action,
                "target_id": item.target_id,
                "value": item.value,
                "status": item.status,
            }
            for item in context.history[-5:]
        ]

        payload = {
            "goal": context.goal,
            "step": context.step,
            "allow_sensitive_actions": context.allow_sensitive_actions,
            "page": {
                "url": context.page.url,
                "title": context.page.title,
                "scroll_y": round(context.page.scroll_y, 1),
                "scroll_height": round(context.page.scroll_height, 1),
                "viewport_width": context.vision.viewport_width,
                "viewport_height": context.vision.viewport_height,
                "text_summary": (context.page.text_summary or "")[:300],
            },
            "redaction_summary": context.vision.redaction_summary.model_dump(),
            "recent_history": history_lines,
            "visible_elements": compact_elements,
        }
        dom_summary_block = "\n".join(formatted_lines) if formatted_lines else "(none)"
        return (
            "Analyze the sanitized screenshot and the DOM elements below to choose the next safe action.\n"
            "For click, type, or select, target_element_id MUST be one of the exact integer id numbers listed below.\n\n"
            f"Candidate DOM Elements:\n{dom_summary_block}\n\n"
            f"Structured Context JSON:\n{json.dumps(payload, ensure_ascii=False)}"
        )

    async def analyze(self, context: UnifiedContext) -> VLMAnalysis:
        """Send sanitized image + context to Ollama and return validated VLMAnalysis."""
        prompt = self.build_prompt(context)
        try:
            image_bytes = base64.b64decode(context.vision.image_base64, validate=False)
        except Exception as exc:  # pragma: no cover - defensive decode guard
            raise OllamaVLMError(f"Invalid base64 image payload: {exc}") from exc

        if not image_bytes:
            raise OllamaVLMError("Empty image payload after base64 decode.")

        dynamic_num_ctx = self.resolve_num_ctx(prompt, has_image=True)

        try:
            response = await self._client.chat(
                model=self.model,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": prompt,
                        "images": [image_bytes],
                    },
                ],
                format=VLMAnalysis.model_json_schema(),
                options={
                    "temperature": self.temperature,
                    "num_ctx": dynamic_num_ctx,
                },
            )
        except Exception as exc:
            raise OllamaVLMError(
                f"Ollama VLM request failed (model={self.model}, host={self.host}, num_ctx={dynamic_num_ctx}): {exc}"
            ) from exc

        raw_content = ""
        if isinstance(response, dict):
            raw_content = str(response.get("message", {}).get("content", ""))
        else:
            message = getattr(response, "message", None)
            raw_content = str(getattr(message, "content", "") or "")

        if not raw_content.strip():
            raise OllamaVLMError("Ollama returned an empty response body.")

        json_candidate = _extract_json_object(raw_content)
        try:
            return VLMAnalysis.model_validate_json(json_candidate)
        except Exception as exc:
            raise OllamaVLMError(
                f"Ollama output failed VLMAnalysis schema validation: {exc}; raw={raw_content[:300]}"
            ) from exc

    async def health_check(self) -> dict[str, Any]:
        """Verify Ollama daemon reachability and report installed models."""
        try:
            listing = await self._client.list()
            models_raw = (
                listing.get("models", [])
                if isinstance(listing, dict)
                else getattr(listing, "models", [])
            )
            names: list[str] = []
            for item in models_raw:
                name = (
                    item.get("model") or item.get("name")
                    if isinstance(item, dict)
                    else getattr(item, "model", None) or getattr(item, "name", None)
                )
                if name:
                    names.append(str(name))
            model_available = any(
                m == self.model or m.startswith(f"{self.model}:") for m in names
            )
            return {
                "reachable": True,
                "host": self.host,
                "configured_model": self.model,
                "model_available": model_available,
                "installed_models": names,
            }
        except Exception as exc:
            return {
                "reachable": False,
                "host": self.host,
                "configured_model": self.model,
                "model_available": False,
                "error": str(exc),
            }