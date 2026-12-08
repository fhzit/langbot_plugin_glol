"""``/在线人数对比``：查网上桂林与两家友商的实时人数。

南宁 Online ``GET https://nanningol.com/v1/population``
柳州 Online ``GET https://liuzhou545000.com/api/health``

两个接口都是公开只读，不改对方任何状态。两个站点**独立降级**：一边超时只影响
它自己那一段，另一边的数字照常显示，不把整条消息拖成「取不到数据」。
"""

from __future__ import annotations

import asyncio
from typing import AsyncGenerator, Optional, Tuple

from langbot_plugin.api.definition.components.command.command import Command
from langbot_plugin.api.entities.builtin.command.context import CommandReturn, ExecuteContext

from lib.client import LiveStats
from lib.competitor import (
    CompetitorError,
    LiuzhouClient,
    LiuzhouPopulation,
    NanningClient,
    NanningPopulation,
)
from lib.format import format_population_comparison
from lib.log import logger

Outcome = Tuple[Optional[object], str]


def _outcome(result: object, site: str) -> Outcome:
    """把 ``asyncio.gather(return_exceptions=True)`` 的一项归一成（数据, 错误码）。

    接口挂了不该在群里刷堆栈，所以这里只留一个错误码进正文、完整信息进日志。
    非 :class:`CompetitorError` 的意外异常也一并收住，避免一个站点的新故障
    把整条命令打成异常回复。
    """
    if isinstance(result, CompetitorError):
        logger.warning(f"[GLOL] {site}在线人数查询失败: {result}")
        return None, result.code
    if isinstance(result, BaseException):
        logger.warning(f"[GLOL] {site}在线人数查询异常: {result!r}")
        return None, type(result).__name__.lower()
    return result, ""


class PopulationComparison(Command):
    """对比南宁 Online 与柳州 Online 的实时人数。"""

    async def initialize(self) -> None:
        await super().initialize()

        @self.subcommand(name="", help="对比两家友商的实时人数", usage="在线人数对比")
        async def handler(
            self: "PopulationComparison", context: ExecuteContext
        ) -> AsyncGenerator[CommandReturn, None]:
            plugin = self.plugin
            config, _client, _service = await plugin.services()

            denied = await plugin.gate(context.session)
            if denied:
                yield CommandReturn(text=denied)
                return

            timeout = config.request_timeout_seconds
            # 三个请求并发，最坏情况只等一个超时而不是三个相加。
            nanning, liuzhou, glol_live = await asyncio.gather(
                NanningClient(
                    endpoint=config.competitor_url, timeout_seconds=timeout
                ).population(),
                LiuzhouClient(
                    endpoint=config.liuzhou_url, timeout_seconds=timeout
                ).population(),
                _client.live(),
                return_exceptions=True,
            )

            nanning_pop, nanning_error = _outcome(nanning, "南宁")
            liuzhou_pop, liuzhou_error = _outcome(liuzhou, "柳州")
            glol_stats, glol_error = _outcome(glol_live, "网上桂林")

            yield CommandReturn(
                text=format_population_comparison(
                    nanning_pop if isinstance(nanning_pop, NanningPopulation) else None,
                    liuzhou_pop if isinstance(liuzhou_pop, LiuzhouPopulation) else None,
                    nanning_error=nanning_error,
                    liuzhou_error=liuzhou_error,
                    glol=glol_stats if isinstance(glol_stats, LiveStats) else None,
                    glol_error=glol_error,
                )
            )
