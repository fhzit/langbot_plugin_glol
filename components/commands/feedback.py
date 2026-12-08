"""``/反馈列表``：查看待处理反馈队列，或按编号查单条详情。"""

from __future__ import annotations

from typing import AsyncGenerator, List

from langbot_plugin.api.definition.components.command.command import Command
from langbot_plugin.api.entities.builtin.command.context import CommandReturn, ExecuteContext

from lib.client import GlolError
from lib.format import format_feedback_detail, format_feedback_list

ERROR_TEXT = {
    "not_found": "没有这个编号的反馈，请核对后重试（编号是 36 位的 UUID）。",
    "bad_id": "编号格式不对，只填反馈编号本身即可。",
    "bridge_unauthorized": "反馈队列令牌无效，请检查插件配置。",
}


def _detail_error(exc: GlolError) -> str:
    """把详情查询的失败翻成群里能看懂的话。"""
    text = ERROR_TEXT.get(exc.code)
    if text is None:
        text = f"读取反馈详情失败：`{exc.detail or exc.code}`"
    return f"**读取反馈详情失败**\n\n{text}"


async def _resolve_id(items, token: str) -> str:
    """把用户输入的编号解析成完整 UUID。

    完整 36 位 UUID 直接用；短编号（表格里只显示前 8 位）拿队列里的 id 做前缀
    匹配——**只有唯一命中才算数**，多个命中交给调用方提示，避免改错记录。
    """
    token = (token or "").strip().lower()
    if len(token) >= 32:
        return token
    matches: List[str] = [item.id for item in items if item.id.lower().startswith(token)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise GlolError(
            "ambiguous",
            "前缀命中 " + "、".join(m[:8] for m in matches[:5]),
        )
    return token


class FeedbackList(Command):
    """按最近更新顺序列出待处理反馈；带编号时显示该条的完整信息。"""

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

        # ``*`` 兜底：``/反馈列表 <编号>`` 不会匹配到任何具名子命令，落到这里。
        @self.subcommand(name="*", help="按编号查看单条反馈详情", usage="反馈列表 <编号>")
        async def detail_handler(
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
                    text="**反馈队列未启用**\n\n管理员未填写反馈队列令牌，无法读取反馈详情。"
                )
                return

            token = "".join(context.crt_params).strip()
            if not token:
                yield CommandReturn(
                    text="**缺少编号**\n\n用法：`/反馈列表 <编号>`，编号取自列表第一列，"
                    "也可以粘完整 UUID。"
                )
                return

            try:
                feedback_id = await _resolve_id(await client.pending_feedback(), token)
            except GlolError as exc:
                if exc.code == "ambiguous":
                    yield CommandReturn(
                        text="**编号前缀不唯一**\n\n" f"命中 {exc.detail}，请多填几位。"
                    )
                    return
                # 队列读不到时不要直接失败：完整 UUID 仍然可以直接查详情。
                feedback_id = token

            try:
                detail = await client.feedback_detail(feedback_id)
            except GlolError as exc:
                yield CommandReturn(text=_detail_error(exc))
                return

            yield CommandReturn(
                text=format_feedback_detail(
                    detail,
                    base_url=config.base_url,
                    prefix=config.message_prefix,
                )
            )
