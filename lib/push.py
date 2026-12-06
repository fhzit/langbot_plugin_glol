"""LangBot 侧投递：把一段 Markdown 文本发到一个群。

与 AstrBot 版的区别：LangBot 用 ``send_message(bot_uuid, target_type, target_id, chain)``，
没有 UMO 概念，也不存在 QQ 官方的会话场景缓存问题（那是 AstrBot 适配器的实现细节）。
这里要解决的是另一个问题：**选哪个机器人**。

优先级：

1. 配置里显式指定的 ``bot_uuid``；
2. 该群真实收到过消息的机器人（:class:`~lib.store.StateStore` 记录）；
3. 适配器名等于 ``platform_id`` 的机器人；
4. 只有一个机器人时就用它。

都匹配不上就失败关闭，不猜——猜错会把消息发给别的平台的群。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple

from .config import GlolConfig


def split_text(text: str, limit: int) -> List[str]:
    """按行把长文本切成多段，每段不超过 ``limit``。

    Args:
        text: 完整文本。
        limit: 单段最大字符数。

    Returns:
        分段列表；单行本身超长时硬切，保证不会有段超限。
    """
    if limit <= 0 or len(text) <= limit:
        return [text] if text else []

    chunks: List[str] = []
    current: List[str] = []
    size = 0

    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if current:
                chunks.append("".join(current))
                current, size = [], 0
            chunks.append(line[:limit])
            line = line[limit:]
        if size + len(line) > limit and current:
            chunks.append("".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line)

    if current:
        chunks.append("".join(current))
    return [chunk for chunk in chunks if chunk.strip()]


@dataclass
class PlatformBot:
    """一个可用的机器人：UUID 与适配器名。"""

    uuid: str
    adapter: str


@dataclass
class SendOutcome:
    """一次批量发送的结果。"""

    sent: int = 0
    failed: List[str] = field(default_factory=list)


class BotDirectory:
    """机器人目录：带短期缓存，避免每次推送都回查宿主。"""

    def __init__(self, plugin: Any, cache_seconds: float = 60.0, now: Any = None) -> None:
        import time

        self.plugin = plugin
        self.cache_seconds = cache_seconds
        self._now = now or time.monotonic
        self._cache: Optional[Tuple[float, List[PlatformBot]]] = None

    def invalidate(self) -> None:
        """丢弃缓存（发送失败或配置变更时调用）。"""
        self._cache = None

    async def bots(self) -> List[PlatformBot]:
        """列出可用机器人；宿主不可用时返回空列表。"""
        cached = self._cache
        if cached is not None and (self._now() - cached[0]) < self.cache_seconds:
            return cached[1]

        result: List[PlatformBot] = []
        try:
            uuids = await self.plugin.get_bots()
        except Exception:  # noqa: BLE001 - 宿主暂不可用时按无机器人处理
            return []
        for uuid in uuids or []:
            try:
                info = await self.plugin.get_bot_info(uuid) or {}
            except Exception:  # noqa: BLE001 - 单个机器人查询失败不影响其余
                continue
            adapter = str(info.get("adapter") or info.get("adapter_name") or "").strip().lower()
            enabled = info.get("enable", True)
            if adapter and str(enabled).strip().lower() not in {"false", "0", "no", "off"}:
                result.append(PlatformBot(uuid=str(uuid), adapter=adapter))

        self._cache = (self._now(), result)
        return result


class Pusher:
    """投递层：选机器人、切分长文本、逐段发送。"""

    def __init__(
        self,
        plugin: Any,
        config: GlolConfig,
        logger: Any = None,
        directory: Optional[BotDirectory] = None,
        known_bot: Any = None,
    ):
        self.plugin = plugin
        self.config = config
        self.logger = logger
        self.directory = directory or BotDirectory(plugin)
        self.known_bot = known_bot or (lambda group_id: "")

    async def resolve_bot(self, group_id: str) -> Optional[PlatformBot]:
        """为某个群挑一个机器人；挑不出来返回 None（失败关闭）。"""
        if self.config.bot_uuid:
            return PlatformBot(uuid=self.config.bot_uuid, adapter="")

        remembered = str(self.known_bot(group_id) or "").strip()
        bots = await self.directory.bots()
        if remembered:
            for bot in bots:
                if bot.uuid == remembered:
                    return bot
            # 记住的机器人已经不在了（被删或被禁用），继续走下面的兜底策略。

        wanted = self.config.platform_id.strip().lower()
        if wanted:
            for bot in bots:
                if bot.adapter == wanted:
                    return bot

        if len(bots) == 1:
            return bots[0]
        return None

    @staticmethod
    def build_chain(text: str) -> Any:
        """构造 LangBot 消息链（延迟导入，便于无宿主环境下的单元测试）。"""
        from langbot_plugin.api.entities.builtin.platform import message as platform_message

        return platform_message.MessageChain([platform_message.Plain(text=text)])

    async def send_text(self, group_id: str, text: str) -> Tuple[bool, str]:
        """向一个群发送一段文本，超长时按行拆成多条。

        Args:
            group_id: 群标识（数字群号或 QQ 官方群 openid）。
            text: 已渲染好的 Markdown。

        Returns:
            ``(是否全部发送成功, 失败原因)``。
        """
        bot = await self.resolve_bot(group_id)
        if bot is None:
            return False, "找不到可用于该群的机器人：请在插件配置的「发送机器人」里选一个，或在白名单群发一次指令"

        parts = split_text(text, self.config.max_message_chars)
        if not parts:
            return False, "内容为空"

        for part in parts:
            try:
                await self.plugin.send_message(
                    bot_uuid=bot.uuid,
                    target_type="group",
                    target_id=str(group_id),
                    message_chain=self.build_chain(part),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 单段失败即视为本群失败
                if self.logger:
                    self.logger.warning(f"[GLOL] 发送到群 {group_id} 失败: {exc}")
                self.directory.invalidate()
                return False, str(exc) or exc.__class__.__name__
        return True, ""
