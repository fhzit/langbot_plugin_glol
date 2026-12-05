"""``/反馈列表``：查看待处理反馈队列。"""

from __future__ import annotations

from typing import AsyncGenerator

from langbot_plugin.api.definition.components.command.command import Command
from langbot_plugin.api.entities.builtin.command.context import CommandReturn, ExecuteContext

from lib.client import GlolError
from lib.format import format_feedback_list


class FeedbackList(Command):
    """按最近更新顺序列出待处理反馈。"""

    async def initialize(self) -> None:
        await super().initialize()

        @self.subcommand(name="", help="查看待处理反馈", usage="反馈列表")
        async def handler(
            self: "FeedbackList", context: ExecuteContext
        ) -> AsyncGenerator[CommandReturn, None]:
            plugin = self.plugin
            config, client, _ = await plugin.services()

            denied = await plugin.gate(context.session)
            if denied:
                yield CommandReturn(text=denied)
                return

            if not config.bridge_ready:
                yield CommandReturn(
                    text="**反馈队列未启用**\n\n管理员未填写反馈队列令牌，无法读取反馈队列。"
                )
                return

            try:
                items = await client.pending_feedback()
            except GlolError as exc:
                yield CommandReturn(
                    text=f"**读取反馈队列失败**\n\n错误：`{exc.detail or exc.code}`"
                )
                return

            yield CommandReturn(
                text=format_feedback_list(items, prefix=config.message_prefix)
            )
