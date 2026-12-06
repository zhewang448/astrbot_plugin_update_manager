import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from test_update_sources import (
    FORK_ID,
    FORK_REPO,
    MARKET,
    ORIGINAL_REPO,
    PARSER,
    make_manager,
    utils,
)

OLD_REPO = f"https://github.com/Zhalslar/{PARSER}"
OLD_ID = f"Zhalslar/{PARSER}"
NEW_ID = f"Zhalstar/{PARSER}"


class RenamedGitHubOwnerTests(unittest.TestCase):
    def test_only_the_github_owner_segment_changes(self):
        for url, expected in [
            (OLD_REPO.lower(), ORIGINAL_REPO),
            (
                f"https://proxy.test/{OLD_REPO}/tree/topic",
                f"https://proxy.test/{ORIGINAL_REPO}/tree/topic",
            ),
            (
                f"https://codeload.github.com/Zhalslar/{PARSER}/zip/main",
                f"https://codeload.github.com/Zhalstar/{PARSER}/zip/main",
            ),
            (
                f"https://astrbot-plugins-s3.astrbot.app/plugins/Zhalslar/{PARSER}.zip",
                None,
            ),
            (f"https://mirror.test/copy?repo={OLD_REPO}", None),
            (f"https://github.com/other/{PARSER}/tree/Zhalslar/new", None),
        ]:
            with self.subTest(url=url):
                self.assertEqual(utils.migrate_github_owner_url(url), expected or url)
        self.assertEqual(
            utils.normalize_repo(OLD_REPO), utils.normalize_repo(ORIGINAL_REPO)
        )
        self.assertEqual(
            utils.normalize_github_url_to_archive(
                f"{OLD_REPO}/archive/refs/tags/v1.0.zip"
            ),
            ("Zhalstar", PARSER, f"{ORIGINAL_REPO}/archive/refs/tags/v1.0.zip"),
        )

    def test_old_market_id_can_identify_the_original_among_homonyms(self):
        index = utils.build_market_index(MARKET)
        for market_id in (OLD_ID, NEW_ID):
            with self.subTest(market_id=market_id):
                match = utils.find_market_entry(
                    {"name": PARSER, "install_source": {"market_plugin_id": market_id}},
                    index,
                )
                self.assertEqual(match.entry["repo"], ORIGINAL_REPO)
        self.assertEqual(
            utils.find_market_entry({"name": PARSER}, index).status, "ambiguous"
        )
        self.assertEqual(
            utils.find_market_entry(
                {
                    "name": PARSER,
                    "repo": OLD_REPO,
                    "install_source": {"market_plugin_id": FORK_ID},
                },
                index,
            ).status,
            "source_conflict",
        )
        self.assertEqual(
            utils.find_market_entry({"name": PARSER, "repo": FORK_REPO}, index).entry[
                "repo"
            ],
            FORK_REPO,
        )

    def test_custom_source_uses_new_owner_without_changing_the_selected_branch(self):
        bindings, _, errors = utils.parse_custom_source_bindings(
            [{"plugin": PARSER, "repo": OLD_REPO, "branch": "topic/current"}]
        )
        self.assertEqual(errors, [])
        self.assertEqual(bindings[PARSER].repo_url, ORIGINAL_REPO)
        self.assertEqual(bindings[PARSER].branch, "topic/current")


class RenamedGitHubOwnerUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_market_update_passes_new_repo_and_archive_to_astrbot(self):
        manager = make_manager(
            [
                {
                    "name": PARSER,
                    "version": "1.6.1",
                    "repo": OLD_REPO,
                    "install_source": {
                        "install_method": "market",
                        "market_plugin_id": OLD_ID,
                    },
                }
            ]
        )
        manager._fetch_online_plugins.return_value = {
            FORK_ID: MARKET[FORK_ID],
            f"饰乐/{PARSER}": {
                **MARKET[f"饰乐/{PARSER}"],
                "repo": OLD_REPO,
                "download_url": f"{OLD_REPO}/archive/refs/tags/v1.6.2.zip",
            },
        }
        result = await manager.get_need_update_plugins_list()
        self.assertEqual(len(result.updates), 1)
        update = result.updates[0]
        self.assertEqual(update["repository_url"], ORIGINAL_REPO)

        async def native_update(plugin_name, proxy, *, repo_url, download_url):
            self.assertEqual(plugin_name, PARSER)
            self.assertEqual(repo_url, ORIGINAL_REPO)
            self.assertEqual(
                download_url, f"{ORIGINAL_REPO}/archive/refs/tags/v1.6.2.zip"
            )

        manager.context = SimpleNamespace(
            _star_manager=SimpleNamespace(update_plugin=native_update)
        )
        await manager._apply_plugin_update(update)

        async def legacy_update(plugin_name, proxy):
            self.fail("legacy update would fall back to the broken repository URL")

        manager.context._star_manager.update_plugin = legacy_update
        with self.assertRaisesRegex(RuntimeError, "无法使用本次确认的插件来源"):
            await manager._apply_plugin_update(update)

    async def test_repository_install_checks_new_owner_with_old_remote_metadata(self):
        manager = make_manager(
            [
                {
                    "name": PARSER,
                    "version": "1.6.1",
                    "repo": OLD_REPO,
                    "install_source": {
                        "install_method": "repository",
                        "repo": OLD_REPO,
                    },
                }
            ]
        )
        manager._fetch_online_plugins.return_value = {FORK_ID: MARKET[FORK_ID]}
        commit = "a" * 40
        manager._fetch_json_cached = AsyncMock(
            side_effect=[{"default_branch": "main"}, {"sha": commit}]
        )
        manager._fetch_text_cached = AsyncMock(
            return_value=f"name: {PARSER}\nversion: v1.6.2\nrepo: {OLD_REPO}\n"
        )

        result = await manager.get_need_update_plugins_list()
        self.assertEqual(result.source_errors, [])
        self.assertEqual(
            result.updates[0]["download_url"], f"{ORIGINAL_REPO}/archive/{commit}.zip"
        )
        api_urls = [call.args[1] for call in manager._fetch_json_cached.await_args_list]
        api_repo = f"https://api.github.com/repos/Zhalstar/{PARSER}"
        self.assertEqual(api_urls, [api_repo, f"{api_repo}/commits/main"])
        self.assertEqual(
            manager._fetch_text_cached.await_args.args[1],
            f"{api_repo}/contents/metadata.yaml?ref={commit}",
        )
