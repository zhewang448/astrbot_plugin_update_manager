from __future__ import annotations

import asyncio
import inspect
import json
import traceback
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import aiohttp
import astrbot.api.message_components as Comp
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from astrbot.api import logger, sp
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, StarTools, register
from astrbot.core.config.astrbot_config import AstrBotConfig
from astrbot.core.utils.version_comparator import VersionComparator

from .dashboard_client import DashboardClient
from .plugin_utils import (
    BoundedCache,
    CustomSourceBinding,
    apply_github_proxy,
    build_market_index,
    clean_version,
    extract_latest_changelog,
    extract_changelog_range,
    find_local_changelog,
    find_market_entry,
    format_update_report,
    is_valid_version,
    migrate_github_owner_url,
    normalize_github_url_to_archive,
    normalize_name,
    normalize_repo,
    normalize_weekdays,
    parse_check_times,
    parse_custom_source_bindings,
    parse_github_repo_ref,
    parse_plugin_metadata,
    parse_rate_limit_headers,
    truncate_text,
)


def _compatible_filter_hook(name: str):
    decorator = getattr(filter, name, None)
    return decorator() if callable(decorator) else (lambda func: func)


# Plugins_Collection 的静态快照已落后于当前市场；不能把它当作可用的更新源，
# 否则网络故障会被误报为插件未上架，甚至拿过期版本参与比较。
MARKET_URLS = (
    "https://cloud.astrbot.app/api/v1/market/plugins.json",
    "https://api.soulter.top/astrbot/plugins",
)
PLUGIN_NAME = "astrbot_plugin_update_manager"
MAX_TOTAL_CHANGELOG_CHARS = 6000
MAX_STATUS_MESSAGE_CHARS = 3000


class GitHubRequestError(RuntimeError):
    def __init__(self, status: int, detail: str = ""):
        self.status = status
        super().__init__(detail or f"GitHub 请求失败（HTTP {status}）")


@dataclass
class UpdateCheckResult:
    status: str
    updates: list[dict[str, Any]] = field(default_factory=list)
    ambiguous: list[dict[str, Any]] = field(default_factory=list)
    not_found: list[dict[str, Any]] = field(default_factory=list)
    invalid_versions: list[dict[str, Any]] = field(default_factory=list)
    custom_source_errors: list[dict[str, Any]] = field(default_factory=list)
    source_errors: list[dict[str, str]] = field(default_factory=list)
    unavailable_repositories: list[str] = field(default_factory=list)
    failed_plugins: list[str] = field(default_factory=list)
    repair_candidate: dict[str, Any] | None = None
    market_fetch_failed: bool = False
    installed_list_unavailable: bool = False


@register(
    PLUGIN_NAME,
    "bushikq",
    "一个用于一键更新和管理所有 AstrBot 插件的工具，支持定时检查",
    "2.8.3",
)
class PluginUpdateManager(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self._config_migrated = False

        self._migrate_legacy_config()

        plugin_config = self._config_section("plugin_updates")
        framework_config = self._config_section("framework_updates")
        notification_config = self._config_section("notifications")
        network_config = self._config_section("network")
        debug_config = self._config_section("debug")

        self.schedule_mode = plugin_config.get("schedule_mode", "interval")
        self.interval_hours = plugin_config.get("interval_hours", 24)
        self.check_weekdays = plugin_config.get(
            "check_weekdays", ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        )
        self.check_times = plugin_config.get("check_times", ["04:00"])
        self.check_on_startup = plugin_config.get("check_on_startup", False)
        self.plugin_auto_update = plugin_config.get("auto_update", True)
        self.proxy_address = str(network_config.get("github_proxy", "") or "").strip()
        self.github_token = str(network_config.get("github_token", "") or "").strip()
        self.test_mode = debug_config.get("test_mode", False)
        self.black_plugin_list = list(plugin_config.get("black_plugin_list", []) or [])
        self.white_plugin_list = list(plugin_config.get("white_plugin_list", []) or [])
        self.admin_sid_list = list(notification_config.get("admin_sid_list", []) or [])
        self.restart_mode = plugin_config.get("restart_mode", False)
        self.astrbot_update_enabled = framework_config.get("enabled", True)
        self.astrbot_include_prerelease = framework_config.get(
            "include_prerelease", False
        )
        self.astrbot_send_changelog_to_admin = framework_config.get(
            "send_changelog_to_admin", True
        )
        try:
            self.astrbot_changelog_forward_threshold = max(
                0,
                int(framework_config.get("changelog_forward_threshold", 100)),
            )
        except (TypeError, ValueError):
            self.astrbot_changelog_forward_threshold = 100
        self.astrbot_auto_update = framework_config.get("schedule_enabled", False)
        self.astrbot_framework_auto_update = framework_config.get("auto_update", True)
        self.astrbot_schedule_mode = framework_config.get("schedule_mode", "interval")
        self.astrbot_interval_hours = framework_config.get("interval_hours", 24)
        self.astrbot_check_weekdays = framework_config.get(
            "check_weekdays",
            ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        )
        self.astrbot_check_times = framework_config.get("check_times", ["04:00"])
        self.astrbot_check_on_startup = framework_config.get("check_on_startup", False)
        self.custom_plugin_sources = list(plugin_config.get("custom_plugin_sources", []) or [])
        self.send_changelog_to_admin = plugin_config.get("send_changelog_to_admin", False)
        self.update_report_fields = list(
            notification_config.get(
                "update_report_fields", ["display_name", "plugin_id", "version"]
            )
            or []
        )
        self._http_cache = BoundedCache(max_entries=128)

        self.dashboard: DashboardClient | None = None
        self.scheduler: AsyncIOScheduler | None = None
        self._startup_task: asyncio.Task | None = None
        self._astrbot_startup_task: asyncio.Task | None = None
        self._pending_restart_task: asyncio.Task | None = None
        self._update_lock = asyncio.Lock()

        self._pending_restart_path = (
            StarTools.get_data_dir(PLUGIN_NAME) / "pending_restart.json"
        )

        if self.proxy_address:
            logger.info(f"使用 GitHub 代理：{self.proxy_address}")

    def _config_section(self, name: str) -> dict[str, Any]:
        section = self.config.get(name)
        return section if isinstance(section, dict) else {}

    def _migrate_legacy_config(self) -> None:
        """把旧版扁平配置迁移到分组配置，兼容已存在的插件配置文件。"""
        sections = {
            "plugin_updates": {
                "schedule_mode": ("schedule_mode", "interval"),
                "interval_hours": ("interval_hours", 24),
                "check_weekdays": (
                    "check_weekdays",
                    ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                ),
                "check_times": ("check_times", ["04:00"]),
                "check_on_startup": ("check_on_startup", False),
                "auto_update": ("plugin_auto_update", True),
                "custom_plugin_sources": ("custom_plugin_sources", []),
                "white_plugin_list": ("white_plugin_list", []),
                "black_plugin_list": ("black_plugin_list", []),
                "restart_mode": ("restart_mode", False),
                "send_changelog_to_admin": ("send_changelog_to_admin", False),
            },
            "framework_updates": {
                "enabled": ("astrbot_update_enabled", True),
                "include_prerelease": ("astrbot_include_prerelease", False),
                "changelog_forward_threshold": (
                    "astrbot_changelog_forward_threshold",
                    100,
                ),
                "send_changelog_to_admin": (
                    "astrbot_send_changelog_to_admin",
                    True,
                ),
                "schedule_enabled": ("astrbot_auto_update", False),
                "auto_update": ("astrbot_auto_update_mode", True),
                "schedule_mode": ("astrbot_schedule_mode", "interval"),
                "interval_hours": ("astrbot_interval_hours", 24),
                "check_weekdays": (
                    "astrbot_check_weekdays",
                    ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                ),
                "check_times": ("astrbot_check_times", ["04:00"]),
                "check_on_startup": ("astrbot_check_on_startup", False),
            },
            "notifications": {
                "admin_sid_list": ("admin_sid_list", []),
                "update_report_fields": (
                    "update_report_fields",
                    ["display_name", "plugin_id", "version"],
                ),
            },
            "network": {
                "github_proxy": ("github_proxy", ""),
                "github_token": ("github_token", ""),
            },
            "debug": {"test_mode": ("test_mode", False)},
        }

        for section_name, fields in sections.items():
            section = self.config.get(section_name)
            if not isinstance(section, dict):
                section = {}
                self.config[section_name] = section
                self._config_migrated = True
            for new_key, (legacy_key, default) in fields.items():
                new_value = section.get(new_key, default)
                legacy_value = self.config.get(legacy_key, default)
                if new_value == default and legacy_value != default:
                    section[new_key] = legacy_value
                    new_value = legacy_value
                    self._config_migrated = True
                if legacy_key in self.config and legacy_value != default:
                    self.config[legacy_key] = default
                    self._config_migrated = True

        if self._config_migrated:
            save_config = getattr(self.config, "save_config", None)
            if callable(save_config):
                try:
                    save_config()
                except Exception as exc:
                    logger.warning(f"更新管理器配置迁移后保存失败：{exc}")

    async def initialize(self):
        self._refresh_plugin_list_schema()
        self._initialize_scheduler()

        if self.restart_mode:
            try:
                self.dashboard = DashboardClient(self.context)
                await self.dashboard.initialize()
                logger.info("插件更新管理器：重启模块已就绪")
            except Exception as exc:
                self.dashboard = None
                logger.error(f"插件更新管理器：重启模块初始化失败：{exc}")

        if self.schedule_mode == "calendar" and self.check_on_startup:
            self._startup_task = asyncio.create_task(
                self._scheduled_update_check(),
                name=f"{PLUGIN_NAME}:startup-check",
            )
        if (
            self.astrbot_update_enabled
            and self.astrbot_auto_update
            and self.astrbot_schedule_mode == "calendar"
            and self.astrbot_check_on_startup
        ):
            self._astrbot_startup_task = asyncio.create_task(
                self._scheduled_astrbot_update(),
                name=f"{PLUGIN_NAME}:astrbot-startup-check",
            )

    async def terminate(self):
        startup_task = self._startup_task
        self._startup_task = None
        if (
            startup_task
            and not startup_task.done()
            and startup_task is not asyncio.current_task()
        ):
            startup_task.cancel()
            with suppress(asyncio.CancelledError):
                await startup_task

        astrbot_startup_task = self._astrbot_startup_task
        self._astrbot_startup_task = None
        if (
            astrbot_startup_task
            and not astrbot_startup_task.done()
            and astrbot_startup_task is not asyncio.current_task()
        ):
            astrbot_startup_task.cancel()
            with suppress(asyncio.CancelledError):
                await astrbot_startup_task

        pending_restart_task = self._pending_restart_task
        self._pending_restart_task = None
        if pending_restart_task and not pending_restart_task.done():
            pending_restart_task.cancel()
            with suppress(asyncio.CancelledError):
                await pending_restart_task

        if self.scheduler and self.scheduler.running:
            self.scheduler.shutdown(wait=False)
            logger.info("定时任务调度器已关闭。")

        if self.dashboard:
            await self.dashboard.terminate()
            logger.info("重启模块连接已断开。")

    @_compatible_filter_hook("on_astrbot_loaded")
    async def on_astrbot_loaded(self):
        """AstrBot 重启完成后，向触发手动重启的会话发送回告。"""
        self._schedule_pending_restart_notification()

    @_compatible_filter_hook("on_platform_loaded")
    async def on_platform_loaded(self):
        """平台加载完成后重试重启完成通知，确保主动发送接口已可用。"""
        self._schedule_pending_restart_notification()

    def _schedule_pending_restart_notification(self) -> None:
        if not self._pending_restart_path.exists():
            return
        if self._pending_restart_task and not self._pending_restart_task.done():
            return
        self._pending_restart_task = asyncio.create_task(
            self._retry_pending_restart_notification(),
            name=f"{PLUGIN_NAME}:pending-restart-notification",
        )

    async def _retry_pending_restart_notification(self) -> None:
        for attempt in range(1, 13):
            await asyncio.sleep(5)
            if await self._notify_pending_restart():
                return
        logger.error("重启完成通知在重试后仍未送达，将保留记录等待下次启动。")

    async def _notify_pending_restart(self) -> bool:
        """尝试发送待发送通知，成功前保留记录以便后续重试。"""
        if not self._pending_restart_path.exists():
            return True

        session = None
        try:
            pending = json.loads(self._pending_restart_path.read_text(encoding="utf-8"))
            session = pending.get("session") if isinstance(pending, dict) else None
            if not isinstance(session, str) or not session.strip():
                raise ValueError("待通知重启会话无效")
            sent = await self.context.send_message(
                session,
                MessageChain([Comp.Plain(text="AstrBot 已重启完成。")]),
            )
            if not sent:
                logger.warning(f"重启完成通知未找到可用平台，会话：{session}")
                return False
        except Exception as exc:
            logger.error(f"重启完成后发送通知失败，会话：{session!r}，异常：{exc!r}")
            return False

        with suppress(OSError):
            self._pending_restart_path.unlink()
        return True

    async def _save_pending_restart(self, session: str) -> None:
        self._pending_restart_path.parent.mkdir(parents=True, exist_ok=True)
        self._pending_restart_path.write_text(
            json.dumps({"session": session}, ensure_ascii=False),
            encoding="utf-8",
        )

    def _clear_pending_restart(self) -> None:
        with suppress(OSError):
            self._pending_restart_path.unlink()

    def _initialize_scheduler(self) -> None:
        self.scheduler = AsyncIOScheduler()
        def add_jobs(
            *,
            mode: object,
            interval: object,
            weekdays_value: object,
            times_value: object,
            job,
            identifier: str,
            label: str,
        ) -> int:
            if mode == "calendar":
                weekdays, invalid_weekdays = normalize_weekdays(weekdays_value)
                check_times, invalid_times = parse_check_times(times_value)
                if invalid_weekdays:
                    logger.warning(f"{label}：已忽略无效星期值：{invalid_weekdays}")
                if invalid_times:
                    logger.warning(
                        f"{label}：已忽略无效检查时间：{invalid_times}，请使用 HH:MM 格式。"
                    )
                if not weekdays or not check_times:
                    logger.warning(f"{label}：日历方式未配置有效的星期和时间。")
                    return 0

                day_of_week = ",".join(weekdays)
                for check_time in check_times:
                    hour, minute = (int(value) for value in check_time.split(":"))
                    self.scheduler.add_job(
                        job,
                        "cron",
                        day_of_week=day_of_week,
                        hour=hour,
                        minute=minute,
                        id=f"calendar_{identifier}_{hour:02d}{minute:02d}",
                        name=f"{label} {check_time}",
                        coalesce=True,
                        max_instances=1,
                        misfire_grace_time=60,
                    )
                logger.info(f"{label}：每周 {day_of_week}，在 {check_times} 执行。")
                return len(check_times)

            try:
                interval_hours = float(interval)
            except (TypeError, ValueError):
                interval_hours = 0
                logger.warning(f"{label}：无效的检查间隔：{interval}")
            if interval_hours <= 0:
                logger.info(f"{label}：间隔为 0，未启用定时任务。")
                return 0

            self.scheduler.add_job(
                job,
                "interval",
                hours=interval_hours,
                id=f"interval_{identifier}",
                name=label,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=60,
            )
            logger.info(f"{label}：每 {interval_hours:g} 小时执行一次。")
            return 1

        job_count = add_jobs(
            mode=self.schedule_mode,
            interval=self.interval_hours,
            weekdays_value=self.check_weekdays,
            times_value=self.check_times,
            job=self._scheduled_update_check,
            identifier="plugin_update",
            label="插件更新定时任务",
        )
        if self.astrbot_update_enabled and self.astrbot_auto_update:
            job_count += add_jobs(
                mode=self.astrbot_schedule_mode,
                interval=self.astrbot_interval_hours,
                weekdays_value=self.astrbot_check_weekdays,
                times_value=self.astrbot_check_times,
                job=self._scheduled_astrbot_update,
                identifier="astrbot_update",
                label="AstrBot 框架更新定时任务",
            )

        if job_count:
            self.scheduler.start()
            for job in self.scheduler.get_jobs():
                logger.info(f"定时任务 {job.id} 下一次执行时间：{job.next_run_time}")
        else:
            self.scheduler = None

    def _refresh_plugin_list_schema(self) -> None:
        schema = getattr(self.config, "schema", None)
        if not isinstance(schema, dict):
            return

        custom_selected: list[str] = []
        for item in self.custom_plugin_sources:
            if not isinstance(item, dict):
                continue
            value = item.get("plugin")
            if isinstance(value, list):
                custom_selected.extend(str(name) for name in value)
            else:
                custom_selected.append(str(value or ""))

        selected = {
            str(name)
            for name in (
                *self.black_plugin_list,
                *self.white_plugin_list,
                *custom_selected,
            )
            if str(name).strip()
        }
        labels_by_name: dict[str, str] = {}
        for plugin in self.context.get_all_stars():
            name = str(getattr(plugin, "name", "") or "").strip()
            if not name or getattr(plugin, "reserved", False):
                continue
            display_name = str(getattr(plugin, "display_name", "") or "").strip()
            author = str(getattr(plugin, "author", "") or "").strip()
            label = display_name if display_name and display_name != name else name
            if display_name and display_name != name:
                label = f"{display_name}（{name}）"
            if author:
                label += f" · {author}"
            labels_by_name[name] = label

        manager = getattr(self.context, "_star_manager", None)
        for directory, record in getattr(manager, "failed_plugin_dict", {}).items():
            if isinstance(record, dict) and not record.get("reserved"):
                name = str(record.get("name") or directory).strip()
                if name:
                    labels_by_name.setdefault(name, f"{name}（加载失败）")

        for name in selected:
            labels_by_name.setdefault(name, f"{name}（当前未加载）")

        options = sorted(labels_by_name, key=str.casefold)
        labels = [labels_by_name[name] for name in options]
        for key in ("white_plugin_list", "black_plugin_list"):
            item_schemas = [schema.get(key)]
            plugin_schema = schema.get("plugin_updates")
            if isinstance(plugin_schema, dict):
                plugin_items = plugin_schema.get("items")
                if isinstance(plugin_items, dict):
                    item_schemas.append(plugin_items.get(key))
            for item_schema in item_schemas:
                if isinstance(item_schema, dict):
                    item_schema["options"] = options
                    item_schema["labels"] = labels

        custom_schemas = [schema.get("custom_plugin_sources")]
        plugin_schema = schema.get("plugin_updates")
        if isinstance(plugin_schema, dict):
            plugin_items = plugin_schema.get("items")
            if isinstance(plugin_items, dict):
                custom_schemas.append(plugin_items.get("custom_plugin_sources"))
        for custom_schema in custom_schemas:
            if not isinstance(custom_schema, dict):
                continue
            templates = custom_schema.get("templates")
            if not isinstance(templates, dict):
                continue
            github_template = templates.get("github_metadata")
            if not isinstance(github_template, dict):
                continue
            template_items = github_template.get("items")
            if not isinstance(template_items, dict):
                continue
            plugin_item = template_items.get("plugin")
            if isinstance(plugin_item, dict):
                plugin_item["options"] = options
                plugin_item["labels"] = labels

    @_compatible_filter_hook("on_plugin_loaded")
    async def on_plugin_loaded(self, metadata):
        self._refresh_plugin_list_schema()

    @_compatible_filter_hook("on_plugin_unloaded")
    async def on_plugin_unloaded(self, metadata):
        self._refresh_plugin_list_schema()

    async def _scheduled_update_check(self):
        if self._update_lock.locked():
            logger.warning("定时任务：已有插件更新检查正在执行，本次跳过。")
            return

        if self.plugin_auto_update:
            logger.info("定时任务：正在检查并更新插件...")
            final_message, need_to_restart = await self._check_and_perform_updates()
        else:
            logger.info("定时任务：正在检查插件更新（仅通知）...")
            try:
                async with self._update_lock:
                    check_result = await self.get_need_update_plugins_list()
                final_message = self._format_plugin_check_result(check_result)
            except Exception as exc:
                logger.error(f"定时插件检查失败：{traceback.format_exc()}")
                final_message = f"定时插件检查失败：{exc}"
            need_to_restart = False
        await self.send_message_to_admin([Comp.Plain(text=final_message)])
        if need_to_restart:
            await self.restart_command()

    async def _scheduled_astrbot_update(self):
        if not self.astrbot_update_enabled or not self.astrbot_auto_update:
            return
        if self._update_lock.locked():
            logger.warning("AstrBot 定时更新：已有更新任务正在执行，本次跳过。")
            return

        logger.info("AstrBot 定时更新：正在检查框架更新...")
        try:
            async with self._update_lock:
                if self.astrbot_framework_auto_update:
                    result_message, need_to_restart, changelog = (
                        await self._perform_astrbot_update()
                    )
                else:
                    result_message = await self._check_astrbot_update_only()
                    need_to_restart = False
                    changelog = ""
        except Exception as exc:
            logger.error(f"AstrBot 定时更新失败：{traceback.format_exc()}")
            result_message = f"AstrBot 定时更新失败：{exc}"
            need_to_restart = False
            changelog = ""

        await self.send_message_to_admin([Comp.Plain(text=result_message)])
        if changelog:
            await self._send_astrbot_changelog(changelog)
        if need_to_restart:
            await self.restart_command()

    async def _check_astrbot_update_only(self) -> str:
        """仅检查 AstrBot 框架更新并生成通知，不启动更新任务。"""
        dashboard = await self._get_dashboard_client()
        update_info = await dashboard.check_astrbot_update(
            include_prerelease=self.astrbot_include_prerelease
        )
        current_version = str(update_info.get("version") or "未知版本")
        if not update_info.get("has_new_version"):
            return f"AstrBot 当前为 {current_version}，已经是最新版本。"

        target_version = str(update_info.get("target_version") or "").strip()
        release = update_info.get("target_release")
        if not isinstance(release, dict):
            release = None
        if release is None and self.astrbot_send_changelog_to_admin:
            try:
                release = await dashboard.get_astrbot_update_release(
                    current_version,
                    include_prerelease=self.astrbot_include_prerelease,
                )
            except Exception as exc:
                logger.warning(f"获取 AstrBot 更新日志失败：{exc}")
        if release:
            target_version = str(release.get("version") or target_version).strip()

        lines = [f"AstrBot 当前为 {current_version}，发现可用更新。"]
        if target_version:
            lines.append(f"目标版本：{target_version}")
        if release:
            notes = truncate_text(
                str(release.get("notes") or "本次发布未提供更新日志。"),
                MAX_TOTAL_CHANGELOG_CHARS,
            )
            lines.append(f"目标版本更新日志：\n\n{notes}")
        lines.append("当前为仅检查模式，未执行更新或重启。")
        return truncate_text("\n".join(lines), MAX_STATUS_MESSAGE_CHARS)

    async def send_message_to_admin(self, msg_components):
        for admin in self.admin_sid_list:
            try:
                await self.context.send_message(admin, MessageChain(msg_components))
            except Exception as exc:
                logger.error(f"定时任务：发送给管理员 {admin} 消息失败：{exc}")

    async def _send_astrbot_changelog(self, changelog: str) -> None:
        """按框架日志阈值向管理员发送更新说明。"""
        if len(changelog) > self.astrbot_changelog_forward_threshold:
            await self._try_send_changelog_forward([changelog])
            return
        await self.send_message_to_admin([Comp.Plain(text=changelog)])

    async def restart_command(self, notify_admin: bool = True) -> str | None:
        try:
            dashboard = await self._get_dashboard_client()
            logger.info("准备执行重启...")
            await dashboard.restart()
            return None
        except Exception as exc:
            error_message = f"尝试重启失败：{exc}"
            logger.error(error_message)
            if notify_admin:
                await self.send_message_to_admin([Comp.Plain(text=error_message)])
            return error_message

    async def _get_dashboard_client(self) -> DashboardClient:
        """返回已连接的本地 Dashboard 客户端。"""
        if not self.dashboard:
            self.dashboard = DashboardClient(self.context)
        await self.dashboard.initialize()
        return self.dashboard

    async def _perform_astrbot_update(self) -> tuple[str, bool, str]:
        """检查并执行 AstrBot 框架更新。

        调用方必须持有 ``_update_lock``，以避免与插件安装、更新或数据清理并发。
        """
        dashboard = await self._get_dashboard_client()
        update_info = await dashboard.check_astrbot_update(
            include_prerelease=self.astrbot_include_prerelease
        )
        current_version = str(update_info.get("version") or "未知版本")
        if not update_info.get("has_new_version"):
            return f"AstrBot 当前为 {current_version}，已经是最新版本。", False, ""

        target_version = str(update_info.get("target_version") or "latest")
        release = update_info.get("target_release")
        if not isinstance(release, dict):
            release = None
        if self.astrbot_send_changelog_to_admin and self.admin_sid_list:
            if release is None:
                try:
                    release = await dashboard.get_astrbot_update_release(
                        current_version,
                        include_prerelease=self.astrbot_include_prerelease,
                    )
                except Exception as exc:
                    logger.warning(f"获取 AstrBot 更新日志失败：{exc}")
            if release:
                target_version = str(release.get("version") or target_version)

        logger.info("发现 AstrBot 可用更新，正在启动更新任务。")
        progress_id = await dashboard.start_astrbot_update(
            version=target_version,
            proxy=self.proxy_address,
            reboot=False,
        )
        last_message = ""
        for _ in range(600):
            progress = await dashboard.get_astrbot_update_progress(progress_id)
            status = str(progress.get("status") or "")
            message = str(progress.get("message") or "")
            if message and message != last_message:
                last_message = message
                logger.info(f"AstrBot 更新：{message}")
            if status == "success":
                changelog = ""
                if release:
                    notes = release["notes"] or "本次发布未提供更新日志。"
                    changelog = f"AstrBot {release['version']} 更新日志：\n\n{notes}"
                return "AstrBot 更新完成。", True, changelog
            if status == "error":
                return (
                    f"AstrBot 更新失败：{message or '请查看 AstrBot 服务端日志。'}",
                    False,
                    "",
                )
            await asyncio.sleep(1)

        return (
            "AstrBot 更新仍在后台执行，超过等待时间后未自动重启；"
            "请在 Dashboard 查看更新进度。",
            False,
            "",
        )

    async def _check_and_perform_updates(self) -> tuple[str, bool]:
        if self._update_lock.locked():
            return "已有一次插件更新检查正在执行，请稍后再试。", False

        async with self._update_lock:
            try:
                check_result = await self.get_need_update_plugins_list()
                if not check_result.updates:
                    message = self._format_plugin_check_result(check_result)
                    logger.info(message)
                    return message, False

                notes = self._format_check_notes(check_result)
                succeeded_plugins: list[str] = []
                succeeded_update_info: list[dict[str, Any]] = []
                failed_plugins: list[str] = []
                error_messages: list[str] = []

                logger.info(
                    f"发现 {len(check_result.updates)} 个需要更新的插件："
                    f"{[plugin['name'] for plugin in check_result.updates]}。"
                )
                ordered_updates = sorted(
                    check_result.updates,
                    key=lambda plugin: plugin["name"] == PLUGIN_NAME,
                )
                for plugin in ordered_updates:
                    plugin_name = plugin["name"]
                    try:
                        await self._apply_plugin_update(plugin)
                        source_label = {
                            "custom": "自定义源",
                            "repository": "原 GitHub 仓库",
                            "market": "插件市场",
                        }[plugin["source_type"]]
                        version_change = (
                            f"{plugin_name} ({plugin.get('version') or '?'} -> "
                            f"{plugin.get('online_version') or '?'}, {source_label})"
                        )
                        succeeded_plugins.append(version_change)
                        succeeded_update_info.append(plugin)
                        logger.info(f"插件更新成功：{version_change}")
                    except Exception as exc:
                        failed_plugins.append(plugin_name)
                        error_messages.append(f"更新插件 {plugin_name} 失败：{exc}")
                        logger.error(f"更新插件 {plugin_name} 失败：{traceback.format_exc()}")

                lines = [
                    format_update_report(
                        check_result.updates, self._get_update_report_fields()
                    )
                ]
                if succeeded_plugins:
                    lines.append(
                        f"成功更新 {len(succeeded_plugins)} 个插件：\n"
                        + "\n".join(succeeded_plugins)
                    )
                if failed_plugins:
                    lines.append(
                        f"有 {len(failed_plugins)} 个插件更新失败：{failed_plugins}\n"
                        + "\n".join(error_messages)
                    )
                if notes:
                    lines.append(notes)

                need_to_restart = bool(succeeded_plugins and self.restart_mode)
                if need_to_restart:
                    lines.append("即将重启 AstrBot...")

                if (
                    self.send_changelog_to_admin
                    and succeeded_update_info
                    and self.admin_sid_list
                ):
                    asyncio.create_task(
                        self._build_and_send_changelogs(succeeded_update_info),
                        name=f"{PLUGIN_NAME}:send-changelogs",
                    )

                return (
                    truncate_text("\n\n".join(lines), MAX_STATUS_MESSAGE_CHARS),
                    need_to_restart,
                )
            except Exception as exc:
                logger.error(f"插件更新流程异常：{traceback.format_exc()}")
                return f"插件更新流程异常终止：{exc}", False

    def _format_plugin_check_result(self, check_result: UpdateCheckResult) -> str:
        """将仅检查模式的结果格式化为管理员通知文本。"""
        if check_result.status == "fetch_failed":
            return "插件市场请求失败，请检查网络或代理设置后重试。"

        notes = self._format_check_notes(check_result)
        if not check_result.updates:
            message = (
                "已完成检查的插件暂无更新。"
                if notes
                else "目前没有发现需要更新的插件。"
            )
            if notes:
                message += f"\n\n{notes}"
            return truncate_text(message, MAX_STATUS_MESSAGE_CHARS)

        lines = [
            format_update_report(
                check_result.updates, self._get_update_report_fields()
            )
        ]
        if notes:
            lines.append(notes)
        return truncate_text("\n\n".join(lines), MAX_STATUS_MESSAGE_CHARS)

    @staticmethod
    def _format_check_notes(result: UpdateCheckResult) -> str:
        lines: list[str] = []
        if result.failed_plugins:
            lines.append(
                "加载失败："
                + ", ".join(result.failed_plugins)
                + "。可用「修复插件 <插件目录名>」按原来源重新安装。"
            )
        if result.installed_list_unavailable:
            lines.append("无法读取 Dashboard 完整列表，本次仅检查已加载的插件。")
        if result.ambiguous:
            details = "; ".join(
                f"{item['name']} -> {', '.join(item['candidates'])}"
                for item in result.ambiguous
            )
            lines.append(
                f"同名匹配存在歧义，已跳过：{details}。可绑定自定义更新源。"
            )
        if result.not_found:
            lines.append(
                "市场无匹配且无可检查的 GitHub 来源："
                + ", ".join(item["name"] for item in result.not_found)
            )
        if result.unavailable_repositories:
            lines.append(
                "GitHub 原仓库或分支不可访问（404，可能需要权限）："
                + ", ".join(sorted(result.unavailable_repositories))
            )
        if result.invalid_versions:
            details = "; ".join(
                f"{item['name']} ({item['version']} -> {item['online_version']})"
                for item in result.invalid_versions
            )
            lines.append(f"版本号无法比较，已跳过：{details}")
        if result.custom_source_errors:
            details = "; ".join(
                f"{item.get('plugin') or '未命名绑定'} -> {item['error']}"
                for item in result.custom_source_errors
            )
            lines.append(f"自定义更新源检查失败，已跳过：{details}")
        if result.source_errors:
            details = "; ".join(
                f"{item['name']} -> {item['error']}" for item in result.source_errors
            )
            lines.append(f"无法确认更新来源：{details}")
        if result.market_fetch_failed:
            lines.append("至少一个插件市场请求失败，部分来源本次未检查。")
        return "\n".join(lines)

    def _get_update_report_fields(self) -> list[str]:
        default_fields = ["display_name", "plugin_id", "version"]
        configured_fields = self.update_report_fields
        if not isinstance(configured_fields, list):
            return default_fields
        return [str(field).strip() for field in configured_fields if str(field).strip()]

    def _get_local_plugin_preview_entries(self) -> list[dict[str, str]]:
        entries: list[dict[str, str]] = []
        for plugin in self.context.get_all_stars():
            if bool(getattr(plugin, "reserved", False)):
                continue
            name = str(getattr(plugin, "name", "") or "").strip()
            if not name:
                continue
            version = str(getattr(plugin, "version", "") or "").strip() or "未知"
            entries.append(
                {
                    "name": name,
                    "display_name": str(
                        getattr(plugin, "display_name", "") or ""
                    ).strip(),
                    "version": version,
                    "online_version": f"{version}（模拟更新）",
                    "repository_url": str(getattr(plugin, "repo", "") or "").strip(),
                    "author": str(getattr(plugin, "author", "") or "").strip(),
                    "root_dir_name": str(
                        getattr(plugin, "root_dir_name", "") or ""
                    ).strip(),
                }
            )
        return entries

    def _build_local_plugin_test_report(
        self, entries: list[dict[str, str]] | None = None
    ) -> str:
        entries = entries if entries is not None else self._get_local_plugin_preview_entries()
        if not entries:
            return "本机没有可用于预览的已加载插件。"
        return format_update_report(entries, self._get_update_report_fields())

    async def _build_local_plugin_changelog_nodes(
        self, entries: list[dict[str, str]]
    ) -> list[str]:
        plugin_dir_base = Path(__file__).resolve().parent.parent
        node_texts: list[str] = []
        for entry in entries:
            display_name = entry.get("display_name") or entry["name"]
            changelog_text = "本机未找到 CHANGELOG.md。"
            root_dir_name = entry.get("root_dir_name", "")
            if root_dir_name:
                changelog_path = find_local_changelog(plugin_dir_base / root_dir_name)
                if changelog_path:
                    try:
                        raw_text = await asyncio.to_thread(
                            changelog_path.read_text,
                            encoding="utf-8",
                            errors="replace",
                        )
                        changelog_text = (
                            extract_latest_changelog(raw_text)
                            or "CHANGELOG.md 中未找到可识别的版本小节。"
                        )
                    except Exception as exc:
                        changelog_text = f"读取本机 CHANGELOG.md 失败：{exc}"
            node_texts.append(
                f"【{display_name}】\n"
                f"模拟更新：{entry['version']} → {entry['online_version']}\n\n"
                f"{changelog_text}"
            )
        return node_texts

    async def _build_latest_astrbot_changelog_node(self) -> str:
        try:
            dashboard = await self._get_dashboard_client()
            release = await dashboard.get_astrbot_latest_release()
        except Exception as exc:
            logger.warning(f"获取最近一次 AstrBot 更新日志失败：{exc}")
            return f"【AstrBot】\n\n获取最近一次更新日志失败：{exc}"
        if not release:
            return "【AstrBot】\n\n未获取到可用的发布更新日志。"
        version = str(release.get("version") or "未知版本")
        notes = str(release.get("notes") or "本次发布未提供更新日志。")
        return f"【AstrBot】\n最近一次发布：{version}\n\n{notes}"




    async def _fetch_online_plugins(
        self, session: aiohttp.ClientSession, registry_url: str = ""
    ) -> object | None:
        for url in (registry_url,) if registry_url else MARKET_URLS:
            proxied_url = apply_github_proxy(url, self.proxy_address)
            try:
                async with session.get(proxied_url) as response:
                    if response.status != 200:
                        logger.warning(
                            f"请求插件市场 {url} 失败，状态码：{response.status}"
                        )
                        continue
                    remote_data = await response.json(content_type=None)
                    if isinstance(remote_data, (dict, list)) and remote_data:
                        logger.info(f"成功从 {url} 获取插件市场数据。")
                        return remote_data
                    logger.warning(f"插件市场 {url} 返回了空数据或未知格式。")
            except Exception as exc:
                logger.warning(f"请求插件市场 {url} 失败：{exc}")
        logger.error("所有插件市场地址均请求失败。")
        return None

    def _github_api_headers(
        self, accept: str = "application/vnd.github+json"
    ) -> dict[str, str]:
        headers = {
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "astrbot-plugin-update-manager",
        }
        if self.github_token:
            headers["Authorization"] = f"Bearer {self.github_token}"
        return headers

    async def _fetch_text_cached(
        self,
        session: aiohttp.ClientSession,
        url: str,
        *,
        accept: str = "application/vnd.github+json",
    ) -> str:
        headers = self._github_api_headers(accept)
        cached = self._http_cache.get(url)
        if cached and cached.get("etag"):
            headers["If-None-Match"] = str(cached["etag"])

        async with session.get(url, headers=headers) as response:
            if response.status == 304 and cached:
                return str(cached["value"])
            if response.status != 200:
                rate_limit_hint = parse_rate_limit_headers(response.headers)
                raise GitHubRequestError(response.status, rate_limit_hint)
            value = await response.text()
            self._http_cache.set(url, {
                "etag": response.headers.get("ETag", ""),
                "value": value,
            })
            return value

    async def _fetch_json_cached(
        self, session: aiohttp.ClientSession, url: str
    ) -> dict[str, Any]:
        text = await self._fetch_text_cached(session, url)
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RuntimeError("GitHub 返回了无法解析的 JSON") from exc
        if not isinstance(value, dict):
            raise RuntimeError("GitHub 返回了未知数据格式")
        return value

    async def _fetch_custom_source(
        self,
        session: aiohttp.ClientSession,
        binding,
    ) -> dict[str, str]:
        repo_api = (
            f"https://api.github.com/repos/{binding.owner}/{binding.repo}"
        )
        target_ref = binding.branch
        if not target_ref:
            repo_info = await self._fetch_json_cached(session, repo_api)
            target_ref = str(repo_info.get("default_branch") or "").strip()
        if not target_ref:
            raise RuntimeError("仓库没有可用的默认分支")

        commit_api = f"{repo_api}/commits/{quote(target_ref, safe='')}"
        commit_info = await self._fetch_json_cached(session, commit_api)
        commit_sha = str(commit_info.get("sha") or "").strip()
        if len(commit_sha) != 40:
            raise RuntimeError("GitHub 未返回有效的提交 SHA")

        metadata = None
        metadata_error = None
        for filename in ("metadata.yaml", "metadata.yml"):
            metadata_api = (
                f"{repo_api}/contents/{quote(filename, safe='')}?"
                f"ref={quote(commit_sha, safe='')}"
            )
            try:
                metadata_text = await self._fetch_text_cached(
                    session,
                    metadata_api,
                    accept="application/vnd.github.raw+json",
                )
                metadata = parse_plugin_metadata(metadata_text)
            except GitHubRequestError as exc:
                if exc.status != 404:
                    raise
            except ValueError as exc:
                metadata_error = exc
            else:
                break
        if not metadata:
            if metadata_error is not None:
                raise RuntimeError("原仓库的插件 metadata 无效。") from metadata_error
            raise RuntimeError("原仓库的目标提交中找不到 metadata.yaml 或 metadata.yml。")

        download_url = apply_github_proxy(
            f"https://github.com/{binding.owner}/{binding.repo}/archive/"
            f"{commit_sha}.zip",
            self.proxy_address,
        )
        return {
            **metadata,
            "ref": target_ref,
            "commit_sha": commit_sha,
            "repo_url": binding.repo_url,
            "download_url": download_url,
        }


    @staticmethod
    def _append_version_update(
        result: UpdateCheckResult,
        plugin: dict[str, Any],
        online_version: str,
        **source_fields: Any,
    ) -> None:
        local_version = clean_version(plugin["version"])
        remote_version = clean_version(online_version)
        if not is_valid_version(local_version) or not is_valid_version(remote_version):
            result.invalid_versions.append(
                {
                    "name": plugin["name"],
                    "version": plugin["version"],
                    "online_version": online_version,
                }
            )
            return

        try:
            is_updatable = (
                VersionComparator.compare_version(local_version, remote_version) == -1
            )
        except Exception as exc:
            logger.error(f"比较插件 {plugin['name']} 的版本时出错：{exc}")
            result.invalid_versions.append(
                {
                    "name": plugin["name"],
                    "version": plugin["version"],
                    "online_version": online_version,
                }
            )
            return

        if is_updatable:
            result.updates.append(
                {
                    **plugin,
                    "online_version": online_version,
                    **source_fields,
                }
            )

    async def _apply_plugin_update(self, plugin: dict[str, Any]) -> None:
        """Apply the resolved source through AstrBot's native plugin manager."""
        update = self.context._star_manager.update_plugin
        parameters = inspect.signature(update).parameters
        kwargs = {"plugin_name": plugin["name"], "proxy": self.proxy_address}
        if plugin.get("failed"):
            if "failed_dir_name" not in parameters:
                raise RuntimeError("修复加载失败的插件需要 AstrBot 4.30.2 或更新版本。")
            kwargs["failed_dir_name"] = plugin["root_dir_name"]
        repo_url = plugin.get("repository_url", "")
        if repo_url and "repo_url" in parameters:
            kwargs["repo_url"] = repo_url
        download_url = plugin.get("download_url", "")
        if download_url and "download_url" in parameters:
            kwargs["download_url"] = apply_github_proxy(
                download_url, self.proxy_address
            )
        elif plugin["source_type"] != "market" or (
            "repo_url" not in kwargs
            and (
                normalize_repo(repo_url) != normalize_repo(plugin.get("repo"))
                or migrate_github_owner_url(plugin.get("repo")) != str(plugin.get("repo") or "").strip()
            )
        ):
            raise RuntimeError("当前 AstrBot 版本无法使用本次确认的插件来源。")
        await update(**kwargs)

    async def get_need_update_plugins_list(
        self, *, repair_target: str = ""
    ) -> UpdateCheckResult:
        """Check installed plugins or resolve the source of one failed installation.

        Args:
            repair_target: Name or installation directory selected by an administrator.

        Returns:
            The version check and any verified source for the selected repair.
        """
        black_set = {normalize_name(n) for n in self.black_plugin_list if n}
        white_set = {normalize_name(n) for n in self.white_plugin_list if n}
        bindings, claimed_plugins, config_errors = parse_custom_source_bindings(
            self.custom_plugin_sources
        )
        result = UpdateCheckResult(status="ok")
        fields = ("name", "display_name", "version", "author", "repo", "root_dir_name")
        try:
            dashboard = await self._get_dashboard_client()
            installed = await dashboard.get_installed_plugins()
        except Exception as exc:
            logger.warning(
                f"Could not read Dashboard plugin inventory: {type(exc).__name__}"
            )
            result.installed_list_unavailable = True
            sources = {}
            try:
                saved = await sp.global_get("plugin_install_sources", {})
                if isinstance(saved, dict):
                    sources = saved
            except Exception as exc:
                logger.debug(
                    f"Could not read persisted plugin sources: {type(exc).__name__}"
                )
            installed = [
                {
                    **{field: getattr(plugin, field, None) for field in fields},
                    "reserved": getattr(plugin, "reserved", False),
                    "install_source": sources.get(
                        getattr(plugin, "root_dir_name", None)
                    )
                    or sources.get(getattr(plugin, "name", None)),
                }
                for plugin in self.context.get_all_stars()
            ]
        local_plugins: list[dict[str, Any]] = []
        for plugin in installed:
            name = str(plugin.get("name") or "").strip()
            if not name or plugin.get("reserved"):
                continue
            if not repair_target and (
                normalize_name(name) in black_set
                or (white_set and normalize_name(name) not in white_set)
            ):
                continue
            source = plugin.get("install_source")
            local_plugins.append(
                {
                    **{field: str(plugin.get(field) or "").strip() for field in fields},
                    "failed": plugin.get("failed") is True,
                    "install_source": source
                    if isinstance(source, dict) and not source.get("implicit")
                    else {},
                }
            )

        if repair_target:
            local_plugins = [
                plugin
                for plugin in local_plugins
                if plugin["root_dir_name"] == repair_target
            ] or [plugin for plugin in local_plugins if plugin["name"] == repair_target]
            if len(local_plugins) != 1 or not local_plugins[0]["failed"]:
                error = (
                    "标识匹配多个安装，请使用唯一的插件目录名。"
                    if len(local_plugins) > 1
                    else (
                        "Dashboard 未返回加载失败的安装。修复功能需要 AstrBot 4.30.2 或更新版本。"
                    )
                )
                result.source_errors.append({"name": repair_target, "error": error})
                return result
            claimed = {local_plugins[0]["name"]}
            result.custom_source_errors = [
                error for error in config_errors if error.get("plugin") in claimed
            ]
        else:
            result.custom_source_errors = list(config_errors)
            checked_names = {plugin["name"] for plugin in local_plugins}
            for name in sorted(claimed_plugins - checked_names):
                result.custom_source_errors.append(
                    {"plugin": name, "error": "未找到可检查的安装，已跳过"}
                )

        registries: dict[str, Any] = {}
        market_data: dict[str, Any] = {}
        repository_checks: list[tuple[dict[str, Any], CustomSourceBinding, str]] = []
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
            for plugin in local_plugins:
                name = plugin["name"]
                if plugin["failed"]:
                    result.failed_plugins.append(plugin["root_dir_name"] or name)
                if name in claimed_plugins:
                    if name in bindings:
                        repository_checks.append((plugin, bindings[name], "custom"))
                    continue
                source = plugin["install_source"]
                method = source.get("install_method")
                recorded_market = method == "market" or (
                    not method
                    and (source.get("registry_url") or source.get("market_plugin_id"))
                )
                if not repair_target and not recorded_market:
                    # A repository or URL used for one installation isn't an update binding.
                    source = {}
                repo = source.get("repo") or plugin["repo"]
                github = parse_github_repo_ref(repo)
                if not (repair_target and method == "repository"):
                    registry_url = str(source.get("registry_url") or "").strip()
                    has_market_source = bool(
                        registry_url or source.get("market_plugin_id")
                    )
                    if registry_url.rstrip("/") in MARKET_URLS:
                        registry_url = ""
                    if registry_url not in registries:
                        data = (
                            await self._fetch_online_plugins(session, registry_url)
                            if registry_url
                            else await self._fetch_online_plugins(session)
                        )
                        market_data[registry_url] = data
                        registries[registry_url] = (
                            build_market_index(data) if data else None
                        )
                    index = registries[registry_url]
                    if index is None:
                        result.market_fetch_failed = True
                    match = (
                        find_market_entry({**plugin, "install_source": source}, index)
                        if index is not None
                        else None
                    )
                    if match and match.entry:
                        if plugin["failed"] and match.matched_by not in {
                            "install_source",
                            "repo",
                        }:
                            result.source_errors.append(
                                {
                                    "name": name,
                                    "error": "缺少可验证的原安装仓库，请绑定更新源。",
                                }
                            )
                            continue
                        entry = match.entry
                        fields_for_update = {
                            "download_url": migrate_github_owner_url(
                                entry.get("download_url")
                            ),
                            "source_type": "market",
                            "repository_url": migrate_github_owner_url(
                                entry.get("repo")
                            ),
                            "market_id": entry["_market_id"],
                            "matched_by": match.matched_by,
                        }
                        online_version = str(entry.get("version") or "").strip()
                        if repair_target:
                            result.repair_candidate = {**plugin, **fields_for_update}
                        self._append_version_update(
                            result, plugin, online_version, **fields_for_update
                        )
                        continue
                    if match and match.status == "source_conflict":
                        result.source_errors.append(
                            {
                                "name": name,
                                "error": "市场条目的仓库与安装记录不一致，已跳过。",
                            }
                        )
                        continue
                    if (
                        match
                        and match.status == "ambiguous"
                        and (has_market_source or not github)
                    ):
                        result.ambiguous.append(
                            {"name": name, "candidates": match.candidates}
                        )
                        continue
                    if has_market_source:
                        if index is not None:
                            result.source_errors.append(
                                {"name": name, "error": "原市场找不到已记录的插件条目。"}
                            )
                        continue
                    if index is None and not github:
                        continue
                if github:
                    repository_checks.append(
                        (plugin, CustomSourceBinding(name, *github), "repository")
                    )
                else:
                    result.not_found.append(plugin)

            semaphore = asyncio.Semaphore(5)

            async def check_repository(
                plugin: dict[str, Any], binding: CustomSourceBinding, source_type: str
            ) -> None:
                async with semaphore:
                    try:
                        remote = await self._fetch_custom_source(session, binding)
                        if normalize_name(remote["name"]) != normalize_name(
                            plugin["name"]
                        ):
                            raise RuntimeError(
                                f"远端插件名 {remote['name']} 与本地插件名不一致"
                            )
                        remote_repo = normalize_repo(remote.get("repo"))
                        if remote_repo and remote_repo != binding.repo_id.lower():
                            raise RuntimeError("远端 metadata 仓库与检查的仓库不一致")
                        fields_for_update = {
                            "download_url": remote["download_url"],
                            "source_type": source_type,
                            "repository_url": remote["repo_url"],
                            "source_ref": remote["ref"],
                            "commit_sha": remote["commit_sha"],
                            "matched_by": "custom_binding"
                            if source_type == "custom"
                            else "repository",
                        }
                        if repair_target:
                            result.repair_candidate = {**plugin, **fields_for_update}
                        self._append_version_update(
                            result, plugin, remote["version"], **fields_for_update
                        )
                    except Exception as exc:
                        logger.debug(
                            "检查插件 %s 的 GitHub 来源失败", plugin["name"], exc_info=True
                        )
                        if source_type == "custom":
                            result.custom_source_errors.append(
                                {"plugin": plugin["name"], "error": str(exc)}
                            )
                        elif isinstance(exc, GitHubRequestError) and exc.status == 404:
                            result.unavailable_repositories.append(plugin["name"])
                        else:
                            result.source_errors.append(
                                {"name": plugin["name"], "error": str(exc)}
                            )

            await asyncio.gather(
                *(check_repository(*check) for check in repository_checks)
            )

        if (
            result.market_fetch_failed
            and not repository_checks
            and not any(index is not None for index in registries.values())
            and not result.failed_plugins
        ):
            result.status = "fetch_failed"
        elif (
            result.market_fetch_failed
            or result.custom_source_errors
            or result.source_errors
            or result.unavailable_repositories
        ):
            result.status = "partial"
        self._write_debug_data(local_plugins, market_data, result)
        return result

    def _write_debug_data(
        self,
        local_plugins: list[dict[str, Any]],
        market_data: object,
        result: UpdateCheckResult,
    ) -> None:
        if not self.test_mode:
            return
        debug_path = Path(__file__).resolve().parent / "test.md"
        try:
            with debug_path.open("w", encoding="utf-8") as file:
                file.write(f"于 {datetime.now().isoformat()} 记录\n\n")
                file.write("## 本地插件\n\n")
                file.write(json.dumps(local_plugins, ensure_ascii=False, indent=2))
                file.write("\n\n## 市场数据\n\n")
                file.write(json.dumps(market_data, ensure_ascii=False, indent=2))
                file.write("\n\n## 检查结果\n\n")
                file.write(json.dumps(asdict(result), ensure_ascii=False, indent=2))
                file.write("\n")
            logger.info(f"调试模式：已生成 {debug_path.name}。")
        except Exception as exc:
            logger.error(f"写入调试文件失败：{exc}")

    async def _build_and_send_changelogs(
        self, succeeded_updates: list[dict[str, Any]]
    ) -> None:
        """更新成功后读取各插件本地 CHANGELOG，以合并转发形式发送给管理员。

        在后台任务中运行，不阻塞更新结果的返回。任何单个插件的失败都只
        记录警告，不影响其他插件的日志发送。
        """
        plugin_dir_base = Path(__file__).resolve().parent.parent
        node_texts: list[str] = []

        for info in succeeded_updates:
            plugin_name = info.get("name", "")
            root_dir = info.get("root_dir_name", "").strip()
            old_version = info.get("version", "")
            new_version = info.get("online_version", "")

            if not root_dir:
                continue

            changelog_path = find_local_changelog(plugin_dir_base / root_dir)
            if not changelog_path:
                continue

            try:
                raw_text = await asyncio.to_thread(
                    changelog_path.read_text, encoding="utf-8", errors="replace"
                )
                changelog_text = extract_changelog_range(raw_text, old_version, new_version)
            except Exception as exc:
                logger.warning(f"读取插件 {plugin_name} 的 CHANGELOG 失败：{exc}")
                continue

            if not changelog_text:
                continue

            display_name = str(info.get("display_name") or plugin_name or "未知")
            header = f"【{display_name}】\n{old_version or '未知'} → {new_version or '未知'}"
            node_texts.append(f"{header}\n\n{changelog_text}")

        if not node_texts:
            return

        await self._try_send_changelog_forward(node_texts)

    async def _try_send_changelog_forward(self, node_texts: list[str]) -> None:
        """尝试以合并转发发送更新日志；平台不支持时降级为长文本。"""
        NodeCls = getattr(Comp, "Node", None)
        NodesCls = getattr(Comp, "Nodes", None)

        if NodeCls and NodesCls:
            try:
                nodes = [
                    NodeCls(
                        uin="0",
                        name="插件更新管理器",
                        content=[Comp.Plain(text=text)],
                    )
                    for text in node_texts
                ]
                await self.send_message_to_admin([NodesCls(nodes=nodes)])
                return
            except Exception as exc:
                logger.warning(f"发送合并转发失败，降级为长文本：{exc}")

        # 降级：拼接成一条长文本，超出限制时截断。
        separator = "\n\n" + "─" * 20 + "\n\n"
        combined = separator.join(node_texts)
        combined = truncate_text(combined, MAX_TOTAL_CHANGELOG_CHARS)
        await self.send_message_to_admin(
            [Comp.Plain(text=f"本次更新日志：\n\n{combined}")]
        )


# ===== 管理命令：帮助 =====
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("更新管理帮助", alias={"updatemanagerhelp"})
    async def update_manager_help_command(self, event: AstrMessageEvent):
        """返回插件全部管理员命令的分类帮助。"""
        yield event.plain_result(
            "插件更新管理帮助\n\n"
            "【插件更新】\n"
            "检查插件更新：仅检查可用更新。\n"
            "更新所有插件：检查并更新全部符合条件的插件。\n"
            "测试插件管理日志：返回最多 5 个本机插件的测试汇报和更新日志；框架更新开启时附加最近一次 AstrBot 发布日志。\n\n"
            "【插件维护】\n"
            "安装插件 <链接>：安装并加载插件。\n"
            "修复插件 <插件目录名>：按原来源重新安装加载失败的插件。\n"
            "重新安装插件 <插件名> [地址] [--no-proxy]：覆盖重装插件。\n"
            "清除插件数据 <插件名> --confirm：清理插件持久化数据并重载。\n\n"
            "【AstrBot 框架】\n"
            "检查astrbot更新：检查框架可用更新。\n"
            "更新astrbot：更新框架、依赖并重启。\n"
            "重启astrbot：重启 AstrBot。"
        ).use_t2i(False)


# ===== 管理命令：插件更新 =====
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("检查插件更新", alias={"checkpluginupdates", "checkplugins"})
    async def check_plugins_command(self, event: AstrMessageEvent):
        """只检查有无可用更新，不执行更新操作。"""
        logger.info("收到用户命令 '检查插件更新'。")
        if self._update_lock.locked():
            yield event.plain_result("已有一次插件更新检查正在执行，请稍后再试。")
            return

        yield event.plain_result("正在检查插件更新，请稍候...")
        async with self._update_lock:
            try:
                check_result = await self.get_need_update_plugins_list()
            except Exception as exc:
                yield event.plain_result(f"检查失败：{exc}")
                return

        yield event.plain_result(
            self._format_plugin_check_result(check_result)
        ).use_t2i(False)


    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command(
        "更新所有插件",
        alias={"updateallplugins", "updateplugins", "更新全部插件"},
    )
    async def update_all_plugins_command(self, event: AstrMessageEvent):
        logger.info("收到用户命令 '更新所有插件'。")
        if self._update_lock.locked():
            yield event.plain_result("已有一次插件更新检查正在执行，请稍后再试。")
            return

        yield event.plain_result("正在检查并更新所有插件，请稍候...")
        result_message, need_to_restart = await self._check_and_perform_updates()
        yield event.plain_result(result_message).use_t2i(False)
        if need_to_restart:
            await self.restart_command()


    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command(
        "测试插件管理日志",
        alias={"testpluginchangelog", "测试插件日志", "测试插件更新日志"},
    )
    async def test_plugin_changelog_command(self, event: AstrMessageEvent):
        """直接返回本机插件的测试汇报和更新日志。"""
        entries = self._get_local_plugin_preview_entries()[:5]
        report = self._build_local_plugin_test_report(entries)
        yield event.plain_result(f"测试更新检查汇报：\n\n{report}").use_t2i(False)

        node_texts = await self._build_local_plugin_changelog_nodes(entries)
        if self.astrbot_update_enabled:
            node_texts.append(await self._build_latest_astrbot_changelog_node())
        if not node_texts:
            yield event.plain_result("本机没有可用于测试日志的已加载插件。")
            return

        NodeCls = getattr(Comp, "Node", None)
        NodesCls = getattr(Comp, "Nodes", None)
        if NodeCls and NodesCls:
            nodes = [
                NodeCls(
                    uin="0",
                    name="插件更新管理器",
                    content=[Comp.Plain(text=node_text)],
                )
                for node_text in node_texts
            ]
            yield event.chain_result([NodesCls(nodes=nodes)]).use_t2i(False)
            return

        yield event.plain_result(
            "测试更新日志：\n\n" + "\n\n".join(node_texts)
        ).use_t2i(False)


# ===== 管理命令：插件维护 =====
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("安装插件", alias={"installplugin", "plugininstall"})
    async def install_plugin_command(self, event: AstrMessageEvent):
        """通过 AstrBot 原生插件管理器安装指定仓库。"""
        parts = str(getattr(event, "message_str", "") or "").strip().split(
            maxsplit=1
        )
        if len(parts) < 2 or not parts[1].strip():
            yield event.plain_result(
                "用法：安装插件 <插件仓库链接>\n"
                "例如：安装插件 https://github.com/owner/repo\n"
                "也支持 AstrBot 原生接受的 Git/仓库链接格式。"
            )
            return

        repo_url = migrate_github_owner_url(parts[1])
        if any(character.isspace() for character in repo_url):
            yield event.plain_result("插件仓库链接不能包含空白字符。")
            return

        if self._update_lock.locked():
            yield event.plain_result("已有一次插件更新或安装正在执行，请稍后再试。")
            return

        yield event.plain_result("正在安装插件，请稍候...")
        async with self._update_lock:
            try:
                install_method = self.context._star_manager.install_plugin
                install_kwargs = {"repo_url": repo_url}
                try:
                    supports_proxy = "proxy" in inspect.signature(
                        install_method
                    ).parameters
                except (TypeError, ValueError):
                    supports_proxy = False
                if supports_proxy and self.proxy_address:
                    install_kwargs["proxy"] = self.proxy_address

                plugin_info = await install_method(**install_kwargs)
                installed_name = (
                    plugin_info.get("name")
                    if isinstance(plugin_info, dict)
                    else None
                )
                suffix = f"：{installed_name}" if installed_name else ""
                yield event.plain_result(
                    f"插件安装成功{suffix}。AstrBot 已完成下载、校验、依赖处理并加载。"
                ).use_t2i(False)
            except Exception as exc:
                logger.error(f"安装插件失败：{traceback.format_exc()}")
                yield event.plain_result(f"插件安装失败：{exc}")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("修复插件", alias={"repairplugin"})
    async def repair_plugin_command(self, event: AstrMessageEvent, target: str = ""):
        """Repair one failed installation from its verified source."""
        if not target.strip():
            yield event.plain_result(
                "用法：修复插件 <插件目录名>。先发送「检查插件更新」查看目录名。"
            )
            return
        if self._update_lock.locked():
            yield event.plain_result("已有一次插件管理任务正在执行，请稍后再试。")
            return
        async with self._update_lock:
            try:
                result = await self.get_need_update_plugins_list(
                    repair_target=target.strip()
                )
                if result.repair_candidate is None:
                    notes = self._format_check_notes(result)
                    message = (
                        notes or "未确认修复来源，请检查插件的安装记录或自定义更新源。"
                    )
                else:
                    await self._apply_plugin_update(result.repair_candidate)
                    message = f"插件 {target} 已按确认的来源重新安装并加载。"
            except Exception as exc:
                logger.exception("Failed to repair plugin %s", target)
                message = f"插件 {target} 修复失败：{exc}"
        yield event.plain_result(
            truncate_text(message, MAX_STATUS_MESSAGE_CHARS)
        ).use_t2i(False)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("重新安装插件", alias={"reinstallplugin", "reinstall"})
    async def reinstall_plugin_command(self, event: AstrMessageEvent):
        """强制重新下载并安装指定插件，不进行版本比较。"""
        message_text = str(getattr(event, "message_str", "") or "").strip()
        command_body = message_text.removeprefix("/").lstrip()
        for command_name in ("重新安装插件", "reinstallplugin"):
            if command_body.startswith(command_name):
                command_body = command_body[len(command_name) :].strip()
                break

        arguments = command_body.split(maxsplit=2)
        link_only = bool(arguments) and arguments[0].startswith(
            ("http://", "https://", "github.com/", "www.github.com/")
        )
        if link_only:
            custom_url = migrate_github_owner_url(arguments[0])
            use_proxy = not any(argument == "--no-proxy" for argument in arguments[1:])
            manager = getattr(self.context, "_star_manager", None)
            inspect_method = getattr(manager, "inspect_plugin_repository", None)
            if not callable(inspect_method):
                yield event.plain_result(
                    "当前 AstrBot 版本不支持从仓库链接读取插件信息，无法使用仅链接格式。"
                )
                return
            try:
                inspect_kwargs = {"repo_url": custom_url}
                if "proxy" in inspect.signature(inspect_method).parameters:
                    inspect_kwargs["proxy"] = self.proxy_address if use_proxy else ""
                remote_plugin = await inspect_method(**inspect_kwargs)
            except Exception as exc:
                yield event.plain_result(f"读取插件仓库信息失败：{exc}")
                return
            target_name = (
                str(remote_plugin.get("name") or "").strip()
                if isinstance(remote_plugin, dict)
                else ""
            )
            if not target_name:
                yield event.plain_result(
                    "插件仓库缺少有效的 metadata.name，未执行重装。"
                )
                return
        else:
            parts = message_text.split(maxsplit=3)
            target_name = parts[1].strip() if len(parts) > 1 else ""
            custom_url = (
                migrate_github_owner_url(parts[2])
                if len(parts) > 2 and not parts[2].startswith("--")
                else ""
            )
            use_proxy = not any(part == "--no-proxy" for part in parts[2:])

        if not target_name:
            yield event.plain_result(
                "用法：重新安装插件 <插件名> [GitHub地址或下载URL] [--no-proxy]\n"
                "或：重新安装插件<GitHub仓库链接> [--no-proxy]\n"
                "例如：\n"
                "  重新安装插件 astrbot_plugin_demo\n"
                "  重新安装插件 astrbot_plugin_demo https://github.com/owner/repo\n"
                "  重新安装插件 astrbot_plugin_demo https://github.com/owner/repo/tree/dev\n"
                "  重新安装插件 astrbot_plugin_demo https://github.com/owner/repo --no-proxy\n"
                "  重新安装插件https://github.com/owner/repo/tree/dev\n"
                "\n"
                "不进行版本比较，直接重新下载覆盖安装。\n"
                "仅链接格式会读取仓库 metadata.name 定位本地插件；第二个参数可以是 GitHub 仓库地址或直接下载地址（.zip）。\n"
                "添加 --no-proxy 禁用 github_proxy 加速（默认启用）。"
            )
            return

        logger.info(
            f"收到用户命令 '重新安装插件 {target_name}'"
            + (f"，指定地址：{custom_url}" if custom_url else "")
            + f"，代理：{'启用' if use_proxy else '禁用'}"
        )

        # 在已加载插件中查找，支持大小写不敏感匹配
        local_plugin = None
        for plugin in self.context.get_all_stars():
            name = str(getattr(plugin, "name", "") or "").strip()
            if name == target_name or normalize_name(name) == normalize_name(target_name):
                local_plugin = {
                    "name": name,
                    "version": str(getattr(plugin, "version", "") or "").strip(),
                    "author": str(getattr(plugin, "author", "") or "").strip(),
                    "repo": str(getattr(plugin, "repo", "") or "").strip(),
                    "root_dir_name": str(
                        getattr(plugin, "root_dir_name", "") or ""
                    ).strip(),
                }
                break

        if not local_plugin:
            yield event.plain_result(f"未找到已加载的插件：{target_name}")
            return

        plugin_name = local_plugin["name"]
        yield event.plain_result(f"正在重新安装插件 {plugin_name}，请稍候...")

        update_method = self.context._star_manager.update_plugin
        try:
            update_parameters = inspect.signature(update_method).parameters
        except (TypeError, ValueError):
            update_parameters = {}
        supports_download_url = "download_url" in update_parameters

        download_url = ""
        source_label = "仓库地址"
        normalized_result = None

        # 如果用户指定了下载地址，先尝试标准化
        if custom_url:
            # 尝试解析为 GitHub 仓库 URL
            normalized_result = normalize_github_url_to_archive(custom_url)
            if normalized_result:
                owner, repo, archive_url = normalized_result
                # 检查是否需要获取默认分支（用户只给了 owner/repo）
                if "/tree/" not in custom_url and not custom_url.endswith(".zip"):
                    # 用户给的是裸仓库地址，需要查默认分支
                    try:
                        timeout = aiohttp.ClientTimeout(total=15)
                        async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
                            repo_api = f"https://api.github.com/repos/{owner}/{repo}"
                            repo_info = await self._fetch_json_cached(session, repo_api)
                            default_branch = str(repo_info.get("default_branch") or "main").strip()
                            # 重新生成带默认分支的归档地址
                            archive_url = f"https://github.com/{owner}/{repo}/archive/{quote(default_branch, safe='')}.zip"
                            source_label = f"GitHub {owner}/{repo}@{default_branch}"
                    except Exception as exc:
                        logger.warning(f"获取默认分支失败，使用 main：{exc}")
                        archive_url = f"https://github.com/{owner}/{repo}/archive/main.zip"
                        source_label = f"GitHub {owner}/{repo}@main（兜底）"
                else:
                    # 用户明确指定了分支或已是 .zip
                    source_label = f"用户指定（{custom_url[:60]}...）" if len(custom_url) > 60 else "用户指定"

                download_url = archive_url
            else:
                # 不是 GitHub 地址，当作直接下载 URL
                parsed = urlparse(custom_url)
                if parsed.scheme not in ("http", "https"):
                    yield event.plain_result(
                        f"下载地址格式错误：{custom_url}\n"
                        "必须是 http:// 或 https:// 开头的完整 URL，或 GitHub 仓库地址。"
                    )
                    return
                download_url = custom_url
                source_label = f"直接下载（{custom_url[:50]}...）" if len(custom_url) > 50 else "直接下载"
        else:
            # 否则自动获取下载地址
            timeout = aiohttp.ClientTimeout(total=30)
            async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
                # 优先检查自定义绑定
                bindings, _, _ = parse_custom_source_bindings(self.custom_plugin_sources)
                if plugin_name in bindings:
                    try:
                        remote = await self._fetch_custom_source(session, bindings[plugin_name])
                        download_url = remote.get("download_url", "")
                        source_label = "自定义源"
                    except Exception as exc:
                        logger.warning(f"获取插件 {plugin_name} 自定义源失败：{exc}")
                        yield event.plain_result(
                            f"获取自定义源下载地址失败：{exc}\n将尝试使用仓库地址重新安装。"
                        )

                # 未找到自定义源或获取失败时，尝试插件市场
                if not download_url:
                    market_data = await self._fetch_online_plugins(session)
                    if market_data:
                        market_index = build_market_index(market_data)
                        match = find_market_entry(local_plugin, market_index)
                        if match.status == "matched" and match.entry:
                            download_url = migrate_github_owner_url(
                                match.entry.get("download_url")
                            )
                            source_label = "插件市场"

        # 执行重新安装（覆盖式）
        try:
            proxy_to_use = self.proxy_address if use_proxy else ""
            update_kwargs = {"plugin_name": plugin_name, "proxy": proxy_to_use}
            if supports_download_url and download_url:
                # AstrBot Core 对 download_url 直接下载，不会再套用 proxy；
                # 在交给 Core 前处理 GitHub 直链，避免绕过配置的加速地址。
                update_kwargs["download_url"] = apply_github_proxy(
                    download_url,
                    proxy_to_use,
                )
            elif custom_url and not supports_download_url:
                yield event.plain_result(
                    "当前 AstrBot 版本不支持指定下载地址。\n"
                    "请升级 AstrBot 或使用不带 URL 参数的重新安装命令。"
                )
                return
            else:
                installed_repo = local_plugin["repo"]
                repo_url = migrate_github_owner_url(installed_repo)
                if repo_url != installed_repo:
                    if "repo_url" not in update_parameters:
                        yield event.plain_result("当前 AstrBot 版本无法使用改名后的 GitHub 仓库。")
                        return
                    update_kwargs["repo_url"] = repo_url

            async with self._update_lock:
                await update_method(**update_kwargs)
            proxy_status = "已启用代理加速" if use_proxy and self.proxy_address else "未使用代理"
            yield event.plain_result(
                f"插件 {plugin_name} 重新安装成功（覆盖式）。\n"
                f"来源：{source_label}\n"
                f"代理：{proxy_status}"
            ).use_t2i(False)
        except Exception as exc:
            logger.error(f"重新安装插件 {plugin_name} 失败：{traceback.format_exc()}")
            yield event.plain_result(f"重新安装插件 {plugin_name} 失败：{exc}")


    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("清除插件数据", alias={"clearplugindata", "clearplugin"})
    async def clear_plugin_data_command(self, event: AstrMessageEvent):
        """清除指定插件的 AstrBot 持久化数据，并重新加载插件。"""
        parts = str(getattr(event, "message_str", "") or "").strip().split(
            maxsplit=2
        )
        if len(parts) < 2 or not parts[1].strip():
            yield event.plain_result(
                "用法：清除插件数据 <插件名> --confirm\n"
                "该操作会删除 AstrBot 管理的插件文件数据和 KV 数据，但保留用户配置文件。"
            )
            return

        target_name = parts[1].strip()
        confirmed = len(parts) == 3 and parts[2].strip() == "--confirm"
        if not confirmed:
            yield event.plain_result(
                f"危险操作警告：将清除插件「{target_name}」的 AstrBot 持久化文件数据和 KV 数据。\n"
                "AstrBot 用户配置文件不会删除，但插件数据目录和 KV 中可能含有用户录入内容，清除后不可恢复。\n"
                "框架未管理的其他路径不会处理。\n"
                f"确认操作请发送：清除插件数据 {target_name} --confirm"
            )
            return

        target = None
        get_registered_star = getattr(self.context, "get_registered_star", None)
        if callable(get_registered_star):
            target = get_registered_star(target_name)
        if target is None:
            candidates = [
                plugin
                for plugin in self.context.get_all_stars()
                if str(getattr(plugin, "root_dir_name", "") or "").strip()
                == target_name
            ]
            if len(candidates) == 1:
                target = candidates[0]

        if target is None:
            yield event.plain_result(f"未找到已加载的插件：{target_name}")
            return

        plugin_name = str(getattr(target, "name", "") or "").strip()
        root_dir_name = str(getattr(target, "root_dir_name", "") or "").strip()
        if not plugin_name or not root_dir_name:
            yield event.plain_result("目标插件信息不完整，未执行任何删除操作。")
            return
        if normalize_name(plugin_name) == normalize_name(PLUGIN_NAME):
            yield event.plain_result("不能清除本插件自身的数据，未执行任何删除操作。")
            return
        if (
            root_dir_name in {".", ".."}
            or any(char in root_dir_name for char in ("/", "\\", ":"))
        ):
            yield event.plain_result("目标插件目录名不安全，未执行任何删除操作。")
            return
        if bool(getattr(target, "reserved", False)):
            yield event.plain_result("不能清除 AstrBot 保留插件的数据，未执行任何删除操作。")
            return

        manager = getattr(self.context, "_star_manager", None)
        cleanup_method = getattr(manager, "_cleanup_plugin_optional_artifacts", None)
        reload_method = getattr(manager, "reload", None)
        required_cleanup_params = {
            "root_dir_name",
            "plugin_label",
            "plugin_id",
            "delete_config",
            "delete_data",
        }
        try:
            cleanup_params = set(inspect.signature(cleanup_method).parameters)
            reload_params = set(inspect.signature(reload_method).parameters)
        except (TypeError, ValueError, AttributeError):
            cleanup_params = set()
            reload_params = set()
        if (
            not callable(cleanup_method)
            or not callable(reload_method)
            or not required_cleanup_params.issubset(cleanup_params)
            or "specified_plugin_name" not in reload_params
        ):
            yield event.plain_result(
                "当前 AstrBot 版本没有可验证的数据清理或插件重载接口，未执行任何删除操作。"
            )
            return

        if self._update_lock.locked():
            yield event.plain_result("已有一次插件更新、安装或数据清理正在执行，请稍后再试。")
            return

        yield event.plain_result(
            f"已确认，正在清除插件「{plugin_name}」的数据并重载插件，请稍候..."
        )
        async with self._update_lock:
            try:
                await cleanup_method(
                    root_dir_name=root_dir_name,
                    plugin_label=plugin_name,
                    plugin_id=str(getattr(target, "plugin_id", "") or "") or None,
                    delete_config=False,
                    delete_data=True,
                )
                reload_result = await reload_method(specified_plugin_name=plugin_name)
                reload_ok = (
                    bool(reload_result[0])
                    if isinstance(reload_result, tuple) and reload_result
                    else reload_result is not False
                )
                if not reload_ok:
                    detail = (
                        reload_result[1]
                        if isinstance(reload_result, tuple) and len(reload_result) > 1
                        else "未知错误"
                    )
                    yield event.plain_result(
                        f"插件「{plugin_name}」的数据清理已执行，但重载失败：{detail}\n"
                        "用户配置文件未删除，请手动检查插件状态。"
                    )
                    return
                yield event.plain_result(
                    f"插件「{plugin_name}」的 AstrBot 持久化数据清理已执行，用户配置文件未删除，插件已重载。"
                ).use_t2i(False)
            except Exception as exc:
                logger.error(f"清除插件 {plugin_name} 数据失败：{traceback.format_exc()}")
                yield event.plain_result(
                    f"清除插件「{plugin_name}」数据或重载失败：{exc}\n"
                    "未执行配置文件删除，请手动检查插件状态。"
                )


# ===== 管理命令：AstrBot 框架 =====
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command(
        "检查astrbot更新",
        alias={"checkastrbotupdates", "checkastrbot", "检查AstrBot更新"},
    )
    async def check_astrbot_update_command(self, event: AstrMessageEvent):
        """检查 AstrBot 框架是否有可用更新。"""
        logger.info("收到用户命令 '检查astrbot更新'。")
        if not self.astrbot_update_enabled:
            yield event.plain_result("AstrBot 框架更新功能已在插件配置中关闭。")
            return
        if self._update_lock.locked():
            yield event.plain_result("已有更新任务正在执行，请稍后再试。")
            return

        yield event.plain_result("正在检查 AstrBot 框架更新，请稍候...")
        release = None
        async with self._update_lock:
            try:
                dashboard = await self._get_dashboard_client()
                update_info = await dashboard.check_astrbot_update(
                    include_prerelease=self.astrbot_include_prerelease
                )
                current_version = str(update_info.get("version") or "未知版本")
                if update_info.get("has_new_version"):
                    release = update_info.get("target_release")
                    if not isinstance(release, dict):
                        try:
                            release = await dashboard.get_astrbot_update_release(
                                current_version,
                                include_prerelease=self.astrbot_include_prerelease,
                            )
                        except Exception as exc:
                            logger.warning(f"获取 AstrBot 更新日志失败：{exc}")
            except Exception as exc:
                logger.error(f"检查 AstrBot 框架更新失败：{traceback.format_exc()}")
                yield event.plain_result(f"检查 AstrBot 框架更新失败：{exc}")
                return

        if not update_info.get("has_new_version"):
            yield event.plain_result(f"AstrBot 当前为 {current_version}，已经是最新版本。")
            return

        message = str(update_info.get("message") or "")
        lines = [f"AstrBot 当前为 {current_version}，发现可用更新。"]
        target_version = str(
            (release or {}).get("version") or update_info.get("target_version") or ""
        ).strip()
        if target_version:
            if self.astrbot_include_prerelease:
                lines.append(f"包含预发布版本的检查已开启，目标版本：{target_version}")
            else:
                lines.append(f"目标版本：{target_version}")
        elif message:
            lines.append(message)
        if release:
            notes = str(release.get("notes") or "").strip()
            displayed_notes = truncate_text(notes, MAX_TOTAL_CHANGELOG_CHARS)
            lines.append(
                f"{target_version or '目标版本'} 更新日志：\n\n"
                f"{displayed_notes or '本次发布未提供更新日志。'}"
            )
        lines.append("发送“更新astrbot”即可下载、更新依赖并重启。")
        result_text = "\n".join(lines)
        if (
            release
            and len(str(release.get("notes") or ""))
            > self.astrbot_changelog_forward_threshold
        ):
            NodeCls = getattr(Comp, "Node", None)
            NodesCls = getattr(Comp, "Nodes", None)
            if NodeCls and NodesCls:
                try:
                    forward_result_text = result_text.replace(displayed_notes, notes)
                    nodes = [
                        NodeCls(
                            uin="0",
                            name="AstrBot 更新日志",
                            content=[Comp.Plain(text=forward_result_text)],
                        )
                    ]
                    yield event.chain_result([NodesCls(nodes=nodes)]).use_t2i(False)
                    return
                except Exception as exc:
                    logger.warning(f"构造 AstrBot 更新日志合并转发失败，降级为文本：{exc}")
        yield event.plain_result(result_text).use_t2i(False)


    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command(
        "更新astrbot",
        alias={"updateastrbot", "astrbotupdate", "更新AstrBot"},
    )
    async def update_astrbot_command(self, event: AstrMessageEvent):
        """通过 AstrBot Dashboard 更新框架、依赖并在成功后重启。"""
        logger.info("收到用户命令 '更新astrbot'。")
        if not self.astrbot_update_enabled:
            yield event.plain_result("AstrBot 框架更新功能已在插件配置中关闭。")
            return
        if self._update_lock.locked():
            yield event.plain_result("已有更新任务正在执行，请稍后再试。")
            return

        yield event.plain_result("正在检查 AstrBot 框架更新，请稍候...")
        async with self._update_lock:
            try:
                result_message, need_to_restart, changelog = (
                    await self._perform_astrbot_update()
                )
            except Exception as exc:
                logger.error(f"更新 AstrBot 框架失败：{traceback.format_exc()}")
                yield event.plain_result(f"更新 AstrBot 框架失败：{exc}")
                return

        if not need_to_restart:
            yield event.plain_result(result_message)
            return

        if changelog:
            await self._send_astrbot_changelog(changelog)
        await self._save_pending_restart(event.unified_msg_origin)
        error_message = await self.restart_command(notify_admin=False)
        if error_message:
            self._clear_pending_restart()
            yield event.plain_result(error_message)
            return
        yield event.plain_result("AstrBot 更新完成，正在重启；启动完成后将发送回告。")


    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("重启astrbot", alias={"restartastrbot", "astrbotrestart"})
    async def restart_astrbot_command(self, event: AstrMessageEvent):
        logger.info("收到用户命令 '重启astrbot'。")
        yield event.plain_result("正在重启，请稍候...")
        await self._save_pending_restart(event.unified_msg_origin)
        error_message = await self.restart_command(notify_admin=False)
        if error_message:
            self._clear_pending_restart()
            yield event.plain_result(error_message)
