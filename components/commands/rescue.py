"""``/捞人 <用户名> <分钟>``：把卡住的玩家送回 N 分钟前的位置。

只给运营管理群用（配置项 ``ops_group_ids``）。按用户裁定：
不做成员级鉴权，群内任何人都能用；操作人昵称由机器人从事件里取，写进审计。
"""

from __future__ import annotations

from typing import AsyncGenerator

from langbot_plugin.api.definition.components.command.command import Command
from langbot_plugin.api.entities.builtin.command.context import CommandReturn, ExecuteContext

from lib.format import format_rescue_error, format_rescue_home, format_rescue_result
from lib.log import logger
from lib.rescue import (
    HOME_WORDS,
    MAX_MINUTES,
    MIN_MINUTES,
    RescueClient,
    RescueError,
    parse_identifier,
    parse_minutes,
)

USAGE = (
    "**用法**\n\n"
    f"`/捞人 <用户名或UID> <分钟>` —— 回到 N 分钟前的位置（{MIN_MINUTES}-{MAX_MINUTES}）\n"
    "`/捞人 <用户名或UID> 回家` —— 直接送回出生点（中心广场）\n\n"
    "例如：`/捞人 Waffing 5`、`/捞人 104383 20`、`/捞人 104383 回家`\n\n"
    "卡在湖面、桥下这种回退也出不来的地方，用「回家」。"
)


class Rescue(Command):
    """把卡住的玩家复原到 N 分钟前的位置。"""

    async def initialize(self) -> None:
        await super().initialize()

        # 必须注册 "*"：LangBot 的 Command._execute 把**首个参数**当子命令名查表，
        # 只注册 "" 的话，`/捞人 螺蛳粉变态辣 20` 会拿昵称去查表，
        # 查不到又没有 "*" 通配，直接回「未知命令: 螺蛳粉变态辣」。
        # 通配分支不会 context.shift()，所以 params 里仍是完整的「昵称… 分钟」。
        @self.subcommand(name="*", help="把玩家复原到 N 分钟前的位置", usage="捞人 <用户名> <分钟>")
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

            # 用户名可能带空格（游戏里允许），所以最后一段是分钟数或「回家」，前面全是名字。
            tail = params[-1]
            name = " ".join(params[:-1]).strip()
            if not name:
                yield CommandReturn(text=USAGE)
                return

            go_home = str(tail).strip() in HOME_WORDS
            minutes = MIN_MINUTES
            if not go_home:
                try:
                    minutes = parse_minutes(tail)
                except RescueError as exc:
                    yield CommandReturn(text=format_rescue_error(exc.code, exc.detail))
                    return

            operator = plugin.operator_name(context.session)
            client = RescueClient(config, timeout_seconds=config.request_timeout_seconds)
            target_name, uid = parse_identifier(name)

            try:
                result = await client.apply(target_name, minutes, operator, uid=uid, home=go_home)
            except RescueError as exc:
                logger.warning(f"[GLOL] 捞人失败 name={name!r} minutes={minutes}: {exc}")
                candidates = (exc.payload or {}).get("candidates")
                yield CommandReturn(
                    text=format_rescue_error(exc.code, exc.detail, candidates=candidates)
                )
                return

            if result.home:
                yield CommandReturn(
                    text=format_rescue_home(
                        result.player_name,
                        moved=result.moved,
                        by=result.by,
                        prefix=config.message_prefix,
                    )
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
