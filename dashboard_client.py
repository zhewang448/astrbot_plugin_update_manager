# dashboard_client.py

import datetime
import os
import re
from typing import Any

import aiohttp
import jwt

from astrbot.api import logger
from astrbot.core.star.context import Context


_VERSION_RE = re.compile(
    r"[vV]?([0-9]+(?:\.[0-9]+)*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)


def get_astrbot_version() -> str:
    """Read the running backend version, not the separately installed WebUI."""
    try:
        from astrbot.api.util import get_astrbot_version as get_version
    except ImportError:
        try:
            from astrbot.core.config.default import VERSION
        except ImportError:
            return ""
        return str(VERSION)
    return str(get_version())


def framework_install_blocked() -> str:
    """Mirror Dashboard's installation restrictions without starting a task."""
    if os.environ.get("ASTRBOT_DESKTOP_MANAGED") == "1":
        return "当前由 AstrBot 桌面客户端托管，请在桌面客户端中更新。"
    if os.environ.get("ASTRBOT_CLI") == "1":
        return "当前通过 CLI 启动，请停止 AstrBot 后使用原安装方式（uv 或 pip）更新。"
    return ""


def _compare_versions(left: object, right: object) -> int | None:
    """按 AstrBot 的 SemVer 规则比较版本；格式无效时返回 None。"""

    def split(value: object) -> tuple[list[int], list[int | str] | None] | None:
        match = _VERSION_RE.fullmatch(value) if isinstance(value, str) else None
        if not match:
            return None
        prerelease = match.group(2)
        return (
            [int(part) for part in match.group(1).split(".")],
            [int(part) if part.isdigit() else part for part in prerelease.split(".")]
            if prerelease
            else None,
        )

    parsed_left = split(left)
    parsed_right = split(right)
    if not parsed_left or not parsed_right:
        return None

    left_core, left_prerelease = parsed_left
    right_core, right_prerelease = parsed_right
    for left_part, right_part in zip(
        left_core + [0] * (len(right_core) - len(left_core)),
        right_core + [0] * (len(left_core) - len(right_core)),
    ):
        if left_part != right_part:
            return 1 if left_part > right_part else -1

    if left_prerelease is None or right_prerelease is None:
        if left_prerelease is right_prerelease:
            return 0
        return 1 if left_prerelease is None else -1

    for index in range(max(len(left_prerelease), len(right_prerelease))):
        left_part = left_prerelease[index] if index < len(left_prerelease) else None
        right_part = right_prerelease[index] if index < len(right_prerelease) else None
        if left_part == right_part:
            continue
        if left_part is None:
            return -1
        if right_part is None:
            return 1
        if isinstance(left_part, int) and isinstance(right_part, str):
            return -1
        if isinstance(left_part, str) and isinstance(right_part, int):
            return 1
        return 1 if left_part > right_part else -1
    return 0


def _release_tag(value: object) -> re.Match[str] | None:
    """The host only treats an original lowercase-v tag as a release, not a SHA."""
    if not isinstance(value, str) or not value.startswith("v"):
        return None
    return _VERSION_RE.fullmatch(value)


def is_framework_upgrade(current: str, target: str, include_prerelease: bool) -> bool:
    """Accept only an exact, newer release tag on the selected channel."""
    match = _release_tag(target)
    return bool(
        match
        and (include_prerelease or not match.group(2))
        and _compare_versions(target, current) == 1
    )


class DashboardClient:
    """
    面板 HTTP 客户端
    - 复用 aiohttp.ClientSession
    - 使用本地 Dashboard JWT 调用内部接口
    """

    def __init__(self, context: Context):
        self.context = context

        dbc = context.get_config().get("dashboard", {})
        self.host = (
            str(
                os.environ.get("DASHBOARD_HOST")
                or os.environ.get("ASTRBOT_DASHBOARD_HOST")
                or dbc.get("host")
                or "127.0.0.1"
            )
            .strip()
            .strip("[]")
        )
        if any(c in self.host for c in "/\\?#@") or any(c.isspace() for c in self.host):
            raise ValueError("Dashboard 主机格式无效")
        port_value = (
            os.environ.get("DASHBOARD_PORT")
            or os.environ.get("ASTRBOT_DASHBOARD_PORT")
            or dbc.get("port", 6185)
        )
        self.port = int(port_value)
        if self.host == "0.0.0.0":
            self.host = "127.0.0.1"

        if self.host == "::":
            self.host = "::1"
        if ":" in self.host:
            self.host = f"[{self.host}]"
        ssl = dbc.get("ssl")
        enabled = isinstance(ssl, dict) and ssl.get("enable")
        override = (
            (
                os.environ.get("DASHBOARD_SSL_ENABLE")
                or os.environ.get("ASTRBOT_DASHBOARD_SSL_ENABLE")
                or ""
            )
            .strip()
            .lower()
        )
        if override in {"true", "1", "on", "yes"}:
            enabled = True
        elif override in {"false", "0", "off", "no"}:
            enabled = False
        scheme = "https" if enabled else "http"
        base = f"{scheme}://{self.host}:{self.port}"
        self.restart_url = f"{base}/api/stat/restart-core"
        self.installed_plugins_url = f"{base}/api/plugin/get"
        self.core_update_check_url = f"{base}/api/update/check"
        self.core_update_url = f"{base}/api/update/do"
        self.core_update_releases_url = f"{base}/api/update/releases"
        self.core_update_progress_url = f"{base}/api/update/progress"
        self._session: aiohttp.ClientSession | None = None

    async def initialize(self):
        if self._session and not self._session.closed:
            return
        timeout = aiohttp.ClientTimeout(total=15)
        self._session = aiohttp.ClientSession(timeout=timeout)

    async def terminate(self):
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

    async def restart(self) -> None:
        """重启 AstrBot 核心。"""
        await self._request("POST", self.restart_url)

    async def get_installed_plugins(self) -> list[dict[str, Any]]:
        """Read the installed plugin list and its installation sources."""
        body = await self._request("GET", self.installed_plugins_url)
        data = body.get("data")
        if not isinstance(data, list):
            raise RuntimeError("Dashboard 返回了无效的已安装插件列表。")
        return [plugin for plugin in data if isinstance(plugin, dict)]

    async def check_astrbot_update(
        self, *, include_prerelease: bool = False
    ) -> dict[str, Any]:
        """每次检查最多读取一次发行列表，锁定与通道对应的实际版本标签。"""
        body = await self._request("GET", self.core_update_check_url)
        data = body.get("data")
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("has_new_version"), bool)
            or not isinstance(data.get("version"), str)
            or not _VERSION_RE.fullmatch(data["version"])
        ):
            raise RuntimeError("Dashboard 返回了无效的框架更新检查结果")
        result = {**data, "message": str(body.get("message") or "")}
        if not include_prerelease and not data["has_new_version"]:
            return result

        target_release = await self.get_astrbot_update_release(
            data["version"], include_prerelease=include_prerelease
        )
        if target_release:
            return {
                **result,
                "has_new_version": True,
                "target_version": target_release["version"],
                "target_release": target_release,
            }
        if data["has_new_version"]:
            raise ValueError("检测到更新，但未能确认目标发行版本，请稍后重查。")
        return result

    async def start_astrbot_update(
        self, *, version: str, proxy: str = "", reboot: bool = False
    ) -> str:
        """启动 AstrBot 框架更新并返回 Dashboard 进度任务 ID。"""
        if not _release_tag(version):
            raise ValueError("必须指定确切的 AstrBot 发行版本。")
        body = await self._request(
            "POST",
            self.core_update_url,
            json={
                "version": version,
                "proxy": proxy or None,
                "reboot": reboot,
            },
        )
        data = body.get("data")
        progress_id = data.get("id") if isinstance(data, dict) else None
        if not isinstance(progress_id, str) or not progress_id:
            raise RuntimeError("Dashboard 未返回框架更新任务 ID")
        return progress_id

    async def get_astrbot_latest_release(self) -> dict[str, str] | None:
        """返回 AstrBot 当前可获取的最新发布信息。"""
        releases = await self._get_astrbot_releases()
        return releases[0] if releases else None

    async def _get_astrbot_releases(self) -> list[dict[str, str]]:
        """读取 Dashboard 返回的全部可用发布版本。"""
        body = await self._request("GET", self.core_update_releases_url)
        data = body.get("data")
        if not isinstance(data, list):
            raise RuntimeError("Dashboard 返回了无效的框架发行列表。")
        return [
            {
                "version": release["tag_name"],
                "notes": str(release.get("body") or "").strip(),
            }
            for release in data
            if isinstance(release, dict) and _release_tag(release.get("tag_name"))
        ]

    async def get_astrbot_update_release(
        self,
        current_version: str,
        *,
        include_prerelease: bool = False,
    ) -> dict[str, str] | None:
        """选择当前更新通道中高于当前版本的最高发布版本。"""
        selected: dict[str, str] | None = None
        for release in await self._get_astrbot_releases():
            if not is_framework_upgrade(
                current_version, release["version"], include_prerelease
            ):
                continue
            if (
                selected is None
                or _compare_versions(release["version"], selected["version"]) == 1
            ):
                selected = release
        return selected

    async def get_astrbot_update_progress(self, progress_id: str) -> dict[str, Any]:
        """查询指定 AstrBot 框架更新任务的进度。"""
        body = await self._request(
            "GET", self.core_update_progress_url, params={"id": progress_id}
        )
        data = body.get("data")
        if not isinstance(data, dict):
            raise RuntimeError("Dashboard 返回了无效的框架更新进度")
        return data

    async def _request(
        self,
        method: str,
        url: str,
        *,
        json: dict[str, Any] | None = None,
        **kwargs,
    ) -> dict[str, Any]:
        """统一发送带本地 Dashboard 鉴权的请求。"""
        if self._session is None or self._session.closed:
            await self.initialize()

        headers = {"Authorization": f"Bearer {self._generate_jwt()}"}
        async with self._session.request(
            method, url, headers=headers, json=json, **kwargs
        ) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Dashboard 请求失败 HTTP {resp.status}")

            body = await resp.json(content_type=None)
            if not isinstance(body, dict):
                raise RuntimeError("Dashboard 返回了未知数据格式")
            if body.get("status") not in {"ok", "success"}:
                raise RuntimeError(
                    f"业务错误: {body.get('message') or body.get('msg')}"
                )
            return body

    def _generate_jwt(self) -> str:
        """使用 AstrBot 本地配置生成 Dashboard JWT。"""
        dbc = self.context.get_config().get("dashboard", {})
        username = dbc.get("username")
        jwt_secret = dbc.get("jwt_secret")
        if not username or not jwt_secret:
            raise RuntimeError("Dashboard 用户名或 jwt_secret 未配置，无法执行重启")

        payload = {
            "username": username,
            "exp": datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(minutes=5),
        }
        logger.debug("已为重启请求生成本地 Dashboard JWT")
        token = jwt.encode(payload, jwt_secret, algorithm="HS256")
        return token.decode("utf-8") if isinstance(token, bytes) else token
