"""Local update plans, version pins and verifiable source snapshots."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import os
import tempfile
from collections.abc import Iterator
from urllib.parse import urlparse
import json
import platform
import re
import shutil
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import aiohttp
import yaml
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from .dashboard_client import get_astrbot_version
from .plugin_utils import apply_github_proxy, normalize_repo, plugin_identity


def _check_identity(
    name: str, author: object, expected: str = "", *, required: bool = False
) -> str:
    """Allow incomplete inventory records, but never incomplete package metadata."""
    if not required and (author is None or author == ""):
        return expected
    identity = plugin_identity(author, name)
    if not identity or (expected and identity != expected):
        raise ValueError("插件身份无效或作者与原插件不一致，请核对 author/name")
    return identity


def _registered_identity(plugin, name: str, expected: str = "") -> str:
    if plugin.name != name:
        raise ValueError("已加载插件的名称与预期不一致")
    return _check_identity(name, getattr(plugin, "author", None), expected)


def _verify_installation(installed, plan: dict, expected: str) -> str:
    identity = _registered_identity(installed, plan["name"], expected)
    version = plan.get("version")
    if version and str(installed.version).lstrip("vV") != version.lstrip("vV"):
        raise ValueError("插件版本在检查后发生变化，请重新检查")
    if plan.get("root_dir_name") and installed.root_dir_name != plan["root_dir_name"]:
        raise ValueError("安装目录发生变化，请重新检查")
    return identity


def _package_identity(info: dict, plugin: dict, expected: str, repository: str) -> str:
    """Verify either a staged repository or the already inspected ZIP against a plan."""
    if info.get("name") != plugin["name"]:
        raise ValueError("安装包插件名和本地插件名不一致")
    identity = _check_identity(
        plugin["name"], info.get("author"), expected, required=True
    )
    if (
        info.get("repo")
        and repository
        and normalize_repo(info["repo"]) != normalize_repo(repository)
    ):
        raise ValueError("安装包的仓库与确认的来源不一致")
    target = plugin.get("online_version")
    if target and str(info.get("version")).lstrip("vV") != target.lstrip("vV"):
        raise ValueError("安装包版本与检查结果不一致，请重新检查")
    return identity


def compatibility_error(metadata: dict) -> str:
    """Check the Python and AstrBot constraints supplied by the publisher.

    Args:
        metadata: Marketplace or plugin metadata.

    Returns:
        A blocking reason, or an empty string when no conflict is known.
    """
    for key in ("astrbot_version", "requires_python", "python_version"):
        spec = str(metadata.get(key) or "").strip()
        if not spec:
            continue
        product = "AstrBot" if key == "astrbot_version" else "Python"
        try:
            installed = (
                get_astrbot_version()
                if product == "AstrBot"
                else platform.python_version()
            )
            if not SpecifierSet(spec).contains(Version(installed), prereleases=True):
                return f"{product} {installed} 不满足版本要求 {spec}"
        except (ImportError, ValueError):
            return f"无法检查 {product} 的版本要求 {spec}"
    return ""


def in_window(value: str, now: datetime) -> bool:
    """Evaluate a local maintenance window, including overnight ranges.

    Args:
        value: Empty string or start and end in HH:MM-HH:MM form.
        now: Local wall clock.

    Returns:
        Whether automatic installation is permitted.
    """
    if not value:
        return True
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d-(?:[01]\d|2[0-3]):[0-5]\d", value):
        return False
    start, end = value.split("-")
    minute = now.strftime("%H:%M")
    if start <= end:
        return start <= minute < end
    return minute >= start or minute < end


class MaintenanceStore:
    """Persist only update metadata and source archives, never AstrBot user data."""

    def __init__(self, root: Path, keep: int):
        self.root = root
        self.keep = max(1, min(20, keep))
        self.path = root / "maintenance.json"
        self.backups = root / "backups"

    def read(self) -> dict:
        """Load state, rejecting an unreadable file rather than erasing old pins.

        Returns:
            The persisted state or initial defaults.

        Raises:
            ValueError: A stored field is malformed.
            OSError: The state cannot be read.
        """
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"locks": {}, "history": [], "backups": [], "last_check": ""}
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("locks"), dict)
            or not isinstance(data.get("history"), list)
            or not isinstance(data.get("backups"), list)
        ):
            raise ValueError("维护记录损坏，请先检查 maintenance.json，未覆盖原文件")
        return data

    def save(self, data: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.root / f".maintenance-{uuid4().hex}.tmp"
        try:
            temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def record(
        self, action: str, name: str, version: str, target: str, ok: bool, message: str
    ) -> None:
        self._record(self.read(), action, name, version, target, ok, message)

    def finish_framework(self, state: dict, ok: bool, message: str) -> None:
        """Commit the terminal result and remove its progress marker atomically."""
        state.pop("progress_id", None)
        state.pop("progress_pid", None)
        before, after = state.pop("progress_versions", ["", ""])
        self._record(state, "framework", "AstrBot", before, after, ok, message)

    def _record(
        self,
        state: dict,
        action: str,
        name: str,
        version: str,
        target: str,
        ok: bool,
        message: str,
    ) -> None:
        # Avoid persisting signed download URLs or tokens in errors.
        message = re.sub(r"https?://\S+", "[URL]", message, flags=re.I)
        state["history"].insert(
            0,
            {
                "time": datetime.now().astimezone().isoformat(timespec="seconds"),
                "action": action,
                "name": name,
                "version": version,
                "target": target,
                "ok": ok,
                "message": message[:500],
            },
        )
        del state["history"][200:]
        self.save(state)

    @staticmethod
    def _digest(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _source_files(source: Path) -> Iterator[Path]:
        """Prune ignored trees before descent, without following any links."""
        pending = [source]
        while pending:
            with os.scandir(pending.pop()) as entries:
                for item in entries:
                    if item.name in {
                        ".git",
                        "__pycache__",
                        ".pytest_cache",
                        ".ruff_cache",
                    }:
                        continue
                    path = Path(item.path)
                    if item.is_symlink() or path.resolve(strict=True) != path:
                        raise ValueError("插件包含链接目录或文件，无法安全备份")
                    if item.is_dir(follow_symlinks=False):
                        pending.append(path)
                    elif item.is_file(follow_symlinks=False) and path.suffix not in (
                        ".pyc",
                        ".pyo",
                    ):
                        yield path

    def capture(
        self,
        base: Path,
        directory: str,
        name: str,
        version: str,
        *,
        expected_identity: str = "",
        defer_rotation: bool = False,
    ) -> dict:
        """Archive one installed plugin and retire old snapshots after commit.

        Args:
            base: AstrBot's plugin installation directory.
            directory: Registered relative directory name.
            name: Expected plugin metadata name.
            version: Registered version to verify.
            expected_identity: Known author/name of the registered plugin or plan.
            defer_rotation: Keep the requested rollback snapshot until restoration succeeds.

        Returns:
            The newly persisted snapshot record.

        Raises:
            ValueError: Installation path or identity is inconsistent.
            OSError: Creation or verification failed.
        """
        state = self.read()
        base = base.resolve(strict=True)
        source = base / directory
        if (
            not directory
            or directory in (".", "..")
            or any(c in directory for c in "/\\:")
            or source.is_symlink()
            or source.resolve(strict=True) != source
            or not source.is_dir()
        ):
            raise ValueError("插件安装目录无效，已停止备份和更新")
        info = next(
            (
                source / file
                for file in ("metadata.yaml", "metadata.yml")
                if (source / file).is_file()
            ),
            None,
        )
        if not info or info.is_symlink():
            raise ValueError("缺少插件元数据，无法生成可恢复的源码备份")
        metadata = yaml.safe_load(info.read_text(encoding="utf-8"))
        if not isinstance(metadata, dict) or metadata.get("name") != name:
            raise ValueError("已安装插件的名称与源码不符")
        if not all(
            isinstance(field, str) and field.strip()
            for field in (
                metadata.get("version"),
                metadata.get("author"),
                metadata.get("desc", metadata.get("description")),
            )
        ):
            raise ValueError("本地元数据缺少有效的版本、作者或描述，框架无法从备份恢复")
        if str(metadata.get("version", "")).lstrip("vV") != version.lstrip("vV"):
            raise ValueError("磁盘和已加载插件版本不一致，请先重载")
        identity = _check_identity(
            name, metadata["author"], expected_identity, required=True
        )
        self.backups.mkdir(parents=True, exist_ok=True)
        identifier = uuid4().hex
        archive = self.backups / f"{identifier}.zip"
        try:
            with ZipFile(archive, "x", compression=ZIP_DEFLATED) as output:
                for path in self._source_files(source):
                    relative = path.relative_to(source)
                    output.write(path, f"{directory}/{relative.as_posix()}")
            with ZipFile(archive) as check:
                try:
                    check.getinfo(f"{directory}/{info.name}")
                except KeyError as exc:
                    raise ValueError("备份校验失败") from exc
                if check.testzip():
                    raise ValueError("备份校验失败")
            entry = {
                "id": identifier,
                "name": name,
                "plugin_id": identity,
                "version": version,
                "directory": directory,
                "time": datetime.now().astimezone().isoformat(timespec="seconds"),
                "size": archive.stat().st_size,
                "sha256": self._digest(archive),
            }
            state["backups"].insert(0, entry)
            expired = [] if defer_rotation else self._prune(state, name)
            self.save(state)
        except BaseException:
            archive.unlink(missing_ok=True)
            raise
        # Never remove a previous archive before the new index is durable.
        self._remove_expired(expired)
        return entry

    def rotate(self, name: str) -> None:
        """Apply retention after committing an archive or a successful rollback.

        Args:
            name: Installed plugin whose older backups can now be retired.
        """
        state = self.read()
        expired = self._prune(state, name)
        if expired:
            self.save(state)
            self._remove_expired(expired)

    def _prune(self, state: dict, name: str) -> list[dict]:
        kept, expired = [], []
        count = 0
        for row in state["backups"]:
            if row["name"] == name:
                count += 1
                if count > self.keep:
                    expired.append(row)
                    continue
            kept.append(row)
        state["backups"] = kept
        return expired

    def _remove_expired(self, expired: list[dict]) -> None:
        for row in expired:
            if re.fullmatch(r"[0-9a-f]{32}", row["id"]):
                (self.backups / f"{row['id']}.zip").unlink(missing_ok=True)

    def delete_backups(self, ids: list[str]) -> str:
        """Validate the entire selection before moving any indexed archives."""
        if (
            not isinstance(ids, list)
            or not ids
            or not all(
                isinstance(i, str) and re.fullmatch("[0-9a-f]{32}", i) for i in ids
            )
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("请选择有效且不重复的备份。")
        state = self.read()
        selected = set(ids)
        rows = [row for row in state["backups"] if row["id"] in selected]
        if len(rows) != len(ids) or {row["id"] for row in rows} != selected:
            raise ValueError("备份列表已变更，请刷新后重新选择。")
        if (
            self.backups.is_symlink()
            or self.backups.resolve() != self.root.resolve() / "backups"
        ):
            raise ValueError("备份目录无效。")
        paths = [self.backups / f"{i}.zip" for i in ids]
        for path in paths:
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise ValueError("备份文件路径无效。")

        state["backups"] = [
            row for row in state["backups"] if row["id"] not in selected
        ]
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        state["history"][:0] = [
            dict(
                time=now,
                action="delete_backup",
                name=row["name"],
                version=row["version"],
                target="",
                ok=True,
                message=f"移除备份 {row['id']}",
            )
            for row in rows
        ]
        del state["history"][200:]
        # Restore the original filenames if staging or committing the index fails.
        staged = {}
        try:
            for path in paths:
                temporary = path.with_suffix(f".{uuid4().hex}.pending")
                try:
                    path.rename(temporary)
                except FileNotFoundError:
                    continue  # Also allow clearing stale index entries.
                staged[path] = temporary
            self.save(state)
        except BaseException:
            for path, temporary in staged.items():
                temporary.rename(path)
            raise
        pending = 0
        for temporary in staged.values():
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pending += 1
        message = f"已移除 {len(rows)} 份备份。"
        if pending:
            message += (
                f"有 {pending} 个文件未能清理，请检查 backups 目录中的 .pending 文件。"
            )
        return message

    def stage(
        self, entry: dict, destination: Path, *, expected_identity: str = ""
    ) -> str:
        """Copy a verified snapshot for AstrBot's consuming ZIP installer.

        Args:
            entry: Stored snapshot, selected by name and backup ID.
            destination: Private temporary archive path.
            expected_identity: Installed identity, if available.

        Returns:
            Verified archive identity, including for old snapshots without plugin_id.

        Raises:
            ValueError: The ID, checksum or archived metadata is inconsistent.
        """
        if not re.fullmatch(r"[0-9a-f]{32}", entry["id"]):
            raise ValueError("备份标识无效")
        source = self.backups / f"{entry['id']}.zip"
        if source.is_symlink():
            raise ValueError("备份文件不能是链接")
        shutil.copyfile(source, destination)
        if self._digest(destination) != entry["sha256"]:
            raise ValueError("备份 SHA-256 不匹配，已取消恢复")
        with ZipFile(destination) as archive:
            for filename in ("metadata.yaml", "metadata.yml"):
                key = f"{entry['directory']}/{filename}"
                try:
                    member = archive.getinfo(key)
                except KeyError:
                    continue
                info = yaml.safe_load(archive.read(member))
                if (
                    not isinstance(info, dict)
                    or info.get("name") != entry["name"]
                    or str(info.get("version")).lstrip("vV")
                    != entry["version"].lstrip("vV")
                ):
                    break
                identity = _check_identity(
                    entry["name"], info.get("author"), expected_identity, required=True
                )
                if "plugin_id" in entry and identity != entry["plugin_id"]:
                    raise ValueError("备份中插件身份与维护记录不符")
                error = compatibility_error(info)
                if error:
                    raise ValueError(error)
                return identity
        raise ValueError("备份中的插件身份或版本无效")


class MaintenanceActions:
    """Operations shared by administrator commands and the authenticated page."""

    def maintenance_snapshot(self) -> dict:
        state = (
            self._maintenance.read()
            if self._maintenance
            else {"locks": {}, "history": [], "backups": [], "last_check": ""}
        )
        return {
            "locks": state["locks"],
            "history": state["history"],
            "backups": state["backups"],
            "backup_keep_count": self._maintenance.keep if self._maintenance else 3,
            "last_check": state["last_check"],
            "maintenance_window": self.maintenance_window,
            "framework": self.framework_view(state),
        }

    def _installed_plugin(self, name: str):
        matches = [
            plugin
            for plugin in self.context.get_all_stars()
            if plugin.name == name and not getattr(plugin, "reserved", False)
        ]
        if len(matches) != 1:
            raise ValueError("未找到唯一匹配的已安装第三方插件，请使用完整插件名")
        return matches[0]

    def _failed_identity(self, name: str, directory: str, expected: str = "") -> str:
        """Failed plugins have no registered star; compare any known local metadata."""
        failed = getattr(self.context._star_manager, "failed_plugin_dict", {})
        record = failed.get(directory) if isinstance(failed, dict) else None
        if isinstance(record, dict):
            if record.get("reserved") or (
                record.get("name") and record["name"] != name
            ):
                raise ValueError("加载失败的插件身份与预期不一致")
            return _check_identity(name, record.get("author"), expected)
        return expected

    async def set_plugin_lock(self, name: str, version: str | None = None) -> str:
        """Pin the installed version, or remove a stale pin even after uninstall.

        Args:
            name: Exact registered plugin name.
            version: Installed version to confirm, None for current, empty to unlock.

        Returns:
            A confirmation for the administrator.

        Raises:
            ValueError: The requested version is not installed.
        """
        async with self._update_lock:
            state = self._maintenance.read()
            if version == "":
                if name not in state["locks"]:
                    raise ValueError("此插件未锁定")
                del state["locks"][name]
                message = f"已解除 {name} 的版本锁定。"
            else:
                plugin = self._installed_plugin(name)
                current = str(plugin.version or "").strip()
                if not current or (
                    version is not None
                    and version.strip().lstrip("vV") != current.lstrip("vV")
                ):
                    raise ValueError("只能锁定当前安装版本，请先回滚或安装目标版本")
                state["locks"][name] = current
                message = f"已锁定 {name} 的版本 {current}。"
            self._maintenance.save(state)
            return message

    async def backup_plugin(self, name: str) -> str:
        async with self._update_lock:
            await self._check_background_update()
            plugin = self._installed_plugin(name)
            entry = await asyncio.to_thread(
                self._maintenance.capture,
                Path(self.context._star_manager.plugin_store_path),
                plugin.root_dir_name,
                name,
                str(plugin.version),
                expected_identity=_registered_identity(plugin, name),
            )
            self._maintenance.record(
                "backup", name, entry["version"], "", True, "源码备份完成"
            )
            return f"已备份 {name} {entry['version']}，备份 ID {entry['id']}。仅包含安装目录，不包含独立数据、依赖和配置。"

    async def rollback_plugin(self, name: str, version: str = "") -> str:
        """Restore the requested snapshot through AstrBot's transactional installer.

        Args:
            name: Exact plugin name.
            version: Optional backup ID or version. Defaults to newest backup.

        Returns:
            A reload confirmation with the rollback scope.

        Raises:
            ValueError: The backup or installation is invalid.
            RuntimeError: The framework failed to restore the plugin.
        """
        async with self._update_lock:
            await self._check_background_update()
            state = self._maintenance.read()
            if name in state["locks"]:
                raise ValueError("此插件已锁定，请先解除锁定")
            entry = next(
                (
                    row
                    for row in state["backups"]
                    if row["name"] == name
                    and (
                        not version
                        or row["id"] == version
                        or row["version"].lstrip("vV") == version.lstrip("vV")
                    )
                ),
                None,
            )
            if not entry:
                raise ValueError("找不到指定的源码备份")
            manager = self.context._star_manager
            installed = self.context.get_registered_star(name)
            if installed:
                installed = self._installed_plugin(name)
                if installed.root_dir_name != entry["directory"]:
                    raise ValueError("当前安装目录与备份来源不同，请手动核对")
            elif entry["directory"] != name or name not in getattr(
                manager, "failed_plugin_dict", {}
            ):
                raise ValueError("插件未安装或已更换目录，无法安全地原位恢复")
            current = str(installed.version) if installed else ""
            identity = (
                _registered_identity(installed, name)
                if installed
                else self._failed_identity(name, entry["directory"])
            )
            try:
                with tempfile.TemporaryDirectory(dir=self._maintenance.root) as tmp:
                    archive = Path(tmp) / "restore.zip"
                    # Preserve both archives if rollback fails, even when retention is one.
                    identity = await asyncio.to_thread(
                        self._maintenance.stage,
                        entry,
                        archive,
                        expected_identity=identity,
                    )
                    if installed:
                        await asyncio.to_thread(
                            self._maintenance.capture,
                            Path(manager.plugin_store_path),
                            installed.root_dir_name,
                            name,
                            current,
                            expected_identity=identity,
                            defer_rotation=True,
                        )
                    await manager.install_plugin_from_file(str(archive))
                    restored = self.context.get_registered_star(name)
                    if not restored or str(restored.version).lstrip("vV") != entry[
                        "version"
                    ].lstrip("vV"):
                        raise RuntimeError("插件恢复后的版本核验失败")
                    _registered_identity(restored, name, identity)
                    await asyncio.to_thread(self._maintenance.rotate, name)
            except Exception as exc:
                self._maintenance.record(
                    "rollback", name, current, entry["version"], False, str(exc)
                )
                raise
            message = f"已将 {name} 恢复至 {entry['version']} 并重载。依赖、数据库和用户数据未回滚。"
            self._maintenance.record(
                "rollback", name, current, entry["version"], True, message
            )
            return message

    async def _download_archive(self, url: str, path: Path) -> dict:
        """Inspect the exact bytes that will be passed to the native installer.

        Args:
            url: Final ZIP URL with any requested mirror prefix.
            path: Temporary download destination.

        Returns:
            Validated metadata from the downloaded plugin.

        Raises:
            ValueError: The archive is oversized, invalid or incompatible.
        """
        if urlparse(url).scheme not in {"http", "https"}:
            raise ValueError("插件下载地址必须使用 HTTP 或 HTTPS")
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=180), trust_env=True
        ) as session:
            async with session.get(url) as response:
                if response.status != 200:
                    raise RuntimeError(f"插件安装包下载失败 HTTP {response.status}")
                with path.open("xb") as handle:
                    async for chunk in response.content.iter_chunked(256 * 1024):
                        if handle.tell() + len(chunk) > 256 * 1024**2:
                            raise ValueError("插件安装包超过 256 MiB，已停止下载")
                        handle.write(chunk)

        def inspect_archive():
            # Reject ambiguous or oversized archives before native metadata parsing.
            with ZipFile(path) as archive:
                seen = set()
                total = 0
                for item in archive.infolist():
                    key = item.filename.replace("\\", "/").rstrip("/")
                    total += item.file_size
                    if total > 1024**3 or len(seen) >= 50000:
                        raise ValueError("插件安装包解压后过大或文件数量过多")
                    if (
                        any(part in {"", ".", ".."} for part in key.split("/"))
                        or ":" in key
                        or key in seen
                    ):
                        raise ValueError("插件安装包文件路径无效或重复")
                    if (
                        key.rsplit("/", 1)[-1] in {"metadata.yaml", "metadata.yml"}
                        and item.file_size > 1024**2
                    ):
                        raise ValueError("插件元数据超过 1 MiB")
                    seen.add(key)
            return self.context._star_manager._updater.inspect_plugin_archive(
                str(path)
            )["metadata"]

        info = await asyncio.to_thread(inspect_archive)
        error = compatibility_error(info)
        if error:
            raise ValueError(error)
        return info

    async def _install_repository(
        self, repo_url: str, plugin: dict | None = None, *, expected_identity: str = ""
    ) -> dict | None:
        """Stage a repository once and prevent implicit replacement by an install command.

        Args:
            repo_url: AstrBot-supported repository URL.
            plugin: Confirmed marketplace update, or None for a fresh install.
            expected_identity: Original author/name verified during backup.

        Returns:
            Native installation result.

        Raises:
            ValueError: The staged identity, compatibility or installed state does not match.
            RuntimeError: The framework cannot safely install a staged repository.
        """
        manager = self.context._star_manager
        if not all(
            hasattr(manager, key)
            for key in ("_updater", "_pm_lock", "_install_plugin_from_directory")
        ):
            raise RuntimeError("此框架版本无法安全地预检安装包，请先升级 AstrBot")
        with tempfile.TemporaryDirectory(
            dir=self._maintenance.root, ignore_cleanup_errors=True
        ) as tmp:
            proxy = (
                plugin.get("proxy", self.proxy_address)
                if plugin
                else self.proxy_address
            )
            options = {"target_dir": Path(tmp) / "plugin"}
            if plugin and plugin.get("download_url"):
                options["download_url"] = apply_github_proxy(
                    plugin["download_url"], proxy
                )
            path = await manager._updater.install(repo_url, proxy, **options)
            info = (
                await asyncio.to_thread(manager._updater.inspect_plugin_directory, path)
            )["metadata"]
            name = str(info["name"]).strip()
            if not name.isidentifier():
                raise ValueError("仓库中的插件名称无效")
            error = compatibility_error(info)
            if error:
                raise ValueError(error)
            async with manager._pm_lock:
                if name in self.maintenance_snapshot()["locks"]:
                    raise ValueError("插件版本已锁定，请先解除锁定")
                install = manager._install_plugin_from_directory
                if plugin:
                    identity = _check_identity(
                        plugin["name"], plugin.get("author"), expected_identity
                    )
                    identity = _package_identity(info, plugin, identity, repo_url)
                    if plugin.get("failed"):
                        directory = plugin["root_dir_name"]
                        if (
                            not directory
                            or directory in {".", ".."}
                            or Path(directory).name != directory
                            or directory not in manager.failed_plugin_dict
                        ):
                            raise ValueError("异常插件目录已变化，请重新检查")
                        self._failed_identity(name, directory, identity)
                        return await install(str(path), failed_dir_name=directory)
                    installed = self._installed_plugin(plugin["name"])
                    _verify_installation(installed, plugin, identity)
                    if "expected_plugin" in inspect.signature(install).parameters:
                        return await install(str(path), expected_plugin=installed)
                elif (
                    self.context.get_registered_star(name)
                    or (Path(manager.plugin_store_path) / name).exists()
                ):
                    raise ValueError("该插件已存在，请改用重新安装插件或修复插件")
                return await install(str(path))

    async def _perform_plugin_change(
        self, plugin: dict, action: str, *, archive: Path | None = None
    ) -> None:
        """Validate a plan and restore source after a failed native update.

        Args:
            plugin: Resolved plugin source and local identity.
            action: Operation name recorded in history.
            archive: Optional inspected one-time reinstall package.

        Raises:
            RuntimeError: The update, reload or recovery failed.
            ValueError: The new package conflicts with the selected plugin.
        """
        await self._check_background_update()
        name = plugin["name"]
        if name in self.maintenance_snapshot()["locks"] or plugin.get("blocked"):
            raise ValueError(plugin.get("blocked") or "插件版本已锁定，请先解除锁定")
        manager = self.context._star_manager
        version = plugin.get("version", "")
        target = plugin.get("online_version", "")
        entry = None
        store = self._maintenance
        try:
            identity = _check_identity(name, plugin.get("author"))
            with tempfile.TemporaryDirectory(dir=store.root) as tmp:
                if plugin.get("failed"):
                    if archive is not None:
                        raise ValueError("加载失败的插件须通过修复流程安装")
                    identity = self._failed_identity(
                        name, plugin["root_dir_name"], identity
                    )
                else:
                    installed = self._installed_plugin(name)
                    identity = _verify_installation(installed, plugin, identity)
                    if archive is not None:
                        info = plugin.get("archive_metadata")
                        if not isinstance(info, dict):
                            raise ValueError(
                                "缺少已检查的安装包元数据，无法核对插件身份"
                            )
                    elif plugin.get("download_url"):
                        archive = Path(tmp) / "update.zip"
                        url = apply_github_proxy(
                            plugin["download_url"],
                            plugin.get("proxy", self.proxy_address),
                        )
                        info = await self._download_archive(url, archive)
                    if archive is not None:
                        identity = _package_identity(
                            info, plugin, identity, plugin.get("repository_url", "")
                        )
                        target = str(info["version"])
                    entry = await asyncio.to_thread(
                        store.capture,
                        Path(manager.plugin_store_path),
                        installed.root_dir_name,
                        name,
                        str(installed.version),
                        expected_identity=identity,
                    )
                    identity = entry["plugin_id"]
                if archive:
                    await manager.install_plugin_from_file(str(archive))
                elif plugin.get("failed") and (
                    hasattr(manager, "_install_plugin_from_directory")
                    and "failed_dir_name"
                    in inspect.signature(
                        manager._install_plugin_from_directory
                    ).parameters
                ):
                    # A failed installation has no expected_plugin object.
                    # Inspect the same staged files that Core will install.
                    await self._install_repository(
                        plugin.get("repository_url", ""),
                        plugin,
                        expected_identity=identity,
                    )
                elif not plugin.get("failed") and plugin.get("repository_url"):
                    await self._install_repository(
                        plugin["repository_url"], plugin, expected_identity=identity
                    )
                else:
                    await self._apply_plugin_update(plugin)
                current = self.context.get_registered_star(name)
                if not current or (
                    target and str(current.version).lstrip("vV") != target.lstrip("vV")
                ):
                    raise RuntimeError("更新后未能确认目标版本已加载")
                _registered_identity(current, name, identity)
                target = str(current.version)
        except Exception as exc:
            error = str(exc)
            if entry:
                try:
                    current = self.context.get_registered_star(name)
                    if not current and entry["directory"] != name:
                        raise RuntimeError("目录名与插件名不同，需手动恢复")
                    if current and current.root_dir_name != entry["directory"]:
                        raise RuntimeError("安装目录已改变，需手动恢复")
                    if current:
                        _registered_identity(current, name, identity)
                    else:
                        self._failed_identity(name, entry["directory"], identity)
                    # AstrBot already restores source when its transactional installer fails.
                    # Retry from our verified snapshot only if registration was not restored.
                    if not current or str(current.version) != entry["version"]:
                        with tempfile.TemporaryDirectory(dir=store.root) as tmp:
                            recovery = Path(tmp) / "recovery.zip"
                            await asyncio.to_thread(
                                store.stage, entry, recovery, expected_identity=identity
                            )
                            await manager.install_plugin_from_file(str(recovery))
                        current = self.context.get_registered_star(name)
                        if not current or str(current.version) != entry["version"]:
                            raise RuntimeError("恢复版本核验失败")
                        _registered_identity(current, name, identity)
                        error += "。已恢复更新前源码，依赖和数据库未回滚"
                    else:
                        error += "。仍为原版本，已保留更新前备份"
                except Exception as recovery_error:
                    error += f"。自动恢复失败：{recovery_error}，备份 ID {entry['id']}"
            store.record(action, name, version, target, False, error)
            raise RuntimeError(error) from exc
        store.record(action, name, version, target, True, "插件已加载并核对版本")
