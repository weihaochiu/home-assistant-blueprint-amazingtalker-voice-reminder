"""Render the Home Assistant Blueprint with synthetic calendar and player data."""

from __future__ import annotations

from ast import literal_eval
from datetime import datetime, timedelta, timezone
import importlib
import json
import os
from pathlib import Path
import re
from urllib.parse import parse_qs, quote_plus, urlparse

from jinja2 import Environment, StrictUndefined
from jinja2.sandbox import ImmutableSandboxedEnvironment
import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
CHECK_TIME = datetime.fromisoformat("2026-08-18T19:30:00+08:00")
BLUEPRINT_PATH = (
    ROOT
    / "blueprints"
    / "automation"
    / "weihaochiu"
    / "amazingtalker_voice_reminder.yaml"
)
VERSION_PATH = ROOT / "VERSION"
VERSION = VERSION_PATH.read_text(encoding="utf-8").strip()
SOURCE_URL = (
    "https://github.com/weihaochiu/"
    "home-assistant-blueprint-amazingtalker-voice-reminder/blob/main/"
    "blueprints/automation/weihaochiu/amazingtalker_voice_reminder.yaml"
)

MORNING_STYLE_IDS = [
    "morning_standard",
    "morning_schedule",
    "morning_today_courses",
    "morning_new_day",
    "morning_brief",
]
PRECLASS_STYLE_IDS = [
    "preclass_standard",
    "preclass_material",
    "preclass_coming",
    "preclass_ready",
    "preclass_short",
]
MORNING_PHRASES = {
    "morning_standard": "早安提醒，今天有 AmazingTalker 課程。",
    "morning_schedule": "早安，今天的 AmazingTalker 課程安排如下。",
    "morning_today_courses": "今天有 AmazingTalker 課程，以下是今天的課程時間。",
    "morning_new_day": "新的一天開始了，今天的 AmazingTalker 課程安排如下。",
    "morning_brief": "早安，以下是今天的 AmazingTalker 課程時間。",
}
PRECLASS_PHRASES = {
    "preclass_standard": "提醒您，{names} 的 AmazingTalker 課程將在{minutes}分鐘後開始。",
    "preclass_material": "記得準備教材，再過{minutes}分鐘，{names} 的 AmazingTalker 課程就要開始了。",
    "preclass_coming": "課程提醒，{names} 的 AmazingTalker 課程再過{minutes}分鐘就要開始了。",
    "preclass_ready": "準備上課囉，{names} 的 AmazingTalker 課程將在{minutes}分鐘後開始。",
    "preclass_short": "別忘了，{minutes}分鐘後有 {names} 的 AmazingTalker 課程。",
}
MORNING_UI_LABELS = list(MORNING_PHRASES.values())
PRECLASS_UI_LABELS = [
    "提醒您，Grace 的 AmazingTalker 課程將在30分鐘後開始。",
    "記得準備教材，再過30分鐘，Grace 的 AmazingTalker 課程就要開始了。",
    "課程提醒，Grace 的 AmazingTalker 課程再過30分鐘就要開始了。",
    "準備上課囉，Grace 的 AmazingTalker 課程將在30分鐘後開始。",
    "別忘了，30分鐘後有 Grace 的 AmazingTalker 課程。",
]


class InputRef(str):
    """Represent a Home Assistant !input value during static parsing."""


class BlueprintLoader(yaml.SafeLoader):
    """PyYAML loader that understands Home Assistant's !input tag."""


def _input(loader: BlueprintLoader, node: yaml.Node) -> InputRef:
    return InputRef(loader.construct_scalar(node))


BlueprintLoader.add_constructor("!input", _input)


@pytest.fixture(scope="module")
def blueprint_text() -> str:
    return BLUEPRINT_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def blueprint(blueprint_text: str) -> dict:
    return yaml.load(blueprint_text, Loader=BlueprintLoader)


def flatten_inputs(input_tree: dict) -> dict:
    flattened: dict = {}
    for key, value in input_tree.items():
        if isinstance(value, dict) and "input" in value:
            flattened.update(value["input"])
        else:
            flattened[key] = value
    return flattened


def walk(value):
    yield value
    if isinstance(value, dict):
        for key, item in value.items():
            yield from walk(key)
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)


def find_variable_block(value, name: str) -> dict:
    for item in walk(value):
        if isinstance(item, dict) and name in item.get("variables", {}):
            return item["variables"]
    raise KeyError(name)


def find_variable_template(value, name: str) -> str:
    return find_variable_block(value, name)[name]


def find_top_action(blueprint: dict, alias: str) -> dict:
    return next(action for action in blueprint["actions"] if action.get("alias") == alias)


def find_variables_for_event(value, event: str) -> dict:
    for item in walk(value):
        if isinstance(item, dict) and item.get("variables", {}).get("diagnostic_event") == event:
            return item["variables"]
    raise KeyError(event)


def trigger_sequence(blueprint: dict, trigger: str) -> list:
    branches = next(step["choose"] for step in blueprint["actions"] if "choose" in step)
    return next(
        branch["sequence"] for branch in branches
        if any(c.get("id") == trigger for c in branch["conditions"])
    )


def render_native(template: str, context: dict | None = None, chooser=None):
    context = context or {}
    environment = ImmutableSandboxedEnvironment(undefined=StrictUndefined)
    environment.filters["regex_search"] = lambda value, pattern: bool(
        re.search(pattern, str(value))
    )
    environment.tests["is_state"] = lambda entity, state: context["states"](entity) == state
    if chooser is not None:
        environment.filters["random"] = chooser
    # Home Assistant strips whitespace before parsing lists, mappings and scalars.
    rendered = environment.from_string(template).render(context).strip()
    try:
        value = literal_eval(rendered)
    except (ValueError, SyntaxError):
        return rendered
    return rendered if isinstance(value, str) else value


def render_variables(variables: dict, context: dict, *, inputs=None, chooser=None) -> None:
    """Apply each assignment in YAML order, like ScriptVariables.async_simple_render."""
    for name, value in variables.items():
        if isinstance(value, InputRef):
            value = inputs[value]
        elif isinstance(value, str) and ("{{" in value or "{%" in value):
            value = render_native(value, context, chooser)
        context[name] = value


class CalendarStates(dict):
    """Allow both states(entity) and states[entity].last_reported in templates."""

    def __call__(self, entity):
        return self.get(entity, {}).get("state", "unknown")


def lesson(minutes=30, *, base=CHECK_TIME, **fields) -> dict:
    start = base + timedelta(minutes=minutes)
    return {
        "start": start.isoformat(),
        "end": (start + timedelta(minutes=50)).isoformat(),
        "summary": "Lesson",
        **fields,
    }


def render_calendar_query(
    blueprint: dict,
    agenda: dict | None,
    *,
    trigger="heartbeat",
    chooser=None,
    moment=CHECK_TIME,
    **overrides,
) -> dict:
    """Render the Blueprint inputs and query variables with a simulated service response."""
    calendars = agenda or {}
    inputs = {
        name: spec["default"]
        for name, spec in flatten_inputs(blueprint["blueprint"]["input"]).items()
        if "default" in spec
    }
    inputs.update(
        learners=[{"calendar_entity": entity} for entity in calendars],
        media_players=["media_player.test"],
        tts_entity="tts.example",
    )
    inputs.update(overrides)
    context = {
        "trigger": {"id": trigger},
        "now": lambda: moment,
        "as_timestamp": datetime.timestamp,
        "as_datetime": lambda value: (
            datetime.fromisoformat(value) if isinstance(value, str)
            else datetime.fromtimestamp(value, timezone.utc)
        ),
        "as_local": lambda value: value.astimezone(moment.tzinfo),
        "timedelta": timedelta,
        "state_attr": lambda entity, attr: calendars.get(entity, {}).get(attr),
    }
    render_variables(blueprint["variables"], context, inputs=inputs)
    context["states"] = CalendarStates({
        entity: {"state": calendars.get(entity, {}).get("state", "off"), "last_reported": moment}
        for entity in context["calendar_entities"]
    })
    sequence = trigger_sequence(blueprint, trigger)
    render_variables(find_variable_block(sequence, "available_calendars"), context)
    query = next(step for step in sequence if step.get("action") == "calendar.get_events")
    if agenda is not None:
        context[query["response_variable"]] = agenda
    result = "morning_event_count" if trigger == "morning_summary" else "cached_events"
    render_variables(find_variable_block(sequence, result), context, chooser=chooser)
    return context


def render_global_phrase_variables(blueprint: dict, **inputs) -> dict:
    variables = blueprint["variables"]
    context = dict(inputs)
    for name in (
        "morning_phrase_map",
        "selected_morning_styles",
        "pre_class_phrase_map",
        "selected_pre_class_styles",
    ):
        context[name] = render_native(variables[name], context)
    return context


def render_actual_morning_message(
    blueprint: dict,
    selected_styles,
    events: list[dict],
    *,
    chooser=None,
) -> str:
    context = render_calendar_query(
        blueprint,
        {"calendar.test": {"events": events}},
        trigger="morning_summary",
        learners=[{"calendar_entity": "calendar.test", "spoken_name": "Grace"}],
        morning_intro_styles=selected_styles,
        chooser=chooser,
    )
    return context["morning_message"]


def render_actual_reminder_message(
    blueprint: dict,
    selected_styles,
    candidates: list[dict],
    chooser=None,
) -> str:
    context = render_global_phrase_variables(
        blueprint,
        morning_intro_styles_input=["morning_standard"],
        pre_class_message_styles_input=selected_styles,
    )
    context["confirmed_candidates"] = candidates
    rendered = render_native(
        find_variable_template(blueprint["actions"], "reminder_message"),
        context,
        chooser,
    )
    return str(rendered or "").strip()


WEEKDAYS = [
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
]


def test_yaml_loads_and_metadata_is_correct(blueprint: dict) -> None:
    metadata = blueprint["blueprint"]
    assert metadata["name"] == f"AmazingTalker 多學員課程語音提醒 · v{VERSION}"
    assert metadata["domain"] == "automation"
    assert metadata["author"] == "weihaochiu"
    assert metadata["source_url"] == SOURCE_URL
    assert metadata["homeassistant"]["min_version"] == "2026.1.0"


def test_version_is_consistent_across_release_surfaces(blueprint: dict) -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", VERSION)
    displayed = f"v{VERSION}"
    metadata = blueprint["blueprint"]
    assert metadata["name"].endswith(f" · {displayed}")
    assert metadata["description"].startswith(f"版本：{displayed}。")
    marker = f"目前 Blueprint：{displayed}"
    first_section = next(iter(metadata["input"].values()))
    assert first_section["description"].startswith(f"{marker}。")
    warning = find_top_action(blueprint, "舊 scalar 排程每日遷移警告")
    assert any(f"Voice Reminder {displayed} " in step.get("data", {}).get("message", "") for step in warning["then"])

    for filename, label in [
        ("README.md", "Current Blueprint version: "),
        ("README.zh-TW.md", "目前 Blueprint 版本："),
    ]:
        readme = (ROOT / filename).read_text(encoding="utf-8")
        assert f"**{label}{displayed}**" in readme
        assert f"{label}`{displayed}`" in readme
        assert f"`{metadata['name']}`" in readme
        assert f"`{marker}`" in readme

    manual = (ROOT / "docs/MANUAL_TEST_CHECKLIST.zh-TW.md").read_text(encoding="utf-8")
    assert metadata["name"] in manual and marker in manual
    guide = (ROOT / "docs/DIAGNOSTIC_LOGGING.md").read_text(encoding="utf-8")
    assert f"Blueprint {displayed}。" in guide
    example = next(line for line in guide.splitlines() if line.startswith('{"timestamp"'))
    assert json.loads(example)["version"] == displayed
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    latest = next(line for line in changelog.splitlines() if line.startswith("## "))
    assert latest.startswith(f"## {displayed} - ")

    # A release tag build must identify the same version as the checked-out files.
    ref = os.environ.get("GITHUB_REF", "")
    if ref.startswith("refs/tags/v"):
        assert ref == f"refs/tags/{displayed}"


def test_all_input_references_are_declared_and_used(blueprint: dict) -> None:
    inputs = flatten_inputs(blueprint["blueprint"]["input"])
    references = {str(value) for value in walk(blueprint) if isinstance(value, InputRef)}
    assert references == set(inputs)


def test_required_and_optional_input_defaults(blueprint: dict) -> None:
    inputs = flatten_inputs(blueprint["blueprint"]["input"])
    required = {"learners", "media_players", "tts_entity"}
    assert required <= set(inputs)
    for key, definition in inputs.items():
        if key not in required:
            assert "default" in definition, f"optional input {key} needs a default"


def test_v041_inputs_remain_compatible_and_diagnostics_are_additive(blueprint: dict) -> None:
    inputs = flatten_inputs(blueprint["blueprint"]["input"])
    v041_inputs = {
        "learners",
        "media_players",
        "tts_entity",
        "tts_language",
        "announcement_volume",
        "restore_original_volume",
        "attempt_media_resume",
        "enable_scheduled_update",
        "update_frequency",
        "enable_morning_summary",
        "morning_summary_time",
        "morning_intro_styles",
        "enable_pre_class_reminders",
        "pre_class_message_styles",
        "reminder_offsets",
        "enable_pre_class_refresh",
        "pre_class_refresh_minutes",
        "verify_before_each_reminder",
    }
    diagnostic_inputs = {
        "enable_diagnostic_logging",
        "diagnostic_log_level",
        "diagnostic_log_retention_days",
        "diagnostic_privacy_mode",
    }
    assert set(inputs) == v041_inputs | diagnostic_inputs
    assert all("default" in inputs[key] for key in diagnostic_inputs)


def test_diagnostic_input_defaults_and_selectors(blueprint: dict) -> None:
    input_tree = blueprint["blueprint"]["input"]
    section = input_tree["diagnostic_logging_section"]
    assert section["name"] == "診斷紀錄與除錯"
    assert section["icon"] == "mdi:file-document-alert"
    assert section["collapsed"] is True

    inputs = flatten_inputs(input_tree)
    assert inputs["enable_diagnostic_logging"]["default"] is False
    assert inputs["diagnostic_log_level"]["default"] == "normal"
    assert inputs["diagnostic_privacy_mode"]["default"] == "safe"
    retention = inputs["diagnostic_log_retention_days"]
    assert retention["default"] == 7
    assert retention["selector"]["number"] == {
        "min": 1,
        "max": 30,
        "step": 1,
        "mode": "box",
    }
    assert [
        option["value"]
        for option in inputs["diagnostic_log_level"]["selector"]["select"]["options"]
    ] == ["normal", "debug"]
    assert [
        option["value"]
        for option in inputs["diagnostic_privacy_mode"]["selector"]["select"]["options"]
    ] == ["safe", "detailed"]


def test_diagnostic_event_codes_and_schema_are_fixed(blueprint: dict) -> None:
    expected = [
        "AUTOMATION_START",
        "SCHEDULED_REFRESH_START",
        "SCHEDULED_REFRESH_RESULT",
        "MORNING_QUERY_START",
        "MORNING_QUERY_RESULT",
        "MORNING_SUMMARY_CREATED",
        "MORNING_SUMMARY_SKIPPED",
        "HEARTBEAT_ACTIONABLE",
        "CALENDAR_QUERY_START",
        "CALENDAR_QUERY_RESULT",
        "REFRESH_REQUIRED",
        "CALENDAR_REFRESH_START",
        "CALENDAR_REFRESH_RESULT",
        "REMINDER_CANDIDATE",
        "REMINDER_VERIFY_START",
        "REMINDER_VERIFY_RESULT",
        "REMINDER_CONFIRMED",
        "REMINDER_SKIPPED",
        "TTS_PREPARE",
        "PLAYER_VOLUME_SET",
        "PLAYER_PLAY_START",
        "PLAYER_PLAY_RESULT",
        "PLAYER_VOLUME_RESTORE",
        "PLAYER_VOLUME_RESTORE_RESULT",
        "AUTOMATION_COMPLETE",
        "WARNING",
        "ERROR",
    ]
    assert blueprint["variables"]["diagnostic_event_codes"] == expected

    emitter = blueprint["actions"][0]
    action = emitter["then"][0]
    assert action["action"] == "system_log.write"
    assert action["data"]["logger"] == (
        "blueprints.weihaochiu.amazingtalker_voice_reminder"
    )
    assert action["data"]["level"] == "info"
    message = action["data"]["message"]
    for required in ("timestamp", "version", "run_id", "trigger", "level", "event", "result"):
        assert f"'{required}'" in message
    assert "| to_json" in message
    assert action["continue_on_error"] is True


def test_diagnostic_emitter_renders_one_valid_json_line(blueprint: dict) -> None:
    message = blueprint["actions"][0]["then"][0]["data"]["message"]
    environment = Environment(autoescape=False)
    environment.filters["to_json"] = lambda value: json.dumps(
        value, ensure_ascii=False, separators=(",", ":")
    )
    rendered = environment.from_string(message).render(
        now=lambda: datetime(2026, 8, 21, 18, 30, tzinfo=timezone.utc),
        diagnostic_run_id="20260821T183000000000-heartbeat",
        diagnostic_trigger="heartbeat",
        diagnostic_event_level="normal",
        diagnostic_event="REMINDER_CANDIDATE",
        diagnostic_result="candidate",
        diagnostic_details={"calendar": "calendar.example", "remaining_minutes": 30},
    )
    assert "\n" not in rendered
    payload = json.loads(rendered)
    assert payload == {
        "timestamp": "2026-08-21T18:30:00+00:00",
        "version": f"v{VERSION}",
        "run_id": "20260821T183000000000-heartbeat",
        "trigger": "heartbeat",
        "level": "normal",
        "event": "REMINDER_CANDIDATE",
        "result": "candidate",
        "calendar": "calendar.example",
        "remaining_minutes": 30,
    }


def test_diagnostic_emitter_respects_disabled_normal_and_debug_levels(
    blueprint: dict,
) -> None:
    condition = blueprint["actions"][0]["if"][0]["value_template"]
    base = {
        "diagnostic_event": "CALENDAR_QUERY_RESULT",
        "diagnostic_event_codes": blueprint["variables"]["diagnostic_event_codes"],
        "diagnostic_emit": True,
    }
    assert render_native(
        condition,
        {
            **base,
            "enable_diagnostic_logging_input": False,
            "diagnostic_event_level": "normal",
            "diagnostic_level": "normal",
        },
    ) is False
    assert render_native(
        condition,
        {
            **base,
            "enable_diagnostic_logging_input": True,
            "diagnostic_event_level": "normal",
            "diagnostic_level": "normal",
        },
    ) is True
    assert render_native(
        condition,
        {
            **base,
            "enable_diagnostic_logging_input": True,
            "diagnostic_event_level": "debug",
            "diagnostic_level": "normal",
        },
    ) is False
    assert render_native(
        condition,
        {
            **base,
            "enable_diagnostic_logging_input": True,
            "diagnostic_event_level": "debug",
            "diagnostic_level": "debug",
        },
    ) is True


def test_diagnostic_run_id_is_safe_and_correlates_one_run(blueprint: dict) -> None:
    rendered = render_native(
        blueprint["variables"]["diagnostic_run_id"],
        {
            "check_time": datetime(2026, 8, 21, 18, 30, tzinfo=timezone.utc).timestamp(),
            "diagnostic_trigger": "heartbeat",
            "as_datetime": lambda value: datetime.fromtimestamp(float(value), timezone.utc),
            "as_local": lambda value: value,
        },
    )
    assert rendered == "20260821T183000000000-heartbeat"
    assert re.fullmatch(r"\d{8}T\d{12}-heartbeat", rendered)
    next_run = render_native(
        blueprint["variables"]["diagnostic_run_id"],
        {
            "check_time": datetime(2026, 8, 21, 18, 31, tzinfo=timezone.utc).timestamp(),
            "diagnostic_trigger": "heartbeat",
            "as_datetime": lambda value: datetime.fromtimestamp(float(value), timezone.utc),
            "as_local": lambda value: value,
        },
    )
    assert next_run != rendered


def test_safe_privacy_omits_learner_and_summary_from_candidate_details(
    blueprint: dict,
) -> None:
    variables = find_variables_for_event(blueprint["actions"], "REMINDER_CANDIDATE")
    candidate = {
        "calendar": "calendar.example",
        "learner": "Private Learner",
        "summary": "Private lesson summary",
        "start_raw": "2026-08-21T19:00:00+08:00",
        "end_raw": "2026-08-21T19:50:00+08:00",
        "remaining": 30,
    }
    safe = render_native(
        variables["diagnostic_details"],
        {"repeat": {"item": candidate}, "diagnostic_privacy": "safe"},
    )
    assert safe == {
        "calendar": "calendar.example",
        "start": candidate["start_raw"],
        "end": candidate["end_raw"],
        "remaining_minutes": 30,
    }
    detailed = render_native(
        variables["diagnostic_details"],
        {
            "repeat": {"item": candidate},
            "diagnostic_privacy": "detailed",
            "diagnostic_sensitive_pattern": blueprint["variables"][
                "diagnostic_sensitive_pattern"
            ],
        },
    )
    assert detailed["learner"] == "Private Learner"
    assert detailed["summary"] == "Private lesson summary"


@pytest.mark.parametrize(
    ("learner", "summary"),
    [
        ("https://private.example/calendar", "Ordinary lesson"),
        ("Ordinary learner", "Authorization: Bearer private-value"),
        ("Ordinary learner", "cookie=session-value"),
        ("Ordinary learner", "password=private-value"),
        ("Ordinary learner", "token=private-value"),
    ],
)
def test_detailed_privacy_redacts_url_and_credential_markers(
    blueprint: dict, learner: str, summary: str
) -> None:
    variables = find_variables_for_event(blueprint["actions"], "REMINDER_CANDIDATE")
    candidate = {
        "calendar": "calendar.example",
        "learner": learner,
        "summary": summary,
        "start_raw": "2026-08-21T19:00:00+08:00",
        "end_raw": "2026-08-21T19:50:00+08:00",
        "remaining": 30,
    }
    detailed = render_native(
        variables["diagnostic_details"],
        {
            "repeat": {"item": candidate},
            "diagnostic_privacy": "detailed",
            "diagnostic_sensitive_pattern": blueprint["variables"][
                "diagnostic_sensitive_pattern"
            ],
        },
    )
    assert detailed["learner"] == (
        "[redacted]" if learner != "Ordinary learner" else learner
    )
    assert detailed["summary"] == (
        "[redacted]" if summary != "Ordinary lesson" else summary
    )


def test_diagnostic_templates_never_serialize_urls_or_credentials(blueprint: dict) -> None:
    diagnostic_templates = []
    for value in walk(blueprint["actions"]):
        if isinstance(value, dict):
            variables = value.get("variables")
            if isinstance(variables, dict) and "diagnostic_details" in variables:
                diagnostic_templates.append(str(variables["diagnostic_details"]))
    diagnostic_templates.append(str(blueprint["actions"][0]["then"][0]["data"]["message"]))
    combined = "\n".join(diagnostic_templates).lower()
    for forbidden in (
        "http://",
        "https://",
        "token=",
        "authorization",
        "cookie",
        "api_key",
        "password",
        "calendar_url",
    ):
        assert forbidden not in combined


@pytest.mark.parametrize(
    ("level", "minutes", "scheduled", "expected"),
    [
        ("normal", [], False, []),
        ("debug", [], False, []),
        ("normal", None, False, ["query"]),
        ("normal", [45], False, []),
        ("debug", [45], False, ["query"]),
        ("normal", [60], False, ["query"]),
        ("normal", [30], False, ["candidates"]),
        ("debug", [30], False, ["query"]),
        ("normal", [60, 30], False, ["query"]),
        ("normal", [60, 30], True, ["schedule"]),
    ],
)
def test_heartbeat_headers_in_assignment_order(
    blueprint: dict, level: str, minutes, scheduled: bool, expected: list[str]
) -> None:
    agenda = None if minutes is None else {"calendar.test": {"events": [lesson(m) for m in minutes]}}
    context = render_calendar_query(
        blueprint, agenda, learners=[{"calendar_entity": "calendar.test"}],
        diagnostic_log_level=level, enable_diagnostic_logging=True,
    )
    actions = blueprint["actions"]
    heartbeat = trigger_sequence(blueprint, "heartbeat")
    query_header, candidate_header = [
        step["variables"] for step in heartbeat
        if step.get("variables", {}).get("diagnostic_event") == "AUTOMATION_START"
    ]
    emitter = actions[0]["if"][0]["value_template"]
    emitted = []

    def check_header(stage: str, variables: dict) -> None:
        render_variables(variables, context)
        if render_native(emitter, context):
            emitted.append(stage)

    if scheduled:
        schedule = find_top_action(blueprint, "符合排程時定期強制更新")
        check_header("schedule", find_variables_for_event(schedule, "AUTOMATION_START"))
    check_header("query", query_header)
    render_variables(find_variables_for_event(heartbeat, "CALENDAR_QUERY_RESULT"), context)
    expect_query_log = minutes is None or (bool(minutes) and level == "debug")
    assert render_native(emitter, context) is expect_query_log

    context.update(refresh_successful_calendars=context["refresh_calendars"], refreshed_agenda=agenda)
    render_variables(find_variable_block(heartbeat, "working_events"), context)
    check_header("candidates", candidate_header)
    assert emitted == expected


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("work", ["empty", "refresh", "playback"])
def test_default_schedule_minute_completes_each_active_heartbeat_once(
    blueprint: dict, enabled: bool, work: str
) -> None:
    moment = CHECK_TIME.replace(hour=7, minute=0)
    events = [] if work == "empty" else [lesson(60 if work == "refresh" else 30, base=moment)]
    agenda = {"calendar.test": {"events": events}}
    context = render_calendar_query(
        blueprint, agenda, moment=moment, enable_scheduled_update=enabled,
        enable_diagnostic_logging=True, verify_before_each_reminder=False,
    )
    assert context["scheduled_update_due"] is True
    schedule = find_top_action(blueprint, "符合排程時定期強制更新")
    heartbeat = trigger_sequence(blueprint, "heartbeat")
    emitter = blueprint["actions"][0]["if"][0]["value_template"]
    emitted = []

    def record(variables: dict) -> None:
        render_variables(variables, context)
        if render_native(emitter, context):
            emitted.append(context["diagnostic_event"])

    if all(render_native(c["value_template"], context) for c in schedule["if"] if c["condition"] == "template"):
        record(find_variables_for_event(schedule, "AUTOMATION_START"))

    # Run the heartbeat's top-level assignments in order. The no-playback
    # condition ends this branch, then the outer sequence resumes.
    context.update(refresh_successful_calendars=[], refreshed_agenda={})
    for step in heartbeat:
        if step.get("condition") == "template" and not render_native(step["value_template"], context):
            break
        variables = step.get("variables", {})
        if variables.get("diagnostic_event") in {"AUTOMATION_START", "AUTOMATION_COMPLETE"}:
            record(variables)
        elif {"working_events", "confirmed_candidates", "diagnostic_flow_started"} & variables.keys():
            render_variables(variables, context)
    for step in blueprint["actions"]:
        if step.get("variables", {}).get("diagnostic_event") == "AUTOMATION_COMPLETE":
            record(step["variables"])
    assert bool(context["reminder_message"]) is (work == "playback")
    assert emitted == (["AUTOMATION_START", "AUTOMATION_COMPLETE"] if enabled or events else [])


def test_all_system_log_actions_use_one_logger_and_nonblocking_warnings(
    blueprint: dict,
) -> None:
    system_log_actions = [
        value
        for value in walk(blueprint["actions"])
        if isinstance(value, dict) and value.get("action") == "system_log.write"
    ]
    assert len(system_log_actions) >= 5
    for action in system_log_actions:
        assert action["data"]["logger"] == (
            "blueprints.weihaochiu.amazingtalker_voice_reminder"
        )
        assert action["continue_on_error"] is True
        if action["data"]["level"] in {"warning", "error"}:
            assert "[run_id={{ diagnostic_run_id }}]" in action["data"]["message"]


def test_repeatable_learner_object_schema(blueprint: dict) -> None:
    inputs = flatten_inputs(blueprint["blueprint"]["input"])
    selector = inputs["learners"]["selector"]["object"]
    assert selector["multiple"] is True
    assert selector["fields"]["calendar_entity"]["required"] is True
    entity = selector["fields"]["calendar_entity"]["selector"]["entity"]
    assert entity["filter"] == [{"domain": "calendar"}]
    assert selector["fields"]["spoken_name"].get("required", False) is False


def test_player_and_tts_selector_schema(blueprint: dict) -> None:
    inputs = flatten_inputs(blueprint["blueprint"]["input"])
    players = inputs["media_players"]["selector"]["entity"]
    assert players["multiple"] is True
    assert players["filter"] == [{"domain": "media_player"}]
    tts = inputs["tts_entity"]["selector"]["entity"]
    assert tts["filter"] == [{"domain": "tts"}]


def test_choose_schedule_selector_schema_and_conditional_fields(blueprint: dict) -> None:
    inputs = flatten_inputs(blueprint["blueprint"]["input"])
    schedule = inputs["update_frequency"]
    choose = schedule["selector"]["choose"]
    assert set(choose) == {"choices"}
    choices = choose["choices"]
    assert set(choices) == {"每天", "每週", "每月"}

    daily = choices["每天"]["selector"]["object"]["fields"]
    weekly = choices["每週"]["selector"]["object"]["fields"]
    monthly = choices["每月"]["selector"]["object"]["fields"]
    assert set(daily) == {"update_time"}
    assert set(weekly) == {"update_time", "update_weekdays"}
    assert set(monthly) == {"update_time", "update_month_days"}
    assert daily["update_time"]["required"] is True
    assert weekly["update_time"]["required"] is True
    assert monthly["update_time"]["required"] is True

    weekday_select = weekly["update_weekdays"]["selector"]["select"]
    assert weekly["update_weekdays"]["required"] is True
    assert weekday_select["multiple"] is True
    assert weekday_select["custom_value"] is False
    assert [option["value"] for option in weekday_select["options"]] == WEEKDAYS
    assert [option["label"] for option in weekday_select["options"]] == [
        "星期一",
        "星期二",
        "星期三",
        "星期四",
        "星期五",
        "星期六",
        "星期日",
    ]

    month_day_select = monthly["update_month_days"]["selector"]["select"]
    assert monthly["update_month_days"]["required"] is True
    assert month_day_select["multiple"] is True
    assert month_day_select["custom_value"] is False
    assert [option["value"] for option in month_day_select["options"]] == [
        str(day) for day in range(1, 32)
    ]
    assert schedule["default"] == {
        "active_choice": "每天",
        "每天": {"update_time": "07:00:00"},
        "每週": {"update_time": "07:00:00", "update_weekdays": ["monday"]},
        "每月": {"update_time": "07:00:00", "update_month_days": ["1"]},
    }


def test_phrase_selector_schemas_defaults_ids_and_full_labels(blueprint: dict) -> None:
    inputs = flatten_inputs(blueprint["blueprint"]["input"])
    cases = (
        (
            "morning_intro_styles",
            "morning_standard",
            MORNING_STYLE_IDS,
            MORNING_UI_LABELS,
        ),
        (
            "pre_class_message_styles",
            "preclass_standard",
            PRECLASS_STYLE_IDS,
            PRECLASS_UI_LABELS,
        ),
    )
    for input_id, default_id, expected_ids, expected_labels in cases:
        definition = inputs[input_id]
        selector = definition["selector"]["select"]
        assert selector["multiple"] is True
        assert selector["custom_value"] is False
        assert selector["mode"] == "list"
        assert definition["default"] == [default_id]
        assert [option["value"] for option in selector["options"]] == expected_ids
        assert [option["label"] for option in selector["options"]] == expected_labels


def test_v040_saved_phrase_machine_ids_remain_compatible(blueprint: dict) -> None:
    context = render_global_phrase_variables(
        blueprint,
        morning_intro_styles_input=["morning_standard", "morning_new_day"],
        pre_class_message_styles_input=["preclass_standard", "preclass_short"],
    )
    assert context["selected_morning_styles"] == [
        "morning_standard",
        "morning_new_day",
    ]
    assert context["selected_pre_class_styles"] == [
        "preclass_standard",
        "preclass_short",
    ]


def test_phrase_maps_are_centralized_and_exact(blueprint: dict) -> None:
    context = render_global_phrase_variables(
        blueprint,
        morning_intro_styles_input=["morning_standard"],
        pre_class_message_styles_input=["preclass_standard"],
    )
    assert context["morning_phrase_map"] == MORNING_PHRASES
    assert context["pre_class_phrase_map"] == PRECLASS_PHRASES


def test_legacy_schedule_section_inputs_and_runtime_are_absent(
    blueprint: dict, blueprint_text: str
) -> None:
    input_tree = blueprint["blueprint"]["input"]
    assert "legacy_scheduled_update_section" not in input_tree
    assert list(input_tree).index("morning_section") == (
        list(input_tree).index("scheduled_update_section") + 1
    )
    inputs = flatten_inputs(input_tree)
    assert {
        "update_time",
        "update_weekday",
        "update_month_day",
    }.isdisjoint(inputs)
    assert "legacy_update_" not in blueprint_text
    assert "!input update_time" not in blueprint_text
    assert "!input update_weekday" not in blueprint_text
    assert "!input update_month_day" not in blueprint_text


def test_modern_automation_syntax_and_heartbeat(blueprint: dict, blueprint_text: str) -> None:
    assert "triggers" in blueprint and "actions" in blueprint
    assert "platform:" not in blueprint_text
    assert "service:" not in blueprint_text
    heartbeat = next(item for item in blueprint["triggers"] if item["id"] == "heartbeat")
    assert heartbeat == {"trigger": "time_pattern", "minutes": "/1", "id": "heartbeat"}
    assert {item["id"] for item in blueprint["triggers"]} == {"heartbeat", "morning_summary"}
    assert "id: scheduled_update" not in blueprint_text
    assert blueprint["mode"] == "parallel"
    assert blueprint["max"] == 10


def test_scheduled_refresh_is_independent_from_reminder_heartbeat(
    blueprint: dict, blueprint_text: str
) -> None:
    scheduled_if = find_top_action(blueprint, "符合排程時定期強制更新")
    legacy_warning_if = find_top_action(blueprint, "舊 scalar 排程每日遷移警告")
    reminder_choose = next(action for action in blueprint["actions"] if "choose" in action)
    assert "if" in scheduled_if and "then" in scheduled_if
    assert "if" in legacy_warning_if and "then" in legacy_warning_if
    assert "choose" in reminder_choose
    assert "本分鐘一次強制更新所有選取的行事曆" in blueprint_text
    assert "每分鐘 heartbeat 課前流程" in blueprint_text
    assert blueprint_text.index("本分鐘一次強制更新所有選取的行事曆") < blueprint_text.index(
        "每分鐘 heartbeat 課前流程"
    )


def test_templates_are_jinja_syntax_valid(blueprint: dict) -> None:
    environment = Environment(autoescape=False)
    environment.filters["urlencode"] = quote_plus
    for value in walk(blueprint):
        if isinstance(value, str) and ("{{" in value or "{%" in value or "{#" in value):
            environment.parse(value)


def test_cross_action_values_use_serializable_primitives(blueprint_text: str) -> None:
    assert 'check_time: "{{ as_timestamp(now()) }}"' in blueprint_text
    assert "'before': as_timestamp(states[entity].last_reported)" in blueprint_text
    cached_section = blueprint_text.split("cached_events: >-", 1)[1].split(
        "refresh_calendars: >-", 1
    )[0]
    assert "'start': start" not in cached_section
    assert "max(default=" not in blueprint_text


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([{"minutes_before": 30}], [30]),
        ([{"minutes_before": 30}, {"minutes_before": 10}], [30, 10]),
        ([{"minutes_before": 60}, {"minutes_before": 30}, {"minutes_before": 10}], [60, 30, 10]),
        ([{"minutes_before": 10}, {"minutes_before": 0}, {"minutes_before": -2}, {"minutes_before": 10}], [10]),
        ([{"minutes_before": "bad"}, {}, None], []),
    ],
)
def test_reminder_offset_normalization(blueprint: dict, values, expected) -> None:
    template = blueprint["variables"]["normalized_offsets"]
    assert render_native(template, {"reminder_offsets_input": values}) == expected


def choose_schedule(choice: str, **values) -> dict:
    return {"active_choice": choice, choice: values}


def render_blueprint_schedule(
    blueprint: dict, schedule, moment: datetime, *, enabled=True
) -> tuple[dict, bool]:
    context = {
        "as_datetime": lambda value: datetime.fromtimestamp(value, timezone.utc),
        "as_local": lambda value: value,
        "timedelta": timedelta,
        "update_frequency_input": schedule,
        "enable_scheduled_update_input": enabled,
        "check_time": moment.replace(tzinfo=timezone.utc).timestamp(),
    }
    variables = {
        name: value for name, value in blueprint["variables"].items()
        if name.startswith("schedule_") or name == "scheduled_update_due"
    }
    render_variables(variables, context)
    scheduled = find_top_action(blueprint, "符合排程時定期強制更新")
    checks = [
        render_native(condition["value_template"], context)
        for condition in scheduled["if"] if condition["condition"] == "template"
    ]
    assert checks and all(isinstance(check, bool) for check in checks)
    return context, all(checks)


def scheduled_update_due(blueprint: dict, moment: datetime, schedule) -> bool:
    return render_blueprint_schedule(blueprint, schedule, moment)[1]


def test_actual_blueprint_schedule_templates_normalize_and_render(blueprint: dict) -> None:
    weekly = choose_schedule(
        "每週",
        update_time="07:00:00",
        update_weekdays=["monday", "wednesday", "friday"],
    )
    context, due = render_blueprint_schedule(
        blueprint, weekly, datetime(2026, 8, 19, 7, 0)
    )
    assert context["schedule_mode"] == "weekly"
    assert context["schedule_time"] == "07:00:00"
    assert context["schedule_weekdays"] == ["monday", "wednesday", "friday"]
    assert due

    monthly = choose_schedule(
        "每月", update_time="07:00:00", update_month_days=["28", "29", "30", "31"]
    )
    context, due = render_blueprint_schedule(
        blueprint, monthly, datetime(2026, 2, 28, 7, 0)
    )
    assert context["schedule_month_days"] == [28, 29, 30, 31]
    assert due

    empty = choose_schedule("每月", update_time="07:00:00", update_month_days=[])
    context, due = render_blueprint_schedule(
        blueprint, empty, datetime(2026, 8, 1, 7, 0)
    )
    assert context["schedule_month_days"] == []
    assert not due


def test_daily_schedule_matches_exact_minute_once(blueprint: dict) -> None:
    schedule = choose_schedule("每天", update_time="07:00:00")
    assert scheduled_update_due(blueprint, datetime(2026, 8, 17, 7, 0, 0), schedule)
    assert scheduled_update_due(blueprint, datetime(2026, 8, 17, 7, 0, 59), schedule)
    assert not scheduled_update_due(blueprint, datetime(2026, 8, 17, 7, 1), schedule)


def test_weekly_single_and_multiple_schedule(blueprint: dict) -> None:
    single = choose_schedule(
        "每週", update_time="07:00:00", update_weekdays=["monday"]
    )
    assert scheduled_update_due(blueprint, datetime(2026, 8, 17, 7, 0), single)
    assert not scheduled_update_due(blueprint, datetime(2026, 8, 18, 7, 0), single)

    multiple = choose_schedule(
        "每週",
        update_time="07:00:00",
        update_weekdays=["monday", "wednesday", "friday"],
    )
    expected = [True, False, True, False, True]
    actual = [
        scheduled_update_due(blueprint, datetime(2026, 8, 17 + offset, 7, 0), multiple)
        for offset in range(5)
    ]
    assert actual == expected


def test_weekly_all_days_and_empty_selection(blueprint: dict) -> None:
    all_days = choose_schedule(
        "每週", update_time="07:00:00", update_weekdays=WEEKDAYS
    )
    assert all(
        scheduled_update_due(blueprint, datetime(2026, 8, 17 + offset, 7, 0), all_days)
        for offset in range(7)
    )
    empty = choose_schedule("每週", update_time="07:00:00", update_weekdays=[])
    assert not scheduled_update_due(blueprint, datetime(2026, 8, 17, 7, 0), empty)


def test_monthly_single_and_multiple_schedule(blueprint: dict) -> None:
    single = choose_schedule(
        "每月", update_time="07:00:00", update_month_days=["1"]
    )
    assert scheduled_update_due(blueprint, datetime(2026, 8, 1, 7, 0), single)
    assert not scheduled_update_due(blueprint, datetime(2026, 8, 2, 7, 0), single)

    multiple = choose_schedule(
        "每月", update_time="07:00:00", update_month_days=["1", "15", "30"]
    )
    assert all(
        scheduled_update_due(blueprint, datetime(2026, 8, day, 7, 0), multiple)
        for day in (1, 15, 30)
    )
    assert not scheduled_update_due(blueprint, datetime(2026, 8, 29, 7, 0), multiple)


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (datetime(2026, 1, 31, 7, 0), True),
        (datetime(2026, 2, 28, 7, 0), True),
        (datetime(2024, 2, 29, 7, 0), True),
        (datetime(2026, 4, 30, 7, 0), True),
        (datetime(2026, 8, 30, 7, 0), False),
    ],
)
def test_monthly_last_day_fallback(blueprint: dict, moment, expected) -> None:
    schedule = choose_schedule(
        "每月", update_time="07:00:00", update_month_days=["31"]
    )
    assert scheduled_update_due(blueprint, moment, schedule) is expected


def test_multiple_month_end_fallback_is_unique_and_runs_once(blueprint: dict) -> None:
    for days, expected in [
        (["1", "15", "30", "31"], [1, 15, 28]),
        (["28", "29", "30", "31"], [28]),
    ]:
        schedule = choose_schedule("每月", update_time="07:00:00", update_month_days=days)
        assert [
            day for day in range(1, 29)
            if scheduled_update_due(blueprint, datetime(2026, 2, day, 7, 0), schedule)
        ] == expected


def test_monthly_empty_selection_and_invalid_types_fail_safe(blueprint: dict) -> None:
    for days in ([], [None, "bad", 0, 32]):
        schedule = choose_schedule("每月", update_time="07:00:00", update_month_days=days)
        context, due = render_blueprint_schedule(blueprint, schedule, datetime(2026, 8, 1, 7, 0))
        assert context["schedule_month_days"] == []
        assert not due


def test_disabled_schedule_skips_the_scheduled_update(blueprint: dict) -> None:
    schedule = choose_schedule("每天", update_time="07:00:00")
    context, due = render_blueprint_schedule(
        blueprint, schedule, datetime(2026, 8, 17, 7, 0), enabled=False
    )
    assert context["scheduled_update_due"] and not due


@pytest.mark.parametrize(
    "schedule",
    [
        "weekly",
        "daily",
        "monthly",
        None,
        [],
        {"active_choice": "未知", "未知": {"update_time": "07:00:00"}},
        {"active_choice": "每週", "每週": "malformed"},
        {"active_choice": "每月", "每月": None},
    ],
)
def test_actual_blueprint_schedule_templates_fail_safe(
    blueprint: dict, schedule
) -> None:
    context, due = render_blueprint_schedule(
        blueprint, schedule, datetime(2026, 8, 17, 7, 0)
    )
    assert context["schedule_mode"] == "" or context["schedule_time"] == ""
    assert not due


@pytest.mark.parametrize("schedule", ["daily", "weekly", "monthly"])
def test_legacy_scalar_schedule_detection_is_exact(
    blueprint: dict, schedule
) -> None:
    detected = render_native(
        blueprint["variables"]["legacy_schedule_detected"],
        {"update_frequency_input": schedule},
    )
    assert detected is True


@pytest.mark.parametrize(
    "schedule",
    [
        choose_schedule("每天", update_time="07:00:00"),
        None,
        [],
        "garbage",
        {"active_choice": "每週", "每週": "malformed"},
    ],
)
def test_nonlegacy_schedule_values_do_not_raise_migration_warning(
    blueprint: dict, schedule
) -> None:
    detected = render_native(
        blueprint["variables"]["legacy_schedule_detected"],
        {"update_frequency_input": schedule},
    )
    assert detected is False


def test_legacy_warning_is_rate_limited_and_nonblocking(
    blueprint: dict, blueprint_text: str
) -> None:
    warning_if = find_top_action(blueprint, "舊 scalar 排程每日遷移警告")
    conditions = warning_if["if"]
    assert conditions[0] == {"condition": "trigger", "id": "heartbeat"}
    assert "enable_scheduled_update_input" in conditions[1]["value_template"]
    assert "legacy_schedule_detected" in conditions[2]["value_template"]
    assert "strftime('%H:%M') == '00:00'" in conditions[3]["value_template"]
    warning_action = next(item for item in warning_if["then"] if "action" in item)
    assert warning_action["action"] == "system_log.write"
    assert warning_action["data"]["level"] == "warning"
    assert warning_action["data"]["logger"] == (
        "blueprints.weihaochiu.amazingtalker_voice_reminder"
    )
    assert warning_action["continue_on_error"] is True
    assert any(action.get("choose") for action in blueprint["actions"])
    assert blueprint_text.count("legacy scheduled-refresh") == 1
    midnight_template = conditions[3]["value_template"]
    base_context = {
        "as_datetime": lambda value: datetime.fromtimestamp(
            float(value), timezone.utc
        ),
        "as_local": lambda value: value,
    }
    at_midnight = {
        **base_context,
        "check_time": datetime(2026, 8, 21, tzinfo=timezone.utc).timestamp(),
    }
    after_midnight = {
        **base_context,
        "check_time": datetime(2026, 8, 21, 0, 1, tzinfo=timezone.utc).timestamp(),
    }
    assert render_native(midnight_template, at_midnight) is True
    assert render_native(midnight_template, after_midnight) is False


@pytest.mark.parametrize(
    ("hour", "minute", "expected"),
    [
        (0, 0, "凌晨12點"),
        (8, 0, "早上8點"),
        (12, 0, "中午12點"),
        (13, 30, "下午1點30分"),
        (20, 0, "晚上8點"),
        (21, 30, "晚上9點30分"),
    ],
)
def test_natural_traditional_chinese_time(blueprint: dict, hour, minute, expected) -> None:
    start = datetime(2026, 8, 18, hour, minute, tzinfo=timezone(timedelta(hours=8)))
    message = render_actual_morning_message(blueprint, ["morning_standard"], [{"start": start.isoformat()}])
    assert message.endswith(f"的課程時間是{expected}。")


@pytest.mark.parametrize(
    ("input_value", "morning_expected", "preclass_expected"),
    [
        ([], ["morning_standard"], ["preclass_standard"]),
        (["unknown"], ["morning_standard"], ["preclass_standard"]),
        ([None], ["morning_standard"], ["preclass_standard"]),
    ],
)
def test_invalid_or_empty_phrase_styles_fall_back_to_standard(
    blueprint: dict, input_value, morning_expected, preclass_expected
) -> None:
    context = render_global_phrase_variables(
        blueprint,
        morning_intro_styles_input=input_value,
        pre_class_message_styles_input=input_value,
    )
    assert context["selected_morning_styles"] == morning_expected
    assert context["selected_pre_class_styles"] == preclass_expected


def test_phrase_style_normalization_filters_unknown_ids_and_duplicates(
    blueprint: dict,
) -> None:
    context = render_global_phrase_variables(
        blueprint,
        morning_intro_styles_input=[
            "bad",
            "morning_brief",
            "morning_brief",
            "morning_schedule",
        ],
        pre_class_message_styles_input=[
            "bad",
            "preclass_short",
            "preclass_short",
            "preclass_material",
        ],
    )
    assert context["selected_morning_styles"] == [
        "morning_brief",
        "morning_schedule",
    ]
    assert context["selected_pre_class_styles"] == [
        "preclass_short",
        "preclass_material",
    ]


@pytest.mark.parametrize(
    ("style", "expected"),
    [
        (
            "preclass_standard",
            "提醒您，Grace 的 AmazingTalker 課程將在30分鐘後開始。",
        ),
        (
            "preclass_material",
            "記得準備教材，再過30分鐘，Grace 的 AmazingTalker 課程就要開始了。",
        ),
        (
            "preclass_coming",
            "課程提醒，Grace 的 AmazingTalker 課程再過30分鐘就要開始了。",
        ),
        (
            "preclass_ready",
            "準備上課囉，Grace 的 AmazingTalker 課程將在30分鐘後開始。",
        ),
        (
            "preclass_short",
            "別忘了，30分鐘後有 Grace 的 AmazingTalker 課程。",
        ),
    ],
)
def test_all_preclass_phrase_outputs(blueprint: dict, style, expected) -> None:
    candidates = [{"identity": "u1", "remaining": 30, "learner": "Grace"}]
    actual = render_actual_reminder_message(
        blueprint, [style], candidates, lambda values: values[0]
    )
    assert actual == expected


def test_single_preclass_selection_is_always_fixed(blueprint: dict) -> None:
    candidates = [{"identity": "u1", "remaining": 30, "learner": "Grace"}]
    results = {
        render_actual_reminder_message(
            blueprint,
            ["preclass_material"],
            candidates,
            lambda values: values[0],
        )
        for _ in range(5)
    }
    assert results == {
        "記得準備教材，再過30分鐘，Grace 的 AmazingTalker 課程就要開始了。"
    }


def test_multiple_preclass_selection_stays_inside_selected_set(
    blueprint: dict,
) -> None:
    selected = ["preclass_standard", "preclass_material", "preclass_short"]
    candidates = [{"identity": "u1", "remaining": 30, "learner": "Grace"}]
    expected = {
        PRECLASS_PHRASES[style].format(names="Grace", minutes=30)
        for style in selected
    }
    results = {
        render_actual_reminder_message(
            blueprint,
            selected,
            candidates,
            lambda values, index=index: values[index],
        )
        for index in range(len(selected))
    }
    assert results == expected


def test_pure_random_allows_consecutive_repeat(
    blueprint: dict, blueprint_text: str
) -> None:
    candidates = [{"identity": "u1", "remaining": 30, "learner": "Grace"}]
    selected = ["preclass_standard", "preclass_short"]
    first = render_actual_reminder_message(
        blueprint, selected, candidates, lambda values: values[0]
    )
    second = render_actual_reminder_message(
        blueprint, selected, candidates, lambda values: values[0]
    )
    assert first == second
    assert "last_phrase" not in blueprint_text
    assert "shuffle" not in blueprint_text
    assert "selected_pre_class_styles | random" in blueprint_text
    assert "selected_morning_styles | random" in blueprint_text


def test_same_preclass_style_is_used_for_every_offset_in_one_playback(
    blueprint: dict,
) -> None:
    calls = []

    def choose_short(values):
        calls.append(list(values))
        return "preclass_short"

    candidates = [
        {"identity": "u1", "remaining": 30, "learner": "Grace"},
        {"identity": "u2", "remaining": 10, "learner": "Amy"},
    ]
    message = render_actual_reminder_message(
        blueprint,
        ["preclass_standard", "preclass_material", "preclass_short"],
        candidates,
        choose_short,
    )
    assert len(calls) == 1
    assert message == (
        "別忘了，30分鐘後有 Grace 的 AmazingTalker 課程。"
        "別忘了，10分鐘後有 Amy 的 AmazingTalker 課程。"
    )


def test_multi_learner_name_formatting_is_shared_across_phrases(blueprint: dict) -> None:
    two = [
        {"identity": "u1", "remaining": 30, "learner": "Grace"},
        {"identity": "u2", "remaining": 30, "learner": "Amy"},
    ]
    three = two + [
        {"identity": "u3", "remaining": 30, "learner": "Kevin"}
    ]
    assert render_actual_reminder_message(blueprint, ["preclass_material"], two) == (
        "記得準備教材，再過30分鐘，Grace 和 Amy 的 AmazingTalker 課程就要開始了。"
    )
    assert render_actual_reminder_message(blueprint, ["preclass_coming"], three) == (
        "課程提醒，Grace、Amy 和 Kevin 的 AmazingTalker 課程再過30分鐘就要開始了。"
    )


@pytest.mark.parametrize(
    ("style", "opening"),
    [
        ("morning_standard", MORNING_PHRASES["morning_standard"]),
        ("morning_schedule", MORNING_PHRASES["morning_schedule"]),
        ("morning_today_courses", MORNING_PHRASES["morning_today_courses"]),
        ("morning_new_day", MORNING_PHRASES["morning_new_day"]),
        ("morning_brief", MORNING_PHRASES["morning_brief"]),
    ],
)
def test_morning_opening_changes_without_changing_course_text(
    blueprint: dict, style, opening
) -> None:
    message = render_actual_morning_message(
        blueprint,
        [style],
        [{"start": "2026-08-21T20:00:00+08:00"}],
    )
    assert message == f"{opening}Grace 的課程時間是晚上8點。"


def test_morning_default_and_invalid_selection_use_standard(
    blueprint: dict,
) -> None:
    event = [{"start": "2026-08-21T20:00:00+08:00"}]
    expected = "早安提醒，今天有 AmazingTalker 課程。Grace 的課程時間是晚上8點。"
    assert render_actual_morning_message(blueprint, ["morning_standard"], event) == expected
    assert render_actual_morning_message(blueprint, [], event) == expected
    assert render_actual_morning_message(blueprint, ["unknown"], event) == expected


def test_morning_multi_selection_randoms_once_per_playback(
    blueprint: dict,
) -> None:
    calls = []

    def choose_schedule(values):
        calls.append(list(values))
        return "morning_schedule"

    selected = ["morning_standard", "morning_schedule", "morning_new_day"]
    events = [
        {"start": "2026-08-21T20:00:00+08:00"},
        {"start": "2026-08-21T21:30:00+08:00"},
    ]
    first = render_actual_morning_message(
        blueprint, selected, events, chooser=choose_schedule
    )
    second = render_actual_morning_message(
        blueprint, selected, events, chooser=choose_schedule
    )
    assert len(calls) == 2
    assert all(call == selected for call in calls)
    assert first == second
    assert first == (
        "早安，今天的 AmazingTalker 課程安排如下。"
        "Grace 的課程時間是晚上8點、晚上9點30分。"
    )


def test_morning_no_course_does_not_create_an_opening_or_reach_playback(
    blueprint: dict,
) -> None:
    calls = []

    def chooser(values):
        calls.append(list(values))
        return values[0]

    assert render_actual_morning_message(blueprint, ["morning_standard"], [], chooser=chooser) == ""
    assert calls == []
    choose_action = next(action for action in blueprint["actions"] if "choose" in action)
    morning_sequence = choose_action["choose"][0]["sequence"]
    no_course_index = next(
        index
        for index, action in enumerate(morning_sequence)
        if action.get("alias") == "沒有課程時不改音量也不播放"
    )
    playback_index = next(
        index
        for index, action in enumerate(morning_sequence)
        if action.get("alias") == "播放早晨摘要"
    )
    assert no_course_index < playback_index


@pytest.fixture
def agenda() -> dict:
    fixture = ROOT / "tests" / "fixtures" / "events.yaml"
    return yaml.safe_load(fixture.read_text(encoding="utf-8"))["calendars"]


def test_duplicate_calendar_uses_first_entry_in_both_queries(blueprint: dict, agenda: dict) -> None:
    first, second = agenda
    learners = [
        {"calendar_entity": f" {first} ", "spoken_name": "A"},
        {"calendar_entity": first, "spoken_name": "A"},
        {"calendar_entity": first, "spoken_name": "Duplicate"},
        {"calendar_entity": second, "spoken_name": " "},
        {"calendar_entity": second, "spoken_name": "Ignored"},
    ]
    morning = render_calendar_query(blueprint, agenda, trigger="morning_summary", learners=learners)
    assert morning["calendar_entities"] == [first, second]
    assert morning["morning_event_count"] == 3
    assert morning["morning_message"] == (
        MORNING_PHRASES["morning_standard"]
        + "A 的課程時間是晚上8點、晚上9點30分。Student Two 的課程時間是晚上8點。"
    )
    heartbeat = render_calendar_query(blueprint, agenda, learners=learners)
    assert [event["learner"] for event in heartbeat["cached_events"]] == ["A", "A", "Student Two"]


def test_no_courses_and_all_day_events_are_ignored(blueprint: dict) -> None:
    agenda = {"calendar.test": {"events": [{"start": "2026-08-18", "end": "2026-08-19"}]}}
    assert render_calendar_query(blueprint, agenda)["cached_events"] == []
    morning = render_calendar_query(blueprint, agenda, trigger="morning_summary")
    assert morning["morning_message"] == ""
    assert morning["morning_event_count"] == 0


def test_offsets_merge_and_duplicate_events_do_not_repeat(blueprint: dict) -> None:
    agenda = {
        "calendar.one": {"events": [lesson(10), lesson(), lesson()]},
        "calendar.two": {"events": [lesson(), lesson()]},
        "calendar.empty": {"events": []},
    }
    context = render_calendar_query(blueprint, agenda, verify_before_each_reminder=False)
    render_variables(find_variable_block(blueprint, "working_events"), context)
    assert len(context["reminder_candidates"]) == 3
    assert context["verify_calendars"] == []
    render_variables(find_variable_block(blueprint, "confirmed_candidates"), context)
    assert context["reminder_message"] == (
        "提醒您，one 和 two 的 AmazingTalker 課程將在30分鐘後開始。"
        "提醒您，one 的 AmazingTalker 課程將在10分鐘後開始。"
    )


@pytest.mark.parametrize(
    ("advanced", "response", "expected"),
    [
        (False, None, ["calendar.b"]),
        (True, None, ["calendar.b"]),
        (True, {}, ["calendar.b"]),
        (True, {"calendar.a": {"events": []}}, ["calendar.b"]),
        (True, {"calendar.a": {"events": [lesson()]}}, ["calendar.a", "calendar.b"]),
    ],
)
def test_refresh_requery_isolates_other_calendars(blueprint: dict, advanced, response, expected) -> None:
    agenda = {
        "calendar.a": {"events": [lesson(60), lesson()]},
        "calendar.b": {"events": [lesson()]},
    }
    context = render_calendar_query(blueprint, agenda)
    assert context["refresh_calendars"] == ["calendar.a"]
    render_variables(find_variable_block(blueprint, "refresh_snapshots"), context)
    if advanced:
        context["states"]["calendar.a"]["last_reported"] += timedelta(seconds=2)
    render_variables(find_variable_block(blueprint, "refresh_successful_calendars"), context)
    requery = next(
        step for step in walk(blueprint["actions"])
        if isinstance(step, dict) and any(
            action.get("response_variable") == "refreshed_agenda" for action in step.get("then", [])
        )
    )
    assert render_native(requery["if"][0]["value_template"], context) is advanced
    if advanced:
        query = requery["then"][0]
        assert render_native(query["target"]["entity_id"], context) == ["calendar.a"]
        if response is not None:
            context[query["response_variable"]] = response
    render_variables(find_variable_block(blueprint, "working_events"), context)
    assert context["verify_calendars"] == expected
    # Simulate a successful final refresh only for the calendars selected by the Blueprint.
    for entity in context["verify_calendars"]:
        context["states"][entity]["last_reported"] += timedelta(seconds=2)
    render_variables(find_variable_block(blueprint, "verified_calendar_entities"), context)
    assert context["verified_calendar_entities"] == expected
    context["verified_agenda"] = {key: agenda[key] for key in context["verified_calendar_entities"]}
    render_variables(find_variable_block(blueprint, "confirmed_candidates"), context)
    assert [event["calendar"] for event in context["confirmed_candidates"]] == expected


@pytest.mark.parametrize("partial", [{}, {"calendar.a": None}, {"calendar.a": {"events": None}}])
def test_partial_refresh_keeps_confirmed_and_untargeted_lessons(blueprint: dict, partial: dict) -> None:
    agenda = {
        "calendar.a": {"events": [lesson(60), lesson()]},
        "calendar.b": {"events": [lesson(60), lesson()]},
        "calendar.c": {"events": [lesson()]},
    }
    context = render_calendar_query(blueprint, agenda, verify_before_each_reminder=False)
    assert context["refresh_calendars"] == ["calendar.a", "calendar.b"]
    context["refresh_successful_calendars"] = context["refresh_calendars"]
    context["refreshed_agenda"] = {**partial, "calendar.b": agenda["calendar.b"]}
    render_variables(find_variable_block(blueprint, "working_events"), context)
    render_variables(find_variable_block(blueprint, "confirmed_candidates"), context)
    assert [item["calendar"] for item in context["confirmed_candidates"]] == ["calendar.b", "calendar.c"]


@pytest.mark.parametrize("stage", ["refresh", "verify"])
@pytest.mark.parametrize(
    ("original", "fresh", "confirmed"),
    [
        (lesson(uid="test"), [], False),
        (lesson(uid="test"), [lesson(40, uid="test")], False),
        (lesson(uid="test"), [lesson(uid="other")], False),
        (lesson(uid="test"), [lesson(uid="test", summary="Renamed")], True),
        (lesson(), [lesson()], True),
        (lesson(), [lesson(summary="Changed")], False),
        (lesson(), [lesson(end=lesson(40)["end"])], False),
        (lesson(), [lesson(40)], False),
    ],
)
def test_cancellation_and_identity_checks(blueprint: dict, stage, original, fresh, confirmed) -> None:
    agenda = {"calendar.test": {"events": [original]}}
    response = {"calendar.test": {"events": fresh}}
    context = render_calendar_query(
        blueprint, agenda, pre_class_refresh_minutes=30,
        enable_pre_class_refresh=stage == "refresh", verify_before_each_reminder=stage == "verify",
    )
    context.update(refresh_successful_calendars=context["refresh_calendars"], refreshed_agenda=response)
    render_variables(find_variable_block(blueprint, "working_events"), context)
    context.update(verified_calendar_entities=context["verify_calendars"], verified_agenda=response)
    render_variables(find_variable_block(blueprint, "confirmed_candidates"), context)
    assert bool(context["confirmed_candidates"]) is confirmed
    assert bool(context["reminder_message"]) is confirmed


def test_uid_api_limitation_is_documented() -> None:
    english = (ROOT / "README.md").read_text(encoding="utf-8")
    chinese = (ROOT / "README.zh-TW.md").read_text(encoding="utf-8")
    assert "calendar.get_events` response currently omits UID" in english
    assert "`calendar.get_events` 目前不回傳 UID" in chinese


def test_teacher_parsing_is_absent_but_summary_identity_is_retained(
    blueprint_text: str,
) -> None:
    for identifier in ("teacher_name", "teacher_parser", "teacher_styles"):
        assert identifier not in blueprint_text
    assert "event.get('summary', '')" in blueprint_text
    assert "original.summary" in blueprint_text


@pytest.mark.parametrize("failure", ["not_advanced", "unavailable", "no_response"])
def test_final_verification_fails_closed(blueprint: dict, failure: str) -> None:
    agenda = {"calendar.test": {"events": [lesson()]}}
    context = render_calendar_query(blueprint, agenda)
    render_variables(find_variable_block(blueprint, "working_events"), context)
    assert context["verify_calendars"] == ["calendar.test"]
    state = context["states"]["calendar.test"]
    if failure != "not_advanced":
        state["last_reported"] += timedelta(seconds=2)
    if failure == "unavailable":
        state["state"] = "unavailable"
    render_variables(find_variable_block(blueprint, "verified_calendar_entities"), context)
    if failure != "no_response":
        context["verified_agenda"] = agenda
    render_variables(find_variable_block(blueprint, "confirmed_candidates"), context)
    assert context["confirmed_candidates"] == []
    assert context["reminder_message"] == ""


@pytest.mark.parametrize("verification", ["unchanged", "missing", "confirmed"])
def test_update_targets_are_unique_per_stage(blueprint: dict, verification: str) -> None:
    agenda = {"calendar.test": {"events": [lesson(), lesson(summary="Second")]}}
    context = render_calendar_query(
        blueprint, agenda, pre_class_refresh_minutes=30,
        update_frequency=choose_schedule("每天", update_time="19:30:00"),
        learners=[{"calendar_entity": "calendar.test"}] * 2,
    )
    schedule = find_top_action(blueprint, "符合排程時定期強制更新")
    update = next(step for step in schedule["then"] if step.get("action") == "homeassistant.update_entity")
    assert context["scheduled_update_due"]
    assert render_native(update["target"]["entity_id"], context) == ["calendar.test"]

    refresh, verify = [
        step["repeat"] for step in trigger_sequence(blueprint, "heartbeat")
        if any(action.get("action") == "homeassistant.update_entity"
               for action in step.get("repeat", {}).get("sequence", []))
    ]

    def update_targets(repeat: dict) -> list[str]:
        targets = []
        for entity in render_native(repeat["for_each"], context):
            iteration = dict(context, repeat={"item": entity})
            for step in repeat["sequence"]:
                if "variables" in step:
                    render_variables(step["variables"], iteration)
                if step.get("action") == "homeassistant.update_entity":
                    targets.append(render_native(step["target"]["entity_id"], iteration))
        return targets

    # Both earlier updates reported new states before the final verification snapshot.
    state = context["states"]["calendar.test"]
    state["last_reported"] += timedelta(seconds=2)
    render_variables(find_variable_block(blueprint, "refresh_snapshots"), context)
    assert update_targets(refresh) == ["calendar.test"]
    state["last_reported"] += timedelta(seconds=2)
    render_variables(find_variable_block(blueprint, "refresh_successful_calendars"), context)
    assert context["refresh_successful_calendars"] == ["calendar.test"]
    context["refreshed_agenda"] = agenda
    render_variables(find_variable_block(blueprint, "working_events"), context)
    assert len(context["reminder_candidates"]) == 2
    assert update_targets(verify) == ["calendar.test"]
    assert context["verify_snapshots"] == [{"calendar": "calendar.test", "before": state["last_reported"].timestamp()}]
    if verification != "unchanged":
        state["last_reported"] += timedelta(seconds=2)
    render_variables(find_variable_block(blueprint, "verified_calendar_entities"), context)
    assert context["verified_calendar_entities"] == ([] if verification == "unchanged" else ["calendar.test"])
    context["verified_agenda"] = {"calendar.test": {"events": []}} if verification == "missing" else agenda
    render_variables(find_variable_block(blueprint, "confirmed_candidates"), context)
    assert len(context["confirmed_candidates"]) == (2 if verification == "confirmed" else 0)
    assert bool(context["reminder_message"]) is (verification == "confirmed")


@pytest.mark.parametrize(
    ("restore_volume", "resume_media"),
    [(False, False), (False, True), (True, False), (True, True)],
)
def test_player_snapshot_playback_and_restore(blueprint: dict, restore_volume: bool, resume_media: bool) -> None:
    states = {
        "media_player.one": "idle",
        "media_player.two": "playing",
        "media_player.offline": "unavailable",
        "media_player.missing_volume": "idle",
        "media_player.at_target": "playing",
    }
    volumes = {"media_player.one": 0.2, "media_player.two": 0.6}
    reported = {**volumes, "media_player.at_target": 0.55}
    context = {
        "media_players_input": list(states),
        "states": states.get,
        "state_attr": lambda player, attr: reported.get(player) if attr == "volume_level" else None,
        "announcement_volume_input": 0.55,
        "restore_original_volume_input": restore_volume,
        "attempt_media_resume_input": resume_media,
        "morning_message": "測試 & 播報",
        "tts_entity_input": "tts.example",
        "tts_language_input": "zh-tw",
    }
    playback = next(
        step["sequence"] for step in walk(blueprint["actions"])
        if isinstance(step, dict) and step.get("alias") == "播放早晨摘要"
    )
    render_variables(find_variable_block(playback, "player_snapshots"), context)
    snapshots = context["player_snapshots"]
    assert [item["entity_id"] for item in snapshots] == [
        "media_player.one", "media_player.two", "media_player.missing_volume", "media_player.at_target",
    ]
    assert [item["volume"] for item in snapshots] == ([0.2, 0.6, None, 0.55] if restore_volume else [None] * 4)
    set_volume = next(step["repeat"] for step in playback if step.get("alias", "").startswith("分別設定"))
    assert render_native(set_volume["for_each"], context) == (snapshots[:-1] if restore_volume else snapshots)

    play = next(
        step for step in walk(playback)
        if isinstance(step, dict) and step.get("action") == "media_player.play_media"
    )
    assert render_native(play["data"]["announce"], context) is resume_media
    url = urlparse(render_native(play["data"]["media_content_id"], context))
    assert (url.scheme, url.netloc, url.path) == ("media-source", "tts", "/tts.example")
    assert parse_qs(url.query) == {"language": ["zh-tw"], "message": ["測試 & 播報"]}
    assert play["data"]["media_content_type"] == "music"

    restore = next(step["repeat"] for step in playback if step.get("alias", "").startswith("分別恢復原始音量"))
    guard = next(
        step for step in restore["sequence"]
        if any(action.get("action") == "media_player.volume_set" for action in step.get("then", []))
    )
    action = guard["then"][0]
    assert action["action"] == "media_player.volume_set"
    restored = {}
    for snapshot in render_native(restore["for_each"], context):
        context["repeat"] = {"item": snapshot}
        if render_native(guard["if"][0]["value_template"], context):
            entity = render_native(action["target"]["entity_id"], context)
            restored[entity] = render_native(action["data"]["volume_level"], context)
    assert restored == (volumes if restore_volume else {})


def test_overlapping_playback_does_not_restore_temporary_volume(blueprint: dict) -> None:
    morning = next(
        step["sequence"] for step in trigger_sequence(blueprint, "morning_summary")
        if step.get("alias") == "播放早晨摘要"
    )
    reminder = next(
        step["sequence"] for step in trigger_sequence(blueprint, "heartbeat")
        if step.get("alias") == "播放合併後的課前提醒"
    )
    assert reminder[-1]["sequence"] is morning
    set_volume, play, restore = [
        step["repeat"] for step in morning if "repeat" in step and "alias" in step
    ]
    initial = {
        "media_players_input": ["media_player.test"],
        "states": lambda _: "playing",
        "restore_original_volume_input": True,
        "announcement_volume_input": 0.8,
        "morning_message": "test",
    }
    first = dict(initial, state_attr=lambda *_: 0.2)
    render_variables(find_variable_block(morning, "player_snapshots"), first)
    targets = render_native(set_volume["for_each"], first)
    assert [item["volume"] for item in targets] == [0.2]
    temporary = render_native(set_volume["sequence"][0]["data"]["volume_level"], first)
    second = dict(initial, state_attr=lambda *_: temporary, reminder_message="test")
    render_variables(reminder[0]["variables"], second)
    render_variables(find_variable_block(reminder, "player_snapshots"), second)
    assert render_native(set_volume["for_each"], second) == []
    assert [item["entity_id"] for item in render_native(play["for_each"], second)] == ["media_player.test"]
    assert [item["volume"] for item in render_native(restore["for_each"], first)] == [0.2]
    assert render_native(restore["for_each"], second) == []


def test_unavailable_calendar_is_filtered(blueprint: dict) -> None:
    agenda = {
        "calendar.one": {"events": [lesson()]},
        "calendar.two": {"events": [lesson()], "state": "unknown"},
        "calendar.three": {"events": [lesson()], "state": "unavailable"},
    }
    context = render_calendar_query(blueprint, agenda)
    assert context["available_calendars"] == ["calendar.one"]
    assert [event["calendar"] for event in context["cached_events"]] == ["calendar.one"]


def test_cross_day_and_timezone_math(blueprint: dict) -> None:
    check = datetime.fromisoformat("2026-08-17T23:50:00+08:00")
    event = {"start": "2026-08-17T16:20:00+00:00", "end": "2026-08-17T17:10:00+00:00"}
    context = render_calendar_query(blueprint, {"calendar.test": {"events": [event]}}, moment=check)
    assert context["cached_events"][0]["remaining"] == 30
    end = render_native(find_variable_template(blueprint, "morning_query_end"), context)
    assert datetime.fromisoformat(end).isoformat() == "2026-08-18T00:00:00+08:00"


def test_privacy_scan() -> None:
    text_files = [
        path
        for path in ROOT.rglob("*")
        if path.is_file()
        and ".git" not in path.parts
        and ".venv" not in path.parts
        and ".pytest_cache" not in path.parts
        and "__pycache__" not in path.parts
        and path.suffix.lower() in {".md", ".yaml", ".yml", ".py", ".txt", ""}
    ]
    combined = "\n".join(path.read_text(encoding="utf-8") for path in text_files)
    private_ics = re.compile(
        r"api\.amazingtalker\.com/v1/user/calendar/(?!REPLACE_WITH_YOUR_PRIVATE_TOKEN(?:\b|/))[A-Za-z0-9_-]{8,}"
    )
    assert not private_ics.search(combined)
    forbidden_player = "media_player." + "ke_ting"
    assert forbidden_player not in combined
    calendar_ids = set(re.findall(r"calendar\.amazingtalker_[a-z0-9_]+", combined))
    assert calendar_ids <= {
        "calendar.amazingtalker_amy",
        "calendar.amazingtalker_grace",
        "calendar.amazingtalker_student_1",
        "calendar.amazingtalker_student_2",
        "calendar.amazingtalker_student_3",
    }


def test_readmes_document_complete_remote_calendar_onboarding() -> None:
    english = (ROOT / "README.md").read_text(encoding="utf-8")
    chinese = (ROOT / "README.zh-TW.md").read_text(encoding="utf-8")
    for phrase in (
        "### 步驟 1：取得 AmazingTalker Calendar URL",
        "### 步驟 2：在 Home Assistant 新增 Remote Calendar",
        "### 步驟 3：填寫 Remote Calendar",
        "### 步驟 4：確認 calendar entity",
        "### 步驟 5：把 AmazingTalker Calendar 加入 Blueprint",
        "### 步驟 6：第一次測試",
        "Calendar Dashboard 看不到課程時，先不要檢查 Blueprint",
    ):
        assert phrase in chinese
    for phrase in (
        "### Step 1: Get the AmazingTalker Calendar URL",
        "### Step 2: Add Remote Calendar in Home Assistant",
        "### Step 3: Complete the Remote Calendar form",
        "### Step 4: Confirm the calendar entity",
        "### Step 5: Add the learner to the Blueprint",
        "### Step 6: Run the first test",
        "do not troubleshoot the Blueprint yet",
    ):
        assert phrase in english

    for text, start_heading, end_heading in (
        (chinese, "## 第一次設定 AmazingTalker 行事曆", "## TTS 設定"),
        (english, "## First-time AmazingTalker calendar setup", "## Configure TTS"),
    ):
        onboarding = text.split(start_heading, 1)[1].split(end_heading, 1)[0]
        assert "Google Calendar" not in onboarding


def test_readmes_remove_legacy_schedule_input_rows() -> None:
    for filename in ("README.md", "README.zh-TW.md"):
        text = (ROOT / filename).read_text(encoding="utf-8")
        assert "| `update_time`" not in text
        assert "| `update_weekday`" not in text
        assert "| `update_month_day`" not in text
        assert "legacy_scheduled_update_section" not in text


def test_diagnostic_documentation_states_real_retention_limit() -> None:
    english = (ROOT / "README.md").read_text(encoding="utf-8")
    chinese = (ROOT / "README.zh-TW.md").read_text(encoding="utf-8")
    guide = (ROOT / "docs" / "DIAGNOSTIC_LOGGING.md").read_text(encoding="utf-8")
    assert "metadata hint only" in english
    assert "不會" in chinese and "rotate" in chinese
    assert "目前沒有真正的自動 N-day retention" in guide
    assert "File integration" in guide
    assert "Recorder" in guide
    assert "shell_command" in guide
    assert "pure Blueprint has no filesystem API" in english


def test_diagnostic_jsonl_example_is_valid_fake_safe_data() -> None:
    path = ROOT / "docs" / "examples" / "diagnostic-log-example.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert 5 <= len(lines) <= 10
    run_ids = set()
    for line in lines:
        payload = json.loads(line)
        assert {"timestamp", "version", "run_id", "trigger", "level", "event", "result"} <= payload.keys()
        assert payload["version"] == f"v{VERSION}"
        run_ids.add(payload["run_id"])
    assert len(run_ids) == 1
    combined = "\n".join(lines).lower()
    for forbidden in ("http://", "https://", "token=", "authorization", "cookie", "password"):
        assert forbidden not in combined


def test_backup_zip_manifest_exclusions_verification_and_retention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backup_module = importlib.import_module("scripts.create_backup")
    monkeypatch.setattr(backup_module, "ROOT", tmp_path)
    monkeypatch.setattr(backup_module, "BACKUP_DIR", tmp_path / "BACKUP")
    monkeypatch.setattr(
        backup_module,
        "git",
        lambda *args: {
            ("branch", "--show-current"): "main",
            ("rev-parse", "HEAD"): "0123456789abcdef0123456789abcdef01234567",
            ("status", "--short"): "clean",
        }[args],
    )
    (tmp_path / "source.txt").write_text("source", encoding="utf-8")
    for excluded in (".git", "BACKUP", ".venv", "venv", "__pycache__", ".pytest_cache", ".storage", ".ssh"):
        directory = tmp_path / excluded
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "secret.txt").write_text("excluded", encoding="utf-8")
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "source.yaml").write_text("included", encoding="utf-8")
    guide = nested / "backup" / "guide.md"
    guide.parent.mkdir()
    guide.write_text("included", encoding="utf-8")
    for name in (
        "ignored.pyc", "ignored.tmp", ".env", ".env.local", ".ENV.production",
        "private.PeM", "private.KEY", "cert.p12", "cert.pfx", "calendar.ics", "secrets.yaml",
        "Credentials.JSON", "token.json", "private.PPK", "private.key.backup",
        "credentials.json.bak", "copy.pem.old.zip", "token.json.backup",
    ):
        (guide.parent / name).write_text("excluded", encoding="utf-8")

    created = [backup_module.create_backup() for _ in range(12)]
    backups = sorted((tmp_path / "BACKUP").glob("*.zip"))
    assert len({path.name for path in created}) == 12
    assert len(backups) == backup_module.KEEP_LATEST == 10

    import zipfile

    with zipfile.ZipFile(backups[-1]) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == {
            "source.txt", "nested/source.yaml", "nested/backup/guide.md", "BACKUP_MANIFEST.txt",
        }
        manifest = archive.read("BACKUP_MANIFEST.txt").decode("utf-8")
        assert "repository:" in manifest
        assert "branch: main" in manifest
        assert "HEAD SHA: 0123456789abcdef" in manifest
        assert "git status:" in manifest


def test_backup_excludes_hard_link_aliases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    backup = importlib.import_module("scripts.create_backup")
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setattr(backup, "ROOT", root)
    monkeypatch.setattr(backup, "BACKUP_DIR", root / "BACKUP")
    (root / "ordinary.txt").write_text("include", encoding="utf-8")
    for secret, alias in [(tmp_path / "outside.txt", "external.txt"), (root / ".env", "internal.txt")]:
        secret.write_text("synthetic", encoding="utf-8")
        try:
            (root / alias).hardlink_to(secret)
        except PermissionError:
            pytest.skip("This environment does not allow creating test hard links")
        assert secret.stat().st_nlink == 2
    assert [rel.as_posix() for _, rel in backup.source_files()] == ["ordinary.txt"]


def test_backup_skips_file_links_and_redirected_directories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    backup = importlib.import_module("scripts.create_backup")
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setattr(backup, "ROOT", root)
    outside = tmp_path / "outside"
    outside.mkdir()
    external = outside / "sample.txt"
    external.write_text("synthetic", encoding="utf-8")
    link = root / "alias.txt"
    redirected = root / "redirected"
    try:
        link.symlink_to(external)
        redirected.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        # Windows without symlink privileges. Simulate a file link and a junction.
        link.write_text("synthetic", encoding="utf-8")
        redirected.mkdir()
        (redirected / "sample.txt").write_text("synthetic", encoding="utf-8")
        is_symlink, resolve = Path.is_symlink, Path.resolve
        monkeypatch.setattr(Path, "is_symlink", lambda path: path == link or is_symlink(path))
        monkeypatch.setattr(Path, "resolve", lambda path: outside if path == redirected else resolve(path))

    assert list(backup.source_files()) == []
    monkeypatch.setattr(backup, "BACKUP_DIR", redirected)
    monkeypatch.setattr(backup, "git", lambda *args: "test")
    with pytest.raises(RuntimeError, match="linked BACKUP"):
        backup.create_backup()


def test_all_repository_text_is_utf8_without_bom() -> None:
    for path in ROOT.rglob("*"):
        if (
            not path.is_file()
            or ".git" in path.parts
            or ".venv" in path.parts
            or ".pytest_cache" in path.parts
            or "__pycache__" in path.parts
        ):
            continue
        raw = path.read_bytes()
        if b"\x00" in raw:
            continue
        assert not raw.startswith(b"\xef\xbb\xbf"), path
        assert b"\r\n" not in raw, f"CRLF line endings are not allowed: {path}"
        raw.decode("utf-8")


def test_markdown_basic_structure_and_local_links() -> None:
    markdown_files = [
        path for path in ROOT.rglob("*.md") if ".git" not in path.parts and ".venv" not in path.parts
    ]
    assert markdown_files
    for path in markdown_files:
        text = path.read_text(encoding="utf-8")
        assert text.startswith("# "), f"{path} must start with one H1"
        for target in re.findall(r"\[[^]]+\]\(([^)]+)\)", text):
            if target.startswith(("http://", "https://", "#")):
                continue
            local_target = target.split("#", 1)[0]
            assert (path.parent / local_target).resolve().exists(), (
                f"broken local Markdown link in {path}: {target}"
            )


def test_my_home_assistant_import_links_are_correctly_encoded() -> None:
    for filename in ("README.md", "README.zh-TW.md"):
        text = (ROOT / filename).read_text(encoding="utf-8")
        match = re.search(
            r"https://my\.home-assistant\.io/redirect/blueprint_import/\?blueprint_url=[^)]+",
            text,
        )
        assert match, filename
        parsed = urlparse(match.group(0))
        assert parse_qs(parsed.query)["blueprint_url"] == [SOURCE_URL]


def test_github_actions_yaml_is_reproducible() -> None:
    workflow_path = ROOT / ".github" / "workflows" / "validate.yaml"
    workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    assert workflow["name"] == "Validate"
    assert "static-tests" in workflow["jobs"]
    rendered = workflow_path.read_text(encoding="utf-8")
    assert "python -m yamllint ." in rendered
    assert "python -m pytest -q" in rendered
    assert "git diff --check" in rendered
    assert "cache-dependency-path: requirements-dev.txt" in rendered
