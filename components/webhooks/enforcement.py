"""Webhook 组件：联机服的封禁/处置事件 → 运营群。

联机服在封禁落地时直接 POST 过来（`RT_OPS_WEBHOOK_URL` 指向本组件），
不走轮询，所以自动封禁、惯犯转隔离这类事能秒级到达运营手里。

安全口径与反馈推送一致：令牌必填、常数时间比较、只收 POST。
事件体 expectation: {type:'enforcement', kind:'ban', uid, minutes, reason, tier, recordId, actor, at}
"""

from __future__ import annotations

import hmac
from typing import Any, Dict, List

from langbot_plugin.api.definition.components.webhook import (
    Webhook,
    WebhookRequest,
    WebhookResponse,
)

from lib.format import format_enforcement
from lib.log import logger


class EnforcementWebhook(Webhook):
    """``POST {webhook_prefix}/plugins/webhooks/<安装 ID>/enforcement``。"""

    async def handle(self, request: WebhookRequest) -> WebhookResponse:
        plugin = self.plugin
        config = await plugin.refresh_config()

        token = str(getattr(config, "webhook_token", "") or "")
        supplied = request.headers.get("x-webhook-token", "") or request.headers.get("x-glol-token", "")
        if not token or not hmac.compare_digest(supplied.encode(), token.encode()):
            return WebhookResponse.json({"error": "unauthorized"}, status=401)

        if request.method != "POST":
            return WebhookResponse.json({"error": "method_not_allowed"}, status=405)

        try:
            payload = request.json_body()
        except ValueError:
            return WebhookResponse.json({"error": "invalid_json"}, status=400)
        if not isinstance(payload, dict):
            return WebhookResponse.json({"error": "empty_body"}, status=400)
        if payload.get("type") != "enforcement":
            return WebhookResponse.json({"error": "unsupported_type"}, status=400)

        events: List[Dict[str, Any]] = [payload]
        nested = payload.get("events")
        if isinstance(nested, list):
            events = [row for row in nested if isinstance(row, dict)]
        if not events:
            return WebhookResponse.json({"error": "no_events"}, status=400)

        # 运营群优先，没配运营群时退回反馈白名单群，避免通知无声丢失。
        groups = list(getattr(config, "ops_group_ids", []) or []) or list(config.group_ids)
        if not groups:
            return WebhookResponse.json({"error": "no_whitelisted_groups"}, status=409)

        pushed, failed = 0, 0
        for event in events:
            text = format_enforcement(event, prefix=config.message_prefix)
            if not text:
                continue
            delivered = False
            for group_id in groups:
                ok, reason = await plugin.transport.send_text(group_id, text)
                if ok:
                    delivered = True
                else:
                    failed += 1
                    logger.warning("[GLOL] 封禁通知发送失败 %s: %s", group_id, reason)
            if delivered:
                pushed += 1

        return WebhookResponse.json({"ok": True, "pushed": pushed, "failed": failed}, status=202 if pushed else 200)
