"""``/桂林状态``：插件自检。"""

from __future__ import annotations

from typing import AsyncGenerator

from langbot_plugin.api.definition.components.command.command import Command
from langbot_plugin.api.entities.builtin.command.context import CommandReturn, ExecuteContext

from lib.format import format_status_report


class Status(Command):
    """报告接口连通性、凭证配置与推送目标数。"""

    async def initialize(self) -> None:
        await super().initialize()

        @self.subcommand(name="", help="查看插件状态", usage="桂林状态")
        async def handler(
            self: "Status", context: ExecuteContext
        ) -> AsyncGenerator[CommandReturn, None]:
            plugin = self.plugin
            config, _, service = await plugin.services()

            denied = await plugin.gate(context.session)
            if denied:
                yield CommandReturn(text=denied)
                return

            snapshot = await service.snapshot()
            groups = await plugin.push_group_ids()
            text = format_status_report(
                live_ok=snapshot.live_ok,
                admin_ready=config.admin_ready and snapshot.admin_ok,
                bridge_ready=config.bridge_ready,
                push_targets=len(groups),
                poll_seconds=config.poll_seconds,
                pushed=plugin.pushed_count(),
                prefix=config.message_prefix,
            )
            yield CommandReturn(text=text)
