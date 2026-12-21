"""Read and validate the public, grouped subset of the plugin configuration."""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from .plugin_utils import parse_check_times, parse_custom_source_bindings

SCHEDULE_FIELDS = {
    "schedule_enabled",
    "enabled",
    "schedule_mode",
    "interval_hours",
    "check_weekdays",
    "check_times",
}


def _sources(value, spec):
    if not isinstance(value, list):
        raise ValueError("自定义更新源格式无效。")
    fields = spec["templates"]["github_metadata"]["items"]
    result = []
    for index, row in enumerate(value, 1):
        if not isinstance(row, dict) or row.keys() - fields.keys() - {"__template_key"}:
            raise ValueError(f"第 {index} 个自定义更新源格式无效。")
        item = {"__template_key": "github_metadata"}
        for key, field in fields.items():
            val = row.get(key, field["default"])
            if key == "plugin" and isinstance(val, str):
                val = [val]
            item[key] = _validate(key, val, field)
        if len(item["plugin"]) != 1:
            raise ValueError(f"第 {index} 个更新源需要选择一个插件。")
        result.append(item)
    _, _, errors = parse_custom_source_bindings(result)
    if errors:
        raise ValueError("自定义更新源：" + errors[0]["error"])
    return result


def _validate(key, value, spec):
    kind = spec["type"]
    error = ValueError(f"请检查「{spec['description']}」的值。")
    if kind == "template_list":
        return _sources(value, spec)
    if kind == "bool":
        if type(value) is not bool:
            raise error
    elif kind in ("int", "float"):
        if (
            type(value) not in (int, float)
            or not 0 <= value <= 2**53 - 1
            or not math.isfinite(value)
        ):
            raise error
        if kind == "int" and type(value) is not int:
            raise error
        if key == "backup_keep_count" and not 1 <= value <= 20:
            raise ValueError("每个插件的备份保留数量应为 1–20 的整数。")
        if key == "interval_hours" and value:
            try:
                interval = timedelta(hours=value)
                datetime.now() + interval
            except OverflowError:
                raise ValueError("检查间隔过大，请缩短间隔。") from None
            if not interval:
                raise ValueError("检查间隔过短，请增加间隔或填 0 停用。")
    elif kind == "string":
        if not isinstance(value, str):
            raise error
        value = value.strip()
        if "options" in spec and value not in spec["options"]:
            raise error
        if key == "maintenance_window" and value:
            times = value.split("-")
            if (
                len(times) != 2
                or len(parse_check_times(times)[0]) != 2
                or any(t.strip() != t for t in times)
            ):
                raise ValueError("维护时段请填写 HH:MM-HH:MM，起止时间不能相同。")
        if key == "github_proxy" and value:
            try:
                url = urlsplit(value)
                if (
                    url.scheme not in {"http", "https"}
                    or not url.hostname
                    or url.username is not None
                    or url.port == 0
                    or re.search(r"\s", value)
                ):
                    raise error
            except ValueError:
                raise ValueError("请输入有效的 HTTP(S) 加速地址。") from None
        if (
            key == "github_token"
            and value
            and (not value.isascii() or not value.isprintable() or " " in value)
        ):
            raise error
    elif kind == "list":
        if not isinstance(value, list) or not all(
            isinstance(v, str) and v.strip() for v in value
        ):
            raise error
        value = list(dict.fromkeys(v.strip() for v in value))
        if "options" in spec and not set(value).issubset(spec["options"]):
            raise error
        if key == "check_times":
            value, invalid = parse_check_times(value)
            if invalid:
                raise ValueError("每日检查时间请按 HH:MM 填写，每行一个。")
    else:
        raise error
    return value


class PageSettings:
    def page_settings(self) -> dict:
        self._refresh_plugin_list_schema()
        schema = {
            k: v
            for k, v in self.config.schema.items()
            if v.get("type") == "object" and not v.get("invisible")
        }
        values = {}
        for group, section in schema.items():
            current = self._config_section(group)
            values[group] = {
                key: current.get(key, spec["default"])
                for key, spec in section["items"].items()
                if not spec.get("secret") and not spec.get("invisible")
            }
        return {
            "schema": schema,
            "values": values,
            "has_token": bool(self.github_token),
        }

    def save_page_settings(self, changes: dict) -> None:
        """Apply a partial edit under the maintenance lock, preserving unrelated keys."""
        if not isinstance(changes, dict) or not changes:
            raise ValueError("没有要保存的修改。")
        schema = self.page_settings()["schema"]
        updated = {}
        reschedule = False
        for group, patch in changes.items():
            if group not in schema or not isinstance(patch, dict) or not patch:
                raise ValueError("配置分组无效。")
            fields = schema[group]["items"]
            section = self._config_section(group).copy()
            for key, value in patch.items():
                if key not in fields or fields[key].get("invisible"):
                    raise ValueError("配置项无效。")
                section[key] = _validate(key, value, fields[key])
            if SCHEDULE_FIELDS.intersection(patch):
                reschedule = True
                if (
                    section.get("schedule_mode") == "calendar"
                    and section.get("enabled", True)
                    and section.get("schedule_enabled", True)
                    and (
                        not section.get("check_weekdays")
                        or not section.get("check_times")
                    )
                ):
                    raise ValueError("日历方式至少需要一个星期和一个检查时间。")
            updated[group] = section

        previous = dict(self.config)
        scheduler = self.scheduler
        try:
            self.config.update(updated)
            self._load_settings()
            if reschedule:
                self._initialize_scheduler()
            self.config.save_config()
        except Exception as exc:
            if (
                self.scheduler is not scheduler
                and self.scheduler
                and self.scheduler.running
            ):
                self.scheduler.pause()
                self.scheduler.shutdown(wait=False)
            self.scheduler = scheduler
            self.config.clear()
            self.config.update(previous)
            self._load_settings()
            raise RuntimeError("配置保存失败") from exc
        if reschedule and scheduler and scheduler.running:
            scheduler.pause()
            scheduler.shutdown(wait=False)
        if "auto_update" in changes.get("plugin_updates", {}):
            self.plugin_auto_update = updated["plugin_updates"]["auto_update"]
