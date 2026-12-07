"""Webhook 组件：接收站点侧推送的新反馈并立刻发到白名单群。

与轮询的区别：轮询是插件主动去拉（最长延迟一个间隔），这里是站点推过来（秒级）。
两者共用同一份去重记录，同时开启也不会重复刷群。
"""

from __future__ import annotations

import hmac
from typing import Any, Dict, List, Optional

from langbot_plugin.api.definition.components.webhook import (
    Webhook,
    WebhookRequest,
    WebhookResponse,
)

from lib.client import FeedbackItem
from lib.format import format_feedback_push
from lib.log import logger


class FeedbackWebhook(Webhook):
    """``POST {webhook_prefix}/plugins/webhooks/<安装 ID>/feedback``。"""

    async def handle(self, request: WebhookRequest) -> WebhookResponse:
        plugin = self.plugin
        config = await plugin.refresh_config()

        # 地址是公开的，先验令牌。没配令牌一律拒绝，绝不默认放行。
        token = str(getattr(config, "webhook_token", "") or "")
        supplied = request.headers.get("x-glol-token", "") or request.headers.get("x-webhook-token", "")
        if not token or not hmac.compare_digest(supplied.encode(), token.encode()):
            return WebhookResponse.json({"error": "unauthorized"}, status=401)

        if request.method != "POST":
            return WebhookResponse.json({"error": "method_not_allowed"}, status=405)

        try:
            payload = request.json_body()
        except ValueError:
            return WebhookResponse.json({"error": "invalid_json"}, status=400)
        if payload is None:
            return WebhookResponse.json({"error": "empty_body"}, status=400)

        items = _coerce_items(payload)
        if not items:
            return WebhookResponse.json({"error": "no_feedback_items"}, status=400)

        groups = list(config.group_ids)
        if not groups:
            return WebhookResponse.json({"error": "no_whitelisted_groups"}, status=409)

        wanted = set(config.feedback_push_statuses)
        pushed, skipped, failed = 0, 0, 0
        for item in items:
            if not item.id or item.status not in wanted:
                skipped += 1
                continue
            # 原子占位：站点超时会重发同一条，两次并发到达时只有一方能发送成功（IDOK 重复推送）。
            if not plugin.store.claim(item.id, item.status, item.seq):
                skipped += 1
                continue

            text = format_feedback_push(
                item, max_chars=config.feedback_max_chars, prefix=config.message_prefix
            )
            delivered = False
            for group_id in groups:
                ok, reason = await plugin.transport.send_text(group_id, text)
                if ok:
                    delivered = True
                else:
                    failed += 1
                    logger.warning("[GLOL] webhook 推送失败 %s: %s", group_id, reason)
            if delivered:
                plugin.store.mark(item.id, item.status, seq=item.seq)
                pushed += 1
            else:
                # 一条都没发出去：撤掉占位，别把这次失败当成「已推送」永久吞掉。
                plugin.store.release(item.id, item.status, item.seq)
                failed += 1

        plugin.store.prune()
        plugin.store.save()
        return WebhookResponse.json(
            {"ok": True, "pushed": pushed, "skipped": skipped, "failed": failed},
            status=202 if pushed else 200,
        )


def _coerce_items(payload: Any) -> List[FeedbackItem]:
    """接受单条、数组、或 ``{"items": [...]}`` / ``{"feedback": {...}}``。"""
    if isinstance(payload, list):
        return [FeedbackItem.from_payload(row) for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("items", "feedback", "data"):
            nested = payload.get(key)
            if isinstance(nested, list):
                return [FeedbackItem.from_payload(row) for row in nested if isinstance(row, dict)]
            if isinstance(nested, dict):
                return [FeedbackItem.from_payload(nested)]
        if "id" in payload:
            return [FeedbackItem.from_payload(payload)]
    return []
