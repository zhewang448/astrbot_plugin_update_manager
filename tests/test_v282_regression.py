import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from test_update_sources import (
    MARKET,
    PARSER,
    ROLLCALL,
    ROLLCALL_REPO,
    main,
    make_manager,
    utils,
)


class UpdateReportRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_market_ids_and_repository_404s_in_the_same_scan(self):
        typst = "astrbot_plugin_help_typst"
        calendar = "astrbot_plugin_ark_calendar"
        restart = "astrbot_plugin_restart"
        box = "astrbot_plugin_box"
        video = "astrbot_plugin_videos_analysis"
        portrayal = "astrbot_plugin_portrayal"
        calendar_repo = f"https://github.com/zhewang448/{calendar}"
        typst_repo = f"https://github.com/bylkuse/{typst}"
        missing = [
            (ROLLCALL, ROLLCALL_REPO),
            (box, f"https://github.com/local/{box}"),
            (video, f"https://github.com/old-owner/{video}"),
        ]
        manager = make_manager(
            [
                {"name": typst, "repo": typst_repo, "version": "v0.1.3"},
                {"name": calendar, "repo": calendar_repo, "version": "v1.3.1"},
                {
                    "name": PARSER,
                    "version": "1.6.1",
                    "install_source": {"market_plugin_id": PARSER},
                },
                {
                    "name": restart,
                    "version": "v1.2.1",
                    "author": "饰乐",
                    "install_source": {
                        "install_method": "market",
                        "market_plugin_id": restart,
                        "registry_url": main.MARKET_URLS[1],
                    },
                },
                {
                    "name": portrayal,
                    "version": "1.0.0",
                    "repo": f"https://github.com/Zhalslar/{portrayal}",
                },
                *[
                    {"name": name, "version": "1.0.0", "repo": repo}
                    for name, repo in missing
                ],
            ]
        )
        manager._fetch_online_plugins.return_value = {
            **MARKET,
            f"bylkuse/{typst}": {"name": typst, "repo": typst_repo, "version": "0.1.3"},
            f"bushikq/{calendar}": {
                "name": calendar,
                "repo": calendar_repo,
                "version": "1.4.1",
            },
            f"饰乐/{restart}": {
                "name": restart,
                "author": "饰乐",
                "repo": f"https://github.com/Zhalstar/{restart}",
                "version": "1.2.2",
            },
            f"Zhalslar/{portrayal}": {
                "name": portrayal,
                "repo": f"https://github.com/Zhalstar/{portrayal}",
                "version": "1.1.7",
            },
        }
        manager._fetch_custom_source = AsyncMock(
            side_effect=main.GitHubRequestError(404)
        )
        manager._get_update_report_fields = lambda: ["plugin_id", "version"]

        result = await manager.get_need_update_plugins_list()
        self.assertEqual(
            {item["name"] for item in result.updates}, {calendar, restart, portrayal}
        )
        self.assertEqual([item["name"] for item in result.ambiguous], [PARSER])
        self.assertCountEqual(
            result.unavailable_repositories, [name for name, _ in missing]
        )
        self.assertEqual(result.source_errors, [])
        self.assertEqual(result.status, "partial")
        self.assertEqual(manager._fetch_online_plugins.await_count, 1)
        report = manager._format_plugin_check_result(result)
        self.assertIn("同名匹配存在歧义", report)
        self.assertEqual(report.count("404"), 1)
        self.assertTrue(all(name in report for name, _ in missing))

    async def test_404_response_does_not_include_raw_github_response(self):
        manager = make_manager([])
        manager.github_token = ""
        manager._http_cache = utils.BoundedCache()
        response = AsyncMock()
        response.status = 404
        response.headers = {}
        response.text.return_value = '{"documentation_url":"https://docs.github.com/"}'
        session = SimpleNamespace(get=lambda *args, **kwargs: response)
        response.__aenter__.return_value = response

        with self.assertRaises(main.GitHubRequestError) as error:
            await manager._fetch_text_cached(
                session, "https://api.github.com/repos/owner/repo"
            )

        self.assertEqual(error.exception.status, 404)
        self.assertNotIn("documentation_url", str(error.exception))
        response.text.assert_not_awaited()

    async def test_unreachable_custom_market_is_not_reported_as_missing_entry(self):
        registry = "https://example.com/plugins.json"
        manager = make_manager(
            [{"name": PARSER, "install_source": {"registry_url": registry}}]
        )
        manager._fetch_online_plugins.return_value = None
        result = await manager.get_need_update_plugins_list()
        self.assertEqual(result.status, "fetch_failed")
        self.assertEqual(result.source_errors, [])
        self.assertEqual(result.not_found, [])

    async def test_unlisted_original_repository_can_be_checked_among_market_homonyms(
        self,
    ):
        repo = f"https://github.com/another-owner/{PARSER}"
        manager = make_manager([{"name": PARSER, "repo": repo, "version": "1.6.1"}])
        commit = "a" * 40
        manager._fetch_custom_source = AsyncMock(
            return_value={
                "name": PARSER,
                "version": "1.6.2",
                "repo": repo,
                "repo_url": repo,
                "download_url": f"{repo}/archive/{commit}.zip",
                "ref": "main",
                "commit_sha": commit,
            }
        )

        result = await manager.get_need_update_plugins_list()
        self.assertEqual(result.ambiguous, [])
        self.assertEqual(result.updates[0]["repository_url"], repo)
        self.assertEqual(result.updates[0]["source_type"], "repository")

    async def test_missing_metadata_is_distinct_from_unreachable_repository(self):
        manager = make_manager([])
        manager._fetch_json_cached = AsyncMock(
            side_effect=[{"default_branch": "main"}, {"sha": "a" * 40}]
        )
        manager._fetch_text_cached = AsyncMock(side_effect=main.GitHubRequestError(404))
        with self.assertRaisesRegex(RuntimeError, "目标提交中找不到 metadata") as error:
            await manager._fetch_custom_source(
                None, utils.CustomSourceBinding(PARSER, "owner", "repo")
            )
        self.assertNotIsInstance(error.exception, main.GitHubRequestError)
        self.assertEqual(manager._fetch_text_cached.await_count, 2)

    def test_native_market_id_and_legacy_author_name_are_indexed(self):
        entry = {
            "market_plugin_id": "opaque-market-id",
            "name": PARSER,
            "author": "饰乐",
            "repo": MARKET[f"饰乐/{PARSER}"]["repo"],
        }
        index = utils.build_market_index({"legacy-key": entry})
        for saved_id in ("opaque-market-id", f"饰乐/{PARSER}"):
            plugin = {"install_source": {"market_plugin_id": saved_id}, "name": PARSER}
            match = utils.find_market_entry(plugin, index)
            self.assertEqual(match.status, "matched")
            self.assertEqual(match.entry["repo"], entry["repo"])
