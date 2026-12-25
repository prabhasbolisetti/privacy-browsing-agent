"""Conservative, site-independent, one-action-at-a-time DOM planning."""

from __future__ import annotations

import re

from app.fusion.schemas import DOMElement, UnifiedContext
from app.planner.schemas import UICommand
from app.privacy import protected

_SEARCH = re.compile(r"(?:search(?: for)?|find|look up) (.+)", re.I)
_RESULT = re.compile(
    r"(?:open|click|select) (?:on )?(?:the )?(first|second|third|1st|2nd|3rd) (?:search )?(?:result|item|product|article|link)",
    re.I,
)
_ORDINAL = {"first": 0, "second": 1, "third": 2, "1st": 0, "2nd": 1, "3rd": 2}
_PAGE = re.compile(r"(?:(?:go to|open|click|show) (?:the )?)?(next|previous|prev)(?: page)?", re.I)
_FIELD = re.compile(r"(?:fill(?: in)?|set) (.+?) (?:with|to) (.+)", re.I)
_TYPE = re.compile(r"(?:type|enter|select|choose) (.+?) (?:in|into|from|for) (.+)", re.I)
_CLICK = re.compile(r"(?:click|open|press) (?:on )?(?:the )?(.+)", re.I)
_COMPLEX = re.compile(
    r"\b(under|below|above|cheapest|highest|lowest|except|unless|without|if|until|and also)\b", re.I
)


def _clean(text: str) -> str:
    return text.strip().strip("\"'“”‘’").strip()


def _names(el: DOMElement) -> set[str]:
    return {s.strip().casefold() for s in (el.label, el.text, el.placeholder) if s and s.strip()}


def _unique(items: list[DOMElement]) -> DOMElement | None:
    return items[0] if len(items) == 1 else None


def _editable(el: DOMElement) -> bool:
    return (
        el.tag == "textarea"
        or (el.tag == "input" and el.type in {None, "", "text", "search", "url", "number"})
        or (el.tag != "input" and el.role in {"textbox", "searchbox"})
    )


def _clickable(el: DOMElement) -> bool:
    return (
        el.tag in {"a", "button", "summary"}
        or el.role in {"button", "link", "tab", "menuitem"}
        or (el.tag == "input" and el.type in {"submit", "button"})
    )


def _search_field(elements: list[DOMElement]) -> DOMElement | None:
    ranked = []
    for el in elements:
        if not _editable(el):
            continue
        score = 2 if el.type == "search" or el.role == "searchbox" else 0
        if any(re.search(r"\b(search|find|look up)\b", name) for name in _names(el)):
            score += 1
        if score:
            ranked.append((score, el))
    best = max((score for score, _ in ranked), default=0)
    return _unique([el for score, el in ranked if score == best])


def _submit(field: DOMElement, elements: list[DOMElement]) -> UICommand | None:
    buttons = [
        el
        for el in elements
        if (
            el.tag == "button"
            or el.role == "button"
            or (el.tag == "input" and el.type in {"submit", "button"})
        )
        and el.form_id == field.form_id
    ]
    matches = [
        el for el in buttons if _names(el) & {"search", "submit search", "go", "find", "run search"}
    ]
    if matches:
        button = _unique(matches)
        if not button:
            return None
        return UICommand(
            action="click", target_id=button.id, reasoning="Submit the search using its search button."
        )
    return UICommand(
        action="press_key", target_id=field.id, key="Enter", reasoning="Press Enter in the search field."
    )


def _results(elements: list[DOMElement], query: str) -> list[DOMElement]:
    links = [
        el
        for el in elements
        if (el.tag == "a" or el.role == "link")
        and not el.rel
        and _names(el)
        and not _names(el) & {"home", "next", "previous", "search", "sign in", "login", "more"}
    ]
    structured = [el for el in links if el.is_result]
    if structured:
        return structured
    words = set(re.findall(r"\w+", query.casefold()))
    return [
        el
        for el in links
        if (words and words <= set(re.findall(r"\w+", " ".join(_names(el)))))
        or any(re.search(r"\bresult\b", name) for name in _names(el))
    ]


def _done(summary: str) -> UICommand:
    return UICommand(action="done", reasoning=summary, summary=summary)


def plan_dom(context: UnifiedContext) -> UICommand | None:
    """Only recognize complete commands. Defer ambiguity or unexpected history to the model."""
    goal = re.sub(r"\s+", " ", context.goal.strip()).removesuffix(".")
    if protected(goal) or _COMPLEX.search(goal):
        return None
    elements = [
        el
        for el in context.elements
        if el.visible
        and el.enabled
        and not el.sensitive
        and not any(protected(s) for s in (el.label, el.text, el.placeholder, el.value_preview))
    ]
    history = list(context.history)
    if any(item.status not in {"execute", "executed", "ok"} for item in history):
        return None

    # Parse the second clause before typing anything. Never drop a price or other constraint.
    parts = re.split(
        r"(?:,\s*(?:then |and )?| (?:and (?:then )?|then ))(?=open |click |select )", goal, flags=re.I
    )
    search = _SEARCH.fullmatch(parts[0])
    if len(parts) > 2 or (len(parts) == 2 and not search):
        return None
    tail = parts[-1]
    result = _RESULT.fullmatch(tail)
    click = _CLICK.fullmatch(tail)
    query = ""
    if search:
        query = _clean(search[1])
        if not query or re.search(
            r"\b(?:and (?:add|buy|filter|sort|fill|go|show|submit|choose|press|type|save)|then)\b",
            query,
            re.I,
        ):
            return None
        if len(parts) == 2 and not (result or click):
            return None
        field = _search_field(elements)
        typed = history and history[0].action == "type"
        if typed:
            if history.pop(0).value != query:
                return None
        if not history:
            if not field:
                return None
            if field.value_preview != query:
                if typed:
                    return None
                return UICommand(
                    action="type",
                    target_id=field.id,
                    value=query,
                    reasoning=f"Type '{query}' into {field.label or field.placeholder or 'the search field'}.",
                )
            if len(parts) == 1 or result:
                return _submit(field, elements)
        if len(parts) == 1 or result:
            if not history or history.pop(0).action not in {"click", "press_key"}:
                return None
            if len(parts) == 1:
                if history:
                    return None
                if query.casefold() in context.page.title.casefold():
                    return _done("The page title matches the submitted search.")
                if _results(elements, query) or re.search(
                    r"\b(?:search results|no results|no matches)\b",
                    context.page.text_summary or "",
                    re.I,
                ):
                    return _done("The search was submitted and the results page is visible.")
                return None

    page = _PAGE.fullmatch(tail)
    if page and history and history[0].action == "scroll":
        history.pop(0)
    if result or page or click:
        if history:
            if len(history) == 1 and history[0].action == "click":
                return _done("I clicked it. Check that the page shows what you wanted.")
            return None
        if result:
            links = _results(elements, query)
            index = _ORDINAL[result[1].lower()]
            if index >= len(links):
                return None
            target = links[index]
        elif page:
            direction = "next" if page[1].lower() == "next" else "prev"
            names = (
                {"next", "next page", "go to next page", "next →", "next »", "›", "»"}
                if direction == "next"
                else {
                    "previous",
                    "prev",
                    "previous page",
                    "go to previous page",
                    "← previous",
                    "« previous",
                    "‹",
                    "«",
                }
            )
            controls = [el for el in elements if _clickable(el)]
            choices = [el for el in controls if el.rel == direction] or [
                el for el in controls if _names(el) & names
            ]
            if (
                not choices
                and not context.history
                and (
                    context.page.scroll_y + context.page.viewport_height < context.page.scroll_height - 1
                )
            ):
                return UICommand(
                    action="scroll",
                    scroll_direction="bottom",
                    reasoning="Look for pagination controls at the bottom of the page.",
                )
            target = _unique(choices)
        else:
            name = _clean(click[1]).casefold()
            target = _unique([el for el in elements if _clickable(el) and name in _names(el)])
        if target:
            return UICommand(
                action="click",
                target_id=target.id,
                reasoning=f"Click {target.label or target.text or tail}.",
            )
        return None

    fill = _FIELD.fullmatch(goal)
    entry = _TYPE.fullmatch(goal)
    if not (fill or entry):
        return None
    label, value = (fill[1], fill[2]) if fill else (entry[2], entry[1])
    label, value = _clean(label).casefold(), _clean(value)
    if not value or re.search(r"\band (?:fill|type|enter|submit|set|press|choose)\b", goal, re.I):
        return None
    select = goal.lower().startswith(("select ", "choose "))
    field = _unique(
        [
            el
            for el in elements
            if label in _names(el) and (el.tag == "select" if select else _editable(el))
        ]
    )
    if not field:
        return None
    if select and field.options:
        matches = [opt for opt in field.options if opt.casefold() == value.casefold()]
        if len(matches) != 1:
            return None
        value = matches[0]
    if field.value_preview == value:
        return _done("The field already shows the requested value.")
    if history:
        return None
    return UICommand(
        action="select" if select else "type",
        target_id=field.id,
        value=value,
        reasoning=f"Set {label} to '{value}'.",
    )
