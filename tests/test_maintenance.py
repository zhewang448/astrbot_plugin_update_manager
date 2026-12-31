"""Offline update exercises using a disposable installation and in-memory APIs."""

import asyncio
import json
import os
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, create_autospec, patch
from zipfile import ZipFile

import pytest
import yaml

from test_update_sources import main, make_manager, utils


REPO = "https://github.com/example/demo"


class Text(str):
    def use_t2i(self, enabled):
        return self


@pytest.fixture
def manager(tmp_path):
    source = tmp_path / "plugins" / "demo"
    source.mkdir(parents=True)
    (source / "metadata.yaml").write_text(
        "name: demo\nauthor: Test\ndesc: Demonstration\nversion: v1.0\nrepo: " + REPO,
        encoding="utf-8",
    )
    (source / "main.py").write_text("original", encoding="utf-8")
    plugin = NS(name="demo", root_dir_name="demo", version="v1.0", repo=REPO)
    m = make_manager([vars(plugin)])
    m._maintenance = main.MaintenanceStore(tmp_path, 3)
    m.admin_sid_list = []
    m.send_changelog_to_admin = False
    m.restart_mode = False
    m.update_report_fields = ["version"]

    async def install(path):
        with ZipFile(path) as archive:
            entry = next(x for x in archive.namelist() if x.endswith("metadata.yaml"))
            info = yaml.safe_load(archive.read(entry))
            plugin.version = info["version"]
            plugin.author = info["author"]
            (source / "metadata.yaml").write_bytes(archive.read(entry))
            (source / "main.py").write_bytes(
                archive.read(entry.replace("metadata.yaml", "main.py"))
            )
        Path(path).unlink()

    m.context = NS(
        get_all_stars=lambda: [plugin],
        get_registered_star=lambda name: plugin if name == "demo" else None,
        _star_manager=NS(
            plugin_store_path=source.parent,
            install_plugin_from_file=AsyncMock(side_effect=install),
            update_plugin=AsyncMock(),
        ),
    )
    return m


async def download(url, path, *, author="Test"):
    info = {
        "name": "demo",
        "version": "v2.0",
        "repo": REPO,
        "author": author,
        "desc": "Demonstration",
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("demo/metadata.yaml", yaml.safe_dump(info))
        archive.writestr("demo/main.py", "new")
    return info


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("author", ["Other", None])
async def test_package_identity_checked_before_backup_or_install(
    manager, explicit, author
):
    native = manager.context._star_manager
    plan = dict(
        name="demo",
        version="v1.0",
        online_version="v2.0",
        download_url=REPO + "/archive/main.zip",
        repository_url=REPO,
    )
    archive = None

    async def wrong_author(url, path):
        return await download(url, path, author=author)

    manager._download_archive = AsyncMock(side_effect=wrong_author)
    if explicit:
        archive = manager._maintenance.root / "explicit.zip"
        plan["archive_metadata"] = await wrong_author("", archive)
    with pytest.raises(RuntimeError, match="作者"):
        await manager._perform_plugin_change(
            plan, "reinstall" if explicit else "update", archive=archive
        )
    assert manager._download_archive.await_count == (0 if explicit else 1)
    assert not manager._maintenance.read()["backups"]
    native.install_plugin_from_file.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_rejects_stale_author_before_downloading(manager):
    manager.context.get_registered_star("demo").author = "Test"
    manager._download_archive = AsyncMock()
    plan = dict(name="demo", author="Old", version="v1.0", download_url="test")
    with pytest.raises(RuntimeError, match="作者"):
        await manager._perform_plugin_change(plan, "update")
    manager._download_archive.assert_not_awaited()


@pytest.mark.asyncio
async def test_backup_requires_author_of_loaded_plugin(manager):
    manager.context.get_registered_star("demo").author = "Different"
    with pytest.raises(ValueError, match="作者"):
        await manager.backup_plugin("demo")
    assert not manager._maintenance.read()["backups"]


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_rollback_rejects_another_author_even_with_legacy_index(manager, legacy):
    await manager.backup_plugin("demo")
    store = manager._maintenance
    state = store.read()
    if legacy:
        state["backups"][0].pop("plugin_id", None)
        store.save(state)
    native = manager.context._star_manager
    metadata = native.plugin_store_path / "demo" / "metadata.yaml"
    metadata.write_text(
        metadata.read_text(encoding="utf-8").replace("Test", "Other"),
        encoding="utf-8",
    )
    if not legacy:
        manager.context.get_registered_star("demo").author = "Other"
    with pytest.raises(ValueError, match="作者"):
        await manager.rollback_plugin("demo")
    native.install_plugin_from_file.assert_not_awaited()
    assert store.read()["backups"] == state["backups"]


@pytest.mark.asyncio
async def test_legacy_backup_uses_archive_identity_and_checks_new_index(
    manager, tmp_path
):
    await manager.backup_plugin("demo")
    store = manager._maintenance
    entry = store.read()["backups"][0]
    destination = tmp_path / "staged.zip"
    assert entry.pop("plugin_id") == "test/demo"
    assert store.stage(entry, destination) == "test/demo"
    with pytest.raises(ValueError, match="身份"):
        store.stage({**entry, "plugin_id": "other/demo"}, destination)


@pytest.mark.asyncio
@pytest.mark.parametrize("modern", [True, False])
@pytest.mark.parametrize("author", ["TEST", "Other"])
async def test_repository_identity_and_native_signature(manager, modern, author):
    native = manager.context._star_manager
    installed = manager.context.get_registered_star("demo")
    installed.author = "Test"
    metadata = dict(name="demo", author=author, version="v2.0", repo=REPO)
    native._pm_lock = asyncio.Lock()
    native._updater = NS(
        install=AsyncMock(return_value="staged"),
        inspect_plugin_directory=lambda path: {"metadata": metadata},
    )
    called = AsyncMock()

    async def new_install(path, *, expected_plugin=None):
        await called(path, expected_plugin)

    async def old_install(path):
        await called(path, None)

    native._install_plugin_from_directory = new_install if modern else old_install
    plan = dict(name="demo", version="v1.0", online_version="v2.0")
    if author == "Other":
        with pytest.raises(ValueError, match="作者"):
            await manager._install_repository(REPO, plan)
        called.assert_not_awaited()
    else:
        await manager._install_repository(REPO, plan)
        called.assert_awaited_once_with("staged", installed if modern else None)
    native._updater.install.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_repair_checks_known_author_without_backing_up_or_redownloading(
    manager,
):
    native = manager.context._star_manager
    native.failed_plugin_dict = {"broken": dict(name="demo", author="Other")}
    manager.context.get_all_stars = lambda: []
    manager.context.get_registered_star = lambda name: None

    async def repair(candidate):
        manager.context.get_registered_star = lambda name: NS(
            name=name, author="Other", version="v2.0", root_dir_name="broken"
        )

    manager._apply_plugin_update = AsyncMock(side_effect=repair)
    manager._download_archive = AsyncMock()
    plan = dict(
        name="demo",
        root_dir_name="broken",
        author="test",
        failed=True,
        online_version="v2.0",
        download_url="test",
    )
    with pytest.raises(RuntimeError, match="作者"):
        await manager._perform_plugin_change(plan, "repair")
    manager._apply_plugin_update.assert_not_awaited()
    native.failed_plugin_dict["broken"].pop("author")
    with pytest.raises(RuntimeError, match="作者"):
        await manager._perform_plugin_change(plan, "repair")
    manager._apply_plugin_update.assert_awaited_once_with(plan)
    manager._download_archive.assert_not_awaited()
    assert not manager._maintenance.read()["backups"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "author,disappeared", [("Fork", False), ("Test", True), ("TEST", False)]
)
async def test_failed_repair_checks_staged_package_and_keeps_failed_dir(
    manager, author, disappeared
):
    native = manager.context._star_manager
    native._pm_lock = asyncio.Lock()
    native.failed_plugin_dict = {"old-dir": {"name": "demo"}}
    manager.context.get_registered_star = lambda name: None
    info = dict(name="demo", author=author, version="v2.0", repo=REPO)

    async def stage(repo_url, proxy, *, download_url, target_dir):
        assert download_url == REPO + "/archive/commit.zip"
        if disappeared:
            native.failed_plugin_dict.clear()
        return str(target_dir)

    async def install(path, *, failed_dir_name):
        assert failed_dir_name == "old-dir" and native._pm_lock.locked()
        manager.context.get_registered_star = lambda name: NS(
            **info, root_dir_name=failed_dir_name
        )

    native._updater = NS(
        install=AsyncMock(side_effect=stage),
        inspect_plugin_directory=lambda path: {"metadata": info},
    )
    native._install_plugin_from_directory = create_autospec(
        install, side_effect=install
    )
    plan = dict(
        name="demo",
        author="Test",
        root_dir_name="old-dir",
        failed=True,
        online_version="v2.0",
        repository_url=REPO,
        download_url=REPO + "/archive/commit.zip",
    )
    if disappeared or author == "Fork":
        with pytest.raises(RuntimeError, match="目录已变化" if disappeared else "作者"):
            await manager._perform_plugin_change(plan, "repair")
        native._install_plugin_from_directory.assert_not_awaited()
    else:
        await manager._perform_plugin_change(plan, "repair")
        native._install_plugin_from_directory.assert_awaited_once()
    native._updater.install.assert_awaited_once()
    native.update_plugin.assert_not_awaited()
    assert not manager._maintenance.read()["backups"]


@pytest.mark.asyncio
async def test_recovery_does_not_replace_a_different_registered_author(manager):
    native = manager.context._star_manager
    manager._download_archive = AsyncMock(side_effect=download)
    registered = manager.context.get_registered_star("demo")

    async def switched_after_install(path):
        registered.author = "Other"
        registered.version = "v2.0"

    native.install_plugin_from_file.side_effect = switched_after_install
    plan = dict(name="demo", version="v1.0", online_version="v2.0", download_url="test")
    with pytest.raises(RuntimeError, match="自动恢复失败.*备份 ID"):
        await manager._perform_plugin_change(plan, "update")
    native.install_plugin_from_file.assert_awaited_once()
    assert manager._maintenance.read()["backups"][0]["plugin_id"] == "test/demo"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("suffix", "archive"),
    [
        ("/commit/1234567", "/archive/1234567.zip"),
        ("/tree/topic/test", "/archive/topic/test.zip"),
        ("/releases/tag/v1.2", "/archive/refs/tags/v1.2.zip"),
        (
            "/releases/download/v1/demo.zip?sig=123",
            "/releases/download/v1/demo.zip?sig=123",
        ),
        ("/archive/test.zip", "/archive/test.zip"),
        ("", "/archive/stable.zip"),
    ],
)
async def test_reinstall_uses_requested_archive_and_rolls_back(
    manager, suffix, archive
):
    manager._download_archive = AsyncMock(side_effect=download)
    manager._fetch_json_cached = AsyncMock(return_value={"default_branch": "stable"})
    manager.proxy_address = "https://mirror.example"
    event = NS(message_str=f"/reinstall {REPO}{suffix} --no-proxy", plain_result=Text)
    output = [s async for s in manager.reinstall_plugin_command(event)]
    assert "已重装" in output[-1]
    assert manager._download_archive.await_args.args[0] == REPO + archive
    assert manager._fetch_json_cached.await_count == int(not suffix)
    plugin = manager.context.get_all_stars()[0]
    assert plugin.version == "v2.0"
    entry = manager.maintenance_snapshot()["backups"][0]
    assert entry["version"] == "v1.0"
    await manager.rollback_plugin("demo", entry["id"])
    assert plugin.version == "v1.0"
    assert (
        manager.context._star_manager.plugin_store_path / "demo" / "main.py"
    ).read_text() == "original"
    assert manager.maintenance_snapshot()["backups"][0]["version"] == "v2.0"


@pytest.mark.asyncio
async def test_bound_reinstall_never_falls_back_or_ignores_identity(manager):
    manager.custom_plugin_sources = [dict(plugin="demo", repo=REPO)]
    event = NS(message_str="重新安装插件 demo", plain_result=Text)
    for response in [
        OSError("offline"),
        {"name": "other", "repo": REPO},
        {"name": "demo", "repo": "https://github.com/other/other"},
    ]:
        manager._fetch_custom_source = AsyncMock(side_effect=[response])
        replies = [s async for s in manager.reinstall_plugin_command(event)]
        assert "失败" in replies[-1]
    manager._fetch_online_plugins.assert_not_awaited()
    manager.context._star_manager.install_plugin_from_file.assert_not_awaited()
    manager.context._star_manager.update_plugin.assert_not_awaited()


@pytest.mark.asyncio
async def test_bound_reinstall_respects_no_proxy(manager):
    manager.custom_plugin_sources = [dict(plugin="demo", repo=REPO, channel="test")]
    manager.proxy_address = "https://mirror.example"
    manager._fetch_json_cached = AsyncMock(return_value={"sha": "a" * 40})
    manager._fetch_text_cached = AsyncMock(
        return_value=f"name: demo\nversion: v2.0\nrepo: {REPO}"
    )
    manager._download_archive = AsyncMock(side_effect=download)
    event = NS(message_str="/reinstallplugin demo --no-proxy", plain_result=Text)
    output = [s async for s in manager.reinstall_plugin_command(event)]
    assert "已重装" in output[-1]
    assert (
        manager._download_archive.await_args.args[0]
        == REPO + "/archive/" + "a" * 40 + ".zip"
    )
    assert manager._fetch_json_cached.await_args.args[1].endswith("/commits/test")


@pytest.mark.asyncio
async def test_release_policy_and_pins(manager):
    manager.custom_plugin_sources = [dict(plugin="demo", repo=REPO, channel="release")]
    manager._fetch_json_cached = AsyncMock(
        side_effect=[{"tag_name": "v2.0"}, {"sha": "b" * 40}] * 2
    )
    manager._fetch_text_cached = AsyncMock(
        return_value=f"name: demo\nversion: v2.0\nrepo: {REPO}"
    )
    result = await manager.get_need_update_plugins_list()
    assert result.updates[0]["source_ref"] == "v2.0"
    assert (
        manager._fetch_json_cached.await_args_list[0]
        .args[1]
        .endswith("/releases/latest")
    )
    assert (
        manager._fetch_json_cached.await_args_list[1].args[1].endswith("/commits/v2.0")
    )
    with pytest.raises(ValueError):
        await manager.set_plugin_lock("demo", "v9.1")
    await manager.set_plugin_lock("demo", "1.0")
    result = await manager.get_need_update_plugins_list()
    assert not result.updates and "锁定" in result.checked[0]["blocked"]
    with pytest.raises(ValueError):
        await manager.rollback_plugin("demo")
    await manager.set_plugin_lock("demo", "")
    assert manager.maintenance_snapshot()["locks"] == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sources",
    [(), ("market",), ("custom",), ("repository",), ("market", "custom", "repository")],
)
async def test_update_plan_command_formats_sources_without_installing(manager, sources):
    rows = [
        {
            "name": f"demo_{source}",
            "source_type": source,
            "version": "v1.0",
            "online_version": "v2.0",
            "repository_url": REPO,
        }
        for source in sources
    ]
    for row in rows:
        if row["source_type"] != "market":
            row.update(source_ref="stable", commit_sha="abcdef0123" * 4)
    manager.get_need_update_plugins_list = AsyncMock(
        return_value=main.UpdateCheckResult(status="ok", updates=rows)
    )
    expected = {
        "market": "demo_market · 市场 · example/demo",
        "custom": "demo_custom · 自定义源 · example/demo · stable · abcdef01",
        "repository": "demo_repository · 原仓库 · example/demo · stable · abcdef01",
    }
    for command in ("检查插件更新", "插件更新计划"):
        event = NS(message_str=command, plain_result=Text)
        replies = [msg async for msg in manager.check_plugins_command(event)]
        assert len(replies) == 2
        report, _, plan = replies[-1].partition("\n\n更新来源\n")
        if not sources:
            assert "没有发现需要更新" in report and not plan
        elif command == "检查插件更新":
            assert "需要更新" in report and not plan
        else:
            assert plan.splitlines()[:-1] == [expected[s] for s in sources]
            assert "安装前备份源码" in plan.splitlines()[-1]
    manager.context._star_manager.install_plugin_from_file.assert_not_awaited()
    manager.context._star_manager.update_plugin.assert_not_awaited()


@pytest.mark.asyncio
async def test_market_compatibility_blocks_plan(manager):
    manager._fetch_online_plugins.return_value = {
        "demo": {
            "name": "demo",
            "version": "v2.0",
            "repo": REPO,
            "requires_python": ">=90",
        }
    }
    result = await manager.get_need_update_plugins_list()
    assert not result.updates
    assert "Python" in result.checked[0]["blocked"]


@pytest.mark.asyncio
async def test_preflight_notes_are_not_reported_as_update_failures(manager):
    manager._fetch_online_plugins.return_value = {
        "demo": {
            "name": "demo",
            "version": "v2.0",
            "repo": REPO,
            "download_url": REPO + "/archive/test.zip",
        }
    }
    inventory = await manager._get_dashboard_client()
    inventory.get_installed_plugins.return_value.append({"name": "unlisted"})
    preview = manager._format_plugin_check_result(
        await manager.get_need_update_plugins_list()
    )
    assert "依赖待安装前确认" not in preview and "unlisted" in preview
    manager._download_archive = AsyncMock(side_effect=download)
    report, _ = await manager._check_and_perform_updates()
    assert "成功更新 1 个插件" in report
    assert "依赖待安装前确认" not in report and "unlisted" not in report


@pytest.mark.asyncio
async def test_update_selection_and_failure_recovery(manager):
    manager._fetch_online_plugins.return_value = {
        "demo": {
            "name": "demo",
            "version": "v2.0",
            "repo": REPO,
            "download_url": REPO + "/archive/test.zip",
        }
    }
    manager._download_archive = AsyncMock(side_effect=download)
    await manager._check_and_perform_updates(selected=set())
    await manager._check_and_perform_updates(selected={"unselected"})
    manager._download_archive.assert_not_awaited()
    native = manager.context._star_manager
    normal = native.install_plugin_from_file.side_effect

    async def fail_after_apply(path):
        await normal(path)
        if manager.context.get_all_stars()[0].version == "v2.0":
            raise RuntimeError("load error")

    native.install_plugin_from_file.side_effect = fail_after_apply
    report, restart = await manager._check_and_perform_updates(selected={"demo"})
    assert not restart and "已恢复" in report
    assert manager.context.get_all_stars()[0].version == "v1.0"
    history = manager.maintenance_snapshot()["history"]
    assert not history[0]["ok"]
    native.install_plugin_from_file.side_effect = normal
    replies = [s async for s in manager.retry_updates_command(NS(plain_result=Text))]
    assert "成功更新" in replies[-1]
    assert manager.context.get_all_stars()[0].version == "v2.0"


@pytest.mark.asyncio
async def test_pin_store_does_not_overwrite_damage(manager):
    manager._maintenance.path.write_text("{", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        await manager.set_plugin_lock("demo")
    assert manager._maintenance.path.read_text() == "{"


@pytest.mark.asyncio
async def test_backup_retention_and_checksum(manager):
    for _ in range(5):
        await manager.backup_plugin("demo")
    entries = manager.maintenance_snapshot()["backups"]
    assert len(entries) == len(list(manager._maintenance.backups.glob("*.zip"))) == 3
    (manager._maintenance.backups / (entries[0]["id"] + ".zip")).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="SHA-256"):
        await manager.rollback_plugin("demo")
    manager.context._star_manager.install_plugin_from_file.assert_not_awaited()


def test_capture_prunes_ignored_subtrees_and_stages_yml(manager, tmp_path):
    store = manager._maintenance
    base = manager.context._star_manager.plugin_store_path
    source = base / "demo"
    (source / "metadata.yaml").rename(source / "metadata.yml")
    nested = source / "nested"
    for name in (".git", "__pycache__", ".pytest_cache", ".ruff_cache"):
        ignored = nested / name / "objects"
        ignored.mkdir(parents=True)
        (ignored / "skip").write_bytes(b"skip")
    for suffix in ("py", "pyc", "pyo"):
        (nested / f"active.{suffix}").write_bytes(b"active")

    with patch("os.scandir", wraps=os.scandir) as scans:
        entry = store.capture(base, "demo", "demo", "v1.0")
    assert [Path(call.args[0]) for call in scans.call_args_list] == [source, nested]
    staged = tmp_path / "verified.zip"
    store.stage(entry, staged)
    with ZipFile(staged) as archive:
        assert set(archive.namelist()) == {
            "demo/metadata.yml",
            "demo/main.py",
            "demo/nested/active.py",
        }
        assert archive.read("demo/nested/active.py") == b"active"


def test_capture_rotates_only_own_snapshots_in_one_index_commit(manager):
    store = manager._maintenance
    store.keep = 1
    base = manager.context._star_manager.plugin_store_path
    other = base / "other"
    other.mkdir()
    (other / "metadata.yaml").write_text(
        "name: other\nauthor: Test\ndesc: Test\nversion: v1.0", encoding="utf-8"
    )
    store.capture(base, "demo", "demo", "v1.0")
    unrelated = store.capture(base, "other", "other", "v1.0")
    store.capture(base, "demo", "demo", "v1.0", defer_rotation=True)
    assert len(store.read()["backups"]) == 3
    with (
        patch.object(store, "read", wraps=store.read) as read,
        patch.object(store, "save", wraps=store.save) as save,
    ):
        latest = store.capture(base, "demo", "demo", "v1.0")
    read.assert_called_once()
    save.assert_called_once()
    assert store.read()["backups"] == [latest, unrelated]
    assert {p.stem for p in store.backups.glob("*.zip")} == {
        latest["id"],
        unrelated["id"],
    }


def test_failed_capture_preserves_previous_index_and_archive(manager):
    store = manager._maintenance
    store.keep = 1
    base = manager.context._star_manager.plugin_store_path
    previous = store.capture(base, "demo", "demo", "v1.0")
    index = store.path.read_bytes()
    with patch.object(store, "save", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            store.capture(base, "demo", "demo", "v1.0")
    assert store.path.read_bytes() == index
    assert list(store.backups.iterdir()) == [store.backups / (previous["id"] + ".zip")]
    store.stage(previous, store.root / "verified.zip")


@pytest.mark.asyncio
async def test_fallback_only_failed_administrators(manager, monkeypatch):
    manager.admin_sid_list = ["yes", "no", "exception"]
    monkeypatch.setattr(main, "Comp", NS(Plain=NS, Node=NS, Nodes=NS))
    monkeypatch.setattr(main, "MessageChain", list)
    send = manager.context.send_message = AsyncMock(
        side_effect=[True, False, OSError(), True, True]
    )
    await manager._try_send_changelog_forward(["x" * 10000])
    assert [a.args[0] for a in send.await_args_list] == [
        "yes",
        "no",
        "exception",
        "no",
        "exception",
    ]
    assert len(send.await_args_list[-1].args[1][0].text) <= 6000


@pytest.mark.asyncio
async def test_schedule_runs_both_jobs_with_one_restart(manager, monkeypatch):
    manager.astrbot_auto_update = manager.astrbot_update_enabled = (
        manager.astrbot_framework_auto_update
    ) = True
    manager.plugin_auto_update = True
    manager.send_message_to_admin = AsyncMock()
    manager.restart_command = AsyncMock()
    manager._check_and_perform_updates = AsyncMock(return_value=("ok", True))
    manager._perform_astrbot_update = AsyncMock(return_value=("ok", True, ""))
    monkeypatch.setattr(main, "Comp", NS(Plain=NS))
    await asyncio.gather(
        manager._scheduled_update_check(), manager._scheduled_astrbot_update()
    )
    manager._check_and_perform_updates.assert_awaited_once()
    manager._perform_astrbot_update.assert_awaited_once()
    manager.restart_command.assert_awaited_once()


def test_maintenance_window():
    midnight = datetime(2026, 1, 1)
    assert main.in_window("", midnight)
    assert main.in_window("23:00-02:00", midnight)
    assert not main.in_window("23:00-02:00", midnight.replace(hour=2))
    assert not main.in_window("bad", midnight)
    assert main.in_window("04:00-08:00", midnight.replace(hour=4))


def test_archive_url_rejects_unknown_github_paths():
    for suffix in (
        "/issues/20",
        "/blob/main/a.py",
        "/commit/no",
        "/releases/download/v1/other.txt",
    ):
        with pytest.raises(ValueError):
            utils.normalize_github_url_to_archive(REPO + suffix)


def test_dashboard_tls_loopback():
    client = main.DashboardClient(
        NS(get_config=lambda: {"dashboard": {"host": "::", "ssl": {"enable": True}}})
    )
    assert client.restart_url.startswith("https://[::1]:")


@pytest.fixture
def page(manager):
    import importlib.util
    import sys
    from unittest.mock import Mock

    request = NS(username="admin", json=AsyncMock())
    api = NS(
        request=request,
        json_response=lambda data: (200, data),
        error_response=lambda message, status_code: (status_code, {"message": message}),
    )
    root = Path(main.__file__).parent
    spec = importlib.util.spec_from_file_location(
        "test_page.manager_page", root / "manager_page.py"
    )
    module = importlib.util.module_from_spec(spec)
    manager.context.register_web_api = Mock()
    with patch.dict(
        sys.modules, {"test_page.plugin_utils": utils, "astrbot.api.web": api}
    ):
        spec.loader.exec_module(module)
        controller = module.ManagerPage(manager)
    assert [
        (call.args[0], call.args[2])
        for call in manager.context.register_web_api.call_args_list
    ] == [
        ("/astrbot_plugin_update_manager/page/overview", ["GET"]),
        ("/astrbot_plugin_update_manager/page/action", ["POST"]),
        ("/astrbot_plugin_update_manager/page/appearance", ["GET"]),
        ("/astrbot_plugin_update_manager/page/appearance", ["POST"]),
    ]
    manager._fetch_online_plugins.return_value = {
        "demo": {
            "name": "demo",
            "version": "v2.0",
            "repo": REPO,
            "download_url": REPO + "/archive/v2.0.zip?key=signed-secret",
        }
    }
    manager._download_archive = AsyncMock(side_effect=download)
    return controller, request


@pytest.mark.asyncio
async def test_page_requires_login_and_confirmation(manager, page):
    controller, request = page
    request.username = None
    assert (await controller.overview())[0] == 403
    assert (await controller.action())[0] == 403
    request.username = "admin"
    request.json.return_value = {"action": "check"}
    async with manager._update_lock:
        assert (await controller.action())[0] == 409
    first = (await controller.action())[1]["state"]
    assert first["items"][0]["available"]
    assert "signed-secret" not in json.dumps(first)
    second = (await controller.action())[1]["state"]
    request.json.return_value = {
        "action": "update",
        "plan_id": first["plan_id"],
        "selected": ["demo"],
        "confirmed": True,
    }
    assert (await controller.action())[0] == 409
    for selected, confirmed in [([], True), (["other"], True), (["demo"], False)]:
        request.json.return_value = {
            "action": "update",
            "plan_id": second["plan_id"],
            "selected": selected,
            "confirmed": confirmed,
        }
        assert (await controller.action())[0] == 400
    manager._download_archive.assert_not_called()


@pytest.mark.asyncio
async def test_page_rechecks_target_and_never_restarts(manager, page):
    controller, request = page
    manager.restart_mode = True
    manager.restart_command = AsyncMock()
    request.json.return_value = {"action": "check"}
    plan = (await controller.action())[1]["state"]
    manager._fetch_online_plugins.return_value["demo"]["version"] = "v3.0"
    request.json.return_value = {
        "action": "update",
        "plan_id": plan["plan_id"],
        "selected": ["demo"],
        "confirmed": True,
    }
    assert "计划或来源已变化" in (await controller.action())[1]["message"]
    manager._download_archive.assert_not_awaited()
    manager._fetch_online_plugins.return_value["demo"]["version"] = "v2.0"
    request.json.return_value = {"action": "check"}
    plan = (await controller.action())[1]["state"]
    request.json.return_value = {
        "action": "update",
        "plan_id": plan["plan_id"],
        "selected": ["demo"],
        "confirmed": True,
    }
    status, result = await controller.action()
    assert status == 200 and "手动重启" in result["message"]
    assert result["state"]["items"][0]["version"] == "v2.0"
    assert "signed-secret" not in json.dumps(result)
    manager.restart_command.assert_not_called()
    assert (await controller.action())[0] == 409


@pytest.mark.asyncio
async def test_page_backups_locks_and_logs(manager, page):
    controller, request = page
    request.json.return_value = {"action": "backup", "name": "demo"}
    entry = (await controller.action())[1]["state"]["backups"][0]
    request.json.return_value = {"action": "lock", "name": "demo"}
    assert (await controller.action())[1]["state"]["locks"]["demo"] == "v1.0"
    request.json.return_value = {
        "action": "rollback",
        "name": "demo",
        "id": entry["id"],
        "confirmed": True,
    }
    assert (await controller.action())[0] == 400
    request.json.return_value = {"action": "unlock", "name": "demo"}
    assert not (await controller.action())[1]["state"]["locks"]
    for key, confirm in [("../unsafe", True), (entry["id"], False)]:
        request.json.return_value = {
            "action": "rollback",
            "name": "demo",
            "id": key,
            "confirmed": confirm,
        }
        assert (await controller.action())[0] == 400
    request.json.return_value = {
        "action": "rollback",
        "name": "demo",
        "id": entry["id"],
        "confirmed": True,
    }
    assert (await controller.action())[1]["state"]["history"][0]["action"] == "rollback"
    local = manager.context._star_manager.plugin_store_path / "demo" / "CHANGELOG.md"
    local.write_text("# Changes\n\n## v1.0\n\n- local", encoding="utf-8")
    manager._fetch_text_cached = AsyncMock(
        return_value="# Changes\n\n## v2.0\n\n- remote"
    )
    request.json.return_value = {"action": "changelog", "name": "demo"}
    status, logs = await controller.action()
    assert status == 200 and "local" in logs["local"] and "remote" in logs["remote"]


@pytest.mark.asyncio
async def test_failed_rollback_with_single_backup_preserves_requested_snapshot(manager):
    manager._maintenance.keep = 1
    await manager.backup_plugin("demo")
    entry = manager.maintenance_snapshot()["backups"][0]
    manager.context._star_manager.install_plugin_from_file.side_effect = RuntimeError(
        "failed"
    )
    with pytest.raises(RuntimeError, match="failed"):
        await manager.rollback_plugin("demo")
    assert entry in manager.maintenance_snapshot()["backups"]
    assert (manager._maintenance.backups / (entry["id"] + ".zip")).is_file()


@pytest.mark.asyncio
async def test_pending_framework_task_is_rechecked_before_plugin_changes(manager):
    store = manager._maintenance
    store.save(
        {
            **store.read(),
            "progress_id": "task",
            "progress_pid": os.getpid(),
            "progress_versions": ["before", "after"],
        }
    )
    dashboard = manager._get_dashboard_client.return_value
    dashboard.get_astrbot_update_progress = AsyncMock(
        side_effect=[{"status": "running"}, {"status": "success"}]
    )
    with pytest.raises(RuntimeError, match="仍在后台"):
        await manager.backup_plugin("demo")
    assert not manager.maintenance_snapshot()["backups"]
    assert store.read()["progress_id"] == "task"
    await manager.backup_plugin("demo")
    assert "progress_id" not in store.read()
    assert store.read()["history"][1]["target"] == "after"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("success", "success"),
        ("error", "error"),
        ("idle", "unknown"),
        ("stale", "unknown"),
    ],
)
async def test_framework_completion_commits_history_and_progress_once(
    manager, status, expected
):
    store = manager._maintenance
    state = store.read()
    state.update(
        progress_id="job",
        progress_pid=-1 if status == "stale" else os.getpid(),
        progress_versions=["before", "after"],
        locks={"demo": "v1.0"},
    )
    store.save(state)
    client = manager._get_dashboard_client.return_value
    client.get_astrbot_update_progress = AsyncMock(
        return_value={"status": status, "message": "see https://example.test/private"}
    )
    with (
        patch.object(store, "read", wraps=store.read) as read,
        patch.object(store, "save", wraps=store.save) as save,
    ):
        result = await manager._check_background_update(poll=True)
    assert result["status"] == expected
    read.assert_called_once()
    save.assert_called_once()
    if status == "stale":
        manager._get_dashboard_client.assert_not_awaited()
    else:
        client.get_astrbot_update_progress.assert_awaited_once_with("job")
    assert not await manager._check_background_update(poll=True)
    final = store.read()
    assert not {"progress_id", "progress_pid", "progress_versions"} & final.keys()
    assert final["locks"] == state["locks"]
    (entry,) = final["history"]
    assert entry["action"] == "framework" and entry["ok"] == (status == "success")
    assert (entry["version"], entry["target"]) == ("before", "after")
    assert "private" not in entry["message"]


@pytest.mark.asyncio
async def test_framework_poll_failure_keeps_pending_task(manager):
    store = manager._maintenance
    manager.astrbot_update_enabled = True
    manager.astrbot_include_prerelease = False
    client = manager._get_dashboard_client.return_value
    client.start_astrbot_update = AsyncMock(return_value="job")
    client.get_astrbot_update_progress = AsyncMock(side_effect=OSError("offline"))
    await manager.start_astrbot_update(client, "v4.30.5", "v4.31.0")
    assert store.read()["progress_versions"] == ["v4.30.5", "v4.31.0"]
    pending = store.path.read_bytes()
    with pytest.raises(OSError, match="offline"):
        await manager._check_background_update(poll=True)
    assert store.path.read_bytes() == pending


@pytest.mark.asyncio
async def test_clean_data_stops_plugin_and_restores_it_on_verification_failure(
    manager, monkeypatch
):
    native = manager.context._star_manager
    plugin = manager.context.get_registered_star("demo")
    plugin.plugin_id = "author/demo"
    trace = []

    async def cleanup(
        *, root_dir_name, plugin_label, plugin_id, delete_config, delete_data
    ):
        assert not delete_config and delete_data
        trace.append("clean")

    async def reload_plugin(specified_plugin_name):
        trace.append("reload")

    native._cleanup_plugin_optional_artifacts = cleanup
    native.reload = reload_plugin
    native.turn_off_plugin = AsyncMock(side_effect=lambda name: trace.append("stop"))
    native.turn_on_plugin = AsyncMock(side_effect=lambda name: trace.append("resume"))
    monkeypatch.setattr(
        main, "sp", NS(range_get_async=AsyncMock(return_value=["remains"]))
    )
    event = NS(message_str="清除插件数据 demo", plain_result=Text)
    assert "警告" in [s async for s in manager.clear_plugin_data_command(event)][-1]
    assert not trace
    event.message_str += " --confirm"
    assert (
        "KV 数据未清除"
        in [s async for s in manager.clear_plugin_data_command(event)][-1]
    )
    assert trace == ["stop", "clean", "resume"]


@pytest.mark.asyncio
async def test_install_command_cannot_replace_existing_plugin(manager):
    native = manager.context._star_manager
    native._pm_lock = asyncio.Lock()
    native._updater = NS(
        install=AsyncMock(return_value="repository"),
        inspect_plugin_directory=lambda path: {"metadata": {"name": "demo"}},
    )
    native._install_plugin_from_directory = AsyncMock()
    with pytest.raises(ValueError, match="已存在"):
        await manager._install_repository(REPO)
    await manager.set_plugin_lock("demo")
    with pytest.raises(ValueError, match="锁定"):
        await manager._install_repository(REPO)
    native._install_plugin_from_directory.assert_not_awaited()


@pytest.mark.asyncio
async def test_scheduled_self_update_defers_executor_shutdown(manager, monkeypatch):
    from unittest.mock import Mock

    manager.scheduler = NS(running=True, pause=Mock(), shutdown=Mock())
    manager._startup_task = manager._astrbot_startup_task = (
        manager._pending_restart_task
    ) = None
    manager.dashboard = None
    manager.plugin_auto_update = True
    manager.send_message_to_admin = AsyncMock()
    monkeypatch.setattr(main, "Comp", NS(Plain=NS))
    trace = []

    async def emulate_native_unload(**kwargs):
        await manager.terminate()
        manager.scheduler.pause.assert_called_once()
        manager.scheduler.shutdown.assert_not_called()
        trace.append("transaction completed")
        return "ok", False

    manager._check_and_perform_updates = emulate_native_unload
    await asyncio.create_task(manager._scheduled_update_check())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert trace == ["transaction completed"]
    manager.scheduler.shutdown.assert_called_once_with(wait=False)


@pytest.mark.asyncio
async def test_archive_stream_is_inspected_before_native_install(
    manager, monkeypatch, tmp_path
):
    from unittest.mock import Mock

    data = tmp_path / "source.zip"
    expected = await download("", data)
    inspector = Mock(return_value={"metadata": expected})
    manager.context._star_manager._updater = NS(inspect_plugin_archive=inspector)
    response = NS(status=200)

    async def stream(limit):
        yield data.read_bytes()

    response.content = NS(iter_chunked=stream)
    session = AsyncMock()
    session.__aenter__.return_value = session
    result = AsyncMock()
    result.__aenter__.return_value = response
    session.get = Mock(return_value=result)
    # The AstrBot stub restores sys.modules, so a fresh import can be a different module.
    monkeypatch.setattr(main.aiohttp, "ClientSession", Mock(return_value=session))
    target = tmp_path / "plugin.zip"
    assert (
        await manager._download_archive("https://example.test/demo.zip", target)
        == expected
    )
    inspector.assert_called_once_with(str(target))
    assert target.read_bytes() == data.read_bytes()
    with ZipFile(data, "w") as archive:
        archive.writestr("demo/metadata.yaml", "x" * (1024 * 1024 + 1))
    with pytest.raises(ValueError, match="1 MiB"):
        await manager._download_archive(
            "https://example.test/demo.zip", tmp_path / "too-large.zip"
        )
    inspector.assert_called_once()


def test_dashboard_environment_overrides(monkeypatch):
    monkeypatch.setenv("DASHBOARD_SSL_ENABLE", "true")
    monkeypatch.setenv("DASHBOARD_HOST", "[::]")
    monkeypatch.setenv("DASHBOARD_PORT", "1234")
    client = main.DashboardClient(
        NS(get_config=lambda: {"dashboard": {"host": "127.0.0.1"}})
    )
    assert client.restart_url == "https://[::1]:1234/api/stat/restart-core"


@pytest.mark.asyncio
async def test_appearance_persists_per_dashboard_user(page):
    controller, request = page
    request.method = "GET"
    assert await controller.appearance() == (200, {"mode": "auto"})
    request.username = None
    assert (await controller.appearance())[0] == 403
    request.method = "POST"
    assert (await controller.appearance())[0] == 403
    request.json.assert_not_called()
    request.username = "admin"
    for mode in ("light", "auto", "dark"):
        request.json.return_value = {"mode": mode}
        assert await controller.appearance() == (200, {"mode": mode})
    for payload in ({"mode": "system"}, {"mode": []}, None, []):
        request.json.return_value = payload
        assert (await controller.appearance())[0] == 400
    request.method = "GET"
    request.username = "../other"
    assert await controller.appearance() == (200, {"mode": "auto"})
    request.username = "admin"
    fresh = type(controller)(controller.manager)
    assert await fresh.appearance() == (200, {"mode": "dark"})
    assert not controller.manager._maintenance.path.exists()
