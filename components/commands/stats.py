"""``/在线人数``：查询网上桂林实时数据。"""

from __future__ import annotations

from typing import AsyncGenerator

from langbot_plugin.api.definition.components.command.command import Command
from langbot_plugin.api.entities.builtin.command.context import CommandReturn, ExecuteContext

from lib.client import GlolError
from lib.format import format_stats
from lib.log import logger

TEXT_UNREACHABLE = "**暂时连不上数据接口**\n\n请稍后再试。"


class LiveStats(Command):
    """查询联机在线、全站在线、今日访客与用户总数。"""

    async def initialize(self) -> None:
        await super().initialize()

        @self.subcommand(name="", help="查询网上桂林实时数据", usage="在线人数")
        async def handler(
            self: "LiveStats", context: ExecuteContext
        ) -> AsyncGenerator[CommandReturn, None]:
            plugin = self.plugin
            config, client, service = await plugin.services()

            denied = await plugin.gate(context.session)
            if denied:
                yield CommandReturn(text=denied)
                return

            try:
                snapshot = await service.snapshot()
            except GlolError as exc:
                logger.warning(f"[GLOL] 查询失败: {exc}")
                yield CommandReturn(text=TEXT_UNREACHABLE)
                return

            if not snapshot.live_ok and not snapshot.admin_ok:
                text = TEXT_UNREACHABLE
                if snapshot.live_error:
                    text += f"\n\n错误：`{snapshot.live_error}`"
                yield CommandReturn(text=text)
                return

            text = format_stats(
                snapshot.live,
                snapshot.admin,
                snapshot.visitors,
                prefix=config.message_prefix,
            )
            if not snapshot.admin_ok:
                text += "\n\n> 今日访客与用户总数需要管理员账号，暂不可用。"
            if not snapshot.live_ok:
                text += "\n\n> 在线数据暂时取不到。"
            yield CommandReturn(text=text)
