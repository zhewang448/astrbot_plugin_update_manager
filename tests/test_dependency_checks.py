"""Offline tests using loaded StarMetadata-shaped records and raw market data."""

from types import SimpleNamespace

import pytest
from packaging.specifiers import SpecifierSet

from dependency_checks import PluginDependencyIndex


TARGET = {"name": "demo", "author": "Team", "root_dir_name": "installed"}
PROPOSED = {"version": "v2.0", "dependencies": {"Team/lib": ">=1,<3"}}


def star(name="lib", version="v1.1", deps=None, **fields):
    return SimpleNamespace(
        plugin_id=f"team/{name}",
        version=version,
        dependencies={k: SpecifierSet(v) for k, v in (deps or {}).items()},
        **fields,
    )


@pytest.mark.parametrize(
    "stars, reason",
    [
        ([], "缺失"),
        ([star(initialized=False)], "未初始化"),
        ([star(activated=False)], "禁用"),
        ([star(), star()], "多个"),
        ([star(version="3.0")], "不满足"),
        ([star(version="invalid")], "不满足"),
        ([star(deps={"team/missing": ">=1"})], "team/missing"),
        ([star(deps={"team/demo": ">=1"})], "循环"),
    ],
)
def test_forward_failures(stars, reason):
    error, _ = PluginDependencyIndex(stars).check(TARGET, PROPOSED)
    assert reason in error


@pytest.mark.parametrize(
    "fields", [{}, {"dependencies": ["old"]}, {"dependencies": None}]
)
def test_legacy_provider_and_inactive_duplicates(fields):
    legacy = SimpleNamespace(author="Team", name="lib", version="1.0", **fields)
    index = PluginDependencyIndex(
        [legacy, star(activated=False), star(initialized=False)]
    )
    assert index.check(TARGET, PROPOSED) == ("", "")


def test_disabled_target_skips_forward_checks_but_not_enabled_sibling():
    index = PluginDependencyIndex(
        [
            star("demo", root_dir_name="installed", activated=False),
            star("demo", root_dir_name="other", activated=True),
        ]
    )
    assert index.check(TARGET, PROPOSED) == ("", "")
    error, _ = index.check({**TARGET, "root_dir_name": "other"}, PROPOSED)
    assert "缺失" in error


def test_target_identity_from_root_detects_deep_cycle_without_author():
    stars = [
        star("demo", root_dir_name="installed"),
        star(deps={"team/middle": ">=1"}),
        star("middle", deps={"team/demo": ">=1"}),
    ]
    error, _ = PluginDependencyIndex(stars).check(
        {"root_dir_name": "installed"}, PROPOSED
    )
    assert "循环" in error


def test_diamond_checks_both_constraints_without_reporting_a_cycle():
    index = PluginDependencyIndex([star(), star("other", deps={"team/lib": ">=1"})])
    deps = {"team/lib": "<3", "team/other": ">=1"}
    assert index.check(TARGET, {"dependencies": deps}) == ("", "")
    deps["team/lib"] = ">=2"
    error, _ = index.check(TARGET, {"dependencies": deps})
    assert "team/lib" in error and ">=2" in error


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        {7: ">1"},
        {"bad": ">=1"},
        {"team/lib/fork": ">=1"},
        {"team/": ">1"},
        {"team/lib": 1},
        {"team/lib": ""},
        {"team/lib": "*"},
    ],
)
def test_malformed_remote_dependencies_block(raw):
    error, _ = PluginDependencyIndex([star()]).check(TARGET, {"dependencies": raw})
    assert "依赖" in error


@pytest.mark.parametrize(
    "key", [" team/lib", "team /lib", "team/ lib", "team/lib ", "team/li\x00b"]
)
def test_reject_malformed_id_before_lookup(key):
    error, _ = PluginDependencyIndex([star()]).check(
        TARGET, {"dependencies": {key: ">=1"}}
    )
    assert "ID" in error


def test_case_only_duplicates_do_not_silently_override_a_constraint():
    deps = {"Team/Lib": "<1", "team/lib": ">=1"}
    error, _ = PluginDependencyIndex([star()]).check(TARGET, {"dependencies": deps})
    assert "重复" in error


def test_market_omission_is_unknown_but_cannot_hide_reverse_constraint():
    index = PluginDependencyIndex([star("reader", deps={"team/demo": "<2"})])
    assert index.check(TARGET, {"version": "v1.5"}) == ("", "依赖待安装前确认")
    assert index.check(TARGET, {"version": "v1.5", "dependencies": {}}) == ("", "")
    error, _ = index.check(TARGET, {"version": "v2.0"})
    assert "team/reader" in error and "<2" in error


def test_inactive_consumers_do_not_block_the_provider():
    deps = {"team/demo": "<2"}
    index = PluginDependencyIndex(
        [
            star("one", deps=deps, activated=False),
            star("two", deps=deps, initialized=False),
        ]
    )
    assert index.check(TARGET, {"version": "v2", "dependencies": {}}) == ("", "")


def test_many_candidates_share_one_stable_registry_snapshot():
    class Registry:
        scans = 0
        visits = 0

        def __iter__(self):
            self.scans += 1
            for item in stars:
                self.visits += 1
                yield item

    stars = [star(), *(star(f"extra{i}") for i in range(100))]
    registry = Registry()
    index = PluginDependencyIndex(registry)
    stars[0].version = "v4"
    stars[0].dependencies["team/missing"] = SpecifierSet(">=1")
    for i in range(100):
        assert index.check({"name": f"extra{i}", "author": "team"}, PROPOSED) == (
            "",
            "",
        )
    assert (registry.scans, registry.visits) == (1, 101)
