"""南宁 Online 实时人数接口客户端（友商调研）。

只调一个公开只读接口：

* ``GET https://nanningol.com/v1/population`` → ``{"maxPlayers":3000,"online":99,"solo":79}``

字段口径（与 ``guilinol-ops`` 的 ``competitor-research.mjs`` 保持一致）：

* ``online``：在联机服里的人数。
* ``solo``：单机模式的人数。
* ``total = online + solo``：上游不直接给，自己加。
* ``maxPlayers``：联机服容量上限，可能缺省。

失败一律抛 :class:`CompetitorError`，由调用方决定怎么降级显示。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Optional

import aiohttp

DEFAULT_ENDPOINT = "https://nanningol.com/v1/population"
SITE_URL = "https://nanningol.com/"
SITE_NAME = "南宁 Online"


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
        headers = {
            "Accept": "application/json",
            # 上游按 UA 做了 robots 标记，带一个明确的身份便于对方识别来源。
            "User-Agent": "langbot-glol-plugin/1.0 (+https://glol.rcpd.cc)",
        }
        started = time.monotonic()
        try:
            async with aiohttp.ClientSession(timeout=self.timeout) as session:
                async with session.get(self.endpoint, headers=headers) as response:
                    latency_ms = int((time.monotonic() - started) * 1000)
                    if response.status != 200:
                        raise CompetitorError(f"http_{response.status}", self.endpoint)
                    try:
                        payload = await response.json(content_type=None)
                    except ValueError as exc:
                        raise CompetitorError("bad_json", "返回不是 JSON") from exc
        except aiohttp.ClientError as exc:
            raise CompetitorError("network", f"{self.endpoint}: {exc}") from exc
        except TimeoutError as exc:
            raise CompetitorError("timeout", str(exc)) from exc

        return parse_payload(payload, latency_ms=latency_ms)
