"""Privacy and action-safety policy enforcement prior to UI execution."""

from __future__ import annotations

from app.fusion.matcher import compute_iou
from app.fusion.schemas import DOMElement, UnifiedContext
from app.planner.schemas import PolicyDecision, UICommand
from app.vision.schemas import BoundingBox
from app.privacy import protected, scrub

_ALLOWED_KEYS = {
    "Enter",
    "Tab",
    "Escape",
    "Backspace",
    "Space",
    " ",
    "ArrowUp",
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
    "Home",
    "End",
    "PageUp",
    "PageDown",
}


def _point_in_box(px: float, py: float, box: BoundingBox) -> bool:
    return box.x <= px <= box.x + box.width and box.y <= py <= box.y + box.height


class PrivacyActionPolicy:
    """Validates commands against privacy redaction boundaries and execution safety."""

    def evaluate(
        self,
        command: UICommand,
        context: UnifiedContext,
        target_element: DOMElement | None,
    ) -> tuple[UICommand, PolicyDecision]:
        warnings: list[str] = []
        sanitized = False

        cleaned_reasoning = scrub(command.reasoning)
        cleaned_summary = scrub(command.summary) if command.summary else None
        if cleaned_reasoning != command.reasoning or cleaned_summary != command.summary:
            sanitized = True
            warnings.append("Scrubbed potential sensitive pattern from model output.")
            command = command.model_copy(
                update={
                    "reasoning": cleaned_reasoning or "",
                    "summary": cleaned_summary,
                }
            )

        if protected(command.value):
            return (
                command.model_copy(update={"value": None}),
                PolicyDecision(
                    allowed=False,
                    sanitized=True,
                    warnings=warnings,
                    blocked_reason=f"Blocked private value or placeholder for target '{command.target_id}'.",
                ),
            )

        if command.action == "done":
            summary = (command.summary or command.reasoning or "Task completed.").strip()
            if not summary:
                summary = "Task completed."
            return (
                command.model_copy(update={"summary": summary}),
                PolicyDecision(
                    allowed=True,
                    blocked_reason=None,
                    sanitized=sanitized,
                    warnings=warnings,
                ),
            )

        if command.action == "scroll":
            direction = command.scroll_direction or "down"
            amount = command.scroll_amount or 500
            amount = max(50, min(3000, amount))
            return (
                command.model_copy(update={"scroll_direction": direction, "scroll_amount": amount}),
                PolicyDecision(
                    allowed=True,
                    blocked_reason=None,
                    sanitized=sanitized,
                    warnings=warnings,
                ),
            )

        if command.action == "press_key" and not command.target_id:
            key = command.key or "Enter"
            if key not in {"Escape", "PageUp", "PageDown", "Tab"}:
                return (
                    command,
                    PolicyDecision(
                        allowed=False,
                        blocked_reason="This key requires a grounded, safe target.",
                        sanitized=sanitized,
                        warnings=warnings,
                    ),
                )
            return (
                command.model_copy(update={"key": key}),
                PolicyDecision(
                    allowed=True,
                    blocked_reason=None,
                    sanitized=sanitized,
                    warnings=warnings,
                ),
            )

        # Element-targeted actions: click, type, select
        if not command.target_id or target_element is None:
            return (
                command,
                PolicyDecision(
                    allowed=False,
                    blocked_reason="Target element could not be grounded to any live DOM element.",
                    sanitized=sanitized,
                    warnings=warnings,
                ),
            )

        if not target_element.visible:
            return (
                command,
                PolicyDecision(
                    allowed=False,
                    blocked_reason=f"Target element '{target_element.id}' is not visible.",
                    sanitized=sanitized,
                    warnings=warnings,
                ),
            )

        if not target_element.enabled:
            return (
                command,
                PolicyDecision(
                    allowed=False,
                    blocked_reason=f"Target element '{target_element.id}' is disabled.",
                    sanitized=sanitized,
                    warnings=warnings,
                ),
            )

        # Strict PII / redaction protection
        is_redacted_marker = any(
            protected(value)
            for value in (
                target_element.label,
                target_element.text,
                target_element.placeholder,
                target_element.value_preview,
            )
        )
        cx, cy = target_element.bbox.center
        overlaps_redacted_region = any(
            (compute_iou(target_element.bbox, reg.box) > 0.30 or _point_in_box(cx, cy, reg.box))
            for reg in context.vision.redacted_regions
        )

        if (
            target_element.sensitive or is_redacted_marker or overlaps_redacted_region
        ) and not context.allow_sensitive_actions:
            reasons = target_element.pii_reasons or ["redacted_region"]
            return (
                command,
                PolicyDecision(
                    allowed=False,
                    blocked_reason=(
                        f"Blocked action '{command.action}' on sensitive/redacted element "
                        f"'{target_element.id}' ({', '.join(reasons)}). User authorization required."
                    ),
                    sanitized=sanitized,
                    warnings=warnings,
                ),
            )

        if command.action == "press_key" and command.key not in _ALLOWED_KEYS:
            return command, PolicyDecision(allowed=False, blocked_reason="Key is not allowed.")

        if command.action == "type":
            val = command.value or ""
            if not val.strip():
                return (
                    command,
                    PolicyDecision(
                        allowed=False,
                        blocked_reason="Action 'type' requires a non-empty value.",
                        sanitized=sanitized,
                        warnings=warnings,
                    ),
                )
            tag = target_element.tag.lower()
            role = (target_element.role or "").lower()
            if tag not in {"input", "textarea"} and role not in {"textbox", "searchbox"}:
                return (
                    command,
                    PolicyDecision(
                        allowed=False,
                        blocked_reason=f"Cannot type into non-editable element <{tag}>.",
                        sanitized=sanitized,
                        warnings=warnings,
                    ),
                )

        if command.action == "select" and (
            target_element.tag != "select"
            or not (command.value or "").strip()
            or (
                target_element.options
                and sum(
                    option.casefold() == command.value.strip().casefold()
                    for option in target_element.options
                )
                != 1
            )
        ):
            return (
                command,
                PolicyDecision(
                    allowed=False,
                    blocked_reason="Action 'select' requires a unique option on a native select.",
                    sanitized=sanitized,
                    warnings=warnings,
                ),
            )

        # Loop prevention: check last 3 identical actions
        recent = context.history[-3:]
        if len(recent) == 3 and all(
            item.action == command.action
            and item.target_id == command.target_id
            and item.value == command.value
            for item in recent
        ):
            return (
                command,
                PolicyDecision(
                    allowed=False,
                    blocked_reason=(
                        f"Loop guard triggered: '{command.action}' on '{command.target_id}' "
                        "repeated 3 consecutive times."
                    ),
                    sanitized=sanitized,
                    warnings=warnings,
                ),
            )

        return (
            command,
            PolicyDecision(
                allowed=True,
                blocked_reason=None,
                sanitized=sanitized,
                warnings=warnings,
            ),
        )
