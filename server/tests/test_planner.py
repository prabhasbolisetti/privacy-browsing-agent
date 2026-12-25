"""Public goals, negative cases, model fallback and privacy regression tests."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.fusion.schemas import UnifiedContext
from app.main import create_app
from app.planner.dom import plan_dom
from app.planner.planner import AgentPlanner
from app.privacy import scrub
from app.vision.ollama_vlm import OllamaVLMClient
from app.vision.schemas import VLMAnalysis
from test_vision import _sample_context_dict


def control(id, tag="input", label="", **kwargs):
    return dict(
        id=id,
        tag=tag,
        label=label,
        visible=True,
        bbox=dict(x=300, y=300, width=200, height=40),
        **kwargs,
    )


def step(action, value=None, status="executed", target="q"):
    return dict(step=1, action=action, value=value, target_id=target, status=status)


def context(goal, *controls, history=(), summary=""):
    data = _sample_context_dict()
    data["page"].update(url="https://unrelated.example/any/path", text_summary=summary)
    data.update(goal=goal, elements=controls, history=history, step=len(history) + 1)
    return UnifiedContext.model_validate(data)


def plan(ctx, model=None):
    return asyncio.run(AgentPlanner(vlm_client=model).plan_step(ctx))


@pytest.mark.parametrize(
    "goal,query",
    [
        ("Search for solar power", "solar power"),
        ("Look up 'water'", "water"),
        ("Find C++", "C++"),
        ("Search for AI and ML", "AI and ML"),
        ("Search for हिंदी", "हिंदी"),
        ("Find X", "X"),
    ],
)
def test_search_does_not_depend_on_url(goal, query):
    model = AsyncMock()
    result = plan(context(goal, control("q", role="searchbox")), model)
    assert (result.command.action, result.command.value) == ("type", query)
    assert result.fusion.matched_element.element.id == "q"
    assert result.timings_ms.vlm_ms == 0
    model.analyze.assert_not_awaited()


def test_search_followed_by_second_result_and_completion():
    goal = "Search for history and open the second result"
    field = control("q", type="search", label="Search", form_id="search")
    buttons = [
        control("bad", "button", "Search", form_id="other"),
        control("go", "button", "Search", form_id="search"),
    ]
    history = []
    assert plan_dom(context(goal, field, *buttons)).target_id == "q"
    field.update(value_preview="history")
    history.append(step("type", "history", "execute"))
    assert plan_dom(context(goal, field, *buttons, history=history)).target_id == "go"
    history.append(step("click", target="go"))
    links = [
        control("home", "a", "Home", href="/p/"),
        control("history-1", "a", "History of space", is_result=True),
        control("history-2", "div", "History of art", role="link", is_result=True),
    ]
    assert plan_dom(context(goal, *links, history=history)).target_id == "history-2"
    history.append(step("click", target="history-2"))
    assert plan_dom(context(goal, history=history)).action == "done"


def test_enter_uses_exact_search_target_and_skips_unrelated_submit():
    field = control("q", type="search", value_preview="code")
    cmd = plan_dom(context("Find code", field, control("other", "input", "Subscribe", type="submit")))
    assert (cmd.action, cmd.key, cmd.target_id) == ("press_key", "Enter", "q")


def test_explicit_apply_does_not_add_extra_enter():
    cmd = plan_dom(
        context(
            "Search for Q2 and click Apply Filter",
            control("q", type="search", value_preview="Q2"),
            control("apply", "button", "Apply Filter"),
            history=[step("type", "Q2")],
        )
    )
    assert (cmd.action, cmd.target_id) == ("click", "apply")


@pytest.mark.parametrize(
    "goal,tag,label,action,value",
    [
        ("Fill City with Kochi", "input", "City", "type", "Kochi"),
        ("Set Topic to Testing", "textarea", "topic", "type", "Testing"),
        ("Enter Open Source into Project", "input", "Project", "type", "Open Source"),
        ("Type Q2 in Quarter", "input", "Quarter", "type", "Q2"),
        ("Select Europe from Region", "select", "Region", "select", "Europe"),
        ("Choose Dark for Theme", "select", "Theme", "select", "Dark"),
        ("Click More", "button", "More", "click", None),
        ("Open Docs", "a", "Docs", "click", None),
        ("Go to the next page", "a", "Next →", "click", None),
        ("Previous page", "button", "Previous", "click", None),
    ],
)
def test_public_controls(goal, tag, label, action, value):
    c = control("target", tag, label)
    cmd = plan_dom(context(goal, c))
    assert (cmd.action, cmd.value, cmd.target_id) == (action, value, "target")
    if value:
        assert plan_dom(context(goal, dict(c, value_preview=value))).action == "done"


def test_pagination_scans_once_then_uses_rel_over_unrelated_buttons():
    goal = "Next page"
    assert plan_dom(context(goal)).scroll_direction == "bottom"
    assert plan_dom(context(goal, history=[step("scroll")])) is None
    cmd = plan_dom(
        context(
            goal,
            control("bad", "button", "Next"),
            control("right", "a", "Suivant", rel="next"),
            history=[step("scroll")],
        )
    )
    assert cmd.target_id == "right"


@pytest.mark.parametrize(
    "extra",
    [
        {"enabled": False},
        {"visible": False},
        {"sensitive": True},
        {"value_preview": "[REDACTED_INPUT]"},
        {"type": "password"},
    ],
)
def test_invalid_field_is_not_a_target(extra):
    assert plan_dom(context("Fill City with Agra", dict(control("q", label="City"), **extra))) is None


@pytest.mark.parametrize(
    "goal",
    [
        "Find a tablet under ₹20,000",
        "Find a camera and add it to cart",
        "Search for bikes and sort by price",
        "Search for shoes below 2000 and open the first result",
        "Buy the cheapest product",
        "Don't search for code",
        "Search for shoes and select Blue from Color",
    ],
)
def test_constraints_are_not_silently_discarded(goal):
    assert plan_dom(context(goal, control("q", type="search"))) is None


def test_ambiguous_fields_and_missing_results_defer():
    assert (
        plan_dom(context("Find test", control("a", type="search"), control("b", type="search"))) is None
    )
    assert (
        plan_dom(context("Open the first result", control("junk", "a", "Home", href="/p/foo"))) is None
    )
    assert (
        plan_dom(context("Click Save", control("x", "button", "Save"), control("y", "button", "Save")))
        is None
    )
    assert (
        plan_dom(
            context("Find data", control("q", type="search"), history=[step("type", "data", "error")])
        )
        is None
    )


def test_search_submission_is_not_repeated_or_assumed_successful():
    field = control("q", type="search", value_preview="data")
    history = [step("type", "data"), step("press_key")]
    assert plan_dom(context("Find data", field, history=history)) is None
    assert plan_dom(context("Find data", field, history=history, summary="No results")).action == "done"


def test_default_mixed_form_fast_path_still_runs_policy():
    data = _sample_context_dict()
    data["vision"]["redacted_regions"][0]["box"] = data["elements"][1]["bbox"]
    model = AsyncMock()
    result = plan(UnifiedContext.model_validate(data), model)
    assert result.status == "blocked"
    assert "agent-2" in result.explanation
    model.analyze.assert_not_awaited()


def test_default_planner_uses_model_for_ambiguity_with_string_ids_and_sanitized_history():
    ctx = context(
        "Review the available choices",
        control("agent-42", "button", "Details"),
        history=[step("click", "demo@upi")],
    )
    model = OllamaVLMClient()
    prompt = model.build_prompt(ctx)
    assert "demo@upi" not in prompt
    assert json.loads(prompt)["visible_elements"][0]["id"] == "agent-42"
    model.analyze = AsyncMock(
        return_value=VLMAnalysis(
            recommended_action="click", target_element_id="agent-42", reasoning="Open details."
        )
    )
    result = plan(ctx, model)
    model.analyze.assert_awaited_once()
    assert result.command.target_id == "agent-42"
    assert result.status == "execute"


def test_unconfirmed_model_stop_is_blocked():
    model = AsyncMock()
    model.analyze.return_value = VLMAnalysis(recommended_action="done", is_goal_complete=False)
    assert plan(context("Which option is safest?"), model).status == "blocked"


def test_api_rejects_unprotected_screenshot():
    payload = _sample_context_dict()
    payload["vision"]["redaction_summary"]["backend"] = "dom-only"
    assert TestClient(create_app()).post("/agent/step", json=payload).status_code == 422


cases = json.loads((Path(__file__).resolve().parents[2] / "shared/privacy-cases.json").read_text())


@pytest.mark.parametrize("value", cases["private"])
def test_private_data_removed_from_prompts_and_model_outputs(value):
    assert scrub(f"Value is {value}.") == "Value is [REDACTED_PII]."
    ctx = context("Review this page", control("q", label="Notes"), summary=value)
    model = OllamaVLMClient()
    assert value not in model.build_prompt(ctx)
    model.analyze = AsyncMock(
        return_value=VLMAnalysis(
            recommended_action="type",
            target_element_id="q",
            action_value=value,
            reasoning=value,
            completion_summary=value,
            page_summary=value,
        )
    )
    result = plan(ctx, model)
    assert result.status == "blocked"
    assert value not in result.model_dump_json()
    assert plan(context("Find " + value), model).status == "blocked"
    assert model.analyze.await_count == 1


@pytest.mark.parametrize("value", cases["public"])
def test_public_text_preserved(value):
    assert scrub(value) == value


def test_ollama_schema_limits_actions_to_live_compatible_ids():
    from app.vision.ollama_vlm import action_schema

    ctx = context(
        "Change the theme",
        control("theme", "select", "Theme", options=["Dark", "Light"]),
        control("secret", "select", "Payment", sensitive=True, options=["Secret Value"]),
        dict(control("hidden", "button"), visible=False),
        control("disabled", "input", enabled=False),
        control("apply", "button", "Apply"),
    )
    actions = {
        variant["properties"]["recommended_action"]["enum"][0]: variant
        for variant in action_schema(ctx)["anyOf"]
    }
    assert "type" not in actions
    assert actions["select"]["properties"]["target_element_id"]["enum"] == ["theme"]
    assert actions["click"]["properties"]["target_element_id"]["enum"] == ["apply"]
    assert "action_value" in actions["select"]["required"]
    prompt = OllamaVLMClient().build_prompt(ctx)
    assert "Dark" in prompt and "Secret Value" not in prompt


def test_enter_is_not_a_way_around_target_policy():
    ctx = context("Continue", control("secret", type="password", sensitive=True))
    for target in (None, "secret"):
        model = AsyncMock()
        model.analyze.return_value = VLMAnalysis(
            recommended_action="press_key", key_name="Enter", target_element_id=target
        )
        assert plan(ctx, model).status == "blocked"


def test_native_select_options_require_one_exact_match():
    field = control("language", "select", "Language", options=["English", "Hindi"])
    assert plan_dom(context("Select hindi from Language", field)).value == "Hindi"
    assert plan_dom(context("Select Hin from Language", field)) is None
    field["options"].append("HINDI")
    assert plan_dom(context("Select Hindi from Language", field)) is None


def test_no_result_click_when_ordinal_is_missing():
    field = control("first", "a", "Guide", is_result=True)
    assert plan_dom(context("Open the second result", field)) is None


def test_redirect_after_search_is_recognized_by_title():
    ctx = context("Find Space", history=[step("type", "Space"), step("press_key")])
    ctx.page.title = "Space - encyclopedia"
    assert plan_dom(ctx).action == "done"
