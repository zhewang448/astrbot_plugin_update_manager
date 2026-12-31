import asyncio
import importlib
import json
import logging
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

# Keep the scheduler and lazily loaded trigger classes in the same module cache
# when the AstrBot stubs below temporarily replace sys.modules.
import apscheduler.schedulers.asyncio  # noqa: F401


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
    def test_same_repo_does_not_override_different_author(self):
        for strict in (False, True):
            for saved in ("", ORIGINAL_ID):
                with self.subTest(strict=strict, saved=saved):
                    market = {FORK_ID: {**MARKET[FORK_ID], "repo": ORIGINAL_REPO}}
                    if strict:
                        market["$meta"] = {"schema_version": 1}
                    plugin = {
                        "name": PARSER,
                        "author": "饰乐",
                        "repo": ORIGINAL_REPO,
                        "install_source": {"market_plugin_id": saved},
                    }
                    match = utils.find_market_entry(
                        plugin, utils.build_market_index(market)
                    )
                    self.assertIsNone(match.entry)

    def test_schema_v1_uses_manifest_not_reserved_fields_or_legacy_aliases(self):
        plugin = {
            "name": PARSER,
            "author": "饰乐",
            "repo": ORIGINAL_REPO,
            "install_source": {"market_plugin_id": ORIGINAL_ID},
        }
        metadata = {
            **MARKET[ORIGINAL_ID],
            "market_plugin_id": FORK_ID,
            "plugin_id": FORK_ID,
        }
        metadata.pop("name")
        data = {"$meta": {"schema_version": 1}, PARSER: metadata}
        index = utils.build_market_index(data)
        self.assertEqual(set(index.by_id), {ORIGINAL_ID})
        self.assertEqual(
            utils.find_market_entry(plugin, index).entry["_market_id"], ORIGINAL_ID
        )
        self.assertFalse(index.by_repo)
        self.assertFalse(index.by_name)
        for key, entry in [
            (ORIGINAL_ID, MARKET[ORIGINAL_ID]),
            (FORK_ID, MARKET[ORIGINAL_ID]),
        ]:
            with self.subTest(key=key):
                duplicate = utils.build_market_index({**data, key: entry})
                self.assertEqual(
                    utils.find_market_entry(plugin, duplicate).status, "source_conflict"
                )
        for version in (None, True, 2):
            with self.assertRaises(ValueError):
                utils.build_market_index(
                    {"$meta": {"schema_version": version}, **MARKET}
                )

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
    async def test_market_accepts_old_owner_ids_and_same_owner_repo_renames(self):
        market = {"$meta": {"schema_version": 1}, **MARKET}
        installed = []
        for name, author, owner, new_owner, new_repo in [
            (PARSER, "饰乐", "Zhalslar", "Zhalstar", PARSER),
            ("restart", "饰乐", "Zhalstar", "Zhalstar", "restart"),
            ("ncm_player", "TZYCENG", "TZYCeng", "TZYCeng", "tzyc_music"),
        ]:
            old = f"https://github.com/{owner}/{name}"
            installed.append(
                dict(
                    name=name,
                    author=author,
                    version="1",
                    repo=old,
                    install_source=dict(
                        install_method="market",
                        market_plugin_id=f"{owner}/{name}",
                        repo=old,
                    ),
                )
            )
            market[f"{author}/{name}"] = dict(
                name=name,
                author=author,
                version="2",
                repo=f"https://github.com/{new_owner}/{new_repo}",
            )
        manager = make_manager(installed)
        manager._fetch_online_plugins.return_value = market
        result = await manager.get_need_update_plugins_list()
        self.assertEqual(result.source_errors, [])
        self.assertEqual(
            [item["market_id"] for item in result.updates],
            [ORIGINAL_ID, "饰乐/restart", "TZYCENG/ncm_player"],
        )
        self.assertTrue(result.updates[-1]["repository_url"].endswith("/tzyc_music"))

    async def test_market_rejects_other_owner_or_unrelated_saved_id(self):
        plugin = {**MARKET[ORIGINAL_ID], "version": "1"}
        for saved, remote in [(FORK_ID, ORIGINAL_REPO), (ORIGINAL_ID, FORK_REPO)]:
            with self.subTest(saved=saved, remote=remote):
                manager = make_manager(
                    [{**plugin, "install_source": {"market_plugin_id": saved}}]
                )
                manager._fetch_online_plugins.return_value = {
                    "$meta": {"schema_version": 1},
                    ORIGINAL_ID: {**MARKET[ORIGINAL_ID], "repo": remote},
                }
                result = await manager.get_need_update_plugins_list()
                self.assertFalse(result.updates)
                self.assertTrue(result.source_errors)

    async def test_unused_custom_sources_are_not_check_failures(self):
        manager = make_manager([{"name": "palette"}, {"name": PARSER}])
        manager.black_plugin_list = ["palette"]
        manager.custom_plugin_sources = [
            {"plugin": name, "repo": ORIGINAL_REPO} for name in ("palette", "removed")
        ]
        manager._fetch_custom_source = AsyncMock()
        result = await manager.get_need_update_plugins_list()
        self.assertEqual(result.custom_source_errors, [])
        self.assertEqual(result.status, "ok")
        manager._fetch_custom_source.assert_not_awaited()

    async def test_broken_install_uses_recorded_identity_even_without_local_metadata(
        self,
    ):
        source = {
            "install_method": "market",
            "market_plugin_id": ORIGINAL_ID,
            "repo": ORIGINAL_REPO,
        }
        for entry in (
            {"author": "chq201019", "name": PARSER},
            {"name": PARSER},
            {"name": PARSER, "market_plugin_id": ORIGINAL_ID, "author": "chq201019"},
        ):
            with self.subTest(entry=entry):
                manager = make_manager(
                    [
                        {
                            "name": PARSER,
                            "root_dir_name": "broken",
                            "failed": True,
                            "install_source": source,
                        }
                    ]
                )
                manager._fetch_online_plugins.return_value = {
                    FORK_ID: {**entry, "version": "2.0", "repo": ORIGINAL_REPO}
                }
                manager._fetch_custom_source = AsyncMock()
                result = await manager.get_need_update_plugins_list(
                    repair_target="broken"
                )
                self.assertIsNone(result.repair_candidate)
                self.assertFalse(result.updates)
                self.assertIn("身份", result.source_errors[0]["error"])
                manager._fetch_custom_source.assert_not_awaited()

    async def test_nonmarket_inventory_never_queries_default_market(self):
        for method in ("repository", "git", "url", "upload", "unknown"):
            with self.subTest(method=method):
                source = {
                    "schema_version": 1,
                    "install_method": method,
                    "repo": ORIGINAL_REPO + "/tree/preview",
                    "download_url": "https://example.test/previous.zip",
                }
                plugin = {
                    **MARKET[ORIGINAL_ID],
                    "install_source": source,
                    "version": "1.0",
                }
                manager = make_manager([plugin])
                manager._fetch_custom_source = AsyncMock(
                    return_value={
                        **MARKET[ORIGINAL_ID],
                        "repo_url": ORIGINAL_REPO,
                        "ref": "preview",
                        "commit_sha": "a" * 40,
                        "download_url": ORIGINAL_REPO + "/archive/latest.zip",
                    }
                )
                result = await manager.get_need_update_plugins_list()
                manager._fetch_online_plugins.assert_not_awaited()
                if method in ("upload", "unknown"):
                    manager._fetch_custom_source.assert_not_awaited()
                    self.assertFalse(result.updates)
                    self.assertIn("绑定", result.source_errors[0]["error"])
                    manager.custom_plugin_sources = [
                        {"plugin": PARSER, "repo": ORIGINAL_REPO}
                    ]
                    checked = await manager.get_need_update_plugins_list()
                    self.assertEqual(checked.updates[0]["source_type"], "custom")
                    manager._fetch_online_plugins.assert_not_awaited()
                else:
                    self.assertEqual(result.updates[0]["source_type"], "repository")
                    self.assertEqual(
                        manager._fetch_custom_source.await_args.args[1].branch,
                        "preview",
                    )

    async def test_dashboard_inventory_avoids_repeated_registry_scans(self):
        registry = "https://registry.test/official"
        data = {"$meta": {"schema_version": 1}}
        installed = []
        for i in range(120):
            name = f"p_{i}"
            key = f"owner/{name}"
            data[key] = {
                "name": name,
                "author": "owner",
                "version": "2",
                "repo": f"https://github.com/owner/{name}",
            }
            installed.append(
                {
                    **data[key],
                    "version": "1",
                    "root_dir_name": name,
                    "install_source": {
                        "registry_url": registry,
                        "market_plugin_id": key,
                        "install_method": "market",
                    },
                }
            )
        manager = make_manager(installed)
        manager.context = SimpleNamespace(get_all_stars=Mock(return_value=[]))
        manager._fetch_online_plugins.return_value = data
        manager._fetch_custom_source = AsyncMock()
        with patch.object(
            main, "build_market_index", wraps=utils.build_market_index
        ) as build:
            result = await manager.get_need_update_plugins_list()
            build.assert_called_once()
        manager.context.get_all_stars.assert_not_called()
        manager._fetch_online_plugins.assert_awaited_once()
        self.assertEqual(manager._fetch_online_plugins.await_args.args[1], registry)
        manager._fetch_custom_source.assert_not_awaited()
        self.assertEqual(len(result.updates), len(installed))
        self.assertTrue(all("dependency_note" not in item for item in result.updates))

    async def test_github_repair_defers_dependencies_but_still_checks_identity(self):
        manager = make_manager(
            [
                {
                    **MARKET[ORIGINAL_ID],
                    "version": "1.0",
                    "failed": True,
                    "root_dir_name": "old",
                }
            ]
        )
        manager.custom_plugin_sources = [{"plugin": PARSER, "repo": ORIGINAL_REPO}]
        manager._fetch_json_cached = AsyncMock(
            side_effect=[{"default_branch": "main"}, {"sha": "a" * 40}] * 2
        )
        manager._fetch_text_cached = AsyncMock(
            side_effect=[
                f'name: {PARSER}\nversion: "2"\nauthor: 饰乐\ndependencies:\n  team/provider: ">=1"',
                f'name: {PARSER}\nversion: "2"\nauthor: fork',
            ]
        )
        result = await manager.get_need_update_plugins_list(repair_target="old")
        self.assertEqual(result.repair_candidate["name"], PARSER)
        self.assertFalse(result.checked[0]["blocked"])
        result = await manager.get_need_update_plugins_list(repair_target="old")
        self.assertIn("author/name", result.checked[0]["blocked"])
        self.assertIsNone(result.repair_candidate)
        self.assertFalse(result.updates)
        manager._fetch_online_plugins.assert_not_awaited()

    async def test_registries_are_bounded_deduplicated_and_preserve_input_order(self):
        urls = [f"https://registry.test/{i}" for i in range(8)]
        installed = [
            {
                "name": PARSER,
                "version": "1.0",
                "root_dir_name": str(i),
                "install_source": {
                    "registry_url": url,
                    "market_plugin_id": ORIGINAL_ID,
                },
            }
            for i, url in enumerate([*urls, urls[0]])
        ]
        manager = make_manager(installed)
        active = peak = 0

        async def fetch(_session, url, *, no_proxy=False):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0)
                if url == urls[0]:
                    await asyncio.sleep(0)
                if url == urls[1]:
                    raise OSError("offline")
                return MARKET
            finally:
                active -= 1

        manager._fetch_online_plugins.side_effect = fetch
        result = await manager.get_need_update_plugins_list(no_proxy=True)
        calls = manager._fetch_online_plugins.await_args_list
        self.assertCountEqual([call.args[1] for call in calls], urls)
        self.assertTrue(all(call.kwargs["no_proxy"] for call in calls))
        self.assertEqual(peak, 5)
        self.assertEqual(result.status, "partial")
        self.assertEqual(
            [row["root_dir_name"] for row in result.updates],
            [str(i) for i in range(len(installed)) if i != 1],
        )

    async def test_repair_keeps_verified_identity_when_local_version_is_missing(self):
        manager = make_manager(
            [
                {
                    "name": PARSER,
                    "root_dir_name": "broken",
                    "failed": True,
                    "install_source": {"market_plugin_id": ORIGINAL_ID},
                }
            ]
        )
        result = await manager.get_need_update_plugins_list(repair_target="broken")
        self.assertEqual(result.repair_candidate["market_id"], ORIGINAL_ID)
        self.assertFalse(result.repair_candidate["blocked"])
        self.assertTrue(result.checked[0]["blocked"])
        self.assertEqual(manager._format_check_notes(result).count("版本号无法比较"), 1)
        self.assertFalse(result.updates)

        manager._maintenance = SimpleNamespace(read=lambda: {"locks": {PARSER: "1.0"}})
        locked = await manager.get_need_update_plugins_list(repair_target="broken")
        self.assertIsNone(locked.repair_candidate)
        self.assertIn("锁定", locked.checked[0]["blocked"])

    async def test_conflicting_custom_bindings_never_reopen_market_lookup(self):
        manager = make_manager(
            [{"name": PARSER, "version": "1.6.1", "repo": ORIGINAL_REPO}]
        )
        manager.custom_plugin_sources = [
            {"plugin": PARSER, "repo": repo} for repo in (ORIGINAL_REPO, FORK_REPO)
        ]
        manager._fetch_custom_source = AsyncMock()

        with patch.object(main.aiohttp, "ClientSession") as session:
            result = await manager.get_need_update_plugins_list(reinstall_target=PARSER)
        session.assert_not_called()
        self.assertIsNone(result.repair_candidate)
        self.assertEqual(result.custom_source_errors[0]["plugin"], PARSER)
        manager._fetch_online_plugins.assert_not_awaited()
        manager._fetch_custom_source.assert_not_awaited()

    async def test_registry_failures_and_identity_conflicts_do_not_fall_back(self):
        offline = "https://example.com/offline.json"
        manager = make_manager(
            [
                {
                    "name": PARSER,
                    "repo": repo,
                    "version": "1.6.1",
                    "install_source": {
                        "registry_url": registry,
                        "market_plugin_id": key,
                    },
                }
                for registry, key, repo in [
                    (offline, ORIGINAL_ID, ORIGINAL_REPO),
                    (offline, FORK_ID, FORK_REPO),
                    ("", FORK_ID, ORIGINAL_REPO),
                    ("", "missing", f"https://github.com/other/{PARSER}"),
                    (main.MARKET_URLS[0], ORIGINAL_ID, ORIGINAL_REPO),
                ]
            ]
        )

        async def fetch(_session, registry_url=""):
            return None if registry_url == offline else MARKET

        manager._fetch_online_plugins.side_effect = fetch
        manager._fetch_custom_source = AsyncMock()
        result = await manager.get_need_update_plugins_list()
        self.assertEqual(manager._fetch_online_plugins.await_count, 2)
        manager._fetch_custom_source.assert_not_awaited()
        self.assertTrue(result.market_fetch_failed)
        self.assertEqual(result.status, "partial")
        self.assertEqual([row["market_id"] for row in result.updates], [ORIGINAL_ID])
        self.assertEqual(len(result.source_errors), 1)
        self.assertIn("不一致", result.source_errors[0]["error"])
        self.assertCountEqual(result.ambiguous[0]["candidates"], [ORIGINAL_ID, FORK_ID])
        self.assertEqual(result.not_found, [])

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
            get_all_stars=Mock(
                return_value=[SimpleNamespace(name=PARSER, version="1.6.1")]
            )
        )
        sources = {
            PARSER: {"install_method": "market", "market_plugin_id": ORIGINAL_ID}
        }
        with patch.object(main.sp, "global_get", AsyncMock(return_value=sources)):
            result = await manager.get_need_update_plugins_list()
        manager.context.get_all_stars.assert_called_once()
        self.assertTrue(result.installed_list_unavailable)
        self.assertEqual(result.updates[0]["repository_url"], ORIGINAL_REPO)


class RepositoryInstallSourceTests(unittest.IsolatedAsyncioTestCase):
    calendar = "astrbot_plugin_ark_calendar"
    repo = f"https://github.com/zhewang448/{calendar}"

    def make_branch_install(self, *, failed=False, repo=None, source_url=None):
        return {
            "name": self.calendar,
            "root_dir_name": self.calendar,
            "version": "v1.4.1",
            "repo": repo if repo is not None else self.repo,
            "failed": failed,
            "install_source": {
                "install_method": "repository",
                "repo": source_url or f"{self.repo}/tree/test",
                "download_url": "https://example.com/last-reinstall.zip",
            },
        }

    def mock_repository(self, manager, version="v1.4.1"):
        commit = "a" * 40
        remote = {
            "name": self.calendar,
            "repo": self.repo,
            "repo_url": self.repo,
            "version": version,
            "download_url": f"{self.repo}/archive/{commit}.zip",
            "ref": "test",
            "commit_sha": commit,
        }
        manager._fetch_custom_source = AsyncMock(return_value=remote)
        return remote

    async def test_github_install_uses_manifest_for_updates_and_original_ref_for_repair(
        self,
    ):
        plugin = self.make_branch_install()
        plugin["install_source"].update(
            install_method="github", schema_version=1, download_url=""
        )
        plugin["author"] = "bushikq"
        manager = make_manager([plugin])
        manager._fetch_online_plugins.return_value = {
            "$meta": {"schema_version": 1},
            self.calendar: {"author": "bushikq", "version": "1.5", "repo": self.repo},
        }
        self.mock_repository(manager)
        result = await manager.get_need_update_plugins_list()
        self.assertEqual(result.source_errors, [])
        self.assertEqual(result.updates[0]["source_type"], "market")
        manager._fetch_custom_source.assert_not_awaited()
        plugin["failed"] = True
        repair = await manager.get_need_update_plugins_list(repair_target=self.calendar)
        self.assertEqual(repair.repair_candidate["source_ref"], "test")
        manager._fetch_online_plugins.assert_awaited_once()

    async def test_shared_fetch_revalidates_each_install_and_expires_after_scan(self):
        manager = make_manager(
            [
                self.make_branch_install(),
                dict(self.make_branch_install(), root_dir_name="old", version="1.0"),
                {"name": "other", "version": "1.0"},
            ]
        )
        manager.custom_plugin_sources = [{"plugin": "other", "repo": self.repo}]

        async def fetch_text(_session, url, **kwargs):
            if url.endswith("/commits/main"):
                return json.dumps({"sha": "a" * 40})
            if "/contents/metadata.yaml?" in url:
                return f"name: {self.calendar}\nversion: v1.4.1\nrepo: {self.repo}"
            return '{"default_branch": "main"}'

        manager._fetch_text_cached = AsyncMock(side_effect=fetch_text)

        result = await manager.get_need_update_plugins_list()
        # Default branch, commit SHA and metadata: one lookup each for all installs.
        self.assertEqual(manager._fetch_text_cached.await_count, 3)
        self.assertEqual(len(result.checked), 2)
        self.assertEqual([row["root_dir_name"] for row in result.updates], ["old"])
        self.assertEqual(result.custom_source_errors[0]["plugin"], "other")
        self.assertIn("插件名", result.custom_source_errors[0]["error"])

        manager._fetch_text_cached.side_effect = main.GitHubRequestError(404)
        retry = await manager.get_need_update_plugins_list()
        self.assertEqual(manager._fetch_text_cached.await_count, 4)
        self.assertEqual(retry.checked, [])
        self.assertEqual(retry.unavailable_repositories, [self.calendar] * 2)
        self.assertEqual(retry.custom_source_errors[0]["plugin"], "other")
        self.assertIn("404", retry.custom_source_errors[0]["error"])

    async def test_different_branches_and_release_channel_are_not_coalesced(self):
        manager = make_manager(
            [
                self.make_branch_install(),
                {"name": "preview", "version": "1.0"},
                {"name": "published", "version": "1.0"},
            ]
        )
        manager.custom_plugin_sources = [
            {"plugin": "preview", "repo": self.repo, "branch": "preview"},
            {"plugin": "published", "repo": self.repo, "channel": "release"},
        ]
        remote = self.mock_repository(manager, version="1.4.2")

        async def fetch(_session, binding):
            ref = binding.branch or (
                "v1.4.2" if binding.channel == "release" else "main"
            )
            return {**remote, "name": binding.plugin, "ref": ref}

        manager._fetch_custom_source.side_effect = fetch
        result = await manager.get_need_update_plugins_list()
        self.assertEqual(manager._fetch_custom_source.await_count, 3)
        self.assertEqual(
            {row["name"]: row["source_ref"] for row in result.updates},
            {self.calendar: "main", "preview": "preview", "published": "v1.4.2"},
        )

    async def test_check_uses_market_instead_of_previous_repository_download(self):
        manager = make_manager(
            [
                self.make_branch_install(
                    source_url="https://github.com/temporary/calendar/tree/test"
                )
            ]
        )
        market_zip = "https://example.com/published-calendar.zip"
        manager._fetch_online_plugins.return_value = {
            f"bushikq/{self.calendar}": {
                "name": self.calendar,
                "repo": self.repo,
                "version": "1.4.2",
                "download_url": market_zip,
            }
        }
        self.mock_repository(manager)

        result = await manager.get_need_update_plugins_list()
        self.assertEqual(result.not_found, [])
        self.assertEqual(result.source_errors, [])
        self.assertEqual(len(result.updates), 1)
        self.assertEqual(result.updates[0]["source_type"], "market")
        self.assertEqual(result.updates[0]["download_url"], market_zip)
        manager._fetch_custom_source.assert_not_awaited()

    async def test_market_miss_uses_declared_repository_without_reinstall_branch(self):
        manager = make_manager([self.make_branch_install()])
        self.mock_repository(manager, version="v1.4.2")["ref"] = "main"

        result = await manager.get_need_update_plugins_list()
        binding = manager._fetch_custom_source.await_args.args[1]
        self.assertEqual(binding.repo_url, self.repo)
        self.assertEqual(binding.branch, "")
        self.assertEqual(result.updates[0]["source_type"], "repository")
        self.assertEqual(result.updates[0]["source_ref"], "main")

    async def test_missing_declared_repo_does_not_use_previous_download_as_fallback(
        self,
    ):
        manager = make_manager([self.make_branch_install(repo="")])
        self.mock_repository(manager)

        result = await manager.get_need_update_plugins_list()
        self.assertEqual([p["name"] for p in result.not_found], [self.calendar])
        manager._fetch_custom_source.assert_not_awaited()

    async def test_explicit_custom_source_keeps_its_configured_branch(self):
        manager = make_manager([self.make_branch_install()])
        manager.custom_plugin_sources = [
            {"plugin": self.calendar, "repo": self.repo, "branch": "test"}
        ]
        self.mock_repository(manager, version="v1.4.2")

        result = await manager.get_need_update_plugins_list()
        binding = manager._fetch_custom_source.await_args.args[1]
        self.assertEqual(binding.branch, "test")
        self.assertEqual(result.updates[0]["source_type"], "custom")
        manager._fetch_online_plugins.assert_not_awaited()

    async def test_repair_uses_original_tree_ref_and_commit_download(self):
        manager = make_manager(
            [
                self.make_branch_install(
                    failed=True,
                    repo="",
                    source_url=f"{self.repo}/tree/team%2Ftest",
                )
            ]
        )
        remote = self.mock_repository(manager)
        remote["ref"] = "team/test"

        result = await manager.get_need_update_plugins_list(repair_target=self.calendar)
        binding = manager._fetch_custom_source.await_args.args[1]
        self.assertEqual(binding.repo_url, self.repo)
        self.assertEqual(binding.branch, "team/test")
        self.assertEqual(result.repair_candidate["source_ref"], "team/test")
        self.assertEqual(
            result.repair_candidate["download_url"], remote["download_url"]
        )
        manager._fetch_online_plugins.assert_not_awaited()
