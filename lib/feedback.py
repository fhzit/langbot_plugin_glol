"""反馈推送编排：对比队列与去重记录，只把新记录交给投递层。

推送目标是白名单群号本身（LangBot 侧用 ``group_id`` 定位会话，机器人另选），
因此这里不需要 UMO 拼装那一层复杂度。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, List, Optional

from .client import FeedbackItem, GlolClient, GlolError
from .config import GlolConfig
from .format import format_feedback_push
from .store import StateStore


@dataclass
class PushOutcome:
    """一次推送的结果。"""

    pushed: int = 0
    failed: int = 0
    skipped: int = 0
    busy: bool = False
    errors: List[str] = field(default_factory=list)


class FeedbackPusher:
    """把新反馈渲染成文本并投递到白名单群。"""

    def __init__(
        self,
        config: GlolConfig,
        client: GlolClient,
        store: StateStore,
        send: Callable[[str, str], Awaitable[Any]],
        logger: Any = None,
    ):
        self.config = config
        self.client = client
        self.store = store
        self.send = send
        self.logger = logger
        self._running = False

    async def run_once(self, seed_only: bool = False) -> PushOutcome:
        """执行一轮推送。

        Args:
            seed_only: 只把当前队列写入去重记录，不实际发送（首次启动防止刷屏）。

        Returns:
            本轮统计。
        """
        outcome = PushOutcome()
        if self._running:
            outcome.busy = True
            return outcome
        if not self.config.bridge_ready:
            return outcome

        self._running = True
        try:
            try:
                items = await self.client.pending_feedback()
            except GlolError as exc:
                outcome.errors.append(str(exc))
                if self.logger:
                    self.logger.warning(f"[GLOL] 拉取反馈队列失败: {exc}")
                return outcome

            wanted = set(self.config.feedback_push_statuses)
            # 不在这里判重：下面逐条用 store.claim() 原子占位，避免与 webhook 并发时双发。
            fresh: List[FeedbackItem] = [
                item for item in items if item.id and item.status in wanted and not self.store.seen(item.id, item.status)
            ]

            if seed_only:
                self.store.seed((item.id, item.status) for item in fresh)
                self.store.save()
                outcome.skipped = len(fresh)
                return outcome

            fresh.sort(key=lambda item: item.submitted_at or 0)
            fresh = fresh[: self.config.feedback_push_limit]
            if not fresh:
                return outcome

            groups = list(self.config.group_ids)
            if not groups:
                outcome.errors.append("群号白名单为空，无处推送")
                outcome.skipped = len(fresh)
                return outcome

            for item in fresh:
                # 与 webhook 路径共用同一份记忆：抢不到（已推送/另一路正在发）就跳过。
                if not self.store.claim(item.id, item.status, item.seq):
                    outcome.skipped += 1
                    continue
                text = format_feedback_push(
                    item,
                    max_chars=self.config.feedback_max_chars,
                    prefix=self.config.message_prefix,
                )
                sent_any = False
                for group_id in groups:
                    try:
                        result = await self.send(group_id, text)
                    except Exception as exc:  # noqa: BLE001 - 单个目标失败不得中断整批
                        outcome.errors.append(f"{group_id}: {exc}")
                        if self.logger:
                            self.logger.warning(f"[GLOL] 反馈推送失败 {group_id}: {exc}")
                        continue
                    ok, reason = result if isinstance(result, tuple) else (bool(result), "")
                    if ok:
                        sent_any = True
                    else:
                        outcome.errors.append(f"{group_id}: {reason or '发送失败'}")

                if sent_any:
                    self.store.mark(item.id, item.status, seq=item.seq)
                    outcome.pushed += 1
                else:
                    self.store.release(item.id, item.status, item.seq)
                    outcome.failed += 1

            self.store.prune()
            self.store.save()
            return outcome
        finally:
            self._running = False

    def seed_from_items(self, items: List[FeedbackItem]) -> int:
        """把一批记录直接标记为已推送，返回条数。"""
        wanted = set(self.config.feedback_push_statuses)
        seeds = [(item.id, item.status) for item in items if item.id and item.status in wanted]
        self.store.seed(seeds)
        self.store.save()
        return len(seeds)
