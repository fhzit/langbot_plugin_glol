"""``/南宁在线人数``：查询南宁 Online 的实时人数（友商调研）。

数据来自对方公开只读接口 ``GET https://nanningol.com/v1/population``。
只读，不改对方任何状态；拉取失败按「取不到数据」降级，不抛错给群友看堆栈。
"""

from __future__ import annotations

from typing import AsyncGenerator

from langbot_plugin.api.definition.components.command.command import Command
from langbot_plugin.api.entities.builtin.command.context import CommandReturn, ExecuteContext

from lib.competitor import CompetitorError, NanningClient
from lib.format import format_competitor
from lib.log import logger


class NanningStats(Command):
    """查询南宁 Online 实时人数：联机在线、单机模式与合计。"""

    async def initialize(self) -> None:
        await super().initialize()

        @self.subcommand(name="", help="查询南宁 Online 实时人数", usage="南宁在线人数")
        async def handler(
            self: "NanningStats", context: ExecuteContext
        ) -> AsyncGenerator[CommandReturn, None]:
            plugin = self.plugin
            config, _client, _service = await plugin.services()

            denied = await plugin.gate(context.session)
            if denied:
                yield CommandReturn(text=denied)
                return

            client = NanningClient(endpoint=config.competitor_url, timeout_seconds=config.request_timeout_seconds)
            try:
                population = await client.population()
            except CompetitorError as exc:
                # 对方接口挂了不该在本群刷一堆堆栈；给一句人话，细节进日志。
                logger.warning(f"[GLOL] 南宁在线人数查询失败: {exc}")
                yield CommandReturn(text=format_competitor(None, error=exc.code))
                return

            text = format_competitor(population)
            yield CommandReturn(text=text)
