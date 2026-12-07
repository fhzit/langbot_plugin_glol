"""友商实时人数接口客户端（友商调研）。

两个公开只读接口：

* ``GET https://nanningol.com/v1/population`` → ``{"maxPlayers":3000,"online":99,"solo":79}``
* ``GET https://liuzhou545000.com/api/health`` → ``{"ok":true,"onlineCount":31,...}``

南宁字段口径（与 ``guilinol-ops`` 的 ``competitor-research.mjs`` 保持一致）：

* ``online``：在联机服里的人数。
* ``solo``：单机模式的人数。
* ``total = online + solo``：上游不直接给，自己加。
* ``maxPlayers``：联机服容量上限，可能缺省。

柳州只给 ``onlineCount`` 一个数，不区分联机与单机，也没有容量上限。

失败一律抛 :class:`CompetitorError`，由调用方决定怎么降级显示。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Optional, Tuple

import aiohttp

DEFAULT_ENDPOINT = "https://nanningol.com/v1/population"
SITE_URL = "https://nanningol.com/"
SITE_NAME = "南宁 Online"

# 柳州 Online 的探活接口。它顺带返回在线人数，字段是 ``onlineCount``；
# 与南宁不同，上游不区分联机/单机，也不给容量上限。
LIUZHOU_ENDPOINT = "https://liuzhou545000.com/api/health"
LIUZHOU_SITE_URL = "https://liuzhou545000.com/"
LIUZHOU_SITE_NAME = "柳州 Online"

# 两个接口都按来源标识自己，便于对方在日志里认出这是哪个站的调用。
USER_AGENT = "langbot-glol-plugin/1.0 (+https://glol.rcpd.cc)"


class CompetitorError(Exception):
    """南宁 Online 接口调用失败。

    Attributes:
        code: 机器可读的错误码（``http_500``、``timeout``、``bad_json`` 等）。
        detail: 面向日志的简短说明。
    """

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class NanningPopulation:
    """一次采样结果。

    Attributes:
        online: 联机服在线人数。
        solo: 单机模式人数。
        total: ``online + solo``。
        max_players: 联机服容量上限；上游没给时为 None。
        latency_ms: 本次请求耗时（毫秒），用于判断接口是否变慢。
    """

    online: int
    solo: int
    total: int
    max_players: Optional[int] = None
    latency_ms: Optional[int] = None

    @property
    def fill_ratio(self) -> Optional[float]:
        """联机服上座率（0..1）；容量未知时为 None。"""
        if not self.max_players:
            return None
        return min(1.0, self.online / self.max_players)


def _dig(payload: Any, *keys: str) -> Any:
    """按路径安全取嵌套字段，中途不是对象就返回 None。"""
    current = payload
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _as_count(value: Any) -> Optional[int]:
    """把 JSON 里的数字归一成非负整数；布尔和非数字一律当无效。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):  # NaN / inf
        return None
    if value < 0:
        return None
    return int(round(value))


def parse_payload(payload: Any, latency_ms: Optional[int] = None) -> NanningPopulation:
    """解析 ``/v1/population`` 的响应体。

    ``online`` 是必需字段，缺失或不合法就判为无效载荷；``solo`` 缺省按 0 处理，
    ``maxPlayers`` 缺省按未知处理（老版本接口没有这个字段时不至于整条报错）。

    Raises:
        CompetitorError: 载荷不是对象或缺少合法的 ``online``。
    """
    if not isinstance(payload, dict):
        raise CompetitorError("bad_payload", "响应不是 JSON 对象")

    online = _as_count(payload.get("online"))
    if online is None:
        raise CompetitorError("bad_payload", "缺少合法的 online 字段")

    raw_solo = payload.get("solo")
    solo = 0 if raw_solo is None else _as_count(raw_solo)
    if solo is None:
        raise CompetitorError("bad_payload", "solo 字段不合法")

    max_players = _as_count(payload.get("maxPlayers"))

    return NanningPopulation(
        online=online,
        solo=solo,
        total=online + solo,
        max_players=max_players,
        latency_ms=latency_ms,
    )


async def _fetch_json(endpoint: str, timeout: aiohttp.ClientTimeout) -> Tuple[Any, int]:
    """``GET`` 一个 JSON 接口，返回 ``(载荷, 耗时毫秒)``。

    两个友商接口的失败口径保持一致，调用方只需要关心 :class:`CompetitorError`。

    Raises:
        CompetitorError: 网络失败、超时、非 200 或响应不是合法 JSON。
    """
    headers = {
        "Accept": "application/json",
        # 上游按 UA 做了 robots 标记，带一个明确的身份便于对方识别来源。
        "User-Agent": USER_AGENT,
    }
    started = time.monotonic()
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(endpoint, headers=headers) as response:
                latency_ms = int((time.monotonic() - started) * 1000)
                if response.status != 200:
                    raise CompetitorError(f"http_{response.status}", endpoint)
                try:
                    payload = await response.json(content_type=None)
                except ValueError as exc:
                    raise CompetitorError("bad_json", "返回不是 JSON") from exc
    except aiohttp.ClientError as exc:
        raise CompetitorError("network", f"{endpoint}: {exc}") from exc
    except TimeoutError as exc:
        raise CompetitorError("timeout", str(exc)) from exc

    return payload, latency_ms


class NanningClient:
    """南宁 Online 人数接口客户端。

    Args:
        endpoint: 接口地址，默认取官方地址；配置里可以改（上游换域名时不用发版）。
        timeout_seconds: 单次请求超时。
    """

    def __init__(self, endpoint: str = DEFAULT_ENDPOINT, timeout_seconds: float = 8.0):
        self.endpoint = (endpoint or DEFAULT_ENDPOINT).strip() or DEFAULT_ENDPOINT
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    async def population(self) -> NanningPopulation:
        """读一次实时人数。

        Raises:
            CompetitorError: 网络失败、超时、非 200 或响应不是合法 JSON。
        """
        payload, latency_ms = await _fetch_json(self.endpoint, self.timeout)
        return parse_payload(payload, latency_ms=latency_ms)


@dataclass(frozen=True)
class LiuzhouPopulation:
    """柳州 Online 一次采样结果。

    与南宁的口径不同：上游只给一个总在线数，**不区分联机和单机**，也没有容量上限。

    Attributes:
        online: 在线人数。
        users: 累计注册用户数（载荷 ``db.users``）；上游没给时为 None。
        latency_ms: 本次请求耗时（毫秒）。
        build_version: 对方构建版本号，出问题时便于核对是哪一版。
    """

    online: int
    users: Optional[int] = None
    latency_ms: Optional[int] = None
    build_version: str = ""


def parse_liuzhou_payload(payload: Any, latency_ms: Optional[int] = None) -> LiuzhouPopulation:
    """解析 ``/api/health`` 的响应体。

    线上真实载荷::

        {"ok":true,"buildVersion":"v20261206-8c7dfc4c","uptime":55493.51,
         "onlineCount":31,"aoiCells":11,"db":{...},"moderation":{...}}

    ``onlineCount`` 是必需字段。``ok`` 为 false 说明对方自报不健康，即使带着
    数字也不可信，直接判失败——总比在群里显示一个假的在线数好。

    Raises:
        CompetitorError: 载荷不是对象、自报不健康或缺少合法的 ``onlineCount``。
    """
    if not isinstance(payload, dict):
        raise CompetitorError("bad_payload", "响应不是 JSON 对象")

    if payload.get("ok") is False:
        raise CompetitorError("not_ok", "接口自报不健康")

    online = _as_count(payload.get("onlineCount"))
    if online is None:
        raise CompetitorError("bad_payload", "缺少合法的 onlineCount 字段")

    version = payload.get("buildVersion")
    return LiuzhouPopulation(
        online=online,
        users=_as_count(_dig(payload, "db", "users")),
        latency_ms=latency_ms,
        build_version=version if isinstance(version, str) else "",
    )


class LiuzhouClient:
    """柳州 Online 人数接口客户端。

    Args:
        endpoint: 接口地址，默认取 ``/api/health``；配置里可以改（上游换域名不用发版）。
        timeout_seconds: 单次请求超时。
    """

    def __init__(self, endpoint: str = LIUZHOU_ENDPOINT, timeout_seconds: float = 8.0):
        self.endpoint = (endpoint or LIUZHOU_ENDPOINT).strip() or LIUZHOU_ENDPOINT
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    async def population(self) -> LiuzhouPopulation:
        """读一次实时人数。

        Raises:
            CompetitorError: 网络失败、超时、非 200 或响应不是合法 JSON。
        """
        payload, latency_ms = await _fetch_json(self.endpoint, self.timeout)
        return parse_liuzhou_payload(payload, latency_ms=latency_ms)
