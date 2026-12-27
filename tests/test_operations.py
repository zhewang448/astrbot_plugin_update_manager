import sys
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import pytest
import pytest_asyncio
from test_page_extensions import setup_page  # noqa: F401
from test_maintenance import Text, manager, page  # noqa: F401
from test_update_sources import main

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def ops(setup_page, monkeypatch):  # noqa: F811 - pytest fixture
    monkeypatch.delenv("ASTRBOT_CLI", raising=False)
    monkeypatch.delenv("ASTRBOT_DESKTOP_MANAGED", raising=False)
    c, call = setup_page
    m = c.manager
    m.config["plugin_updates"].update(interval_hours=12, auto_update=False)
    m.config["framework_updates"].update(
        schedule_enabled=True, schedule_mode="calendar", check_times=["04:00", "06:15"]
    )
    m._load_settings()
    m.plugin_auto_update = False
    m.send_message_to_admin = AsyncMock()
    m.restart_command = AsyncMock(return_value=None)
    m._save_pending_restart = AsyncMock()
    monkeypatch.setattr(main, "Comp", NS(Plain=NS))
    m.context._star_manager.failed_plugin_dict = {
        "broken_dir": {
            "name": "broken_plugin",
            "version": "v1.2.0",
            "error": "No module named 'demo_lib' https://private.example/secret token=private-key",
        },
        "reserved": {"reserved": True},
    }
    m._initialize_scheduler()
    m.scheduler.pause()
    client = m._get_dashboard_client.return_value
    client.check_astrbot_update = AsyncMock(
        return_value={
            "has_new_version": True,
            "version": "v4.30.2",
            "target_release": {
                "version": "v4.31.0",
                "notes": "测试发布说明\n<script>throw 1</script>",
            },
        }
    )
    client.start_astrbot_update = AsyncMock(return_value="task")
    client.get_astrbot_update_progress = AsyncMock(
        side_effect=[
            {"status": "running", "message": "更新依赖", "overall_percent": 92},
            {
                "status": "success",
                "message": "更新成功，请手动重启。",
                "overall_percent": 100,
            },
        ]
    )
    candidate = {
        "name": "broken_plugin",
        "root_dir_name": "broken_dir",
        "failed": True,
        "source_type": "market",
        "online_version": "1.2.1",
        "repository_url": "https://github.com/demo/broken_plugin",
        "download_url": "https://private.example/123",
    }

    async def resolve(**kw):
        if kw.get("repair_target") == "broken_dir":
            return main.UpdateCheckResult(
                status="ok", repair_candidate=candidate.copy()
            )
        return main.UpdateCheckResult(status="ok")

    async def change(row, action):
        assert action == "repair" and row["name"] == "broken_plugin"
        del m.context._star_manager.failed_plugin_dict["broken_dir"]

    m._perform_plugin_change = AsyncMock(side_effect=change)
    m.get_need_update_plugins_list = AsyncMock(side_effect=resolve)
    try:
        yield c, call, m, client, candidate
    finally:
        m.scheduler.shutdown(wait=False)


async def test_schedule(ops):
    c, call, m, client, _ = ops
    rev = c.settings_revision
    assert len(m.schedule_jobs("framework")) == 2
    assert all(t["next"] for t in m.schedule_view()["tasks"])
    assert (await call("schedule_pause", revision=rev, name="framework", paused=True))[
        0
    ] == 200
    assert m._maintenance.read()["paused_schedules"] == ["framework"]
    assert all(j.next_run_time is None for j in m.schedule_jobs("framework"))
    await m._scheduled_astrbot_update()
    client.check_astrbot_update.assert_not_called()
    m.save_page_settings({"plugin_updates": {"interval_hours": 15}})
    assert all(j.next_run_time is None for j in m.schedule_jobs("framework"))
    await call("schedule_pause", revision=rev, name="framework", paused=False)
    assert all(j.next_run_time for j in m.schedule_jobs("framework"))
    for confirm, will in [(False, False), (True, True)]:
        assert (
            await call(
                "schedule_run",
                revision=rev,
                name="plugins",
                confirmed=confirm,
                will_install=will,
            )
        )[0] == 400
    assert (
        await call(
            "schedule_run",
            revision=rev,
            name="plugins",
            confirmed=True,
            will_install=False,
        )
    )[0] == 200
    assert (
        await call(
            "schedule_run",
            revision=rev,
            name="plugins",
            confirmed=True,
            will_install=False,
        )
    )[0] == 409
    await m._page_run
    m.get_need_update_plugins_list.assert_awaited_once()
    m.send_message_to_admin.assert_awaited_once()
    m.restart_command.assert_not_called()


async def test_failures(ops):
    c, call, m, client, candidate = ops
    assert len(c.inventory()["failures"]) == 1
    assert "private" not in str(c.inventory())
    assert (await call("repair_preview", name="../bad"))[0] == 400
    assert (await call("repair", name="broken_dir", confirmed=True))[0] == 400
    plan = (await call("repair_preview", name="broken_dir"))[1]
    assert "private" not in str(plan)
    candidate["online_version"] = "1.2.2"
    assert (await call("repair", name="broken_dir", confirmed=True, id=plan["id"]))[
        0
    ] == 409
    m._perform_plugin_change.assert_not_called()
    plan = (await call("repair_preview", name="broken_dir"))[1]
    assert (await call("repair", name="broken_dir", confirmed=True, id=plan["id"]))[
        0
    ] == 200
    assert not c.inventory()["failures"]


async def test_framework(ops):
    c, call, m, client, _ = ops
    m.astrbot_update_enabled = False
    assert (await call("framework_check"))[0] == 400
    m.astrbot_update_enabled = True
    await call("framework_check")
    plan = c.framework_plan
    assert (await call("framework_update", id=plan["id"]))[0] == 400
    client.check_astrbot_update.return_value["target_release"]["version"] = "v4.32.0"
    assert (await call("framework_update", confirmed=True, id=plan["id"]))[0] == 409
    client.start_astrbot_update.assert_not_awaited()
    await call("framework_check")
    await call("framework_update", confirmed=True, id=c.framework_plan["id"])
    client.start_astrbot_update.assert_awaited_once_with(
        version="v4.32.0", proxy="", reboot=False
    )
    assert (await call("framework_progress"))[1]["progress"]["percent"] == 92
    assert (await call("framework_progress"))[1]["state"]["framework"]["last"]["ok"]
    assert not m._maintenance.read().get("progress_id")
    m.restart_command.assert_not_awaited()


async def test_framework_version_prefers_public_api_and_supports_legacy(
    ops, monkeypatch
):
    controller, *_ = ops
    legacy = NS(VERSION="4.29.0")
    monkeypatch.setitem(sys.modules, "astrbot.core.config.default", legacy)
    monkeypatch.setitem(sys.modules, "astrbot.api.util", NS())
    assert controller.inventory()["framework"]["current"] == "4.29.0"
    monkeypatch.setitem(
        sys.modules, "astrbot.api.util", NS(get_astrbot_version=lambda: "4.30.5")
    )
    assert controller.inventory()["framework"]["current"] == "4.30.5"


async def test_framework_long_notes_and_check_only_mode_never_install(ops):
    _, _, m, client, _ = ops
    client.check_astrbot_update.return_value["target_release"]["notes"] = "a" * 15000
    event = NS(plain_result=Text)
    replies = [reply async for reply in m.check_astrbot_update_command(event)]
    assert "v4.31.0" in replies[-1] and len(replies[-1]) <= 6000
    m.astrbot_framework_auto_update = False
    message, restart = await m._scheduled_astrbot_update()
    assert not restart and "v4.31.0" in message
    client.start_astrbot_update.assert_not_awaited()
    m.restart_command.assert_not_awaited()


@pytest.mark.parametrize("flag", ["ASTRBOT_CLI", "ASTRBOT_DESKTOP_MANAGED"])
async def test_managed_framework_is_check_only_across_all_entry_points(
    ops, monkeypatch, flag
):
    c, call, m, client, _ = ops
    monkeypatch.setenv(flag, "1")
    assert (await call("framework_check"))[0] == 200
    plan = c.framework_plan
    assert plan["target"] == "v4.31.0" and plan["blocked"]
    assert c.inventory()["framework"]["blocked"] == plan["blocked"]
    task = next(t for t in m.schedule_view()["tasks"] if t["kind"] == "framework")
    assert not task["will_install"]
    status, _ = await call("framework_update", id=plan["id"], confirmed=True)
    assert status in (400, 409)
    with pytest.raises(ValueError):
        await m.start_astrbot_update(client, plan["current"], plan["target"])

    event = NS(plain_result=Text, unified_msg_origin="test")
    for command in (m.check_astrbot_update_command, m.update_astrbot_command):
        replies = [reply async for reply in command(event)]
        assert plan["blocked"] in replies[-1]
    message, restart = await m._scheduled_astrbot_update()
    assert not restart and plan["blocked"] in message
    client.start_astrbot_update.assert_not_awaited()
    m._save_pending_restart.assert_not_awaited()
    m.restart_command.assert_not_awaited()
    assert not m._maintenance.read().get("progress_id")


@pytest.mark.parametrize(
    "target", ["", "latest", "4.31.0", "V4.31.0", "v4.30.2", "v4.29.0", "v4.31.0-rc.1"]
)
async def test_framework_rejects_invalid_or_out_of_channel_target(ops, target):
    _, _, m, client, _ = ops
    client.check_astrbot_update.return_value["target_release"]["version"] = target
    with pytest.raises(ValueError):
        await m.framework_check()
    with pytest.raises(ValueError):
        await m.start_astrbot_update(client, "v4.30.2", target)
    client.start_astrbot_update.assert_not_awaited()
    assert not m._maintenance.read().get("progress_id")


@pytest.mark.parametrize("scheduled", [False, True])
@pytest.mark.parametrize("admin,notify", [(False, True), (True, False), (True, True)])
async def test_framework_target_is_independent_of_notifications(
    ops, scheduled, admin, notify
):
    _, _, m, client, _ = ops
    m.admin_sid_list = ["test"] if admin else []
    m.astrbot_send_changelog_to_admin = notify
    m._send_astrbot_changelog = AsyncMock()
    client.get_astrbot_update_progress.side_effect = [{"status": "success"}]
    if scheduled:
        await m._scheduled_astrbot_update()
    else:
        event = NS(plain_result=Text, unified_msg_origin="test")
        _ = [reply async for reply in m.update_astrbot_command(event)]
    client.check_astrbot_update.assert_awaited_once_with(include_prerelease=False)
    client.start_astrbot_update.assert_awaited_once_with(
        version="v4.31.0", proxy="", reboot=False
    )
    assert m._send_astrbot_changelog.await_count == int(admin and notify)
    m.restart_command.assert_awaited_once()
