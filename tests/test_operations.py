from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import pytest
import pytest_asyncio
from test_page_extensions import setup_page  # noqa: F401
from test_maintenance import manager, page  # noqa: F401
from test_update_sources import main

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def ops(setup_page, monkeypatch):  # noqa: F811 - pytest fixture
    c, call = setup_page
    m = c.manager
    m.config["plugin_updates"].update(interval_hours=12, auto_update=False)
    m.config["framework_updates"].update(
        schedule_enabled=True, schedule_mode="calendar", check_times=["04:00", "06:15"]
    )
    m._load_settings()
    m.plugin_auto_update = False
    m.send_message_to_admin = AsyncMock()
    m.restart_command = AsyncMock()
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
    client = m._get_dashboard_client.return_value
    client.check_astrbot_update = AsyncMock(
        return_value={"has_new_version": True, "version": "v4.30.2"}
    )
    client.get_astrbot_update_release = AsyncMock(
        return_value={
            "version": "v4.31.0",
            "notes": "测试发布说明\n<script>throw 1</script>",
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
    return c, call, m, client, candidate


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
    m.scheduler.shutdown(wait=False)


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
    m.scheduler.shutdown(wait=False)


async def test_framework(ops):
    c, call, m, client, _ = ops
    m.astrbot_update_enabled = False
    assert (await call("framework_check"))[0] == 400
    m.astrbot_update_enabled = True
    await call("framework_check")
    plan = c.framework_plan
    assert (await call("framework_update", id=plan["id"]))[0] == 400
    client.get_astrbot_update_release.return_value["version"] = "v4.32.0"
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
    m.scheduler.shutdown(wait=False)
