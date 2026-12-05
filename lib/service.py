"""数据汇总：三路并行取数 + 短时缓存。

``StatsService`` 只负责「怎么取数」，不关心宿主是 AstrBot 还是 LangBot；
宿主差异全部收在 :mod:`lib.push` 与命令组件里。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Optional, Tuple

from .client import AdminStats, DailyVisitors, GlolClient, GlolError, LiveStats
from .config import GlolConfig


@dataclass
class StatsSnapshot:
    """一次查询的完整结果。"""

    live: Optional[LiveStats] = None
    admin: Optional[AdminStats] = None
    visitors: Optional[DailyVisitors] = None
    live_error: Optional[str] = None
    admin_error: Optional[str] = None

    @property
    def live_ok(self) -> bool:
        return self.live is not None

    @property
    def admin_ok(self) -> bool:
        return self.admin is not None or self.visitors is not None


class StatsService:
    """三路数据并行获取 + 短时内存缓存。"""

    def __init__(self, client: GlolClient, config: GlolConfig, logger: Any = None):
        self.client = client
        self.config = config
        self.logger = logger
        self._cache: Optional[Tuple[float, StatsSnapshot]] = None
        self._inflight: Optional[asyncio.Task] = None

    def invalidate(self) -> None:
        """丢弃缓存（管理员手动刷新）。"""
        self._cache = None

    async def snapshot(self, force: bool = False) -> StatsSnapshot:
        """取一份数据快照。

        Args:
            force: 忽略缓存。

        Returns:
            数据快照；单项失败只把该字段留空，不影响其他数据。
        """
        ttl = self.config.cache_seconds
        now = time.monotonic()
        if not force and self._cache and ttl > 0 and now - self._cache[0] < ttl:
            return self._cache[1]
        if self._inflight and not force and not self._inflight.done():
            return await self._inflight

        task = asyncio.ensure_future(self._fetch())
        self._inflight = task
        try:
            snapshot = await task
        finally:
            if self._inflight is task:
                self._inflight = None
        self._cache = (time.monotonic(), snapshot)
        return snapshot

    async def _fetch(self) -> StatsSnapshot:
        live, admin, visitors = await asyncio.gather(
            self._safe_live(), self._safe_admin(), self._safe_visitors()
        )
        return StatsSnapshot(
            live=live[0],
            admin=admin[0],
            visitors=visitors[0],
            live_error=live[1],
            admin_error=admin[1] or visitors[1],
        )

    async def _safe_live(self) -> Tuple[Optional[LiveStats], Optional[str]]:
        try:
            return await self.client.live(), None
        except GlolError as exc:
            if self.logger:
                self.logger.warning(f"[GLOL] 在线数据获取失败: {exc}")
            return None, exc.code

    async def _safe_admin(self) -> Tuple[Optional[AdminStats], Optional[str]]:
        try:
            return await self.client.admin_stats(), None
        except GlolError as exc:
            if self.logger:
                self.logger.warning(f"[GLOL] 后台统计获取失败: {exc}")
            return None, exc.code

    async def _safe_visitors(self) -> Tuple[Optional[DailyVisitors], Optional[str]]:
        try:
            return await self.client.visitors_today(), None
        except GlolError as exc:
            if self.logger:
                self.logger.warning(f"[GLOL] 今日访客获取失败: {exc}")
            return None, exc.code
