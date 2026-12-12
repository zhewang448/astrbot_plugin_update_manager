"""Dashboard actions for the local plugin inventory."""

from __future__ import annotations

import asyncio
import hashlib
import re
from uuid import uuid4
from pathlib import Path
from urllib.parse import quote

import aiohttp
from astrbot.api.web import error_response, json_response, request

from .plugin_utils import (
    extract_changelog_range,
    extract_latest_changelog,
    find_local_changelog,
    parse_github_repo_url,
)


class ManagerPage:
    def __init__(self, manager):
        self.manager = manager
        self.plan_id = ""
        self.checked = {}
        self.updates = {}
        self.notes = ""
        self.busy = asyncio.Lock()
        for method, path, handler in (
            ("GET", "overview", self.overview),
            ("POST", "action", self.action),
            ("GET", "appearance", self.appearance),
            ("POST", "appearance", self.appearance),
        ):
            manager.context.register_web_api(
                f"/astrbot_plugin_update_manager/page/{path}",
                handler,
                [method],
                "Manage installed plugin versions",
            )

    async def appearance(self):
        """Read or save the signed-in user's dashboard color preference.

        Returns:
            The effective mode, or an authentication, input or storage error.
        """
        if not request.username:
            return error_response("请从已登录的管理面板打开。", status_code=403)
        user = hashlib.sha256(request.username.encode("utf-8")).hexdigest()
        path = self.manager._maintenance.root / f"page-appearance-{user}.txt"
        modes = ("auto", "light", "dark")
        try:
            if path.is_symlink():
                raise OSError("Invalid preference path")
            if request.method == "POST":
                payload = await request.json(default={})
                mode = payload.get("mode") if isinstance(payload, dict) else None
                if mode not in modes:
                    return error_response("外观模式无效。", status_code=400)
                temp = path.with_suffix(f".{uuid4().hex}.tmp")
                try:
                    with temp.open("x", encoding="ascii") as handle:
                        handle.write(mode)
                    temp.replace(path)
                finally:
                    temp.unlink(missing_ok=True)
            else:
                try:
                    with path.open("rb") as handle:
                        mode = handle.read(6).decode("ascii", errors="replace")
                except FileNotFoundError:
                    mode = "auto"
        except OSError:
            return error_response("无法读取或保存外观偏好。", status_code=500)
        return json_response({"mode": mode if mode in modes else "auto"})

    def inventory(self):
        """Combine local inventory with the most recent successful check.

        Returns:
            A public projection without credentials or package URLs.
        """
        manager = self.manager
        state = manager.maintenance_snapshot()
        entries = {
            entry["name"]: entry
            for entry in manager._get_local_plugin_preview_entries()
        }
        items = []
        for name, entry in entries.items():
            check = self.checked.get(name, {})
            if str(check.get("version") or "").lstrip("vV") != entry["version"].lstrip(
                "vV"
            ):
                check = {}
            repo = parse_github_repo_url(
                check.get("repository_url") or entry.get("repository_url")
            )
            items.append(
                {
                    "name": name,
                    "label": entry["display_name"] or name,
                    "version": entry["version"],
                    "online": check.get("online_version", ""),
                    "repository": "/".join(repo) if repo else "",
                    "source": check.get("source_type", ""),
                    "ref": check.get("source_ref", ""),
                    "sha": str(check.get("commit_sha") or "")[:10],
                    "blocked": check.get("blocked") or "",
                    "available": bool(
                        check
                        and name in self.updates
                        and not state["locks"].get(name)
                        and not check.get("blocked")
                    ),
                }
            )
        return {
            **state,
            "plan_id": self.plan_id,
            "items": items,
            "notes": self.notes,
            "busy": manager._update_lock.locked(),
        }

    async def overview(self):
        if not request.username:
            return error_response("请从已登录的管理面板打开。", status_code=403)
        return json_response(self.inventory())

    async def action(self):
        """Restrict operations to the server's inventory and verified backup IDs.

        Returns:
            The operation result and the latest local inventory.
        """
        if not request.username:
            return error_response("请从已登录的管理面板打开。", status_code=403)
        body = await request.json(default={})
        if not isinstance(body, dict):
            return error_response("请求格式无效", status_code=400)
        manager = self.manager
        if self.busy.locked() or manager._update_lock.locked():
            return error_response(
                "另一个维护任务正在执行，请稍后刷新。", status_code=409
            )
        async with self.busy:
            action = str(body.get("action", ""))
            name = str(body.get("name", ""))
            entries = {
                item["name"]: item
                for item in manager._get_local_plugin_preview_entries()
            }
            message = ""
            try:
                if action == "check":
                    self.plan_id = ""
                    self.checked.clear()
                    self.updates.clear()
                    self.notes = ""
                    async with manager._update_lock:
                        result = await manager.get_need_update_plugins_list()
                    self.plan_id = uuid4().hex
                    self.checked = {
                        x["name"]: x for x in result.checked if not x.get("failed")
                    }
                    self.updates = {
                        x["name"]: x for x in result.updates if not x.get("failed")
                    }
                    self.notes = re.sub(
                        r"https?://\S+",
                        "[链接已隐藏]",
                        manager._format_check_notes(result),
                        flags=re.I,
                    )
                    message = manager._format_plugin_check_result(result)
                elif action == "update":
                    if not self.plan_id or body.get("plan_id") != self.plan_id:
                        return error_response(
                            "检查结果已失效，请重新检查并确认。", status_code=409
                        )
                    selected = body.get("selected")
                    if (
                        not isinstance(selected, list)
                        or not selected
                        or not all(
                            isinstance(n, str) and n in self.updates and n in entries
                            for n in selected
                        )
                    ):
                        raise ValueError("请先检查更新并选择可更新的插件。")
                    if body.get("confirmed") is not True:
                        raise ValueError("需要确认更新。")
                    self.plan_id = ""
                    message, restart = await manager._check_and_perform_updates(
                        selected=set(selected),
                        expected={n: self.updates[n] for n in selected},
                    )
                    if restart:
                        message = (
                            message.replace("即将重启 AstrBot...", "")
                            + "\n请在 Dashboard 手动重启 AstrBot。"
                        )
                    self.checked.clear()
                    self.updates.clear()
                    self.notes = ""
                elif (
                    action == "unlock"
                    and name in manager.maintenance_snapshot()["locks"]
                ):
                    message = await manager.set_plugin_lock(name, "")
                    self.checked.pop(name, None)
                    self.updates.pop(name, None)
                elif action == "rollback":
                    backup = str(body.get("id", ""))
                    if (
                        body.get("confirmed") is not True
                        or not backup
                        or not any(
                            item["name"] == name and item["id"] == backup
                            for item in manager.maintenance_snapshot()["backups"]
                        )
                    ):
                        raise ValueError("请确认有效的备份。")
                    message = await manager.rollback_plugin(name, backup)
                    self.checked.pop(name, None)
                    self.updates.pop(name, None)
                elif name not in entries:
                    raise ValueError("请刷新列表并重新选择插件。")
                elif action == "lock":
                    message = await manager.set_plugin_lock(name)
                elif action == "backup":
                    message = await manager.backup_plugin(name)
                elif action == "changelog":
                    entry = entries[name]
                    base = Path(
                        manager.context._star_manager.plugin_store_path
                    ).resolve(strict=True)
                    root = base / entry["root_dir_name"]
                    if (
                        root.parent != base
                        or root.is_symlink()
                        or root.resolve() != root
                    ):
                        raise ValueError("本地插件目录无效")
                    path = find_local_changelog(root)
                    local = (
                        extract_latest_changelog(
                            await asyncio.to_thread(
                                path.read_text, encoding="utf-8", errors="replace"
                            )
                        )
                        if path
                        else ""
                    )
                    check = self.checked.get(name, {})
                    if str(check.get("version") or "").lstrip("vV") != entry[
                        "version"
                    ].lstrip("vV"):
                        check = {}
                    github = parse_github_repo_url(
                        check.get("repository_url") or entry.get("repository_url")
                    )
                    remote = ""
                    if github:
                        ref = (
                            check.get("commit_sha") or check.get("source_ref") or "HEAD"
                        )
                        url = f"https://api.github.com/repos/{github[0]}/{github[1]}/contents/CHANGELOG.md?ref={quote(str(ref), safe='')}"
                        try:
                            async with aiohttp.ClientSession(
                                timeout=aiohttp.ClientTimeout(total=12), trust_env=True
                            ) as session:
                                raw = await manager._fetch_text_cached(
                                    session,
                                    url,
                                    accept="application/vnd.github.raw+json",
                                )
                            remote = extract_changelog_range(
                                raw, entry["version"], check.get("online_version") or ""
                            ) or extract_latest_changelog(raw)
                        except Exception:
                            remote = "暂时无法读取目标仓库的 CHANGELOG.md。"
                    return json_response(
                        {
                            "local": local[:6000],
                            "remote": remote[:6000],
                            "ref": str(ref) if github else "",
                        }
                    )
                else:
                    raise ValueError("不支持的维护操作。")
            except ValueError as exc:
                return error_response(
                    re.sub(r"https?://\S+", "[链接已隐藏]", str(exc), flags=re.I),
                    status_code=400,
                )
            except Exception as exc:
                from astrbot.api import logger

                logger.warning(
                    "Plugin page operation %s failed: %s", action, type(exc).__name__
                )
                return error_response(
                    f"操作未完成（{type(exc).__name__}），请检查插件日志。",
                    status_code=500,
                )
            return json_response(
                {
                    "message": re.sub(r"https?://\S+", "[链接已隐藏]", message),
                    "state": self.inventory(),
                }
            )
