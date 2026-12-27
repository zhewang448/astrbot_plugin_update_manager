from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import traceback
import tempfile
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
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
from .dependency_checks import PluginDependencyIndex
from .maintenance import (
    MaintenanceActions,
    MaintenanceStore,
    compatibility_error,
    in_window,
)
from .page_settings import PageSettings
from .page_operations import PageOperations
from .plugin_utils import (
    BoundedCache,
    CustomSourceBinding,
    MarketIndex,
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
    plugin_identity,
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
SOURCE_CONCURRENCY = 5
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
    checked: list[dict[str, Any]] = field(default_factory=list)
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


@dataclass
class _SourceLookup:
    """One installation: a binding, a market lookup, or direct repository repair."""

    plugin: dict[str, Any]
    custom: CustomSourceBinding | None = None
    source: dict[str, Any] = field(default_factory=dict)
    # None skips markets. An empty URL selects the default failover pair.
    registry_url: str | None = None

    @classmethod
    def from_installation(cls, plugin: dict, *, repair: bool) -> _SourceLookup:
        source = plugin["install_source"]
        method = str(source.get("install_method") or "").strip().lower()
        # Pre-schema one-off downloads historically did not bind the test
        # branch. Do not mistake a modern registry record for that old shape.
        legacy_download = (
            not repair
            and method == "repository"
            and source.get("download_url")
            and "schema_version" not in source
            and "installed_at" not in source
        )
        if method and method != "market" and not legacy_download:
            return cls(plugin, source=source)
        recorded_market = method == "market" or (
            not method
            and (source.get("registry_url") or source.get("market_plugin_id"))
        )
        if not repair and not recorded_market:
            # A one-time reinstall URL or branch is not a persistent update binding.
            source = {}
        url = str(source.get("registry_url") or "").strip()
        return cls(
            plugin,
            source=source,
            registry_url="" if url.rstrip("/") in MARKET_URLS else url,
        )


@register(
    PLUGIN_NAME,
    "bushikq",
    "检查、备份、更新与回滚 AstrBot 插件，支持定时维护和框架更新",
    "3.2.0",
)
class PluginUpdateManager(MaintenanceActions, PageSettings, PageOperations, Star):
    _maintenance: MaintenanceStore | None = None
    maintenance_window = ""
    _scheduled_jobs: set[asyncio.Task] | None = None
    _defer_shutdown = False
    _scheduled_restart = False

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self._config_migrated = False

        self._migrate_legacy_config()
        plugin_config = self._config_section("plugin_updates")
        self.plugin_auto_update = plugin_config.get("auto_update", True)

        self.dashboard: DashboardClient | None = None
        self.scheduler: AsyncIOScheduler | None = None
        self._startup_task: asyncio.Task | None = None
        self._astrbot_startup_task: asyncio.Task | None = None
        self._pending_restart_task: asyncio.Task | None = None
        self._update_lock = asyncio.Lock()

        self._pending_restart_path = (
            StarTools.get_data_dir(PLUGIN_NAME) / "pending_restart.json"
        )

        self._load_settings()
        self._paused_schedules = set(
            self._maintenance.read().get("paused_schedules", [])
        ) & {"plugins", "framework"}
        if self.proxy_address:
            logger.info("Configured GitHub download mirror")

    def _load_settings(self) -> None:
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
        self.custom_plugin_sources = list(
            plugin_config.get("custom_plugin_sources", []) or []
        )
        self.send_changelog_to_admin = plugin_config.get(
            "send_changelog_to_admin", False
        )
        self.update_report_fields = list(
            notification_config.get(
                "update_report_fields", ["display_name", "plugin_id", "version"]
            )
            or []
        )
        self._http_cache = BoundedCache(max_entries=128)

        self.maintenance_window = str(
            plugin_config.get("maintenance_window") or ""
        ).strip()
        try:
            keep = int(plugin_config.get("backup_keep_count", 3))
        except (ValueError, TypeError):
            keep = 3
        if self._maintenance is None:
            self._maintenance = MaintenanceStore(
                self._pending_restart_path.parent, keep
            )
        else:
            self._maintenance.keep = max(1, min(20, keep))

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
        if hasattr(self.context, "register_web_api"):
            try:
                from .manager_page import ManagerPage
            except ImportError:
                logger.warning("Plugin Pages unavailable", exc_info=True)
            else:
                self._manager_page = ManagerPage(self)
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
        # A scheduled self-update unloads this instance from inside an APScheduler job.
        # Cancelling its executor here would interrupt the native install transaction.
        if self._scheduled_jobs and asyncio.current_task() in self._scheduled_jobs:
            self._defer_shutdown = True
            if self.scheduler and self.scheduler.running:
                self.scheduler.pause()
            return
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
            self.scheduler.start(paused=True)
            for kind in self._paused_schedules:
                for job in self.schedule_jobs(kind):
                    job.pause()
            self.scheduler.resume()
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
            label = (
                f"{display_name}（{name}）"
                if display_name and display_name != name
                else name
            )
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
        # Keep legacy and grouped schemas in sync using the same inventory.
        sections = [schema]
        group = schema.get("plugin_updates")
        if isinstance(group, dict) and isinstance(group.get("items"), dict):
            sections.append(group["items"])
        for section in sections:
            for key in ("white_plugin_list", "black_plugin_list"):
                item_schema = section.get(key)
                if isinstance(item_schema, dict):
                    item_schema["options"] = options
                    item_schema["labels"] = labels

            custom_schema = section.get("custom_plugin_sources")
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

    @asynccontextmanager
    async def _scheduled_batch(self):
        """Let concurrent scheduled jobs share one final restart."""
        if self._scheduled_jobs is None:
            self._scheduled_jobs = set()
        task = asyncio.current_task()
        self._scheduled_jobs.add(task)
        try:
            # Let jobs that became runnable on this tick join before any restart.
            await asyncio.sleep(0)
            yield
        finally:
            self._scheduled_jobs.discard(task)
            if not self._scheduled_jobs:
                try:
                    if self._scheduled_restart:
                        self._scheduled_restart = False
                        async with self._update_lock:
                            await self.restart_command()
                finally:
                    if self._defer_shutdown:
                        self._defer_shutdown = False
                        # APScheduler must finish the current job before shutdown.
                        task.add_done_callback(
                            lambda _: asyncio.create_task(self.terminate())
                        )

    async def _scheduled_update_check(self, *, manual=False, allow_install=True):
        if not manual and "plugins" in self._paused_schedules:
            return
        async with self._scheduled_batch():
            allowed = in_window(self.maintenance_window, datetime.now())
            if self.plugin_auto_update and allowed and allow_install:
                final_message, need_to_restart = await self._check_and_perform_updates(
                    scheduled=True
                )
            else:
                try:
                    async with self._update_lock:
                        check_result = await self.get_need_update_plugins_list()
                    final_message = self._format_plugin_check_result(check_result)
                except Exception as exc:
                    logger.exception("Scheduled plugin check failed")
                    final_message = f"定时插件检查失败：{exc}"
                if not allowed and self.plugin_auto_update:
                    final_message += "\n当前不在有效维护时段，仅检查不安装。"
                need_to_restart = False
            if manual and need_to_restart:
                final_message = final_message.replace(
                    "即将重启 AstrBot...", "请手动重启 AstrBot。"
                )
            await self.send_message_to_admin([Comp.Plain(text=final_message)])
            if need_to_restart and not manual:
                self._scheduled_restart = True
            return final_message, need_to_restart

    async def _scheduled_astrbot_update(self, *, manual=False, allow_install=True):
        if not manual and "framework" in self._paused_schedules:
            return
        if not self.astrbot_update_enabled or not self.astrbot_auto_update:
            return
        async with self._scheduled_batch():
            try:
                async with self._update_lock:
                    allowed = in_window(self.maintenance_window, datetime.now())
                    if self.astrbot_framework_auto_update and allowed and allow_install:
                        (
                            result_message,
                            need_to_restart,
                            changelog,
                        ) = await self._perform_astrbot_update()
                    else:
                        result_message = await self._check_astrbot_update_only()
                        if not allowed and self.astrbot_framework_auto_update:
                            result_message += "\n当前不在有效维护时段，仅检查不安装。"
                        need_to_restart = False
                        changelog = ""
            except Exception as exc:
                logger.exception("Scheduled framework update failed")
                result_message = f"AstrBot 定时更新失败：{exc}"
                need_to_restart = False
                changelog = ""
            await self.send_message_to_admin([Comp.Plain(text=result_message)])
            if changelog:
                await self._send_astrbot_changelog(changelog)
            if need_to_restart and not manual:
                self._scheduled_restart = True
            return result_message, need_to_restart

    async def _check_background_update(self, *, poll=False):
        """Block modifications while a prior Dashboard job is still active.

        Raises:
            RuntimeError: The task is pending or its state cannot be confirmed.
        """
        if self._maintenance is None:
            return
        state = self._maintenance.read()
        progress_id = state.get("progress_id")
        if not progress_id:
            return
        if state.get("progress_pid") == os.getpid():
            dashboard = await self._get_dashboard_client()
            progress = await dashboard.get_astrbot_update_progress(progress_id)
            if progress.get("status") == "idle":
                progress = {
                    "status": "unknown",
                    "message": "Dashboard 已无此任务，请核对已安装版本。",
                }
            elif progress.get("status") not in {"success", "error"}:
                if poll:
                    return progress
                raise RuntimeError("上次框架更新仍在后台运行，请稍后再试。")
        else:
            progress = {
                "status": "unknown",
                "message": "进程已重启，上次框架任务结果未知，请核对已安装版本。",
            }
        self._maintenance.finish_framework(
            state,
            progress.get("status") == "success",
            str(progress.get("message") or "框架后台任务已结束"),
        )
        return progress

    async def _check_astrbot_update_only(self) -> str:
        """仅检查 AstrBot 框架更新并生成通知，不启动更新任务。"""
        plan = await self.framework_check()
        if not plan["target"]:
            return f"AstrBot 当前为 {plan['current']}，已经是最新版本。"
        lines = [
            f"AstrBot 当前为 {plan['current']}，发现可用更新。",
            f"目标版本：{plan['target']}",
        ]
        if plan.get("blocked"):
            lines.append(plan["blocked"])
        if self.astrbot_send_changelog_to_admin:
            notes = plan["notes"] or "本次发布未提供更新日志。"
            lines.append(f"目标版本更新日志：\n\n{notes}")
        lines.append("当前为仅检查模式，未执行更新或重启。")
        return truncate_text("\n".join(lines), MAX_STATUS_MESSAGE_CHARS)

    async def send_message_to_admin(self, msg_components, targets=None):
        failed = []
        for admin in dict.fromkeys(self.admin_sid_list if targets is None else targets):
            try:
                if (
                    await self.context.send_message(admin, MessageChain(msg_components))
                    is False
                ):
                    failed.append(admin)
            except Exception:
                logger.warning(
                    "Could not deliver notification to %s", admin, exc_info=True
                )
                failed.append(admin)
        return failed

    async def _send_astrbot_changelog(self, changelog: str) -> None:
        """按框架日志阈值向管理员发送更新说明。"""
        changelog = truncate_text(changelog, MAX_TOTAL_CHANGELOG_CHARS)
        if len(changelog) > self.astrbot_changelog_forward_threshold:
            await self._try_send_changelog_forward([changelog])
            return
        await self.send_message_to_admin([Comp.Plain(text=changelog)])

    async def restart_command(self, notify_admin: bool = True) -> str | None:
        try:
            await self._check_background_update()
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
        plan = await self.framework_check()
        current_version, target_version = plan["current"], plan["target"]
        if not target_version:
            return f"AstrBot 当前为 {current_version}，已经是最新版本。", False, ""
        if plan.get("blocked"):
            return (
                f"发现 AstrBot {target_version}，仅检查：{plan['blocked']}",
                False,
                "",
            )

        dashboard = await self._get_dashboard_client()
        logger.info("发现 AstrBot 可用更新，正在启动更新任务。")
        progress_id = await self.start_astrbot_update(
            dashboard, current_version, target_version
        )
        last_message = ""
        for _ in range(600):
            progress = await dashboard.get_astrbot_update_progress(progress_id)
            status = str(progress.get("status") or "")
            message = str(progress.get("message") or "")
            if message and message != last_message:
                last_message = message
                logger.info("AstrBot update progress: %s", message)
            if status in {"success", "error"} and self._maintenance:
                self._maintenance.finish_framework(
                    self._maintenance.read(), status == "success", message
                )
            if status == "success":
                changelog = ""
                if self.astrbot_send_changelog_to_admin and self.admin_sid_list:
                    notes = plan["notes"] or "本次发布未提供更新日志。"
                    changelog = f"AstrBot {target_version} 更新日志：\n\n{notes}"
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

    async def _check_and_perform_updates(
        self,
        selected: set[str] | None = None,
        *,
        expected: dict[str, dict] | None = None,
        scheduled: bool = False,
    ) -> tuple[str, bool]:
        async with self._update_lock:
            try:
                await self._check_background_update()
                check_result = await self.get_need_update_plugins_list()
                if selected is not None:
                    check_result.updates = [
                        p for p in check_result.updates if p["name"] in selected
                    ]
                if scheduled and not in_window(self.maintenance_window, datetime.now()):
                    return self._format_plugin_check_result(
                        check_result
                    ) + "\n已过维护时段，仅检查不安装。", False
                if expected is not None:
                    fields = (
                        "name",
                        "author",
                        "version",
                        "root_dir_name",
                        "online_version",
                        "source_type",
                        "repository_url",
                        "market_id",
                        "registry_url",
                        "source_ref",
                        "commit_sha",
                        "download_url",
                    )
                    if (
                        len(check_result.updates) != len(expected)
                        or {row["name"] for row in check_result.updates}
                        != set(expected)
                        or any(
                            row.get(key) != expected[row["name"]].get(key)
                            for row in check_result.updates
                            for key in fields
                        )
                    ):
                        return (
                            "更新计划或来源已变化，请重新检查并确认。未执行安装。",
                            False,
                        )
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
                        await self._perform_plugin_change(plugin, "update")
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
                        logger.warning(
                            "Update failed for %s: %s", plugin_name, type(exc).__name__
                        )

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
                    try:
                        await self._build_and_send_changelogs(succeeded_update_info)
                    except Exception:
                        logger.exception("Failed to send plugin changelogs")
                        lines.append("插件已更新，发送变更日志失败。")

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
            format_update_report(check_result.updates, self._get_update_report_fields())
        ]
        if notes:
            lines.append(notes)
        return truncate_text("\n\n".join(lines), MAX_STATUS_MESSAGE_CHARS)

    @staticmethod
    def _format_check_notes(result: UpdateCheckResult) -> str:
        lines: list[str] = []
        blocked = [
            f"{item['name']}（{item['blocked']}）"
            for item in result.checked
            if item.get("blocked")
        ]
        if blocked:
            lines.append("已跳过：" + "、".join(blocked))
        pending = [row["name"] for row in result.updates if row.get("dependency_note")]
        if pending:
            lines.append("依赖待安装前确认：" + "、".join(pending))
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
            lines.append(f"同名匹配存在歧义，已跳过：{details}。可绑定自定义更新源。")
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
        entries = (
            entries if entries is not None else self._get_local_plugin_preview_entries()
        )
        if not entries:
            return "本机没有可用于预览的已加载插件。"
        return format_update_report(entries, self._get_update_report_fields())

    async def _build_local_plugin_changelog_nodes(
        self, entries: list[dict[str, str]]
    ) -> list[str]:
        plugin_dir_base = Path(self.context._star_manager.plugin_store_path)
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
        return truncate_text(
            f"【AstrBot】\n最近一次发布：{version}\n\n{notes}",
            MAX_TOTAL_CHANGELOG_CHARS,
        )

    async def _fetch_online_plugins(
        self,
        session: aiohttp.ClientSession,
        registry_url: str = "",
        *,
        no_proxy: bool = False,
    ) -> object | None:
        for url in (registry_url,) if registry_url else MARKET_URLS:
            proxied_url = (
                url if no_proxy else apply_github_proxy(url, self.proxy_address)
            )
            try:
                async with session.get(proxied_url) as response:
                    if response.status != 200:
                        logger.warning(
                            "Plugin market returned HTTP %s", response.status
                        )
                        continue
                    remote_data = await response.json(content_type=None)
                    if isinstance(remote_data, (dict, list)) and remote_data:
                        logger.info("Fetched plugin market data")
                        return remote_data
                    logger.warning("Plugin market returned empty or invalid data")
            except Exception as exc:
                logger.warning("Plugin market request failed: %s", type(exc).__name__)
        logger.error("All plugin market requests failed")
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
            self._http_cache.set(
                url,
                {
                    "etag": response.headers.get("ETag", ""),
                    "value": value,
                },
            )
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
    ) -> dict[str, Any]:
        repo_api = f"https://api.github.com/repos/{binding.owner}/{binding.repo}"
        target_ref = binding.branch
        if binding.channel == "release":
            release = await self._fetch_json_cached(
                session, f"{repo_api}/releases/latest"
            )
            target_ref = str(release.get("tag_name") or "").strip()
            if not target_ref or release.get("prerelease") or release.get("draft"):
                raise RuntimeError("未找到可用的正式发行标签")
        if not target_ref:
            repo_info = await self._fetch_json_cached(session, repo_api)
            target_ref = str(repo_info.get("default_branch") or "").strip()
        if not target_ref:
            raise RuntimeError("仓库没有可用的默认分支")

        commit_api = f"{repo_api}/commits/{quote(target_ref, safe='')}"
        commit_info = await self._fetch_json_cached(session, commit_api)
        commit_sha = str(commit_info.get("sha") or "").strip()
        if not re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha):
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
            raise RuntimeError(
                "原仓库的目标提交中找不到 metadata.yaml 或 metadata.yml。"
            )

        download_url = f"{binding.repo_url}/archive/{commit_sha}.zip"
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
        metadata: dict[str, Any],
        pins: dict,
        targeted: bool,
        dependencies: PluginDependencyIndex,
        **source_fields: Any,
    ) -> None:
        """Apply the same lock, compatibility and comparison rules to all sources."""
        name = plugin["name"]
        online_version = str(metadata.get("version") or "").strip()
        author = plugin.get("author")
        if (
            not author
            and plugin.get("failed")
            and source_fields.get("source_type") != "market"
        ):
            saved = str(plugin["install_source"].get("market_plugin_id") or "")
            owner, _, saved_name = saved.partition("/")
            if saved_name.lower() == name.lower():
                author = owner
        author = author or metadata.get("author") or ""
        identity = plugin_identity(author, name)
        remote_identity = plugin_identity(metadata.get("author"), metadata.get("name"))
        blocked = (
            f"版本锁定 {pins[name]}" if name in pins else compatibility_error(metadata)
        )
        note = ""
        if not blocked:
            if metadata.get("author") and (not identity or identity != remote_identity):
                blocked = "目标插件身份与本地 author/name 不一致"
            else:
                blocked, note = dependencies.check(plugin, metadata)
        item = {
            **plugin,
            "author": author,
            "online_version": online_version,
            "blocked": blocked,
            "dependency_note": note,
            **source_fields,
        }
        result.checked.append(item)
        if blocked:
            return
        if targeted:
            # Repair can use verified metadata even when the local version is missing.
            result.repair_candidate = item.copy()

        local_version = clean_version(plugin["version"])
        remote_version = clean_version(online_version)
        if not is_valid_version(local_version) or not is_valid_version(remote_version):
            item["blocked"] = "版本号无效，无法比较"
        else:
            try:
                if (
                    VersionComparator.compare_version(local_version, remote_version)
                    == -1
                ):
                    result.updates.append(item)
                return
            except Exception as exc:
                logger.warning(
                    "Version comparison failed for %s: %s", name, type(exc).__name__
                )
                item["blocked"] = "版本号无法比较"
        result.invalid_versions.append(
            {
                "name": name,
                "version": plugin["version"],
                "online_version": online_version,
            }
        )

    async def _fetch_market_indexes(
        self,
        session: aiohttp.ClientSession,
        lookups: list[_SourceLookup],
        no_proxy: bool,
    ) -> dict[str, MarketIndex | None]:
        """Fetch each required registry once; keep only its index for this scan."""
        urls = dict.fromkeys(
            row.registry_url for row in lookups if row.registry_url is not None
        )
        limit = asyncio.Semaphore(SOURCE_CONCURRENCY)

        async def fetch(url: str) -> MarketIndex | None:
            async with limit:
                try:
                    if no_proxy:
                        data = await self._fetch_online_plugins(
                            session, url, no_proxy=True
                        )
                    elif url:
                        data = await self._fetch_online_plugins(session, url)
                    else:
                        data = await self._fetch_online_plugins(session)
                    return (
                        await asyncio.to_thread(build_market_index, data)
                        if data
                        else None
                    )
                except Exception as exc:
                    logger.warning(
                        "Plugin market lookup failed: %s", type(exc).__name__
                    )
                    return None

        indexes = await asyncio.gather(*(fetch(url) for url in urls))
        return dict(zip(urls, indexes))

    def _resolve_market(
        self,
        result: UpdateCheckResult,
        lookup: _SourceLookup,
        index: MarketIndex | None,
        pins: dict,
        targeted: bool,
        dependencies: PluginDependencyIndex,
    ) -> CustomSourceBinding | None:
        """Record a market result; only return a binding for eligible GitHub fallback."""
        plugin, source = lookup.plugin, lookup.source
        name = plugin["name"]
        if lookup.registry_url is None:
            method = str(source.get("install_method") or "").strip().lower()
            if method in {"repository", "url", "git"}:
                repo = parse_github_repo_ref(source.get("repo") or plugin["repo"])
                if repo:
                    return CustomSourceBinding(name, *repo)
            result.source_errors.append(
                {
                    "name": name,
                    "error": "非市场安装，缺少可核对的仓库，请先绑定更新源。",
                }
            )
            return None
        recorded = bool(
            source.get("install_method")
            or str(source.get("registry_url") or "").strip()
            or source.get("market_plugin_id")
        )
        if index is None:
            result.market_fetch_failed = True
            if recorded:
                return None
        match = (
            find_market_entry({**plugin, "install_source": source}, index)
            if index is not None
            else None
        )
        if match and match.entry:
            entry = match.entry
            if not (entry.get("download_url") or entry.get("repo")):
                result.source_errors.append(
                    {"name": name, "error": "市场条目缺少可验证的仓库或安装包"}
                )
            elif plugin["failed"] and match.matched_by not in {
                "install_source",
                "repo",
            }:
                result.source_errors.append(
                    {"name": name, "error": "缺少可验证的原安装仓库，请绑定更新源。"}
                )
            else:
                self._append_version_update(
                    result,
                    plugin,
                    entry,
                    pins,
                    targeted,
                    dependencies,
                    download_url=migrate_github_owner_url(entry.get("download_url")),
                    source_type="market",
                    repository_url=migrate_github_owner_url(entry.get("repo")),
                    market_id=entry["_market_id"],
                    registry_url=lookup.registry_url,
                    matched_by=match.matched_by,
                )
            return None
        if match and match.status == "source_conflict":
            result.source_errors.append(
                {
                    "name": name,
                    "error": "市场条目的身份或仓库与安装记录不一致，已跳过。",
                }
            )
            return None

        github = parse_github_repo_ref(source.get("repo") or plugin["repo"])
        if match and match.status == "ambiguous" and (recorded or not github):
            result.ambiguous.append({"name": name, "candidates": match.candidates})
        elif match and recorded:
            result.source_errors.append(
                {"name": name, "error": "原市场找不到已记录的插件条目。"}
            )
        elif github:
            return CustomSourceBinding(name, *github)
        elif match:
            result.not_found.append(plugin)
        return None

    async def _check_repositories(
        self,
        session: aiohttp.ClientSession,
        checks: list[tuple[dict, CustomSourceBinding, bool]],
        result: UpdateCheckResult,
        pins: dict,
        targeted: bool,
        dependencies: PluginDependencyIndex,
    ) -> None:
        """Share network work only; validate identity and classify errors per install."""
        limit = asyncio.Semaphore(SOURCE_CONCURRENCY)
        requests: dict[tuple[str, str, str], asyncio.Task] = {}

        async def fetch(binding: CustomSourceBinding):
            async with limit:
                return await self._fetch_custom_source(session, binding)

        pending = []
        for plugin, binding, custom in checks:
            key = (binding.repo_id, binding.branch, binding.channel)
            if key not in requests:
                requests[key] = asyncio.create_task(fetch(binding))
            pending.append((plugin, binding, custom, requests[key]))

        # One task per distinct source. Consume results in installation order, not
        # completion order; a failed request may affect several different installs.
        await asyncio.gather(*requests.values(), return_exceptions=True)
        for plugin, binding, custom, request in pending:
            name = plugin["name"]
            try:
                remote = request.result()
                if remote["name"] != name:
                    raise RuntimeError(
                        f"远端插件名 {remote['name']} 与本地插件名不一致"
                    )
                remote_repo = normalize_repo(remote.get("repo"))
                if remote_repo and remote_repo != binding.repo_id.lower():
                    raise RuntimeError("远端 metadata 仓库与检查的仓库不一致")
                self._append_version_update(
                    result,
                    plugin,
                    remote,
                    pins,
                    targeted,
                    dependencies,
                    download_url=remote["download_url"],
                    source_type="custom" if custom else "repository",
                    repository_url=remote["repo_url"],
                    source_ref=remote["ref"],
                    commit_sha=remote["commit_sha"],
                    matched_by="custom_binding" if custom else "repository",
                )
            except Exception as exc:
                logger.debug("检查插件 %s 的 GitHub 来源失败", name, exc_info=True)
                if custom:
                    result.custom_source_errors.append(
                        {"plugin": name, "error": str(exc)}
                    )
                elif isinstance(exc, GitHubRequestError) and exc.status == 404:
                    result.unavailable_repositories.append(name)
                else:
                    result.source_errors.append({"name": name, "error": str(exc)})

    async def _apply_plugin_update(self, plugin: dict[str, Any]) -> None:
        """Apply the resolved source through AstrBot's native plugin manager."""
        update = self.context._star_manager.update_plugin
        parameters = inspect.signature(update).parameters
        proxy = plugin.get("proxy", self.proxy_address)
        kwargs = {"plugin_name": plugin["name"], "proxy": proxy}
        if plugin.get("failed"):
            if "failed_dir_name" not in parameters:
                raise RuntimeError("修复加载失败的插件需要 AstrBot 4.30.2 或更新版本。")
            kwargs["failed_dir_name"] = plugin["root_dir_name"]
        repo_url = plugin.get("repository_url", "")
        if repo_url and "repo_url" in parameters:
            kwargs["repo_url"] = repo_url
        download_url = plugin.get("download_url", "")
        if download_url and "download_url" in parameters:
            kwargs["download_url"] = apply_github_proxy(download_url, proxy)
        elif plugin["source_type"] != "market" or (
            "repo_url" not in kwargs
            and (
                normalize_repo(repo_url) != normalize_repo(plugin.get("repo"))
                or migrate_github_owner_url(plugin.get("repo"))
                != str(plugin.get("repo") or "").strip()
            )
        ):
            raise RuntimeError("当前 AstrBot 版本无法使用本次确认的插件来源。")
        await update(**kwargs)

    async def _local_plugins_for_check(
        self,
        result: UpdateCheckResult,
        repair_target: str,
        reinstall_target: str,
        stars: tuple,
    ) -> list[dict[str, Any]]:
        """Prefer the Dashboard inventory, which also includes failed installations."""
        targeted = bool(repair_target or reinstall_target)
        black_set = {normalize_name(n) for n in self.black_plugin_list if n}
        white_set = {normalize_name(n) for n in self.white_plugin_list if n}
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
                for plugin in stars
            ]
        local_plugins: list[dict[str, Any]] = []
        for plugin in installed:
            name = str(plugin.get("name") or "").strip()
            if not name or plugin.get("reserved"):
                continue
            if reinstall_target and (name != reinstall_target or plugin.get("failed")):
                continue
            normalized = normalize_name(name)
            if not targeted and (
                normalized in black_set or (white_set and normalized not in white_set)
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
        return local_plugins

    async def get_need_update_plugins_list(
        self,
        *,
        repair_target: str = "",
        reinstall_target: str = "",
        no_proxy: bool = False,
    ) -> UpdateCheckResult:
        """Check installed plugins or resolve the source of one failed installation.

        Args:
            repair_target: Name or installation directory selected by an administrator.
            reinstall_target: Exact loaded plugin selected for reinstallation.
            no_proxy: Bypass the GitHub prefix for this manual source lookup.

        Returns:
            The version check and any verified source for the selected repair.
        """
        pins = self._maintenance.read()["locks"] if self._maintenance else {}
        targeted = bool(repair_target or reinstall_target)
        bindings, claimed_plugins, config_errors = parse_custom_source_bindings(
            self.custom_plugin_sources
        )
        result = UpdateCheckResult(status="ok")
        get_stars = getattr(getattr(self, "context", None), "get_all_stars", None)
        stars = tuple(get_stars()) if get_stars else ()
        local_plugins = await self._local_plugins_for_check(
            result, repair_target, reinstall_target, stars
        )
        if reinstall_target and len(local_plugins) != 1:
            result.source_errors.append(
                {"name": reinstall_target, "error": "找不到唯一匹配的本地插件。"}
            )
            return result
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

        lookups = []
        for plugin in local_plugins:
            name = plugin["name"]
            if plugin["failed"]:
                result.failed_plugins.append(plugin["root_dir_name"] or name)
            if name in claimed_plugins:
                # Invalid explicit bindings must not silently fall back to another source.
                if name in bindings:
                    lookups.append(_SourceLookup(plugin, custom=bindings[name]))
            else:
                lookups.append(
                    _SourceLookup.from_installation(plugin, repair=bool(repair_target))
                )

        registry_count = 0
        if lookups:
            registry_count = await self._check_sources(
                lookups, result, pins, targeted, no_proxy, PluginDependencyIndex(stars)
            )

        if result.status == "ok" and (
            result.market_fetch_failed
            or result.custom_source_errors
            or result.source_errors
            or result.unavailable_repositories
        ):
            result.status = "partial"
        if self._maintenance is not None and not targeted:
            state = self._maintenance.read()
            state["last_check"] = (
                datetime.now().astimezone().isoformat(timespec="seconds")
            )
            self._maintenance.save(state)
        self._write_debug_data(local_plugins, registry_count, result)
        return result

    async def _check_sources(
        self,
        lookups: list[_SourceLookup],
        result: UpdateCheckResult,
        pins: dict,
        targeted: bool,
        no_proxy: bool,
        dependencies: PluginDependencyIndex,
    ) -> int:
        """Resolve markets before scheduling repository fallbacks in the same session."""
        repository_checks = []
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
            registries = await self._fetch_market_indexes(session, lookups, no_proxy)
            for lookup in lookups:
                binding = lookup.custom or self._resolve_market(
                    result,
                    lookup,
                    registries.get(lookup.registry_url),
                    pins,
                    targeted,
                    dependencies,
                )
                if binding:
                    repository_checks.append(
                        (lookup.plugin, binding, lookup.custom is not None)
                    )
            count = len(registries)
            if (
                result.market_fetch_failed
                and not repository_checks
                and not any(index is not None for index in registries.values())
                and not result.failed_plugins
            ):
                result.status = "fetch_failed"
            # Large market indexes need not survive the GitHub phase.
            del registries
            if repository_checks:
                await self._check_repositories(
                    session, repository_checks, result, pins, targeted, dependencies
                )
            return count

    def _write_debug_data(
        self,
        local_plugins: list[dict[str, Any]],
        registry_count: int,
        result: UpdateCheckResult,
    ) -> None:
        if not self.test_mode:
            return
        # Do not persist registry payloads or authenticated URLs in debug output.
        debug_path = self._maintenance.root / "last_check.json"
        try:
            snapshot = {
                "time": datetime.now().astimezone().isoformat(timespec="seconds"),
                "status": result.status,
                "market_entries": registry_count,
                "installed": [item["name"] for item in local_plugins],
                "checked": [
                    {
                        key: item.get(key)
                        for key in (
                            "name",
                            "version",
                            "online_version",
                            "source_type",
                            "commit_sha",
                        )
                    }
                    for item in result.checked
                ],
                "updates": [item["name"] for item in result.updates],
            }
            debug_path.write_text(
                json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            logger.warning("Failed to write the local check summary", exc_info=True)

    async def _build_and_send_changelogs(
        self, succeeded_updates: list[dict[str, Any]]
    ) -> None:
        """Send installed changelogs before requesting a restart.

        Args:
            succeeded_updates: Version ranges confirmed by the installer.
        """
        plugin_dir_base = Path(self.context._star_manager.plugin_store_path)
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
                changelog_text = extract_changelog_range(
                    raw_text, old_version, new_version
                )
            except Exception as exc:
                logger.warning(f"读取插件 {plugin_name} 的 CHANGELOG 失败：{exc}")
                continue

            if not changelog_text:
                continue

            display_name = str(info.get("display_name") or plugin_name or "未知")
            header = (
                f"【{display_name}】\n{old_version or '未知'} → {new_version or '未知'}"
            )
            node_texts.append(f"{header}\n\n{changelog_text}")

        if not node_texts:
            return

        await self._try_send_changelog_forward(node_texts)

    async def _try_send_changelog_forward(self, node_texts: list[str]) -> None:
        """尝试以合并转发发送更新日志；平台不支持时降级为长文本。"""
        NodeCls = getattr(Comp, "Node", None)
        NodesCls = getattr(Comp, "Nodes", None)

        targets = self.admin_sid_list
        if NodeCls and NodesCls:
            try:
                nodes = [
                    NodeCls(
                        uin="0",
                        name="插件更新管理器",
                        content=[
                            Comp.Plain(
                                text=truncate_text(text, MAX_TOTAL_CHANGELOG_CHARS)
                            )
                        ],
                    )
                    for text in node_texts
                ]
                targets = await self.send_message_to_admin([NodesCls(nodes=nodes)])
                if not targets:
                    return
            except Exception as exc:
                logger.warning(f"发送合并转发失败，降级为长文本：{exc}")

        # 降级：拼接成一条长文本，超出限制时截断。
        separator = "\n\n" + "─" * 20 + "\n\n"
        combined = separator.join(node_texts)
        combined = truncate_text(
            f"本次更新日志：\n\n{combined}", MAX_TOTAL_CHANGELOG_CHARS
        )
        await self.send_message_to_admin([Comp.Plain(text=combined)], targets)

    # ===== 管理命令：帮助 =====
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("更新管理帮助", alias={"updatemanagerhelp"})
    async def update_manager_help_command(self, event: AstrMessageEvent):
        """返回插件全部管理员命令的分类帮助。"""
        yield event.plain_result(
            "插件更新管理帮助\n\n"
            "【插件更新】\n"
            "检查插件更新 / 插件更新计划：仅检查来源、兼容性和可用更新。\n"
            "插件更新历史 / 重试更新 [插件名]：查看记录或重试失败项。\n"
            "锁定插件 <插件名> [版本] / 解除锁定 <插件名> / 查看锁定插件\n"
            "备份插件 <插件名> / 插件备份列表 [插件名] / 插件回滚 <插件名> [版本或备份 ID]\n"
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
    @filter.command(
        "检查插件更新", alias={"checkpluginupdates", "checkplugins", "插件更新计划"}
    )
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

        report = self._format_plugin_check_result(check_result)
        if "插件更新计划" in event.message_str and check_result.updates:
            plan = []
            for item in check_result.updates:
                source = {
                    "market": "市场",
                    "custom": "自定义源",
                    "repository": "原仓库",
                }.get(item["source_type"], "未知")
                repository = parse_github_repo_ref(item.get("repository_url"))
                repo = "/".join(repository[:2]) if repository else ""
                ref = item.get("source_ref", "")
                sha = item.get("commit_sha", "")[:8]
                parts = (item["name"], source, repo, ref, sha)
                plan.append(" · ".join(part for part in parts if part))
            report += "\n\n更新来源\n" + "\n".join(plan)
            report += "\n安装前备份源码并核对安装包，依赖与数据库不参与回滚。"
        yield event.plain_result(
            truncate_text(report, MAX_STATUS_MESSAGE_CHARS)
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
            async with self._update_lock:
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

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("插件更新历史")
    async def history_command(self, event: AstrMessageEvent):
        rows = self.maintenance_snapshot()["history"][:20]
        lines = [
            f"{row['time'][:16]} · {row['name']} · {row['action']} · "
            f"{row['version'] or '-'} → {row['target'] or '-'} · "
            f"{'成功' if row['ok'] else '失败'} {row['message']}"
            for row in rows
        ]
        yield event.plain_result(
            truncate_text(
                "\n".join(lines) or "暂无更新历史。", MAX_STATUS_MESSAGE_CHARS
            )
        ).use_t2i(False)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("重试更新")
    async def retry_updates_command(self, event: AstrMessageEvent, name: str = ""):
        latest = {}
        for row in self.maintenance_snapshot()["history"]:
            if row["action"] in {"update", "rollback", "repair", "reinstall"}:
                latest.setdefault(row["name"], row)
        selected = {
            key
            for key, row in latest.items()
            if row["action"] == "update" and not row["ok"]
        }
        if name:
            selected.intersection_update({name})
        if not selected:
            yield event.plain_result("没有可重试的失败更新。")
            return
        yield event.plain_result("正在重新检查失败项的来源和版本。")
        message, restart = await self._check_and_perform_updates(selected=selected)
        yield event.plain_result(message).use_t2i(False)
        if restart:
            async with self._update_lock:
                await self.restart_command()

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("锁定插件")
    async def pin_command(self, event: AstrMessageEvent, name: str, version: str = ""):
        try:
            message = await self.set_plugin_lock(name, version or None)
        except Exception as exc:
            message = f"锁定失败：{exc}"
        yield event.plain_result(message)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("解除锁定")
    async def unpin_command(self, event: AstrMessageEvent, name: str):
        try:
            message = await self.set_plugin_lock(name, "")
        except Exception as exc:
            message = f"解除锁定失败：{exc}"
        yield event.plain_result(message)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("查看锁定插件")
    async def pins_command(self, event: AstrMessageEvent):
        pins = self.maintenance_snapshot()["locks"]
        lines = [f"{name} · {version}" for name, version in pins.items()]
        yield event.plain_result(
            truncate_text(
                "\n".join(lines) or "暂无版本锁定。", MAX_STATUS_MESSAGE_CHARS
            )
        )

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("备份插件")
    async def backup_command(self, event: AstrMessageEvent, name: str):
        try:
            message = await self.backup_plugin(name)
        except Exception as exc:
            message = f"备份失败：{exc}"
        yield event.plain_result(message)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("插件备份列表")
    async def backups_command(self, event: AstrMessageEvent, name: str = ""):
        rows = self.maintenance_snapshot()["backups"]
        lines = [
            f"{row['name']} · {row['version']} · {row['time'][:16]} · {row['size'] / 1024:.1f} KiB\n{row['id']}"
            for row in rows
            if not name or row["name"] == name
        ]
        yield event.plain_result(
            truncate_text(
                "\n".join(lines) or "未找到源码备份。", MAX_STATUS_MESSAGE_CHARS
            )
        ).use_t2i(False)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("插件回滚")
    async def rollback_command(
        self, event: AstrMessageEvent, name: str, version: str = ""
    ):
        yield event.plain_result("正在校验并回滚插件源码。依赖和数据库变更需单独核实。")
        try:
            message = await self.rollback_plugin(name, version)
        except Exception as exc:
            message = f"回滚失败：{exc}"
        yield event.plain_result(message)

    # ===== 管理命令：插件维护 =====
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("安装插件", alias={"installplugin", "plugininstall"})
    async def install_plugin_command(self, event: AstrMessageEvent):
        """通过 AstrBot 原生插件管理器安装指定仓库。"""
        parts = str(getattr(event, "message_str", "") or "").strip().split(maxsplit=1)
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
                await self._check_background_update()
                plugin_info = await self._install_repository(repo_url)
                installed_name = (
                    plugin_info.get("name") if isinstance(plugin_info, dict) else None
                )
                suffix = f"：{installed_name}" if installed_name else ""
                yield event.plain_result(
                    f"插件安装成功{suffix}。AstrBot 已完成下载、校验、依赖处理并加载。"
                ).use_t2i(False)
            except Exception as exc:
                logger.warning("Installation failed: %s", type(exc).__name__)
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
                    await self._perform_plugin_change(result.repair_candidate, "repair")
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
        parts = str(event.message_str or "").strip().removeprefix("/").strip().split()
        if parts and parts[0].lower() in {
            "重新安装插件",
            "reinstallplugin",
            "reinstall",
        }:
            parts.pop(0)
        use_proxy = "--no-proxy" not in parts
        parts = [part for part in parts if part != "--no-proxy"]
        link_only = bool(parts) and parts[0].startswith(
            ("http://", "https://", "github.com/", "www.github.com/")
        )
        if (
            not parts
            or len(parts) > (1 if link_only else 2)
            or any(p.startswith("--") for p in parts)
        ):
            yield event.plain_result(
                "用法：重新安装插件 <插件名> [仓库地址或下载链接] [--no-proxy]\n"
                "或：重新安装插件 <仓库链接> [--no-proxy]"
            )
            return
        target = "" if link_only else parts.pop(0)
        custom_url = migrate_github_owner_url(parts[0]) if parts else ""
        proxy = self.proxy_address if use_proxy else ""
        yield event.plain_result("正在核对重装来源和版本，请稍候。")
        async with self._update_lock:
            try:
                await self._check_background_update()
                if target:
                    matches = [
                        p
                        for p in self.context.get_all_stars()
                        if normalize_name(p.name) == normalize_name(target)
                        and not getattr(p, "reserved", False)
                    ]
                    if len(matches) != 1:
                        raise ValueError("未找到唯一匹配的第三方插件")
                    target = matches[0].name
                with tempfile.TemporaryDirectory(dir=self._maintenance.root) as tmp:
                    archive = None
                    if custom_url:
                        parsed = urlparse(
                            custom_url
                            if "://" in custom_url
                            else f"https://{custom_url}"
                        )
                        github = normalize_github_url_to_archive(custom_url)
                        if github:
                            owner, repo, download = github
                            if len(parsed.path.strip("/").split("/")) == 2:
                                async with aiohttp.ClientSession(
                                    timeout=aiohttp.ClientTimeout(total=15),
                                    trust_env=True,
                                ) as session:
                                    info = await self._fetch_json_cached(
                                        session,
                                        f"https://api.github.com/repos/{owner}/{repo}",
                                    )
                                branch = str(info.get("default_branch") or "").strip()
                                if not branch:
                                    raise ValueError(
                                        "无法确定默认分支，请指定分支或安装包"
                                    )
                                download = normalize_github_url_to_archive(
                                    custom_url, branch
                                )[2]
                        elif parsed.hostname in {"github.com", "www.github.com"}:
                            raise ValueError("无法识别 GitHub 仓库地址")
                        else:
                            download = custom_url
                        archive = Path(tmp) / "reinstall.zip"
                        # Read metadata from the same immutable bytes consumed by the installer.
                        remote_plugin = await self._download_archive(
                            apply_github_proxy(download, proxy), archive
                        )
                        remote_name = str(remote_plugin.get("name") or "").strip()
                        if target and target != remote_name:
                            raise ValueError("指定安装包的插件名与本地插件名不一致")
                        target = remote_name
                        installed = self._installed_plugin(target)
                        candidate = {
                            "name": target,
                            "author": getattr(installed, "author", ""),
                            "archive_metadata": remote_plugin,
                            "version": str(installed.version),
                            "root_dir_name": installed.root_dir_name,
                            "online_version": str(remote_plugin["version"]),
                            "source_type": "explicit",
                            "download_url": download,
                        }
                    else:
                        result = await self.get_need_update_plugins_list(
                            reinstall_target=target, no_proxy=not use_proxy
                        )
                        candidate = result.repair_candidate
                        if not candidate:
                            raise ValueError(
                                self._format_check_notes(result)
                                or "无法确认重装来源，已停止。"
                            )
                    candidate["proxy"] = proxy
                    await self._perform_plugin_change(
                        candidate, "reinstall", archive=archive
                    )
                    source = {
                        "custom": "自定义源",
                        "market": "原市场",
                        "repository": "原仓库",
                        "explicit": "指定地址",
                    }[candidate["source_type"]]
                    accelerated = apply_github_proxy(
                        candidate.get("download_url", ""), proxy
                    ) != candidate.get("download_url", "")
                    mode = (
                        "已使用代理"
                        if accelerated
                        else ("代理已启用" if proxy else "未使用代理")
                    )
                    message = f"插件 {target} 已重装并重新加载。\n来源：{source}\n代理：{mode}"
            except Exception as exc:
                logger.warning(
                    "Reinstallation stopped for %s: %s", target, type(exc).__name__
                )
                message = f"重新安装失败：{exc}"
        yield event.plain_result(
            truncate_text(message, MAX_STATUS_MESSAGE_CHARS)
        ).use_t2i(False)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("清除插件数据", alias={"clearplugindata", "clearplugin"})
    async def clear_plugin_data_command(self, event: AstrMessageEvent):
        """清除指定插件的 AstrBot 持久化数据，并重新加载插件。"""
        parts = str(getattr(event, "message_str", "") or "").strip().split(maxsplit=2)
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
        if root_dir_name in {".", ".."} or any(
            char in root_dir_name for char in ("/", "\\", ":")
        ):
            yield event.plain_result("目标插件目录名不安全，未执行任何删除操作。")
            return
        if bool(getattr(target, "reserved", False)):
            yield event.plain_result(
                "不能清除 AstrBot 保留插件的数据，未执行任何删除操作。"
            )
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
            yield event.plain_result(
                "已有一次插件更新、安装或数据清理正在执行，请稍后再试。"
            )
            return

        yield event.plain_result(
            f"已确认，正在清除插件「{plugin_name}」的数据并重载插件，请稍候..."
        )
        async with self._update_lock:
            try:
                await self._check_background_update()
                if self.context.get_registered_star(plugin_name) is not target:
                    raise RuntimeError("插件状态已变化，未清理数据，请重新确认")
                active = bool(getattr(target, "activated", True))
                plugin_id = str(getattr(target, "plugin_id", "") or "") or None
                base = Path(manager.plugin_store_path).parent.resolve(strict=True)
                directories = [
                    base / key / root_dir_name
                    for key in ("plugin_data", "plugins_data")
                ]
                if any(
                    path.is_symlink() or path.resolve() != path for path in directories
                ):
                    raise RuntimeError("数据目录包含链接，已取消清理")
                if active:
                    if not all(
                        callable(getattr(manager, op, None))
                        for op in ("turn_off_plugin", "turn_on_plugin")
                    ):
                        raise RuntimeError("框架不支持先停用再清理，未执行删除")
                    await manager.turn_off_plugin(plugin_name)
                try:
                    if getattr(target, "activated", False):
                        raise RuntimeError("插件未停用，已取消清理")
                    await cleanup_method(
                        root_dir_name=root_dir_name,
                        plugin_label=plugin_name,
                        plugin_id=plugin_id,
                        delete_config=False,
                        delete_data=True,
                    )
                    if any(path.exists() for path in directories):
                        raise RuntimeError("插件文件数据未清除，请查看框架日志")
                    if plugin_id and await sp.range_get_async("plugin", plugin_id):
                        raise RuntimeError("插件 KV 数据未清除，请查看框架日志")
                finally:
                    if active:
                        await manager.turn_on_plugin(plugin_name)
                reload_result = (
                    True
                    if active
                    else await reload_method(specified_plugin_name=plugin_name)
                )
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
                logger.error(
                    f"清除插件 {plugin_name} 数据失败：{traceback.format_exc()}"
                )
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
        async with self._update_lock:
            try:
                plan = await self.framework_check()
            except Exception as exc:
                logger.error(f"检查 AstrBot 框架更新失败：{traceback.format_exc()}")
                yield event.plain_result(f"检查 AstrBot 框架更新失败：{exc}")
                return

        current_version, target_version = plan["current"], plan["target"]
        if not target_version:
            yield event.plain_result(
                f"AstrBot 当前为 {current_version}，已经是最新版本。"
            )
            return

        lines = [f"AstrBot 当前为 {current_version}，发现可用更新。"]
        channel = "包含预发布版本的检查已开启，" if plan["prerelease"] else ""
        lines.append(f"{channel}目标版本：{target_version}")
        lines.append(
            plan.get("blocked") or "发送“更新astrbot”即可下载、更新依赖并重启。"
        )
        notes = plan["notes"] or "本次发布未提供更新日志。"
        lines.append(f"{target_version} 更新日志：\n\n{notes}")
        result_text = "\n".join(lines)
        if len(notes) > self.astrbot_changelog_forward_threshold:
            NodeCls = getattr(Comp, "Node", None)
            NodesCls = getattr(Comp, "Nodes", None)
            if NodeCls and NodesCls:
                try:
                    forward_result_text = truncate_text(
                        result_text, MAX_TOTAL_CHANGELOG_CHARS
                    )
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
                    logger.warning(
                        f"构造 AstrBot 更新日志合并转发失败，降级为文本：{exc}"
                    )
        yield event.plain_result(
            truncate_text(result_text, MAX_TOTAL_CHANGELOG_CHARS)
        ).use_t2i(False)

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
                (
                    result_message,
                    need_to_restart,
                    changelog,
                ) = await self._perform_astrbot_update()
            except Exception as exc:
                logger.error(f"更新 AstrBot 框架失败：{traceback.format_exc()}")
                yield event.plain_result(f"更新 AstrBot 框架失败：{exc}")
                return

        if not need_to_restart:
            yield event.plain_result(result_message)
            return

        if changelog:
            await self._send_astrbot_changelog(changelog)
        async with self._update_lock:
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
        if self._update_lock.locked():
            yield event.plain_result("更新管理任务运行中，暂时不能重启。")
            return
        yield event.plain_result("正在重启，请稍候...")
        async with self._update_lock:
            await self._save_pending_restart(event.unified_msg_origin)
            error_message = await self.restart_command(notify_admin=False)
            if error_message:
                self._clear_pending_restart()
                yield event.plain_result(error_message)
