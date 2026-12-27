import ast
import json
import logging
import sys
import types
from pathlib import Path

import pytest


astrbot_module = types.ModuleType("astrbot")
astrbot_api_module = types.ModuleType("astrbot.api")
astrbot_api_module.logger = logging.getLogger("astrbot-test")
astrbot_core_module = types.ModuleType("astrbot.core")
astrbot_star_module = types.ModuleType("astrbot.core.star")
astrbot_context_module = types.ModuleType("astrbot.core.star.context")
astrbot_context_module.Context = object
sys.modules.setdefault("astrbot", astrbot_module)
sys.modules.setdefault("astrbot.api", astrbot_api_module)
sys.modules.setdefault("astrbot.core", astrbot_core_module)
sys.modules.setdefault("astrbot.core.star", astrbot_star_module)
sys.modules.setdefault("astrbot.core.star.context", astrbot_context_module)

from dashboard_client import DashboardClient  # noqa: E402


class FakeResponse:
    def __init__(self, body):
        self.status = 200
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def json(self, **_kwargs):
        return self._body


class FakeSession:
    closed = False

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return FakeResponse(self.responses.pop(0))


def build_client(responses):
    client = object.__new__(DashboardClient)
    client._session = FakeSession(responses)
    client.core_update_check_url = "http://localhost/api/update/check"
    client.core_update_url = "http://localhost/api/update/do"
    client.core_update_releases_url = "http://localhost/api/update/releases"
    client.core_update_progress_url = "http://localhost/api/update/progress"
    client._generate_jwt = lambda: "test-token"
    return client


@pytest.mark.asyncio
async def test_framework_update_uses_dashboard_progress_endpoints():
    client = build_client(
        [
            {
                "status": "success",
                "message": "ReleaseInfo(version='v4.28.0')",
                "data": {"version": "4.27.4", "has_new_version": True},
            },
            {
                "status": "ok",
                "data": [
                    {"tag_name": "4.31.0"},
                    {"tag_name": "V4.30.0"},
                    {"tag_name": " v4.30.0 "},
                    {"tag_name": "v4.29.0-beta.2"},
                    {"tag_name": "v4.27.5"},
                    {"tag_name": "v4.28.0", "body": "正式版"},
                ],
            },
            {"status": "ok", "data": {"id": "progress-1"}},
            {
                "status": "ok",
                "data": {"id": "progress-1", "status": "success"},
            },
        ]
    )

    check = await client.check_astrbot_update()
    progress_id = await client.start_astrbot_update(
        version=check["target_version"], proxy="https://proxy.example", reboot=False
    )
    progress = await client.get_astrbot_update_progress(progress_id)

    assert check["has_new_version"] is True
    assert check["target_release"] == {"version": "v4.28.0", "notes": "正式版"}
    assert check["message"] == "ReleaseInfo(version='v4.28.0')"
    assert progress_id == "progress-1"
    assert progress["status"] == "success"
    assert client._session.calls == [
        (
            "GET",
            "http://localhost/api/update/check",
            {"headers": {"Authorization": "Bearer test-token"}, "json": None},
        ),
        (
            "GET",
            "http://localhost/api/update/releases",
            {"headers": {"Authorization": "Bearer test-token"}, "json": None},
        ),
        (
            "POST",
            "http://localhost/api/update/do",
            {
                "headers": {"Authorization": "Bearer test-token"},
                "json": {
                    "version": "v4.28.0",
                    "proxy": "https://proxy.example",
                    "reboot": False,
                },
            },
        ),
        (
            "GET",
            "http://localhost/api/update/progress",
            {
                "headers": {"Authorization": "Bearer test-token"},
                "json": None,
                "params": {"id": "progress-1"},
            },
        ),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("preview", [True, False])
async def test_no_update_fetches_releases_only_for_preview(preview):
    client = build_client(
        [
            {"status": "ok", "data": {"version": "v4.30.5", "has_new_version": False}},
            {"status": "ok", "data": [{"tag_name": "v4.30.5-rc.1"}]},
        ]
    )
    result = await client.check_astrbot_update(include_prerelease=preview)
    assert not result["has_new_version"]
    assert len(client._session.calls) == (2 if preview else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("preview", [True, False])
@pytest.mark.parametrize("status", ["ok", "error"])
async def test_unconfirmed_update_does_not_retry_or_use_latest(preview, status):
    client = build_client(
        [
            {"status": "ok", "data": {"version": "v4.30.5", "has_new_version": True}},
            {
                "status": status,
                "data": [
                    {"tag_name": "latest"},
                    {"tag_name": 42},
                    {"tag_name": "4.31.1"},
                    {"tag_name": "V4.31.0"},
                    {"tag_name": "v4.30.5"},
                    {"tag_name": "4.30.4"},
                ],
            },
        ]
    )
    with pytest.raises(ValueError if status == "ok" else RuntimeError):
        await client.check_astrbot_update(include_prerelease=preview)
    assert [(verb, url) for verb, url, _ in client._session.calls] == [
        ("GET", client.core_update_check_url),
        ("GET", client.core_update_releases_url),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "version", ["", "latest", None, "v4.31.0+bad/tag", "4.31.0", "V4.31.0", " v4.31.0 "]
)
async def test_dashboard_requires_explicit_release_tag(version):
    client = build_client([])
    with pytest.raises(ValueError):
        await client.start_astrbot_update(version=version)
    assert not client._session.calls


@pytest.mark.asyncio
async def test_framework_update_reads_latest_release_notes():
    client = build_client(
        [
            {
                "status": "ok",
                "data": [
                    {
                        "tag_name": "v4.28.0",
                        "published_at": "2026-09-01T00:00:00Z",
                        "body": "- 修复更新流程",
                    }
                ],
            }
        ]
    )

    release = await client.get_astrbot_latest_release()

    assert release == {"version": "v4.28.0", "notes": "- 修复更新流程"}
    assert client._session.calls == [
        (
            "GET",
            "http://localhost/api/update/releases",
            {"headers": {"Authorization": "Bearer test-token"}, "json": None},
        )
    ]


@pytest.mark.asyncio
async def test_framework_update_release_notes_match_the_selected_channel():
    client = build_client(
        [
            {
                "status": "ok",
                "data": [
                    {"tag_name": "v4.29.0-beta.1", "body": "- 预发布版"},
                    {"tag_name": "v4.28.0", "body": "- 正式版"},
                ],
            }
        ]
    )

    release = await client.get_astrbot_update_release("v4.27.4")

    assert release == {"version": "v4.28.0", "notes": "- 正式版"}


@pytest.mark.asyncio
async def test_framework_update_can_select_and_install_prerelease():
    client = build_client(
        [
            {
                "status": "success",
                "message": "已经是最新正式版本了。",
                "data": {"version": "v4.27.4", "has_new_version": False},
            },
            {
                "status": "ok",
                "data": [
                    {"tag_name": "v4.28.0", "body": "- 正式版"},
                    {"tag_name": "v4.29.0-beta.2", "body": "- 预发布版"},
                    {"tag_name": "v4.29.0-beta.1", "body": "- 较早预发布版"},
                ],
            },
            {"status": "ok", "data": {"id": "progress-prerelease"}},
        ]
    )

    check = await client.check_astrbot_update(include_prerelease=True)
    progress_id = await client.start_astrbot_update(
        version=check["target_version"], proxy="", reboot=False
    )

    assert check["has_new_version"] is True
    assert check["target_version"] == "v4.29.0-beta.2"
    assert check["target_release"] == {
        "version": "v4.29.0-beta.2",
        "notes": "- 预发布版",
    }
    assert progress_id == "progress-prerelease"
    assert client._session.calls[-1] == (
        "POST",
        "http://localhost/api/update/do",
        {
            "headers": {"Authorization": "Bearer test-token"},
            "json": {"version": "v4.29.0-beta.2", "proxy": None, "reboot": False},
        },
    )


def test_astrbot_update_commands_check_before_starting_update():
    source = Path("main.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    functions = {
        node.name: node
        for node in ast.walk(module)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }

    check_command = functions["check_astrbot_update_command"]
    update_command = functions["update_astrbot_command"]
    update_helper = functions["_perform_astrbot_update"]
    command_names = {}
    for function in (check_command, update_command):
        decorator = next(
            decorator
            for decorator in function.decorator_list
            if isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and decorator.func.attr == "command"
        )
        command_names[function.name] = (
            ast.literal_eval(decorator.args[0]),
            ast.literal_eval(next(keyword.value for keyword in decorator.keywords)),
        )

    assert command_names["check_astrbot_update_command"] == (
        "检查astrbot更新",
        {"checkastrbotupdates", "checkastrbot", "检查AstrBot更新"},
    )
    assert command_names["update_astrbot_command"] == (
        "更新astrbot",
        {"updateastrbot", "astrbotupdate", "更新AstrBot"},
    )

    assert "astrbot_update_enabled" in ast.get_source_segment(source, check_command)
    assert "astrbot_update_enabled" in ast.get_source_segment(source, update_command)
    assert "framework_check" in ast.get_source_segment(source, check_command)

    calls = [
        (node.lineno, node.value.func.attr)
        for node in ast.walk(update_helper)
        if isinstance(node, ast.Await)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
        and node.value.func.attr in {"framework_check", "start_astrbot_update"}
    ]
    assert calls == [
        (
            min(line for line, name in calls if name == "framework_check"),
            "framework_check",
        ),
        (
            min(line for line, name in calls if name == "start_astrbot_update"),
            "start_astrbot_update",
        ),
    ]

    schema = json.loads(Path("_conf_schema.json").read_text(encoding="utf-8"))
    legacy_plugin_schedule = {
        "schedule_mode",
        "interval_hours",
        "check_weekdays",
        "check_times",
        "check_on_startup",
    }
    assert legacy_plugin_schedule.issubset(schema)
    framework_schema = schema["framework_updates"]["items"]
    assert framework_schema["enabled"]["default"] is True
    assert framework_schema["include_prerelease"]["default"] is False
    assert framework_schema["include_prerelease"]["condition"] == {"enabled": True}
    assert framework_schema["schedule_enabled"]["default"] is False
    assert framework_schema["auto_update"]["default"] is True
    assert framework_schema["send_changelog_to_admin"]["default"] is True
    assert framework_schema["send_changelog_to_admin"]["condition"] == {"enabled": True}
    assert framework_schema["changelog_forward_threshold"]["default"] == 100
    check_command_source = ast.get_source_segment(source, check_command)
    update_command_source = ast.get_source_segment(source, update_command)
    update_helper_source = ast.get_source_segment(source, update_helper)
    scheduled_update_source = ast.get_source_segment(
        source, functions["_scheduled_astrbot_update"]
    )
    assert "astrbot_changelog_forward_threshold" in check_command_source
    assert (
        "forward_result_text = truncate_text(result_text, MAX_TOTAL_CHANGELOG_CHARS)"
        in ast.unparse(check_command)
    )
    assert "event.chain_result" in check_command_source
    assert (
        "truncate_text(result_text, MAX_TOTAL_CHANGELOG_CHARS)" in check_command_source
    )
    assert "_send_astrbot_changelog" in update_command_source
    assert "_send_astrbot_changelog" in scheduled_update_source
    assert '"latest"' not in update_helper_source
    assert framework_schema["schedule_mode"]["default"] == "interval"
    assert framework_schema["interval_hours"]["default"] == 24
    assert framework_schema["check_weekdays"]["default"] == [
        "mon",
        "tue",
        "wed",
        "thu",
        "fri",
        "sat",
        "sun",
    ]
    assert framework_schema["check_times"]["default"] == ["04:00"]
    assert framework_schema["check_on_startup"]["default"] is False
    assert schema["notifications"]["items"]["update_report_fields"]["default"] == [
        "display_name",
        "plugin_id",
        "version",
    ]

    scheduler = functions["_initialize_scheduler"]
    scheduler_source = ast.get_source_segment(source, scheduler)
    assert "self._scheduled_update_check" in scheduler_source
    assert "self._scheduled_astrbot_update" in scheduler_source
    assert "self.astrbot_schedule_mode" in scheduler_source
