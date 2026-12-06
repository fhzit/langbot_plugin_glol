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

import os
from typing import Any, List, Optional, Tuple

from langbot_plugin.api.definition.plugin import BasePlugin
from langbot_plugin.api.entities.builtin.command.context import (  # noqa: F401 - 类型提示用
    ExecuteContext,
)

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
        # 是否已读到过真实配置。专属 Worker 的 initialize() 可能读空，
        # 用它区分「真的没配」和「SDK 还没给配置」。
        self._config_loaded = False

        self.store = StateStore(os.path.join(data_dir(), "state.json"))
        self.client: Optional[GlolClient] = None
        self.stats: Optional[StatsService] = None
        self.pusher: Optional[FeedbackPusher] = None
        self.transport: Optional[Pusher] = None

        self._first_seed_pending = True

    # ------------------------------------------------------------------
    # 生命周期与配置
    # ------------------------------------------------------------------

    async def initialize(self) -> None:
        """读取配置、记录降级项，并在需要时启动反馈轮询。"""
        config = await self.refresh_config()

        if not self._config_loaded:
            # 专属 Worker 的 initialize() 可能拿不到配置（SDK 在写配置前就绑定了
            # 作用域）。这里不能报「群号为空」——那是误报，配置其实已经填好了。
            logger.info(
                "[GLOL] 本次 initialize() 未读到插件配置（专属 Worker 已知问题），"
                "等第一次带配置的调用生效；在此之前不发「群号为空」告警。"
            )
            return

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
        elif config.polling_enabled:
            # 轮询改由 Core 的定时任务驱动（见 poll_feedback），不再自己起
            # asyncio.create_task：专属 Worker 里后台任务的授权会在本次调用结束后
            # 被回收，裸任务调 send_message 会抛 `Plugin invocation has ended`。
            logger.info(
                "[GLOL] 反馈轮询已交由 Core 定时任务驱动，间隔 %s 秒。",
                config.poll_seconds,
            )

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
        字典。专属 Worker 的 ``INITIALIZE_PLUGIN`` 也可能拿到空配置（SDK 侧在写
        真正配置之前就绑定了作用域），此时**不能**用空字典构造配置对象——
        那样白名单、令牌、轮询开关全部回落默认值，表现为「配置明明填了却不生效」。
        因此：读到空字典就沿用上一次快照，没有快照就先用默认值占位并标记
        ``_config_loaded = False``，等第一次带配置的调用再真正生效。
        """
        raw = self.get_config() or {}
        if not raw:
            if self._signature is not None:
                return self.plugin_config
            # 首次就拿到空配置：保留默认对象，但要记住「还没读到真配置」，
            # 越过后面所有派生服务的重建，等一次真实调用再说。
            self._config_loaded = False
            return self.plugin_config

        config = GlolConfig.from_mapping(raw)
        signature = config.signature()
        if signature == self._signature and self.client is not None:
            self._config_loaded = True
            return self.plugin_config

        self.plugin_config = config
        self._signature = signature
        self._config_loaded = True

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
    # 轮询（由 Core 定时任务驱动）
    # ------------------------------------------------------------------

    @BasePlugin.schedule_handler("poll_feedback")
    async def poll_feedback(self, context: Any = None) -> None:
        """拉取一次反馈队列并推送新记录。

        由 Core 的定时任务调用，每次都是**一次完整的 Host 调用**，因此
        ``send_message`` 有授权作用域，不会再撞上 ``Plugin invocation has ended``。
        单轮失败只记日志，不抛出——否则 Core 会把这次定时任务记成失败。
        """
        try:
            await self._poll_once()
        except Exception as exc:  # noqa: BLE001 - 定时任务必须活下去
            logger.warning("[GLOL] 反馈轮询异常: %s", exc)

    async def _poll_once(self) -> None:
        """执行一轮轮询。"""
        config = self.plugin_config
        # 定时任务与轮询同样可能没有调用作用域，沿用最后一次快照。
        seed_only = self._first_seed_pending and not config.push_existing_on_first_run
        outcome = await self.pusher.run_once(seed_only=seed_only) if self.pusher else None
        if outcome is None:
            return
        if seed_only and not outcome.errors:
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
        if outcome.errors:
            logger.warning("[GLOL] 本轮推送问题：%s", "；".join(outcome.errors[:3]))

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

    async def ops_gate(self, session: Any) -> Optional[str]:
        """运营专属群校验：捞人这类会动别人位置的指令只在这里能用。

        按用户裁定**不做成员级鉴权**——运营专属群里的人都是管理员，
        群本身就是权限边界。这里只判断「这个群是不是运营群」。

        没配运营群时一律拒绝：捞人能改玩家位置，宁可关着也不能默认放开。
        """
        config = await self.refresh_config()
        ops = list(getattr(config, "ops_group_ids", []) or [])
        if not ops:
            return (
                "**捞人功能未启用**\n\n"
                "请管理员先在插件配置里填「运营管理群号」，捞人指令只在该群可用。"
            )
        if not self.is_group(session):
            return "**请在运营管理群里使用**\n\n捞人指令会改动玩家位置，只能在运营群使用。"
        group_id = self.group_id(session)
        if group_id not in ops:
            return "**本群不是运营管理群**\n\n捞人指令只能在运营管理群使用。"
        return None

    @staticmethod
    def operator_name(session: Any) -> str:
        """从会话里取操作人昵称，写进审计。

        群昵称取不到时退回 sender_id，至少能追溯到人。
        """
        for attr in ("sender_name", "sender_nickname", "sender_card", "nickname"):
            value = str(getattr(session, attr, "") or "").strip()
            if value:
                return value[:64]
        sender_id = str(getattr(session, "sender_id", "") or "").strip()
        return sender_id[:64] if sender_id else "unknown"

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
