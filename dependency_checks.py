"""Preflight an update against one read-only snapshot of loaded AstrBot plugins."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from packaging.specifiers import SpecifierSet
from packaging.version import Version

if __package__:
    from .plugin_utils import plugin_identity
else:  # Standalone offline checks.
    from plugin_utils import plugin_identity


def _matches(version: str, constraint: SpecifierSet) -> bool:
    try:
        return Version(version) in constraint
    except ValueError:
        return False


@dataclass(frozen=True)
class _Provider:
    version: str
    dependencies: dict[str, SpecifierSet]


class PluginDependencyIndex:
    """Index providers and their live consumers once per update scan."""

    def __init__(self, stars: Iterable[object]):
        self._providers: dict[str, list[_Provider]] = {}
        self._consumers: dict[str, list[tuple[str, SpecifierSet]]] = {}
        self._disabled: set[str] = set()
        self._uninitialized: set[str] = set()
        self._roots: dict[str, tuple[str, bool]] = {}
        for star in stars:
            key = str(getattr(star, "plugin_id", "") or "").strip().lower()
            if not key:
                key = plugin_identity(
                    getattr(star, "author", ""), getattr(star, "name", "")
                )
            active = bool(getattr(star, "activated", True))
            root = getattr(star, "root_dir_name", "")
            if root:
                self._roots[root] = key, active
            if not key:
                continue
            if not active:
                self._disabled.add(key)
                continue
            # Legacy stars can lack initialization state and typed requirements.
            if not getattr(star, "initialized", True):
                self._uninitialized.add(key)
                continue
            raw = getattr(star, "dependencies", None)
            deps = {}
            if isinstance(raw, dict):
                for name, spec in raw.items():
                    if isinstance(name, str) and isinstance(spec, SpecifierSet):
                        deps[name.lower()] = spec
            provider = _Provider(str(getattr(star, "version", "") or ""), deps)
            self._providers.setdefault(key, []).append(provider)
            for dependency, spec in deps.items():
                self._consumers.setdefault(dependency, []).append((key, spec))

    def check(self, plugin: dict, metadata: dict) -> tuple[str, str]:
        """Return (blocking error, nonblocking note) for one prospective replacement."""
        key, active = self._roots.get(plugin.get("root_dir_name"), ("", None))
        key = key or plugin_identity(
            plugin.get("author") or metadata.get("author"),
            plugin.get("name") or metadata.get("name"),
        )
        if active is None:
            active = plugin.get(
                "activated", key not in self._disabled or key in self._providers
            )
        note = "" if "dependencies" in metadata else "依赖待安装前确认"
        raw = metadata.get("dependencies", {})
        if not isinstance(raw, dict):
            return "插件依赖 dependencies 必须是对象", ""
        deps = {}
        for name, value in raw.items():
            dependency = ""
            if isinstance(name, str) and name.isprintable():
                author, _, short_name = name.partition("/")
                dependency = plugin_identity(author, short_name)
            if not dependency or dependency != name.lower():
                return "插件依赖 ID 必须为 author/name", ""
            if dependency in deps:
                return f"插件依赖 ID 重复：{dependency}", ""
            if not isinstance(value, str) or not value.strip():
                return f"依赖 {dependency} 的版本要求无效", ""
            try:
                deps[dependency] = SpecifierSet(value)
            except ValueError:
                return f"依赖 {dependency} 的版本要求无效", ""

        if active:
            error = self._check_providers(key, deps)
            if error:
                return error, ""
        # A market entry may omit its own dependencies, but the installed
        # consumers' requirements on the proposed version are still known.
        version = str(metadata.get("version") or "")
        for consumer, spec in self._consumers.get(key, ()):
            if consumer != key and not _matches(version, spec):
                return (
                    f"反向依赖：{consumer} 要求 {key} {spec}，目标版本 {version} 不满足",
                    note,
                )
        return "", note

    def _check_providers(self, target: str, deps: dict[str, SpecifierSet]) -> str:
        pending = list(deps.items())
        visited = set()
        while pending:
            name, spec = pending.pop()
            if name == target:
                return f"检测到循环依赖：{target}"
            providers = self._providers.get(name)
            if not providers:
                if name in self._uninitialized:
                    return f"依赖插件 {name} 未初始化"
                if name in self._disabled:
                    return f"依赖插件 {name} 已禁用"
                return f"依赖插件 {name} 缺失"
            if len(providers) != 1:
                return f"依赖插件 {name} 有多个已启用实例"
            provider = providers[0]
            if not _matches(provider.version, spec):
                return f"依赖插件 {name} {provider.version} 不满足版本要求 {spec}"
            # Visit each provider once but verify every incoming constraint.
            if name not in visited:
                visited.add(name)
                pending.extend(provider.dependencies.items())
        return ""
