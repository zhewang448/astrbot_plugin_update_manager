import json
from pathlib import Path
from unittest.mock import Mock, patch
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
