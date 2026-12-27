"""Operations shared by the plugin page and the live scheduler."""

from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime

from astrbot.api import sp

from .dashboard_client import (
    framework_install_blocked,
    get_astrbot_version,
    is_framework_upgrade,
)
from .maintenance import in_window
from .plugin_utils import parse_custom_source_bindings, normalize_name


def public_text(value):
    text = re.sub(r"https?://\S+", "[链接已隐藏]", str(value or ""), flags=re.I)
    return re.sub(
        r"(?i)\b(?:bearer|token|password|api[_-]?key|secret|authorization)\b[\s:=]+[^\n]+",
        "[凭据已隐藏]",
        text,
    )[:500]


class PageOperations:
    _paused_schedules = frozenset()
    _page_run = None
    _last_run = None
    _markets = None

    async def refresh_markets(self):
        """Only expose the market identifier, never source URLs or credentials."""
        self._markets = {}
        try:
            records = await sp.global_get("plugin_install_sources", {})
        except Exception:
            return
        if isinstance(records, dict):
            self._markets = {
                directory: str(row["market_plugin_id"])
                for directory, row in records.items()
                if isinstance(row, dict)
                and row.get("install_method") == "market"
                and row.get("market_plugin_id")
            }

    @staticmethod
    def source_issues(result):
        notes = {row["name"]: "未找到匹配的市场条目或仓库" for row in result.not_found}
        notes.update({row["name"]: "存在多个同名市场条目" for row in result.ambiguous})
        notes.update(
            {name: "仓库或分支不可访问" for name in result.unavailable_repositories}
        )
        for row in result.source_errors + result.custom_source_errors:
            notes[row.get("name") or row.get("plugin")] = public_text(row["error"])
        return notes

    def _all_jobs(self):
        return self.scheduler.get_jobs() if getattr(self, "scheduler", None) else []

    def schedule_jobs(self, kind, jobs=None):
        if jobs is None:
            jobs = self._all_jobs()
        suffix = "_plugin_update" if kind == "plugins" else "_astrbot_update"
        return [job for job in jobs if suffix in job.id]

    def schedule_view(self):
        now = datetime.now().astimezone()
        allowed = in_window(self.maintenance_window, now)
        all_jobs = self._all_jobs()
        tasks = []
        for kind, section in (
            ("plugins", "plugin_updates"),
            ("framework", "framework_updates"),
        ):
            cfg = self._config_section(section) if hasattr(self, "config") else {}
            jobs = self.schedule_jobs(kind, all_jobs)
            times = [j.next_run_time for j in jobs if j.next_run_time]
            tasks.append(
                {
                    "kind": kind,
                    "enabled": bool(jobs),
                    "paused": kind in self._paused_schedules,
                    "next": min(times).astimezone().isoformat(timespec="seconds")
                    if times
                    else "",
                    "mode": cfg.get("schedule_mode", "interval"),
                    "hours": cfg.get("interval_hours", 24),
                    "days": cfg.get("check_weekdays", []),
                    "times": cfg.get("check_times", []),
                    "startup": cfg.get("check_on_startup", False),
                    "automatic": cfg.get("auto_update", True),
                    "will_install": bool(
                        cfg.get("auto_update", True)
                        and allowed
                        and (kind != "framework" or not framework_install_blocked())
                    ),
                }
            )
        return {
            "tasks": tasks,
            "host_time": now.isoformat(timespec="seconds"),
            "running": self._page_run is not None,
            "last": self._last_run,
        }

    def change_schedule(self, kind, paused):
        jobs = self.schedule_jobs(kind)
        if not jobs or kind not in ("plugins", "framework") or type(paused) is not bool:
            raise ValueError("请先在配置中启用该定时任务。")
        pending = set(self._paused_schedules)
        if paused:
            pending.add(kind)
        else:
            pending.discard(kind)
        state = self._maintenance.read()
        state["paused_schedules"] = sorted(pending)
        self._maintenance.save(state)
        self._paused_schedules = pending
        for job in jobs:
            if paused:
                job.pause()
            elif not job.next_run_time:
                job.resume()

    def run_schedule(self, kind, will_install):
        task = next(
            (t for t in self.schedule_view()["tasks"] if t["kind"] == kind), None
        )
        if not task or not task["enabled"] or task["will_install"] is not will_install:
            raise ValueError("任务或维护时段已变化，请刷新后重新确认。")
        if self._page_run or self._scheduled_jobs:
            raise ValueError("已有定时任务正在执行。")

        async def execute():
            try:
                run = (
                    self._scheduled_update_check
                    if kind == "plugins"
                    else self._scheduled_astrbot_update
                )
                message, restart = await run(manual=True, allow_install=will_install)
                if restart and kind == "framework":
                    message = (
                        message.replace("即将重启 AstrBot...", "")
                        + "\n请手动重启 AstrBot。"
                    )
                self._last_run = {"kind": kind, "message": public_text(message)}
            except Exception as exc:
                self._last_run = {
                    "kind": kind,
                    "message": f"任务失败（{type(exc).__name__}），请查看日志。",
                }
            finally:
                self._page_run = None

        self._last_run = None
        self._page_run = asyncio.create_task(execute(), name=f"maintenance:{kind}")

    def failed_installations(self):
        rows = []
        for directory, record in getattr(
            self.context._star_manager, "failed_plugin_dict", {}
        ).items():
            if not isinstance(record, dict) or record.get("reserved"):
                continue
            name = record.get("name") or directory
            rows.append(
                {
                    "directory": directory,
                    "name": name,
                    "label": record.get("display_name") or name,
                    "version": record.get("version") or "",
                    "error": public_text(record.get("error"))
                    or "请查看 AstrBot 加载日志。",
                }
            )
        return rows

    async def repair_candidate(self, directory):
        failed = next(
            (
                row
                for row in self.failed_installations()
                if row["directory"] == directory
            ),
            None,
        )
        if not failed:
            raise ValueError("该目录已不在加载失败列表，请刷新。")
        result = await self.get_need_update_plugins_list(repair_target=directory)
        candidate = result.repair_candidate
        if (
            not candidate
            or not candidate.get("failed")
            or candidate.get("blocked")
            or candidate.get("name") != failed["name"]
            or candidate.get("root_dir_name") != directory
        ):
            raise ValueError(
                public_text(self._format_check_notes(result))
                or "未找到可验证且未锁定的修复来源，请检查安装来源或自定义绑定。"
            )
        return candidate

    def source_view(self, items):
        bindings, claimed, errors = parse_custom_source_bindings(
            self.custom_plugin_sources
        )
        white = {normalize_name(n) for n in self.white_plugin_list}
        black = {normalize_name(n) for n in self.black_plugin_list}
        first_error = {}
        for error in errors:
            first_error.setdefault(error["plugin"], error["error"])
        for item in items:
            name = item["name"]
            normalized = normalize_name(name)
            binding = bindings.get(name)
            item["custom"] = name in claimed
            item["channel"] = binding.channel if binding else ""
            if binding:
                item["repository"] = f"{binding.owner}/{binding.repo}"
                item["ref"] = item["ref"] or binding.branch
            item["source_note"] = first_error.get(name, item.get("source_note", ""))
            if normalized in black:
                item["source_note"] = "黑名单已跳过"
            elif white and normalized not in white:
                item["source_note"] = "不在白名单内"

    async def framework_check(self):
        """Build the same pinned plan for commands, the scheduler and the page."""
        if not self.astrbot_update_enabled:
            raise ValueError("已关闭框架更新，请先在配置中启用。")
        await self._check_background_update()
        client = await self._get_dashboard_client()
        preview = self.astrbot_include_prerelease
        result = await client.check_astrbot_update(include_prerelease=preview)
        current = str(result.get("version") or "")
        target = ""
        notes = ""
        if result.get("has_new_version"):
            release = result.get("target_release")
            if not isinstance(release, dict) or not is_framework_upgrade(
                current, release.get("version"), preview
            ):
                raise ValueError("检测到更新，但未能确认目标发行版本，请稍后重查。")
            target = release["version"]
            notes = str(release.get("notes") or "")[:12000]
        return {
            "current": current,
            "target": target,
            "notes": notes,
            "prerelease": preview,
            "blocked": framework_install_blocked(),
        }

    async def start_astrbot_update(self, dashboard, current, target):
        blocked = framework_install_blocked()
        if blocked:
            raise ValueError(blocked)
        if not self.astrbot_update_enabled or not is_framework_upgrade(
            current, target, self.astrbot_include_prerelease
        ):
            raise ValueError("框架更新已关闭或目标版本无效，请重新检查。")
        progress_id = await dashboard.start_astrbot_update(
            version=target, proxy=self.proxy_address, reboot=False
        )
        if self._maintenance:
            state = self._maintenance.read()
            state.update(
                progress_id=progress_id,
                progress_pid=os.getpid(),
                progress_versions=[current, target],
            )
            self._maintenance.save(state)
        return progress_id

    def framework_view(self, state):
        last = next(
            (row for row in state["history"] if row["action"] == "framework"), None
        )
        return {
            "enabled": getattr(self, "astrbot_update_enabled", True),
            "prerelease": getattr(self, "astrbot_include_prerelease", False),
            "current": get_astrbot_version(),
            "blocked": framework_install_blocked(),
            "pending": bool(state.get("progress_id")),
            "versions": state.get("progress_versions", []),
            "last": last,
        }

    async def framework_progress(self):
        progress = await self._check_background_update(poll=True) or {}
        percent = progress.get("overall_percent")
        return {
            "status": progress.get("status", "idle"),
            "message": public_text(progress.get("message")),
            "percent": max(0, min(100, percent))
            if isinstance(percent, (int, float))
            else None,
        }
