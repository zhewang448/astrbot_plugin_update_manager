import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
import pytest
from test_maintenance import manager, page  # noqa: F401
from test_update_sources import main

ROOT = Path(main.__file__).parent
pytestmark = pytest.mark.asyncio


class Config(dict):
    def __init__(self):
        self.schema = json.loads(
            (ROOT / "_conf_schema.json").read_text(encoding="utf8")
        )
        super().__init__(
            {
                k: {name: s["default"] for name, s in v["items"].items()}
                for k, v in self.schema.items()
                if v["type"] == "object"
            }
        )
        self["network"]["github_token"] = "never-return-this"
        self["plugin_updates"]["interval_hours"] = 0
        self["other"] = "preserve"
        self.save_config = Mock()


@pytest.fixture
def setup_page(page):  # noqa: F811 - pytest fixture
    controller, req = page
    m = controller.manager
    m.config = Config()
    m.scheduler = None
    m._load_settings()
    m.plugin_auto_update = True

    async def call(action, **kwargs):
        req.json.return_value = dict(action=action, **kwargs)
        code, r = await controller.action()
        assert "never-return-this" not in json.dumps(r)
        return code, r

    return controller, call


async def test_delete(setup_page):
    c, call = setup_page
    store = c.manager._maintenance
    for _ in range(3):
        assert (await call("backup", name="demo"))[0] == 200
    before = store.read()
    ids = [x["id"] for x in before["backups"]]
    for selected, confirm in [
        ([], True),
        (ids, False),
        ([ids[0], "../x"], True),
        ([ids[1]] * 2, True),
        ([ids[1], "a" * 32], True),
        (None, True),
        ([{}, 1], True),
    ]:
        assert (await call("delete_backup", selected=selected, confirmed=confirm))[
            0
        ] == 400
    with patch.object(store, "save", side_effect=OSError()):
        with pytest.raises(OSError):
            store.delete_backups(ids)
    assert store.read() == before and len(list(store.backups.glob("*.zip"))) == 3
    assert (await call("delete_backup", selected=ids[:2], confirmed=True))[0] == 200
    assert list(store.backups.iterdir()) == [store.backups / (ids[-1] + ".zip")]
    assert store.read()["history"][0]["action"] == "delete_backup"
    assert (await call("delete_backup", selected=ids[2:], confirmed=True))[0] == 200
    assert not store.read()["backups"]


async def test_validation(setup_page):
    c, call = setup_page
    code, initial = await call("settings")
    assert (
        code == 200
        and initial["has_token"]
        and sum(map(len, initial["values"].values())) == 28
    )
    for group, key, bad in [
        ("plugin_updates", "auto_update", "false"),
        ("plugin_updates", "interval_hours", -1),
        ("plugin_updates", "backup_keep_count", 21),
        ("plugin_updates", "backup_keep_count", True),
        ("plugin_updates", "check_times", ["24:01"]),
        ("plugin_updates", "maintenance_window", "12:00-25:00"),
        (
            "plugin_updates",
            "custom_plugin_sources",
            [{"plugin": ["demo"], "repo": "bad"}],
        ),
        ("plugin_updates", "white_plugin_list", ["unknown"]),
        ("network", "github_proxy", "file:///a"),
        ("debug", "unknown", True),
        ("github_token", "key", "test"),
        ("notifications", "update_report_fields", ["fake"]),
    ]:
        assert (
            await call(
                "save_settings",
                revision=initial["revision"],
                changes={group: {key: bad}},
            )
        )[0] == 400
    c.manager.config.save_config.assert_not_called()
    assert (
        await call(
            "save_settings", revision="old", changes={"network": {"github_token": ""}}
        )
    )[0] == 409
    assert c.manager.github_token == "never-return-this"


async def test_settings_save(setup_page):
    c, call = setup_page
    m = c.manager
    current = (await call("settings"))[1]
    c.plan_id = "stale"
    changes = {
        "plugin_updates": {
            "backup_keep_count": 1,
            "schedule_mode": "calendar",
            "check_times": ["15:30", "02:00"],
            "check_weekdays": ["sun"],
            "auto_update": False,
            "custom_plugin_sources": [
                {
                    "plugin": ["demo"],
                    "repo": "https://github.com/example/demo",
                    "channel": "test",
                }
            ],
        },
        "framework_updates": {"schedule_enabled": True, "interval_hours": 12.5},
        "notifications": {"admin_sid_list": ["a", "b"]},
        "network": {"github_proxy": "https://example.org"},
        "debug": {"test_mode": True},
    }
    code, reply = await call(
        "save_settings", revision=current["revision"], changes=changes
    )
    assert (
        code == 200
        and m.config["other"] == "preserve"
        and m.github_token == "never-return-this"
    )
    assert (
        reply["state"]["backup_keep_count"] == 1
        and not m.plugin_auto_update
        and not c.plan_id
    )
    assert (
        len(m.scheduler.get_jobs()) == 3
        and m.test_mode
        and m.admin_sid_list == ["a", "b"]
    )
    first = m.scheduler
    assert (await call("save_settings", revision=current["revision"], changes=changes))[
        0
    ] == 409
    code, reply = await call(
        "save_settings",
        revision=reply["settings"]["revision"],
        changes={"network": {"github_token": ""}},
    )
    assert code == 200 and not m.github_token and first is m.scheduler
    m.config.save_config.side_effect = OSError()
    with pytest.raises(RuntimeError):
        m.save_page_settings(
            {
                "framework_updates": {"enabled": False},
                "plugin_updates": {"backup_keep_count": 8, "auto_update": True},
            }
        )
    assert (
        m.scheduler is first
        and first.running
        and m._maintenance.keep == 1
        and not m.plugin_auto_update
    )
    m.config.save_config.side_effect = None
    m.save_page_settings(
        {
            "framework_updates": {"enabled": False},
            "plugin_updates": {"schedule_mode": "interval"},
        }
    )
    assert m.scheduler is None


async def test_actions_only_read_inventory_when_needed(setup_page):
    c, call = setup_page
    ctx = c.manager.context
    with patch.object(ctx, "get_all_stars", wraps=ctx.get_all_stars) as scan:
        assert (await call("save_settings", revision="stale"))[0] == 409
        assert (await call("repair_preview", name="missing"))[0] == 400
        scan.assert_not_called()
        assert (await call("settings"))[0] == 200
        scan.assert_called_once_with()  # Dynamic plugin names for the schema only.
        scan.reset_mock()
        status, reply = await call("framework_progress")
        assert status == 200 and reply["state"]["items"][0]["name"] == "demo"
        scan.assert_called_once_with()


async def test_settings_share_inventory_across_legacy_and_grouped_fields(setup_page):
    c, call = setup_page
    m = c.manager
    m.context.get_registered_star("demo").display_name = "示例"
    m.context._star_manager.failed_plugin_dict = {
        "broken": {"name": "failed"},
        "internal": {"reserved": True},
    }
    m.black_plugin_list = ["missing"]
    code, result = await call("settings")
    assert code == 200
    grouped = result["schema"]["plugin_updates"]["items"]
    template = grouped["custom_plugin_sources"]["templates"]["github_metadata"]
    selectors = [template["items"]["plugin"]]
    for key in ("white_plugin_list", "black_plugin_list"):
        selectors.extend([grouped[key], m.config.schema[key]])
    for selector in selectors:
        assert selector["options"] == ["demo", "failed", "missing"]
        assert selector["labels"] == [
            "示例（demo）",
            "failed（加载失败）",
            "missing（当前未加载）",
        ]


async def test_schedule_uses_one_job_snapshot(setup_page):
    c, _ = setup_page
    scheduler = c.manager.scheduler = Mock()
    first = datetime(2030, 1, 1, tzinfo=timezone.utc)
    scheduler.get_jobs.return_value = [
        Mock(id="demo_plugin_update_1", next_run_time=first.replace(hour=2)),
        Mock(id="demo_plugin_update_2", next_run_time=first),
        Mock(id="demo_astrbot_update", next_run_time=None),
    ]
    tasks = {task["kind"]: task for task in c.manager.schedule_view()["tasks"]}
    scheduler.get_jobs.assert_called_once_with()
    assert tasks["plugins"]["next"] == first.astimezone().isoformat(timespec="seconds")
    assert tasks["framework"]["enabled"] and not tasks["framework"]["next"]


async def test_source_notes_keep_first_error_and_list_precedence(setup_page):
    c, _ = setup_page
    m = c.manager
    m.custom_plugin_sources = [
        {"plugin": "demo", "channel": "invalid"},
        {"plugin": "demo", "repo": "bad"},
    ]
    m.white_plugin_list = ["DEMO"]
    items = [{"name": "demo"}, {"name": "other"}]
    m.source_view(items)
    assert items[0]["custom"] and items[0]["source_note"] == "未知更新通道"
    assert items[1]["source_note"] == "不在白名单内"
    m.black_plugin_list = ["Demo"]
    m.source_view(items)
    assert items[0]["source_note"] == "黑名单已跳过"


async def test_inventory_and_logs_discard_stale_source_together(setup_page):
    c, call = setup_page
    m = c.manager
    m._fetch_text_cached = AsyncMock(return_value="")
    c.checked["demo"] = c.updates["demo"] = {
        "version": "1.0",
        "online_version": "2.0",
        "repository_url": "https://github.com/other/fork",
        "commit_sha": "a" * 40,
    }
    plugin = m.context.get_registered_star("demo")
    for version, available, repo, ref in [
        ("V1.0", True, "other/fork", "a" * 40),
        ("v1.1", False, "example/demo", "HEAD"),
    ]:
        plugin.version = version
        item = c.inventory()["items"][0]
        assert item["available"] is available and item["repository"] == repo
        status, reply = await call("changelog", name="demo")
        assert status == 200 and reply["ref"] == ref
        assert f"/repos/{repo}/" in m._fetch_text_cached.await_args.args[1]


async def test_failed_recheck_invalidates_previous_plan(setup_page):
    c, call = setup_page
    m = c.manager
    c.plan_id = "old"
    c.checked["demo"] = c.updates["demo"] = {"version": "1.0"}
    c.notes = "old notes"
    m.get_need_update_plugins_list = AsyncMock(side_effect=ValueError("offline"))
    m._check_and_perform_updates = AsyncMock()
    assert (await call("check"))[0] == 400
    assert not c.plan_id and not c.checked and not c.updates and not c.notes
    assert (await call("update", selected=["demo"], plan_id="old", confirmed=True))[
        0
    ] == 409
    m._check_and_perform_updates.assert_not_awaited()


async def test_dependency_decision_and_failure_come_from_native_install(setup_page):
    controller, call = setup_page
    m = controller.manager
    m._fetch_online_plugins.return_value["demo"]["dependencies"] = {"team/lib": ">=1"}
    code, reply = await call("check")
    state = reply["state"]
    item = state["items"][0]
    assert code == 200 and item["available"] and not item["blocked"]
    assert "dependency_note" not in item and "team/lib" not in reply["message"]
    native = m.context._star_manager.install_plugin_from_file
    native.side_effect = RuntimeError("AstrBot: team/lib is not loaded")
    _, result = await call(
        "update", selected=["demo"], plan_id=state["plan_id"], confirmed=True
    )
    native.assert_awaited_once()
    assert "AstrBot: team/lib is not loaded" in result["message"]
    assert "仍为原版本" in result["message"]
    assert len(m._maintenance.read()["backups"]) == 1
    assert not m._maintenance.read()["history"][0]["ok"]


async def test_market_registry_change_invalidates_plan_even_if_same_zip(setup_page):
    c, call = setup_page
    m = c.manager
    source = {"install_method": "market", "registry_url": "https://a.test/list"}
    client = await m._get_dashboard_client()
    client.get_installed_plugins.return_value[0]["install_source"] = source
    _, result = await call("check")
    state = result["state"]
    assert state["items"][0]["available"] and "https://a.test" not in json.dumps(state)
    source["registry_url"] = "https://b.test/list"
    _, result = await call(
        "update", selected=["demo"], plan_id=state["plan_id"], confirmed=True
    )
    assert "计划或来源已变化" in result["message"]
    m._download_archive.assert_not_awaited()


async def test_concurrent_page_checks_never_replace_the_active_scan(setup_page):
    c, call = setup_page
    m = c.manager
    entered = asyncio.Event()
    release = asyncio.Event()

    async def fetch(*args, **kwargs):
        entered.set()
        await release.wait()
        return m._fetch_online_plugins.return_value

    m._fetch_online_plugins.side_effect = fetch
    first = asyncio.create_task(call("check"))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert (await call("check"))[0] == 409
        assert not c.plan_id
    finally:
        release.set()
        code, result = await first
    assert code == 200 and c.plan_id == result["state"]["plan_id"]
    m._fetch_online_plugins.assert_awaited_once()
    m._download_archive.assert_not_awaited()


async def test_page_revalidates_selection_and_requires_exact_backup_id(setup_page):
    c, call = setup_page
    m = c.manager
    status, reply = await call("backup", name="demo")
    assert status == 200
    entry = reply["state"]["backups"][0]
    for name, identifier in [("other", entry["id"]), ("demo", entry["version"])]:
        status, _ = await call("rollback", name=name, id=identifier, confirmed=True)
        assert status == 400
    m.context._star_manager.install_plugin_from_file.assert_not_awaited()

    c.plan_id = "plan"
    c.updates["demo"] = {"version": "1.0"}
    m.context.get_all_stars = Mock(return_value=[])
    m._check_and_perform_updates = AsyncMock()
    status, _ = await call("update", selected=["demo"], plan_id="plan", confirmed=True)
    assert status == 400
    m._check_and_perform_updates.assert_not_awaited()
