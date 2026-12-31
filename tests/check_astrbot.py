"""Load this development tree in a disposable AstrBot 4.30.5 process. No live bot."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

NAME = "astrbot_plugin_update_manager"


def launch(host: Path):
    """Invoke with AstrBot's Python and pass the source root; never copy its data."""
    source = Path(__file__).resolve().parents[1]
    if not (host / "astrbot" / "__init__.py").is_file():
        raise ValueError("请指定含 astrbot/ 的框架根目录")
    with tempfile.TemporaryDirectory(prefix="um-astrbot4305-") as d:
        root = Path(d)
        pkg = root / "data/plugins" / NAME
        pkg.mkdir(parents=True)
        for p in [
            *source.glob("*.py"),
            source / "metadata.yaml",
            source / "_conf_schema.json",
            source / "requirements.txt",
        ]:
            shutil.copyfile(p, pkg / p.name)
        shutil.copytree(source / "pages", pkg / "pages")
        for fp in [root / "data", pkg.parent]:
            (fp / "__init__.py").touch()
        env = {
            k: os.environ[k]
            for k in (
                "PATH",
                "SYSTEMROOT",
                "WINDIR",
                "PATHEXT",
                "COMSPEC",
                "PROCESSOR_ARCHITECTURE",
                "NUMBER_OF_PROCESSORS",
                "SYSTEMDRIVE",
            )
            if k in os.environ
        }
        env.update(
            ASTRBOT_ROOT=d,
            ASTRBOT_RELOAD="0",
            PIP_NO_INDEX="1",
            PIP_DISABLE_PIP_VERSION_CHECK="1",
            PYTHONDONTWRITEBYTECODE="1",
            HOME=d,
            USERPROFILE=d,
            TMP=d,
            TEMP=d,
            APPDATA=d,
            LOCALAPPDATA=d,
            HF_HUB_OFFLINE="1",
            TRANSFORMERS_OFFLINE="1",
            ASTRBOT_LOG_LEVEL="ERROR",
        )
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-X",
                "utf8",
                str(Path(__file__).resolve()),
                str(host),
                "--child",
            ],
            cwd=root,
            env=env,
            check=True,
            timeout=60,
        )


def child(host: Path):
    """Only the temporary copy is visible as the data package."""
    root = Path.cwd()
    if root != Path(os.environ["ASTRBOT_ROOT"]) or not root.name.startswith(
        "um-astrbot4305-"
    ):
        raise RuntimeError("临时目录不匹配")
    sys.path[:0] = [str(root), str(host)]
    bad = []

    def guard(e, a):
        if e in (
            "socket.connect",
            "socket.getaddrinfo",
            "socket.sendto",
            "socket.bind",
        ):
            if sys._getframe(1).f_code.co_name in (
                "_fallback_socketpair",
                "socketpair",
            ):
                return
            bad.append(e)
            raise RuntimeError(e)
        if e in (
            "subprocess.Popen",
            "os.system",
            "os.startfile",
            "os.spawn",
            "os.exec",
        ):
            bad.append(e)
            raise RuntimeError(e)
        if (
            e
            in (
                "open",
                "os.mkdir",
                "os.remove",
                "os.rmdir",
                "os.rename",
                "os.listdir",
                "os.scandir",
            )
            and a
            and isinstance(a[0], (str, bytes))
        ):
            p = Path(os.path.abspath(os.fsdecode(a[0])))
            if p.is_relative_to(host / "data") or (
                e not in ("os.listdir", "os.scandir")
                and (
                    e != "open"
                    or a[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)
                )
                and not p.is_relative_to(root)
                and p.name.lower() != "nul"
            ):
                bad.append((e, p.name))
                raise PermissionError(("isolated", e, p.name))

    sys.addaudithook(guard)
    # Do not import framework modules until cwd, data path and audit hooks are ready.
    import astrbot
    import data

    assert Path(data.__file__).parent == root / "data"
    from astrbot.core.star.star_manager import PluginManager
    from astrbot.api.star import Context
    from astrbot.api.util import get_astrbot_version

    assert Path(astrbot.__file__).resolve().parent == host / "astrbot"
    assert astrbot.__version__ == get_astrbot_version() == "4.30.5"
    print("isolation", get_astrbot_version(), str(root))
    from astrbot.core import astrbot_config, sp
    from zipfile import ZipFile
    import yaml

    name = NAME
    pkg = root / "data/plugins" / name
    astrbot_config.update(
        platform=[], provider=[], dashboard={"enable": False}, auto_update=False
    )
    config = root / "data/config"
    config.mkdir(exist_ok=True)
    (config / (name + "_config.json")).write_text(
        json.dumps(
            dict(
                plugin_updates=dict(
                    auto_update=False,
                    interval_hours=0,
                    check_on_startup=False,
                    restart_mode=False,
                    send_changelog_to_admin=False,
                ),
                framework_updates=dict(
                    enabled=True,
                    auto_update=False,
                    schedule_enabled=False,
                    send_changelog_to_admin=False,
                    check_on_startup=False,
                ),
                notifications=dict(admin_sid_list=[]),
            )
        ),
        encoding="utf8",
    )

    async def run():
        ctx = Context(asyncio.Queue(), astrbot_config, *[Mock() for i in range(9)])
        manager = PluginManager(ctx, astrbot_config)
        assert Path(manager.plugin_store_path) == pkg.parent
        manager.reserved_plugin_path = str(root / "builtins")
        (root / "builtins").mkdir()
        manager._ensure_plugin_requirements = AsyncMock()
        manager._check_plugin_dept_update = AsyncMock()
        sp.global_get = AsyncMock(side_effect=lambda key, default=None, **kw: default)
        sp.get_async = AsyncMock(
            side_effect=lambda *args, **kwargs: args[-1] if len(args) > 3 else None
        )
        sp.range_get_async = AsyncMock(return_value={})
        sp.global_put = AsyncMock()
        sp.put_async = AsyncMock()
        result = await manager.load(specified_dir_name=name)
        print("manager.load", result)
        assert result[0]
        star = ctx.get_registered_star(name)
        assert (
            star.initialized and Path(star.module.__file__).resolve() == pkg / "main.py"
        )
        print("dev path", star.module.__file__)
        print(
            "registered",
            len(star.star_handler_full_names),
            len(ctx.registered_web_apis),
        )
        m = star.star_cls
        assert m._maintenance.root.is_relative_to(root)
        assert (
            not m._startup_task
            and not m._astrbot_startup_task
            and not m.plugin_auto_update
            and not m.astrbot_auto_update
            and not m.admin_sid_list
        )
        assert len(ctx.registered_web_apis) == 4
        from astrbot.core.star.star_manager import PluginDependencyError

        class Text(str):
            def use_t2i(self, flag):
                return self

        req = NS(username="offline", json=AsyncMock())
        plugin_id = star.plugin_id
        local = dict(
            name=star.name,
            author=star.author,
            root_dir_name=star.root_dir_name,
            version=star.version,
            repo=star.repo,
            install_source=dict(install_method="market", market_plugin_id=plugin_id),
        )
        next_version = f"v{int(star.version.lstrip('vV').split('.')[0]) + 1}.0.0"
        entry = dict(
            name=star.name, author=star.author, version=next_version, repo=star.repo
        )
        data = {"$meta": {"schema_version": 1}, plugin_id: entry}
        client = object.__new__(star.module.DashboardClient)
        client.core_update_check_url = "check"
        client.core_update_releases_url = "releases"

        async def fake_get(method, url, **kw):
            assert method == "GET"
            return {
                "data": {
                    "check": {"version": "v4.30.5", "has_new_version": True},
                    "releases": [
                        {"tag_name": v}
                        for v in ("v4.32.0-beta.2", "V4.33.0", "4.33.1", "v4.31.0")
                    ],
                }[url]
            }

        client._request = AsyncMock(side_effect=fake_get)
        client.get_installed_plugins = AsyncMock(return_value=[local])
        m._get_dashboard_client = AsyncMock(return_value=client)
        m._fetch_online_plugins = AsyncMock(return_value=data)
        m._fetch_custom_source = AsyncMock(
            return_value={
                **entry,
                "repo_url": star.repo,
                "ref": "main",
                "commit_sha": "a" * 40,
                "download_url": "https://example.test/archive.zip",
                "dependencies": {},
            }
        )
        m._perform_plugin_change = AsyncMock(
            side_effect=AssertionError("never install")
        )
        m.send_message_to_admin = AsyncMock(side_effect=AssertionError("never send"))
        page = m._manager_page
        page_module = sys.modules[page.__class__.__module__]
        event = NS(plain_result=Text, message_str="插件更新计划")

        async def plan():
            return [str(x) async for x in m.check_plugins_command(event)][-1]

        def body(response):
            return json.loads(response.body)

        async def page_action(action):
            req.json.return_value = {"action": action}
            res = await page.action()
            return body(res)["state"]

        with patch.object(page_module, "request", req):
            assert body(await page.overview())["items"][0]["name"] == name
            assert "市场" in await plan()
            state = await page_action("check")
            item = state["items"][0]
            assert item["available"] and "dependency_note" not in item
            local["install_source"] = {
                "install_method": "github",
                "repo": star.repo + "/tree/test",
            }
            assert "市场" in await plan()
            local["install_source"] = {
                "install_method": "market",
                "market_plugin_id": star.repo.removeprefix("https://github.com/"),
                "repo": star.repo,
            }
            assert "市场" in await plan()
            entry["repo"] = star.repo + "_renamed"
            assert "市场" in await plan()
            entry["repo"] = star.repo
            m._fetch_custom_source.assert_not_awaited()
            m.custom_plugin_sources = [{"plugin": name, "repo": star.repo}]
            assert "自定义源" in await plan()
            m.custom_plugin_sources = []
            local["install_source"] = {
                "install_method": "repository",
                "repo": star.repo,
                "schema_version": 1,
            }
            assert "原仓库" in await plan()
            local["install_source"] = {
                "install_method": "market",
                "market_plugin_id": plugin_id,
            }
            entry["version"] = star.version
            assert "没有发现" in await plan()
            entry.update(version=next_version, dependencies={"team/lib": ">=1"})
            assert "市场" in await plan()
            item = (await page_action("check"))["items"][0]
            assert item["available"] and not item["blocked"]
            # Exercise the real Core ZIP path in the disposable tree. The missing
            # provider must be rejected before the old source is replaced.
            archive = root / "missing-provider.zip"
            manifest = pkg / "metadata.yaml"
            original = manifest.read_bytes()
            proposed = yaml.safe_load(original)
            proposed.update(version=next_version, dependencies=entry["dependencies"])
            with ZipFile(archive, "w") as bundle:
                bundle.writestr(f"{name}/metadata.yaml", yaml.safe_dump(proposed))
                bundle.writestr(
                    f"{name}/main.py", "raise AssertionError('unexpected load')"
                )
            try:
                await manager.install_plugin_from_file(str(archive))
            except PluginDependencyError as exc:
                assert "team/lib" in str(exc), str(exc)
            else:
                raise AssertionError("Core must reject the missing provider")
            assert (
                manifest.read_bytes() == original
                and ctx.get_registered_star(name) is star
            )
            local.update(author="", version="", repo="", failed=True)
            m._fetch_online_plugins.return_value = {
                "fork/" + name: {**entry, "author": "fork", "dependencies": {}}
            }
            repair = await m.get_need_update_plugins_list(repair_target=name)
            assert not repair.repair_candidate and repair.source_errors
            framework = (await page_action("framework_check"))["framework_plan"]
            assert framework["target"] == "v4.31.0"
            with patch.dict(os.environ, {"ASTRBOT_CLI": "1"}):
                assert (await m.framework_check())["blocked"]
            assert client._request.await_count == 4
            print(
                "PASS: plan market/custom/repository/empty; page preview + native ZIP dependency rejection; wrong author broken; pinned stable + CLI"
            )
        m._perform_plugin_change.assert_not_awaited()
        m.send_message_to_admin.assert_not_awaited()
        await manager._terminate_plugin(star)
        print("terminated")

    asyncio.run(run())

    assert not bad, bad
    print("isolated framework checks passed")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("请勿禁用断言")
    if len(sys.argv) == 2:
        launch(Path(sys.argv[1]).resolve())
    elif len(sys.argv) == 3 and sys.argv[2] == "--child":
        child(Path(sys.argv[1]).resolve())
    else:
        raise SystemExit("usage: python -B tests/check_astrbot.py ASTRBOT_SOURCE_ROOT")
