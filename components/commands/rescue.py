"""``/捞人 <用户名> <分钟>``：把卡住的玩家送回 N 分钟前的位置。

只给运营管理群用（配置项 ``ops_group_ids``）。按用户裁定：
不做成员级鉴权，群内任何人都能用；操作人昵称由机器人从事件里取，写进审计。
"""

from __future__ import annotations

from typing import AsyncGenerator

from langbot_plugin.api.definition.components.command.command import Command
from langbot_plugin.api.entities.builtin.command.context import CommandReturn, ExecuteContext

from lib.format import format_rescue_error, format_rescue_result
from lib.log import logger
from lib.rescue import MAX_MINUTES, MIN_MINUTES, RescueClient, RescueError, parse_minutes

USAGE = (
    "**用法**\n\n"
    "`/捞人 <用户名> <分钟>`\n\n"
    f"分钟填 {MIN_MINUTES}-{MAX_MINUTES} 的整数，表示回到多少分钟前的位置。\n\n"
    "例如：`/捞人 Waffing 5`"
)


class Rescue(Command):
    """把卡住的玩家复原到 N 分钟前的位置。"""

    async def initialize(self) -> None:
        await super().initialize()

        @self.subcommand(name="", help="把玩家复原到 N 分钟前的位置", usage="捞人 <用户名> <分钟>")
        async def handler(
            self: "Rescue", context: ExecuteContext
        ) -> AsyncGenerator[CommandReturn, None]:
            plugin = self.plugin
            config = await plugin.refresh_config()

            # 运营专属群校验：捞人只能在运营群里用，避免玩家自己喊人捞自己。
            denied = await plugin.gate(context.session)
            if denied:
                yield CommandReturn(text=denied)
                return

            ops_denied = await plugin.ops_gate(context.session)
            if ops_denied:
                yield CommandReturn(text=ops_denied)
                return

            params = list(context.crt_params or [])
            if len(params) < 2:
                yield CommandReturn(text=USAGE)
                return

            # 用户名可能带空格（游戏里允许），所以最后一段是分钟数，前面全是名字。
            raw_minutes = params[-1]
            name = " ".join(params[:-1]).strip()
            if not name:
                yield CommandReturn(text=USAGE)
                return

            try:
                minutes = parse_minutes(raw_minutes)
            except RescueError as exc:
                yield CommandReturn(text=format_rescue_error(exc.code, exc.detail))
                return

            operator = plugin.operator_name(context.session)
            client = RescueClient(config, timeout_seconds=config.request_timeout_seconds)

            try:
                result = await client.apply(name, minutes, operator)
            except RescueError as exc:
                logger.warning(f"[GLOL] 捞人失败 name={name!r} minutes={minutes}: {exc}")
                candidates = (exc.payload or {}).get("candidates")
                yield CommandReturn(
                    text=format_rescue_error(exc.code, exc.detail, candidates=candidates)
                )
                return

            yield CommandReturn(
                text=format_rescue_result(
                    result.player_name,
                    result.minutes,
                    result.effective_minutes,
                    moved=result.moved,
                    by=result.by,
                    prefix=config.message_prefix,
                )
            )
