"""网上桂林（桂林OL）数据查询与反馈推送插件 —— LangBot 版。

两个职责：

1. 白名单群里的成员可以查询站点公开数据（联机在线人数、全站在线、今日访客、
   用户总数、待处理反馈数）。全部是只读 HTTP，插件不缓存业务数据、不落库。
2. 定时拉取站点反馈队列，把新的用户反馈推送到白名单群。

与 AstrBot 版的差异全部来自宿主：LangBot 用 ``manifest.yaml`` 声明配置、用组件
目录声明指令、用 ``send_message`` 主动推送，也没有入站 webhook，因此推送只能靠
轮询。业务代码（``lib/client.py``、``lib/format.py``）两边完全一致。

导入约定：插件主模块由运行时以顶层模块 ``main`` 导入，因此这里使用绝对导入
``from lib.xxx import ...``；``lib`` 是普通包，内部用相对导入。
"""

from __future__ import annotations

import asyncio
import os
from typing import Any, List, Optional, Tuple

from langbot_plugin.api.definition.plugin import BasePlugin

from lib.client import GlolClient
from lib.config import GlolConfig
from lib.feedback import FeedbackPusher
from lib.log import logger
from lib.push import BotDirectory, Pusher
from lib.service import StatsService
from lib.store import StateStore

PLUGIN_NAME = "langbot_plugin_glol"


def data_dir() -> str:
    """插件自己的数据目录：``<插件目录>/data``。

    不用宿主存储接口：后台轮询任务没有调用作用域，拿不到存储授权。
    """
    directory = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    return directory


class GlolPlugin(BasePlugin):
    """网上桂林数据助手。"""

    def __init__(self) -> None:
        super().__init__()
        self.plugin_config = GlolConfig()
        self._signature: Optional[tuple] = None

        self.store = StateStore(os.path.join(data_dir(), "state.json"))
        self.client: Optional[GlolClient] = None
        self.stats: Optional[StatsService] = None
        self.pusher: Optional[FeedbackPusher] = None
        self.transport: Optional[Pusher] = None

        self._poll_task: Optional[asyncio.Task] = None
        self._first_seed_pending = True

    # ------------------------------------------------------------------
    # 生命周期与配置
    # ------------------------------------------------------------------

    async def initialize(self) -> None:
        """读取配置、记录降级项，并在需要时启动反馈轮询。"""
        config = await self.refresh_config()

        if config.dropped_groups:
            logger.warning(
                "[GLOL] 以下群号形状不合法，已忽略：%s。正确写法是纯群号或 3-64 位字母数字。",
                config.dropped_groups,
            )
        if not config.group_ids:
            logger.warning(
                "[GLOL] 群号白名单为空：群内指令不会生效。"
                "把机器人拉进群后，在群里发一次 /在线人数 即可同时验证并记录该群。"
            )
        if not config.admin_ready:
            logger.info(
                "[GLOL] 未配置管理员账号：今日访客与用户总数不可用，其余数据照常查询。"
            )
        if not config.bridge_ready:
            logger.info("[GLOL] 未配置反馈队列令牌：自动反馈推送已关闭。")
        elif config.polling_enabled and self._poll_task is None:
            self._poll_task = asyncio.create_task(self._poll_loop())
            logger.info("[GLOL] 反馈轮询已启动，间隔 %s 秒。", config.poll_seconds)

    async def services(self) -> Tuple[GlolConfig, GlolClient, StatsService]:
        """返回当前配置与客户端；配置变化时重建。

        LangBot 的 ``get_config()`` 只在一次调用内有效，后台任务读到的是空字典，
        因此这里把最后一次读到的配置保存下来，供轮询任务复用。
        """
        config = await self.refresh_config()
        assert self.client is not None and self.stats is not None
        return config, self.client, self.stats

    async def refresh_config(self) -> GlolConfig:
        """从宿主读取配置；与上次相同则复用已构造的对象。

        后台任务（轮询、事件监听）拿不到调用作用域的配置，``get_config()`` 返回空
        字典。此时**必须沿用上次快照**，否则轮询会拿着一份全是默认值的配置跑，
        白名单和令牌凭空消失，表现为「反馈突然不推了」。
        """
        raw = self.get_config() or {}
        if not raw and self._signature is not None:
            return self.plugin_config

        config = GlolConfig.from_mapping(raw)
        signature = config.signature()
        if signature == self._signature and self.client is not None:
            return self.plugin_config

        self.plugin_config = config
        self._signature = signature

        old_client = self.client
        if old_client is not None:
            try:
                await old_client.close()
            except Exception:  # noqa: BLE001 - 关旧连接失败不影响新连接
                pass

        self.client = GlolClient(config, logger)
        self.stats = StatsService(self.client, config, logger)
        self.transport = Pusher(
            self,
            config,
            logger,
            directory=BotDirectory(self),
            known_bot=self.store.bot_for,
        )
        self.pusher = FeedbackPusher(config, self.client, self.store, self.transport.send_text, logger)
        return config

    # ------------------------------------------------------------------
    # 轮询
    # ------------------------------------------------------------------

    async def _poll_loop(self) -> None:
        """按配置间隔轮询反馈队列；单轮失败只记日志，不退出循环。"""
        while True:
            config = self.plugin_config
            try:
                # 轮询任务没有调用作用域，get_config() 为空；沿用最后一次快照。
                seed_only = self._first_seed_pending and not config.push_existing_on_first_run
                outcome = await self.pusher.run_once(seed_only=seed_only) if self.pusher else None
                if outcome is None:
                    pass
                elif seed_only and not outcome.errors:
                    # 只有真正读到队列才算播种成功；网络失败时保留标记，
                    # 否则下一轮会把积压的历史反馈一次性刷进群。
                    self._first_seed_pending = False
                    if outcome.skipped:
                        logger.info(
                            "[GLOL] 首次启动已把 %s 条历史反馈记为已推送，之后只推新记录。",
                            outcome.skipped,
                        )
                elif outcome.busy:
                    logger.debug("[GLOL] 上一轮推送还没结束，本轮跳过。")
                elif outcome.pushed:
                    logger.info("[GLOL] 已推送 %s 条新反馈。", outcome.pushed)
                if outcome is not None and outcome.errors:
                    logger.warning("[GLOL] 本轮推送问题：%s", "；".join(outcome.errors[:3]))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 轮询任务必须活下去
                logger.warning("[GLOL] 反馈轮询异常: %s", exc)
            await asyncio.sleep(config.poll_seconds or 300)

    # ------------------------------------------------------------------
    # 会话辅助：群号、白名单、机器人记忆
    # ------------------------------------------------------------------

    @staticmethod
    def is_group(session: Any) -> bool:
        """当前会话是否为群聊。"""
        launcher_type = getattr(session, "launcher_type", None)
        return str(getattr(launcher_type, "value", launcher_type)).lower() == "group"

    @staticmethod
    def group_id(session: Any) -> str:
        """取当前群号；私聊返回空字符串。"""
        return str(getattr(session, "launcher_id", "") or "").strip()

    async def gate(self, session: Any) -> Optional[str]:
        """返回值非空表示应当拒绝，内容是给用户的说明。

        白名单群顺手记下「这个群由哪个机器人服务」，主动推送时直接用，不用猜适配器。
        """
        config = await self.refresh_config()
        if self.is_group(session):
            group_id = self.group_id(session)
            if not config.is_group_allowed(group_id):
                return (
                    "**本群未授权**\n\n本群不在「网上桂林」插件的白名单内，暂时不能查询。"
                    "请管理员把群号加进插件配置的「白名单群号」。"
                )
            bot_uuid = str(getattr(session, "bot_uuid", "") or "")
            if self.store.remember_target(group_id, bot_uuid):
                self.store.save()
            return None
        if not config.allow_private:
            return "**请在群聊中使用**\n\n私聊查询已关闭；需要时可在插件配置里开启「允许私聊查询」。"
        return None

    # ------------------------------------------------------------------
    # 供命令组件使用
    # ------------------------------------------------------------------

    async def push_group_ids(self) -> List[str]:
        """主动推送目标：白名单群号。"""
        config, _, _ = await self.services()
        return list(config.group_ids)

    def pushed_count(self) -> int:
        """已推送记录条数（自检用）。"""
        return len(self.store)


__all__ = ["GlolPlugin", "PLUGIN_NAME", "data_dir"]
