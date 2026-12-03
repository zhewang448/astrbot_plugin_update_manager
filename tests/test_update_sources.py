import asyncio
import importlib
import logging
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, patch


def load_plugin():
    package_name = "_update_manager_under_test"
    package = ModuleType(package_name)
    package.__path__ = [str(Path(__file__).resolve().parents[1])]
    modules = {package_name: package}
    for name in (
        "astrbot",
        "astrbot.api",
        "astrbot.api.event",
        "astrbot.api.message_components",
        "astrbot.api.star",
        "astrbot.core",
        "astrbot.core.config",
        "astrbot.core.config.astrbot_config",
        "astrbot.core.star",
        "astrbot.core.star.context",
        "astrbot.core.utils",
        "astrbot.core.utils.version_comparator",
    ):
        module = modules[name] = ModuleType(name)
        module.__path__ = []
        parent, _, child = name.rpartition(".")
        if parent:
            setattr(modules[parent], child, module)

    def decorator(*_args, **_kwargs):
        return lambda wrapped: wrapped

    def compare_version(left, right):
        left = tuple(map(int, left.split(".")))
        right = tuple(map(int, right.split(".")))
        return (left > right) - (left < right)

    api = modules["astrbot.api"]
    api.logger = logging.getLogger(__name__)
    api.sp = SimpleNamespace(global_get=AsyncMock(return_value={}))
    api.event.AstrMessageEvent = api.event.MessageChain = object
    api.event.filter = SimpleNamespace(
        command=decorator,
        permission_type=decorator,
        PermissionType=SimpleNamespace(ADMIN=1),
    )
    api.star.Context = api.star.Star = api.star.StarTools = object
    api.star.register = decorator
    modules["astrbot.core.star.context"].Context = object
    modules["astrbot.core.config.astrbot_config"].AstrBotConfig = dict
    modules[
        "astrbot.core.utils.version_comparator"
    ].VersionComparator = SimpleNamespace(compare_version=compare_version)

    with patch.dict(sys.modules, modules):
        return (
            importlib.import_module(f"{package_name}.main"),
            importlib.import_module(f"{package_name}.plugin_utils"),
        )


main, utils = load_plugin()

PARSER = "astrbot_plugin_parser"
ORIGINAL_ID = f"饰乐/{PARSER}"
FORK_ID = f"chq201019/{PARSER}"
ORIGINAL_REPO = f"https://github.com/Zhalstar/{PARSER}"
FORK_REPO = f"https://github.com/chq201019/{PARSER}"
ROLLCALL = "astrbot_plugin_usst_rollcall"
ROLLCALL_REPO = f"https://github.com/zhewang448/{ROLLCALL}"
MARKET = {
    FORK_ID: {
        "name": PARSER,
        "author": "chq201019",
        "repo": FORK_REPO,
        "version": "1.6.2",
    },
    ORIGINAL_ID: {
        "name": PARSER,
        "author": "饰乐",
        "repo": ORIGINAL_REPO,
        "version": "1.6.2",
    },
}


def make_manager(installed):
    manager = object.__new__(main.PluginUpdateManager)
    manager.black_plugin_list = []
    manager.white_plugin_list = []
    manager.custom_plugin_sources = []
    manager.proxy_address = ""
    manager.test_mode = False
    manager._update_lock = asyncio.Lock()
    dashboard = SimpleNamespace(get_installed_plugins=AsyncMock(return_value=installed))
    manager._get_dashboard_client = AsyncMock(return_value=dashboard)
    manager._fetch_online_plugins = AsyncMock(return_value=MARKET)
    return manager


class MarketIdentityTests(unittest.TestCase):
    def test_homonyms_use_the_original_market_id(self):
        plugin = {"name": PARSER, "install_source": {"market_plugin_id": ORIGINAL_ID}}
        index = utils.build_market_index(MARKET)
        self.assertEqual(
            utils.find_market_entry(plugin, index).entry["repo"], ORIGINAL_REPO
        )
        self.assertEqual(
            utils.find_market_entry({"name": PARSER}, index).status, "ambiguous"
        )

    def test_known_repository_does_not_fall_back_to_the_wrong_fork(self):
        index = utils.build_market_index({FORK_ID: MARKET[FORK_ID]})
        plugin = {"name": PARSER, "repo": ORIGINAL_REPO, "author": "chq201019"}
        self.assertEqual(utils.find_market_entry(plugin, index).status, "not_found")
        plugin["install_source"] = {"market_plugin_id": FORK_ID}
        self.assertEqual(
            utils.find_market_entry(plugin, index).status, "source_conflict"
        )

    def test_github_owner_matches_market_author_alias(self):
        index = utils.build_market_index(MARKET)
        match = utils.find_market_entry({"name": PARSER, "author": "Zhalstar"}, index)
        self.assertEqual(match.matched_by, "repository_owner")
        self.assertEqual(match.entry["repo"], ORIGINAL_REPO)


class UpdateSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_plugin_uses_original_market_and_exact_directory(self):
        directory = f"{PARSER}-old"
        registry = "https://example.com/plugins.json"
        manager = make_manager(
            [
                {
                    "name": PARSER,
                    "root_dir_name": directory,
                    "version": "1.6.2",
                    "failed": True,
                    "install_source": {
                        "install_method": "market",
                        "market_plugin_id": ORIGINAL_ID,
                        "registry_url": registry,
                        "repo": ORIGINAL_REPO,
                    },
                }
            ]
        )
        result = await manager.get_need_update_plugins_list()
        self.assertEqual(result.failed_plugins, [directory])
        self.assertEqual(result.updates, [])
        self.assertEqual(manager._fetch_online_plugins.await_args.args[1], registry)

        calls = []

        async def update_plugin(plugin_name, proxy, *, repo_url, failed_dir_name):
            calls.append((plugin_name, repo_url, failed_dir_name))

        manager.context = SimpleNamespace(
            _star_manager=SimpleNamespace(update_plugin=update_plugin)
        )
        repair = await manager.get_need_update_plugins_list(repair_target=directory)
        await manager._apply_plugin_update(repair.repair_candidate)
        self.assertEqual(calls, [(PARSER, ORIGINAL_REPO, directory)])

    async def test_unlisted_plugin_compares_its_verified_github_commit(self):
        manager = make_manager(
            [{"name": ROLLCALL, "repo": ROLLCALL_REPO, "version": "v0.3.3"}]
        )
        commit = "a" * 40
        download = f"{ROLLCALL_REPO}/archive/{commit}.zip"
        manager._fetch_custom_source = AsyncMock(
            return_value={
                "name": ROLLCALL,
                "repo": ROLLCALL_REPO,
                "repo_url": ROLLCALL_REPO,
                "version": "v0.3.4",
                "download_url": download,
                "ref": "main",
                "commit_sha": commit,
            }
        )
        result = await manager.get_need_update_plugins_list()
        binding = manager._fetch_custom_source.await_args.args[1]
        self.assertEqual(binding.repo_url, ROLLCALL_REPO)
        self.assertEqual(result.not_found, [])
        self.assertEqual(result.updates[0]["download_url"], download)
        self.assertEqual(result.updates[0]["source_type"], "repository")

    async def test_dashboard_unavailable_keeps_older_astrbot_check_working(self):
        manager = make_manager([])
        manager._get_dashboard_client.side_effect = OSError
        manager.context = SimpleNamespace(
            get_all_stars=lambda: [SimpleNamespace(name=PARSER, version="1.6.1")]
        )
        sources = {
            PARSER: {"install_method": "market", "market_plugin_id": ORIGINAL_ID}
        }
        with patch.object(main.sp, "global_get", AsyncMock(return_value=sources)):
            result = await manager.get_need_update_plugins_list()
        self.assertTrue(result.installed_list_unavailable)
        self.assertEqual(result.updates[0]["repository_url"], ORIGINAL_REPO)
