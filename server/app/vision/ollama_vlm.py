from __future__ import annotations

import json
import os
import re
from typing import Any

import httpx

from .schemas import VisionContext


OLLAMA_URL = os.getenv(
    "OLLAMA_URL",
    "http://localhost:11434",
)

OLLAMA_VISION_MODEL = os.getenv(
    "OLLAMA_VISION_MODEL",
    "qwen2.5vl:3b",
)


class OllamaVisionModel:
    """
    Connects Dev 1 to Qwen2.5-VL through Ollama.

    Input:
        - user task
        - sanitized browser context
        - redacted screenshot

    Output:
        VisionContext

    This component does NOT generate AgentCommand.
    """

    def __init__(
        self,
        base_url: str = OLLAMA_URL,
        model: str = OLLAMA_VISION_MODEL,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model

    async def analyze(
        self,
        user_prompt: str,
        sanitized_context: dict[str, Any],
        screenshot_data_url: str,
    ) -> VisionContext:

        image_base64 = extract_base64_image(
            screenshot_data_url
        )

        prompt = build_vision_prompt(
            user_prompt=user_prompt,
            sanitized_context=sanitized_context,
        )

        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are the vision understanding component "
                        "of a privacy-preserving browser agent. "
                        "You receive a redacted screenshot and "
                        "sanitized browser context. "
                        "Never reconstruct, guess, or reveal "
                        "redacted private information. "
                        "Your job is only to understand the visible "
                        "browser interface. "
                        "Return exactly one JSON object."
                    ),
                },
                {
                    "role": "user",
                    "content": prompt,
                    "images": [image_base64],
                },
            ],
            "stream": False,
            "format": "json",
        }

        try:
            async with httpx.AsyncClient(
                timeout=90
            ) as client:

                response = await client.post(
                    f"{self.base_url}/api/chat",
                    json=payload,
                )

                response.raise_for_status()

        except httpx.HTTPError as exc:
            print(
                f"[vision] Ollama request failed: {exc}"
            )

            return fallback_vision_context()

        except Exception as exc:
            print(
                f"[vision] Unexpected Ollama error: {exc}"
            )

            return fallback_vision_context()

        try:
            data = response.json()

            content = (
                data
                .get("message", {})
                .get("content", "")
            )

            parsed = parse_json_object(content)

            normalized = normalize_vision_output(
                parsed
            )

            return VisionContext.model_validate(
                normalized
            )

        except Exception as exc:
            print(
                f"[vision] Invalid model output: {exc}"
            )

            return fallback_vision_context()


def build_vision_prompt(
    user_prompt: str,
    sanitized_context: dict[str, Any],
) -> str:

    return f"""
You are analyzing a browser screenshot for a privacy-preserving
browser automation system.

USER TASK:
{user_prompt}

SANITIZED BROWSER CONTEXT:
{json.dumps(
    sanitized_context,
    ensure_ascii=False,
    indent=2,
)}

Analyze the screenshot and determine:

1. The high-level type of page.
2. Important visible interactive elements.
3. Visible non-sensitive text associated with those elements.
4. Approximate bounding boxes for identifiable elements.
5. Confidence from 0.0 to 1.0.

PRIVACY RULES:

- The screenshot has already been redacted.
- Never reconstruct redacted information.
- Never output passwords.
- Never output OTP values.
- Never output credit/debit card numbers.
- Never output CVV/CVC values.
- Never output authentication tokens.
- Never output cookies or secrets.
- Never infer private information from surrounding context.

IDENTIFIER RULES:

- Use vision-local IDs.
- IDs must look like:
  "vision_1"
  "vision_2"
  "vision_3"
- Do NOT use DOM IDs.
- Do NOT create IDs such as:
  "el_1"
  "el_2"

ELEMENT TYPES:

Use appropriate types such as:

- button
- link
- input
- checkbox
- select
- image
- text
- heading
- navigation
- unknown

OUTPUT:

Return exactly this JSON structure:

{{
  "pageType": "product",
  "elements": [
    {{
      "id": "vision_1",
      "type": "button",
      "text": "Add to Cart",
      "bbox": {{
        "x": 700,
        "y": 500,
        "width": 150,
        "height": 50
      }},
      "confidence": 0.95
    }}
  ]
}}

If no useful visual elements can be identified:

{{
  "pageType": "unknown",
  "elements": []
}}

Return JSON only.
""".strip()


def extract_base64_image(
    data_url: str,
) -> str:

    if not data_url:
        raise ValueError(
            "Screenshot is empty."
        )

    if data_url.startswith("data:"):

        try:
            header, encoded = data_url.split(
                ",",
                1,
            )
        except ValueError as exc:
            raise ValueError(
                "Invalid screenshot data URL."
            ) from exc

        if ";base64" not in header:
            raise ValueError(
                "Screenshot must use base64 encoding."
            )

        if not encoded:
            raise ValueError(
                "Screenshot contains no image data."
            )

        return encoded

    return data_url


def parse_json_object(
    text: str,
) -> dict[str, Any]:

    if not text:
        raise ValueError(
            "Model returned empty content."
        )

    try:

        parsed = json.loads(text)

        if not isinstance(parsed, dict):
            raise ValueError(
                "Model output is not a JSON object."
            )

        return parsed

    except json.JSONDecodeError:

        match = re.search(
            r"\{.*\}",
            text,
            re.DOTALL,
        )

        if not match:
            raise ValueError(
                "No JSON object found in model output."
            )

        parsed = json.loads(
            match.group(0)
        )

        if not isinstance(parsed, dict):
            raise ValueError(
                "Extracted output is not a JSON object."
            )

        return parsed


def normalize_vision_output(
    data: dict[str, Any],
) -> dict[str, Any]:

    page_type = data.get(
        "pageType",
        data.get(
            "page_type",
            "unknown",
        ),
    )

    raw_elements = data.get(
        "elements",
        [],
    )

    if not isinstance(
        raw_elements,
        list,
    ):
        raw_elements = []

    elements: list[dict[str, Any]] = []

    for index, raw in enumerate(
        raw_elements,
        start=1,
    ):

        if not isinstance(
            raw,
            dict,
        ):
            continue

        element_id = raw.get(
            "id",
            f"vision_{index}",
        )

        element_type = raw.get(
            "type",
            "unknown",
        )

        text = raw.get(
            "text"
        )

        bbox = raw.get(
            "bbox"
        )

        confidence = raw.get(
            "confidence",
            0.5,
        )

        if not isinstance(
            element_id,
            str,
        ):
            element_id = (
                f"vision_{index}"
            )

        if not element_id.startswith(
            "vision_"
        ):
            element_id = (
                f"vision_{index}"
            )

        if not isinstance(
            element_type,
            str,
        ):
            element_type = "unknown"

        if text is not None and not isinstance(
            text,
            str,
        ):
            text = None

        if not isinstance(
            confidence,
            (int, float),
        ):
            confidence = 0.5

        confidence = max(
            0.0,
            min(
                1.0,
                float(confidence),
            ),
        )

        normalized_bbox = normalize_bbox(
            bbox
        )

        elements.append(
            {
                "id": element_id,
                "type": element_type,
                "text": text,
                "bbox": normalized_bbox,
                "confidence": confidence,
            }
        )

    return {
        "pageType": (
            page_type
            if isinstance(
                page_type,
                str,
            )
            else "unknown"
        ),
        "elements": elements,
    }


def normalize_bbox(
    bbox: Any,
) -> dict[str, float] | None:

    if not isinstance(
        bbox,
        dict,
    ):
        return None

    required = (
        "x",
        "y",
        "width",
        "height",
    )

    if not all(
        key in bbox
        for key in required
    ):
        return None

    try:

        return {
            "x": float(
                bbox["x"]
            ),
            "y": float(
                bbox["y"]
            ),
            "width": float(
                bbox["width"]
            ),
            "height": float(
                bbox["height"]
            ),
        }

    except (
        TypeError,
        ValueError,
    ):
        return None


def fallback_vision_context() -> VisionContext:

    return VisionContext(
        pageType="unknown",
        elements=[],
    )
