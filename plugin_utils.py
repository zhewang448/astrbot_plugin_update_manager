"""插件市场、自定义更新源和定时配置的纯函数工具。"""

from __future__ import annotations

import re
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse, quote

import yaml


PLUGIN_PREFIX = "astrbot_plugin_"
WEEKDAY_ORDER = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

#: 可以安全套用 GitHub 加速前缀的主机。
#: 刻意不包含 api.github.com：多数加速服务不代理 API 域名，而且 API 请求
#: 会携带 Authorization 头，不应经过第三方中转。
PROXYABLE_GITHUB_HOSTS = frozenset(
    {
        "github.com",
        "raw.githubusercontent.com",
        "codeload.github.com",
        "objects.githubusercontent.com",
    }
)

# GitHub no longer redirects these legacy account URLs.
_GITHUB_OWNER_RENAMES = {"zhalslar": "Zhalstar"}
_GITHUB_OWNER_IN_URL = re.compile(
    r"(?:(?:(?:^|(?<=/))https?://|^)"
    r"(?:(?:www\.)?github\.com|codeload\.github\.com|raw\.githubusercontent\.com)/"
    r"|^(?:ssh://)?git@github\.com[:/])(?P<owner>[A-Za-z0-9-]+)(?=/[^/?#])",
    re.IGNORECASE,
)


CHANGELOG_FILENAMES = (
    "CHANGELOG.md",
    "changelog.md",
    "Changelog.md",
    "CHANGELOG.MD",
    "CHANGELOG",
    "changelog",
    "docs/CHANGELOG.md",
    "docs/changelog.md",
)

UPDATE_REPORT_FIELD_ORDER = (
    "display_name",
    "plugin_id",
    "version",
    "repository_url",
    "author",
)

UPDATE_REPORT_FIELD_LABELS = {
    "display_name": "插件名称",
    "plugin_id": "插件 ID",
    "version": "版本",
    "repository_url": "仓库链接",
    "author": "作者",
}

_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*$")
_VERSION_TOKEN_RE = re.compile(r"v?(\d+(?:\.\d+)+(?:-[0-9A-Za-z.-]+)?)", re.IGNORECASE)


@dataclass
class MarketMatch:
    status: str
    entry: dict[str, Any] | None = None
    candidates: list[str] = field(default_factory=list)
    matched_by: str | None = None


@dataclass
class MarketIndex:
    by_id: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    by_repo: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    by_author_name: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    by_name: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    strict: bool = False
    conflicts: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class CustomSourceBinding:
    plugin: str
    owner: str
    repo: str
    branch: str = ""
    channel: str = "branch"

    @property
    def repo_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repo}"

    @property
    def repo_id(self) -> str:
        return f"{self.owner}/{self.repo}"


def apply_github_proxy(url: str, proxy: str) -> str:
    """为可加速的 GitHub 地址套上 URL 前缀式加速服务。

    只处理 :data:`PROXYABLE_GITHUB_HOSTS` 中的主机；其他地址（含
    api.github.com）原样返回。已经带有加速前缀的地址不会被重复包装。
    """
    target = str(url or "").strip()
    prefix = str(proxy or "").strip().rstrip("/")
    if not target or not prefix:
        return target

    parsed = urlparse(target)
    if parsed.scheme not in ("http", "https"):
        return target
    if parsed.netloc.lower().removeprefix("www.") not in PROXYABLE_GITHUB_HOSTS:
        return target

    # 加速地址本身指向 GitHub 时不做处理，避免出现自我嵌套。
    proxy_parsed = urlparse(prefix if "://" in prefix else f"https://{prefix}")
    if proxy_parsed.netloc.lower().removeprefix("www.") in PROXYABLE_GITHUB_HOSTS:
        return target
    if "://" not in prefix:
        prefix = f"https://{prefix}"

    return f"{prefix}/{target}"


class BoundedCache:
    """带容量上限的 LRU 缓存，用于存放 ETag 和响应体。

    自定义源会把 commit SHA 拼进 URL，上游每发一版就多出一个永不复用的
    键，因此必须限制条目数量，否则长期运行会一直增长。
    """

    def __init__(self, max_entries: int = 128):
        self.max_entries = max(1, int(max_entries))
        self._store: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def get(self, key: str) -> dict[str, Any] | None:
        if key not in self._store:
            return None
        self._store.move_to_end(key)
        return self._store[key]

    def set(self, key: str, value: dict[str, Any]) -> None:
        self._store[key] = value
        self._store.move_to_end(key)
        while len(self._store) > self.max_entries:
            self._store.popitem(last=False)

    def __len__(self) -> int:
        return len(self._store)


def normalize_name(value: object) -> str:
    return str(value or "").strip().lower().replace("-", "_")


def format_update_report(updates: list[dict[str, Any]], selected_fields: object) -> str:
    """按固定字段顺序生成发现插件更新的汇报文本。"""
    selected = {
        str(value).strip()
        for value in (selected_fields if isinstance(selected_fields, list) else [])
    }
    lines = [f"发现 {len(updates)} 个插件需要更新："]
    for index, plugin in enumerate(updates, start=1):
        lines.append(f"{index}.")
        for field_name in UPDATE_REPORT_FIELD_ORDER:
            if field_name not in selected:
                continue
            if field_name == "plugin_id":
                value = plugin.get("name") or "未知"
            elif field_name == "version":
                value = (
                    f"{plugin.get('version') or '未知'} → "
                    f"{plugin.get('online_version') or '未知'}"
                )
            else:
                value = plugin.get(field_name) or "未知"
            lines.append(f"   {UPDATE_REPORT_FIELD_LABELS[field_name]}：{value}")
    return "\n".join(lines)


def normalize_author(value: object) -> str:
    return str(value or "").strip().lower()


def plugin_identity(author: object, name: object) -> str:
    """Return the canonical package ID, never a guessed repository identity."""
    if not isinstance(author, str) or not isinstance(name, str):
        return ""
    author, name = author.strip(), name.strip()
    if not author or not name or re.search(r"[/\x00-\x1f\x7f]", author + name):
        return ""
    return f"{author}/{name}".lower()


def _canonical_github_owner(owner: str) -> str:
    return _GITHUB_OWNER_RENAMES.get(owner.casefold(), owner)


def migrate_github_owner_url(value: object) -> str:
    """Rewrite a renamed GitHub owner in repository and download URLs."""
    url = str(value or "").strip()
    match = _GITHUB_OWNER_IN_URL.search(re.split(r"[?#]", url, maxsplit=1)[0])
    if match is None:
        return url
    start, end = match.span("owner")
    return url[:start] + _canonical_github_owner(url[start:end]) + url[end:]


def normalize_repo(value: object) -> str:
    """将 GitHub 仓库及常见代理、分支 URL 统一为 owner/repo。"""
    raw = unquote(str(value or "").strip()).replace("\\", "/")
    if not raw:
        return ""

    github_match = re.search(
        r"(?<![A-Za-z0-9.-])(?:www\.)?github\.com(?::|/)+"
        r"(?P<owner>[^/?#]+)/(?P<repo>[^/?#]+)",
        raw,
        flags=re.IGNORECASE,
    )
    if github_match:
        owner = _canonical_github_owner(github_match.group("owner")).lower()
        repo = re.sub(r"\.git$", "", github_match.group("repo"), flags=re.I)
        return f"{owner}/{repo.lower()}"

    candidate = raw if "://" in raw else f"https://{raw}"
    parsed = urlparse(candidate)
    host = parsed.netloc.lower().removeprefix("www.")
    parts = [part for part in parsed.path.strip("/").split("/") if part]
    if len(parts) >= 2:
        parts = parts[:2]
    normalized_path = "/".join(parts).lower()
    normalized_path = re.sub(r"\.git$", "", normalized_path, flags=re.I)
    return "/".join(part for part in (host, normalized_path) if part)


def parse_github_repo_url(value: object) -> tuple[str, str] | None:
    """解析标准 GitHub 仓库地址，不接受代理地址和仓库内页面地址。"""
    raw = str(value or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = f"https://{raw}"

    parsed = urlparse(raw)
    host = parsed.netloc.lower().removeprefix("www.")
    parts = [part for part in parsed.path.strip("/").split("/") if part]
    if host != "github.com" or len(parts) != 2:
        return None

    owner = parts[0].strip()
    repo = re.sub(r"\.git$", "", parts[1].strip(), flags=re.I)
    github_name = re.compile(r"^[A-Za-z0-9_.-]+$")
    if not owner or not repo or not github_name.fullmatch(owner):
        return None
    if not github_name.fullmatch(repo):
        return None
    return _canonical_github_owner(owner), repo


def parse_github_repo_ref(value: object) -> tuple[str, str, str] | None:
    """Parse a GitHub repository URL and an optional tree ref."""
    raw = str(value or "").strip()
    if "://" not in raw:
        raw = f"https://{raw}"
    parsed = urlparse(raw)
    parts = parsed.path.strip("/").split("/", 3)
    if len(parts) == 2:
        repo = parse_github_repo_url(raw)
        return (*repo, "") if repo else None
    if len(parts) != 4 or parts[2] != "tree":
        return None
    repo = parse_github_repo_url(
        parsed._replace(path=f"/{parts[0]}/{parts[1]}").geturl()
    )
    ref = unquote(parts[3])
    if not repo or not ref or any(char.isspace() or char == "\x00" for char in ref):
        return None
    return (*repo, ref)


def parse_custom_source_bindings(
    values: object,
) -> tuple[dict[str, CustomSourceBinding], set[str], list[dict[str, str]]]:
    """校验自定义源配置，并返回有效绑定、已占用插件名和错误。"""
    if not isinstance(values, list):
        return {}, set(), [{"plugin": "", "error": "配置不是列表"}]

    bindings: dict[str, CustomSourceBinding] = {}
    claimed_plugins: set[str] = set()
    errors: list[dict[str, str]] = []
    duplicate_plugins: set[str] = set()

    for index, item in enumerate(values, start=1):
        if not isinstance(item, dict):
            errors.append({"plugin": "", "error": f"第 {index} 项不是有效对象"})
            continue

        plugin_value = item.get("plugin")
        if isinstance(plugin_value, list):
            selected = [str(value or "").strip() for value in plugin_value]
            selected = [value for value in selected if value]
            claimed_plugins.update(selected)
            if len(selected) != 1:
                errors.append(
                    {
                        "plugin": ", ".join(selected),
                        "error": "每条绑定必须且只能选择一个本地插件",
                    }
                )
                continue
            plugin = selected[0]
        else:
            plugin = str(plugin_value or "").strip()

        repo_url = str(item.get("repo") or "").strip()
        branch = str(item.get("branch") or "").strip()
        if plugin:
            claimed_plugins.add(plugin)
        if not plugin:
            errors.append({"plugin": "", "error": f"第 {index} 项未选择本地插件"})
            continue
        if plugin in bindings or plugin in duplicate_plugins:
            bindings.pop(plugin, None)
            duplicate_plugins.add(plugin)
            errors.append({"plugin": plugin, "error": "同一个插件只能绑定一个自定义源"})
            continue

        channel = str(item.get("channel") or "branch").strip()
        if channel not in {"branch", "test", "release"}:
            errors.append({"plugin": plugin, "error": "未知更新通道"})
            continue
        if channel == "test":
            branch = "test"
        elif channel == "release":
            branch = ""
        parsed_repo = parse_github_repo_url(repo_url)
        if not parsed_repo:
            errors.append(
                {
                    "plugin": plugin,
                    "error": "仓库地址必须是 https://github.com/owner/repo",
                }
            )
            continue
        if branch and (any(char.isspace() for char in branch) or "\x00" in branch):
            errors.append({"plugin": plugin, "error": "分支名称不能包含空白字符"})
            continue

        owner, repo = parsed_repo
        bindings[plugin] = CustomSourceBinding(
            plugin=plugin,
            owner=owner,
            repo=repo,
            branch=branch,
            channel=channel,
        )

    return bindings, claimed_plugins, errors


def parse_plugin_metadata(value: object) -> dict[str, Any]:
    """解析远端插件 metadata.yaml，并提取更新检查所需字段。"""
    try:
        data = yaml.safe_load(str(value or ""))
    except yaml.YAMLError as exc:
        raise ValueError(f"metadata YAML 解析失败：{exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("metadata 内容不是对象")

    name_value = data.get("name")
    version_value = data.get("version")
    name = name_value.strip() if isinstance(name_value, str) else ""
    version = version_value.strip() if isinstance(version_value, str) else ""
    if not name:
        raise ValueError("metadata 缺少有效的字符串字段 name")
    if not version:
        raise ValueError("metadata 缺少有效的字符串字段 version")

    optional_fields: dict[str, str] = {}
    for field_name in (
        "author",
        "repo",
        "astrbot_version",
        "python_version",
        "requires_python",
    ):
        field_value = data.get(field_name)
        if field_value is None:
            optional_fields[field_name] = ""
        elif isinstance(field_value, str):
            optional_fields[field_name] = field_value.strip()
        else:
            raise ValueError(f"metadata 字段 {field_name} 必须是字符串")

    return {
        "name": name,
        "version": version,
        **optional_fields,
    }


def clean_version(value: object) -> str:
    return re.sub(r"^[vV]", "", str(value or "").strip())


def is_valid_version(value: object) -> bool:
    version = clean_version(value)
    return bool(
        re.fullmatch(
            r"[0-9]+(?:\.[0-9]+)*(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+.+)?",
            version,
        )
    )


def _append_unique(
    index: dict[str, list[dict[str, Any]]],
    key: str,
    entry: dict[str, Any],
) -> None:
    if not key:
        return
    bucket = index.setdefault(key, [])
    entry_id = entry["_market_id"]
    if all(item["_market_id"] != entry_id for item in bucket):
        bucket.append(entry)


def _iter_market_entries(market_data: object):
    if isinstance(market_data, dict):
        for key, value in market_data.items():
            if key == "$meta" or not isinstance(value, dict):
                continue
            yield str(key), value
    elif isinstance(market_data, list):
        for index, value in enumerate(market_data):
            if isinstance(value, dict):
                yield str(value.get("plugin_id") or value.get("id") or index), value


def build_market_index(market_data: object) -> MarketIndex:
    meta = market_data.get("$meta") if isinstance(market_data, dict) else None
    strict = isinstance(meta, dict) and "schema_version" in meta
    if strict and (
        type(meta["schema_version"]) is not int or meta["schema_version"] != 1
    ):
        raise ValueError("不支持的插件市场格式版本")
    index = MarketIndex(strict=strict)
    for fallback_id, raw_entry in _iter_market_entries(market_data):
        if strict:
            # Schema v1: only author/name is authoritative. A bare root key
            # can stand in for a missing name; reserved client IDs cannot.
            author = raw_entry.get("author")
            name = raw_entry.get("name", fallback_id if "/" not in fallback_id else "")
            identity = plugin_identity(author, name)
            if not identity:
                continue
            if fallback_id not in (name, f"{author}/{name}") or identity in index.by_id:
                index.conflicts.add(identity)
                continue
            index.by_id[identity] = [
                {**raw_entry, "name": name, "_market_id": f"{author}/{name}"}
            ]
            continue
        market_id = str(
            raw_entry.get("market_plugin_id")
            or raw_entry.get("plugin_id")
            or raw_entry.get("id")
            or fallback_id
        ).strip()
        key_author, _, key_name = market_id.partition("/")
        name = str(raw_entry.get("name") or key_name or fallback_id).strip()
        author = str(
            raw_entry.get("author") or (key_author if key_name else "")
        ).strip()
        entry = {
            **raw_entry,
            "name": name,
            "author": author,
            "_manifest_id": plugin_identity(
                raw_entry.get("author") or (key_author if key_name == name else ""),
                name,
            ),
            "_market_id": market_id,
        }

        _append_unique(index.by_id, market_id.casefold(), entry)
        repo_url = entry.get("repo")
        _append_unique(index.by_repo, normalize_repo(repo_url), entry)
        github_repo = parse_github_repo_url(repo_url)
        if github_repo:
            owner = github_repo[0].casefold()
            for old_owner, new_owner in _GITHUB_OWNER_RENAMES.items():
                if owner == new_owner.casefold():
                    _append_unique(index.by_id, f"{old_owner}/{name}".casefold(), entry)
                    _append_unique(index.by_id, f"{owner}/{name}".casefold(), entry)
        normalized_name = normalize_name(name)
        normalized_author = normalize_author(author)
        if normalized_author and normalized_name:
            # AstrBot also records author/name for markets with legacy keys.
            _append_unique(index.by_id, f"{author}/{name}".casefold(), entry)
            _append_unique(
                index.by_author_name,
                f"{normalized_author}/{normalized_name}",
                entry,
            )
        _append_unique(index.by_name, normalized_name, entry)

    return index


def _resolve_candidates(
    candidates: list[dict[str, Any]],
    matched_by: str,
) -> MarketMatch | None:
    unique = {entry["_market_id"]: entry for entry in candidates}
    if len(unique) == 1:
        return MarketMatch(
            status="matched",
            entry=next(iter(unique.values())),
            matched_by=matched_by,
        )
    if len(unique) > 1:
        return MarketMatch(
            status="ambiguous",
            candidates=sorted(unique),
            matched_by=matched_by,
        )
    return None


def find_market_entry(local_plugin: dict[str, Any], index: MarketIndex) -> MarketMatch:
    source = local_plugin.get("install_source") or {}
    repo_url = source.get("repo") or local_plugin.get("repo")
    repo = normalize_repo(repo_url)
    saved_id = str(source.get("market_plugin_id") or "").strip()
    if index.strict:
        name = str(local_plugin.get("name") or "").strip().lower()
        local_id = plugin_identity(local_plugin.get("author"), name)
        saved = saved_id.lower()
        identity = local_id or (saved if saved != name else "")
        if identity in index.conflicts or (
            identity and identity.partition("/")[2] != name
        ):
            return MarketMatch(status="source_conflict")
        # Older clients stored the GitHub owner/repo instead of author/name.
        # Resolve that alias against the recorded repository, never a homonym.
        if saved and saved not in (name, identity):
            if (
                saved in index.by_id
                or saved in index.conflicts
                or not repo
                or (normalize_repo(f"https://github.com/{saved}") != repo)
            ):
                return MarketMatch(status="source_conflict")
        candidates = index.by_id.get(identity)
        if not candidates:
            return MarketMatch(status="not_found")
        entry = candidates[0]
        if repo and normalize_repo(entry.get("repo")) != repo:
            # A publisher may rename the repository without changing the plugin ID.
            previous = parse_github_repo_ref(repo_url)
            current = parse_github_repo_ref(entry.get("repo"))
            if not (
                local_id
                and previous
                and current
                and previous[0].lower() == current[0].lower()
            ):
                return MarketMatch(status="source_conflict")
        return MarketMatch(
            status="matched",
            entry=entry,
            matched_by="install_source" if saved_id else "author_name",
        )
    result = _legacy_market_entry(local_plugin, index, repo, saved_id.casefold())
    entry = result.entry
    if not entry:
        return result
    # A legacy alias can locate a candidate, not authorize a different
    # package at the same repository. Some old records only have a repo
    # owner as a key, not a declared metadata.author.
    expected = plugin_identity(local_plugin.get("author"), local_plugin.get("name"))
    actual = entry["_manifest_id"]
    if expected and actual and expected != actual and (repo or saved_id):
        return MarketMatch(status="source_conflict")
    if "/" in saved_id and saved_id.lower() != actual:
        # Known pre-migration GitHub account IDs were aliases, not authors.
        owner, _, saved_name = saved_id.lower().partition("/")
        github = parse_github_repo_url(entry.get("repo"))
        known_alias = (
            github
            and _canonical_github_owner(owner).lower() == github[0].lower()
            and github[0].lower()
            in {new.lower() for new in _GITHUB_OWNER_RENAMES.values()}
            and saved_name == entry["name"].lower()
            and result.matched_by == "install_source"
        )
        if not known_alias:
            return MarketMatch(status="source_conflict")
    return result


def _legacy_market_entry(
    local_plugin: dict[str, Any], index: MarketIndex, repo: str, market_id: str
) -> MarketMatch:
    if market_id:
        candidates = index.by_id.get(market_id, [])
        result = _resolve_candidates(
            [
                entry
                for entry in candidates
                if not repo or normalize_repo(entry.get("repo")) == repo
            ],
            "install_source",
        )
        if result:
            return result
        if candidates:
            return MarketMatch(status="source_conflict")

    author = normalize_author(local_plugin.get("author"))
    name = normalize_name(local_plugin.get("name"))
    aliases = [name]
    if name.startswith(PLUGIN_PREFIX):
        aliases.append(name[len(PLUGIN_PREFIX) :])
    elif name:
        aliases.append(f"{PLUGIN_PREFIX}{name}")

    name_candidates = [
        entry for alias in aliases for entry in index.by_name.get(alias, [])
    ]
    if repo:
        candidates = index.by_repo.get(repo, [])
        result = _resolve_candidates(
            [entry for entry in candidates if normalize_name(entry["name"]) in aliases],
            "repo",
        )
        if result and result.status == "matched":
            return result
        result = _resolve_candidates(candidates, "repo")
        if result:
            return result
    elif author and (not market_id or market_id in aliases):
        result = _resolve_candidates(
            [
                entry
                for alias in aliases
                for entry in index.by_author_name.get(f"{author}/{alias}", [])
            ],
            "author_name",
        )
        if result:
            return result

    if repo or market_id:
        # A stale market ID or an old metadata URL can leave homonyms.
        # Show the candidates without selecting a different repository.
        result = _resolve_candidates(name_candidates, "name")
        if result and result.status == "ambiguous":
            return result
        return MarketMatch(status="not_found")

    if author:
        owner_matches = [
            entry
            for entry in name_candidates
            if (github := parse_github_repo_url(entry.get("repo")))
            and normalize_author(github[0]) == _canonical_github_owner(author).lower()
        ]
        result = _resolve_candidates(owner_matches, "repository_owner")
        if result:
            return result

    result = _resolve_candidates(name_candidates, "name")
    if result:
        return result
    return MarketMatch(status="not_found")


def version_sort_key(value: object) -> tuple[int, ...]:
    """把版本号转成可比较的数字元组，用于截取区间。"""
    cleaned = clean_version(value)
    core = re.split(r"[-+]", cleaned, maxsplit=1)[0]
    parts: list[int] = []
    for chunk in core.split("."):
        try:
            parts.append(int(chunk))
        except ValueError:
            break
    return tuple(parts)


def extract_changelog_range(
    text: object,
    from_version: object,
    to_version: object,
) -> str:
    """截取 (from_version, to_version] 区间内的 CHANGELOG 小节。

    不依赖标题层级或文件结构：扫描所有包含版本号的标题，按版本号大小
    判断是否落在区间内。这样即使文件里小节顺序错乱、或正文标题混在
    版本标题之间，也能得到正确结果。
    """
    content = str(text or "")
    if not content.strip():
        return ""

    lines = content.splitlines()
    sections: list[tuple[tuple[int, ...], int, int]] = []
    current: tuple[tuple[int, ...], int] | None = None

    for line_no, line in enumerate(lines):
        heading = _HEADING_RE.match(line)
        if not heading:
            continue
        token = _VERSION_TOKEN_RE.search(heading.group(2))
        if not token:
            continue
        version_key = version_sort_key(token.group(1))
        if not version_key:
            continue
        if current is not None:
            sections.append((current[0], current[1], line_no))
        current = (version_key, line_no)

    if current is not None:
        sections.append((current[0], current[1], len(lines)))
    if not sections:
        return ""

    low = version_sort_key(from_version)
    high = version_sort_key(to_version)

    selected = [
        (key, start, end)
        for key, start, end in sections
        if (not high or key <= high) and (not low or key > low)
    ]
    # 版本号无法解析时至少给出最新一节，避免整段留空。
    if not selected and high:
        selected = [max(sections, key=lambda item: item[0])]

    selected.sort(key=lambda item: item[0], reverse=True)
    blocks: list[str] = []
    for _, start, end in selected:
        block = "\n".join(lines[start:end]).strip()
        if block:
            blocks.append(block)
    return "\n\n".join(blocks).strip()


def extract_latest_changelog(text: object) -> str:
    """提取 CHANGELOG 中版本号最高的一节。"""
    content = str(text or "")
    if not content.strip():
        return ""

    lines = content.splitlines()
    sections: list[tuple[tuple[int, ...], int, int]] = []
    current: tuple[tuple[int, ...], int] | None = None
    for line_no, line in enumerate(lines):
        heading = _HEADING_RE.match(line)
        if not heading:
            continue
        token = _VERSION_TOKEN_RE.search(heading.group(2))
        if not token:
            continue
        version_key = version_sort_key(token.group(1))
        if not version_key:
            continue
        if current is not None:
            sections.append((current[0], current[1], line_no))
        current = (version_key, line_no)

    if current is not None:
        sections.append((current[0], current[1], len(lines)))
    if not sections:
        return ""

    _, start, end = max(sections, key=lambda item: item[0])
    return "\n".join(lines[start:end]).strip()


def parse_rate_limit_headers(headers: object) -> str:
    """从 GitHub 响应头识别限流，返回可读提示，未限流则返回空串。"""
    getter: Callable[[str], Any] | None = getattr(headers, "get", None)
    if not callable(getter):
        return ""

    remaining = str(getter("X-RateLimit-Remaining") or "").strip()
    if remaining != "0":
        return ""

    limit = str(getter("X-RateLimit-Limit") or "").strip()
    reset_raw = str(getter("X-RateLimit-Reset") or "").strip()
    reset_text = ""
    if reset_raw.isdigit():
        from datetime import datetime, timezone

        reset_at = datetime.fromtimestamp(int(reset_raw), tz=timezone.utc).astimezone()
        reset_text = f"，将于 {reset_at.strftime('%H:%M')} 恢复"

    quota = f"（每小时 {limit} 次）" if limit else ""
    return (
        f"GitHub API 限额已用尽{quota}{reset_text}。"
        "建议在配置页填写 github_token 以提高限额。"
    )


def truncate_text(value: object, max_chars: int, suffix: str = "……（已截断）") -> str:
    """限制单段文本长度，避免超出平台消息上限。"""
    text = str(value or "")
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    keep = max(0, max_chars - len(suffix))
    return text[:keep].rstrip() + suffix


def find_local_changelog(plugin_dir: object) -> Path | None:
    """在插件目录内按常见文件名查找 CHANGELOG。"""
    if not plugin_dir:
        return None
    try:
        base = Path(str(plugin_dir)).resolve()
    except (OSError, ValueError):
        return None
    if not base.is_dir():
        return None

    for filename in CHANGELOG_FILENAMES:
        candidate = base / filename
        try:
            resolved = candidate.resolve()
            # 防止 CHANGELOG 是指向目录外的符号链接。
            resolved.relative_to(base)
        except (OSError, ValueError):
            continue
        if resolved.is_file():
            return resolved
    return None


def normalize_github_url_to_archive(
    url: str, default_branch: str = "main"
) -> tuple[str, str, str] | None:
    """将 GitHub 仓库 URL（含分支/tag/commit）转换为下载地址和元信息。

    支持的输入格式：
        - https://github.com/owner/repo
        - https://github.com/owner/repo/tree/branch-name
        - https://github.com/owner/repo/archive/refs/tags/v1.0.0.zip（已是归档地址，原样返回）
        - github.com/owner/repo（自动补 https://）

    返回 (owner, repo, archive_url) 或 None（无法解析时）。
    archive_url 是可下载的 .zip 地址。

    当输入不带分支/tag 时，使用 default_branch（默认 "main"）。
    调用方可先用 GitHub API 查默认分支，传给这个函数。
    """
    raw = migrate_github_owner_url(url)
    if not raw:
        return None

    # 补全 scheme
    if "://" not in raw:
        raw = f"https://{raw}"

    parsed = urlparse(raw)
    host = parsed.netloc.lower().removeprefix("www.")
    if host != "github.com":
        return None

    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if len(parts) < 2:
        return None

    owner, repo = parts[0], parts[1]
    # 去掉 .git 后缀
    repo = re.sub(r"\.git$", "", repo, flags=re.IGNORECASE)

    if not parse_github_repo_url(f"https://github.com/{owner}/{repo}"):
        raise ValueError("GitHub 仓库地址无效")
    # Preserve signed links and the exact asset selected by the administrator.
    if (len(parts) >= 4 and parts[2] == "archive") or (
        len(parts) >= 6 and parts[2:4] == ["releases", "download"]
    ):
        if not parsed.path.lower().endswith(".zip"):
            raise ValueError("请指定 ZIP 格式的插件安装包")
        return owner, repo, raw

    if len(parts) == 2:
        ref = default_branch
    elif len(parts) >= 4 and parts[2] == "tree":
        ref = unquote("/".join(parts[3:]))
    elif (
        len(parts) == 4
        and parts[2] == "commit"
        and re.fullmatch(r"[a-fA-F0-9]{7,40}", parts[3])
    ):
        ref = parts[3]
    elif len(parts) >= 5 and parts[2:4] == ["releases", "tag"]:
        ref = "refs/tags/" + unquote("/".join(parts[4:]))
    else:
        raise ValueError(
            "无法识别 GitHub 链接，请提供仓库、分支、提交、发行标签或 ZIP 地址"
        )
    if (
        not ref
        or any(c.isspace() for c in ref)
        or any(k in {"", ".", ".."} for k in ref.split("/"))
    ):
        raise ValueError("GitHub 分支、提交或标签无效")
    archive_url = (
        f"https://github.com/{owner}/{repo}/archive/{quote(ref, safe='/')}.zip"
    )
    return owner, repo, archive_url


def parse_check_times(values: object) -> tuple[list[str], list[str]]:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple)):
        return [], [str(values)] if values is not None else []

    valid: set[str] = set()
    invalid: list[str] = []
    for value in values:
        text = str(value or "").strip()
        match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", text)
        if match:
            valid.add(f"{match.group(1)}:{match.group(2)}")
        elif text:
            invalid.append(text)
    return sorted(valid), invalid


def normalize_weekdays(values: object) -> tuple[list[str], list[str]]:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple)):
        return [], [str(values)] if values is not None else []

    selected = {str(value or "").strip().lower() for value in values}
    valid = [day for day in WEEKDAY_ORDER if day in selected]
    invalid = sorted(
        value for value in selected if value and value not in WEEKDAY_ORDER
    )
    return valid, invalid
