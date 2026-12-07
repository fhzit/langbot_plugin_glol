"""Webhook 组件测试：令牌校验、载荷归一、去重、发送。"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("langbot_plugin")

from langbot_plugin.api.definition.components.webhook import WebhookRequest
from langbot_plugin.utils.discover.engine import ComponentDiscoveryEngine

ROOT = Path(__file__).resolve().parents[1]


class StubTransport:
    """记录发送调用的投递层替身。"""

    def __init__(self, ok=True):
        self.sent = []
        self.ok = ok

    async def send_text(self, group_id, text):
        self.sent.append((group_id, text))
        return (self.ok, "" if self.ok else "找不到机器人")


class StubStore:
    """与 StateStore 同语义的替身：键只到 id+status，seq 另行记最高版本。"""

    def __init__(self):
        self.seen_keys = set()
        self.seqs = {}
        self.saved = 0

    @staticmethod
    def _key(fid, status):
        return (fid, status)

    def seen(self, fid, status, seq=0):
        key = self._key(fid, status)
        if key not in self.seen_keys:
            return False
        return seq <= 0 or self.seqs.get(key, 0) >= seq

    def claim(self, fid, status, seq=0):
        key = self._key(fid, status)
        if key in self.seen_keys and (seq <= 0 or self.seqs.get(key, 0) >= seq):
            return False
        self.seen_keys.add(key)
        if seq > 0:
            self.seqs[key] = max(self.seqs.get(key, 0), seq)
        return True

    def release(self, fid, status, seq=0):
        key = self._key(fid, status)
        self.seen_keys.discard(key)
        self.seqs.pop(key, None)

    def mark(self, fid, status, at=None, seq=0):
        key = self._key(fid, status)
        self.seen_keys.add(key)
        if seq > 0:
            self.seqs[key] = max(self.seqs.get(key, 0), seq)

    def prune(self):
        pass

    def save(self):
        self.saved += 1


class StubPlugin:
    def __init__(self, config, store=None, transport=None):
        self.plugin_config = config
        self.store = store or StubStore()
        self.transport = transport or StubTransport()

    async def refresh_config(self):
        return self.plugin_config


def load_webhook():
    engine = ComponentDiscoveryEngine()
    cwd = os.getcwd()
    os.chdir(ROOT)
    try:
        manifest = engine.load_component_manifest(str(ROOT / "components/webhooks/feedback.yaml"))
        cls = manifest.get_python_component_class()
    finally:
        os.chdir(cwd)
    return cls()


def make_config(**extra):
    from lib.config import GlolConfig

    mapping = {
        "group_ids": "123456789",
        "webhook_token": "secret-token",
        "feedback_push_statuses": "submitted,need_info",
        "message_prefix": "网上桂林",
    }
    mapping.update(extra)
    return GlolConfig.from_mapping(mapping)


def build(config=None, **kwargs):
    component = load_webhook()
    plugin = StubPlugin(config or make_config(), **kwargs)
    component.plugin = plugin
    return component, plugin


def request(body, token="secret-token", method="POST"):
    import json

    headers = {"x-glol-token": token} if token else {}
    return WebhookRequest(
        method=method,
        path="",
        headers=headers,
        body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
    )


ITEM = {
    "id": "2ca8d7dc-d24c",
    "kind": "其他",
    "title": "游戏没声音感觉有点单调",
    "body": "放点背景音乐",
    "status": "submitted",
    "submitted_at": 1795498520,
    "submitter_nickname": "申",
}


def test_webhook_manifest_loads():
    component = load_webhook()
    assert component.__class__.__name__ == "FeedbackWebhook"


def test_rejects_wrong_token():
    component, plugin = build()
    result = asyncio.run(component.handle(request([ITEM], token="wrong")))
    assert result.status == 401
    assert plugin.transport.sent == []


def test_rejects_when_token_not_configured():
    component, plugin = build(make_config(webhook_token=""))
    result = asyncio.run(component.handle(request([ITEM], token="")))
    assert result.status == 401
    assert plugin.transport.sent == []


def test_pushes_single_item():
    component, plugin = build()
    result = asyncio.run(component.handle(request(ITEM)))
    assert result.status == 202
    assert len(plugin.transport.sent) == 1
    group_id, text = plugin.transport.sent[0]
    assert group_id == "123456789"
    assert "游戏没声音感觉有点单调" in text
    assert "已收到，正在确认细节" in text


def test_accepts_items_wrapper():
    component, plugin = build()
    asyncio.run(component.handle(request({"items": [ITEM]})))
    assert len(plugin.transport.sent) == 1


def test_skips_duplicate():
    component, plugin = build()
    asyncio.run(component.handle(request(ITEM)))
    second = asyncio.run(component.handle(request(ITEM)))
    assert len(plugin.transport.sent) == 1
    assert b'"skipped": 1' in second.body


def test_skips_unwanted_status():
    component, plugin = build()
    result = asyncio.run(component.handle(request({**ITEM, "status": "live"})))
    assert plugin.transport.sent == []
    assert b'"skipped": 1' in result.body


def test_rejects_bad_json():
    component, _ = build()
    req = WebhookRequest(method="POST", headers={"x-glol-token": "secret-token"}, body=b"not json")
    result = asyncio.run(component.handle(req))
    assert result.status == 400


def test_rejects_empty_body():
    component, _ = build()
    req = WebhookRequest(method="POST", headers={"x-glol-token": "secret-token"}, body=b"")
    result = asyncio.run(component.handle(req))
    assert result.status == 400


def test_rejects_get_method():
    component, _ = build()
    req = WebhookRequest(method="GET", headers={"x-glol-token": "secret-token"})
    result = asyncio.run(component.handle(req))
    assert result.status == 405


def test_reports_when_no_whitelisted_groups():
    component, _ = build(make_config(group_ids=""))
    result = asyncio.run(component.handle(request(ITEM)))
    assert result.status == 409


def test_send_failure_keeps_item_unmarked():
    component, plugin = build(transport=StubTransport(ok=False))
    result = asyncio.run(component.handle(request(ITEM)))
    assert b'"pushed": 0' in result.body
    assert (ITEM["id"], "submitted") not in plugin.store.seen_keys


# ---------------------------------------------------------------------------
# 跨仓库契约：站点侧 lib/feedback-webhook.ts 的 toWebhookPayload 发什么，
# 插件这里就必须能收什么。改动任一侧都要同步这两个测试。
# ---------------------------------------------------------------------------

# 站点侧 toWebhookPayload() 的真实产出（字段名逐字对齐）。
SITE_PAYLOAD = {
    "id": "fb-e2e-1",
    "kind": "Bug",
    "title": "象鼻山入口卡住",
    "body": "复位没用，动不了了",
    "status": "submitted",
    "updated_at": 1796542400,
    "submitter_nickname": "Waffing",
    "submitter_uid": 970001,
}


def test_accepts_site_webhook_payload_shape():
    """站点主动推送的单条对象要能直接收下并发出。"""
    component, plugin = build()
    result = asyncio.run(component.handle(request(SITE_PAYLOAD)))
    assert result.status == 202
    assert len(plugin.transport.sent) == 1
    _, text = plugin.transport.sent[0]
    assert "象鼻山入口卡住" in text
    assert "Waffing" in text


def test_site_payload_time_comes_from_updated_at():
    """站点推的是 updated_at，不是 submitted_at；时间不能丢。"""
    from lib.client import FeedbackItem

    item = FeedbackItem.from_payload(SITE_PAYLOAD)
    assert item.submitted_at == 1796542400


def test_site_payload_detail_is_filtered_by_status():
    """站点会把所有状态变化都推过来，插件只推白名单里的状态。"""
    component, plugin = build()
    payload = dict(SITE_PAYLOAD, status="resolved")
    asyncio.run(component.handle(request(payload)))
    assert plugin.transport.sent == []


def test_same_status_different_seq_pushes_twice():
    """同一状态变化两次（need_info 补充后再 submitted），seq 不同就要再推。"""
    component, plugin = build()
    first = dict(ITEM, status="submitted", seq=100)
    second = dict(ITEM, status="submitted", seq=200)
    asyncio.run(component.handle(request(first)))
    asyncio.run(component.handle(request(second)))
    assert len(plugin.transport.sent) == 2, "第二次补充应该再推一次"


def test_same_seq_is_deduped():
    """重复投递（网络重试）同一个 seq 要跳过。"""
    component, plugin = build()
    payload = dict(ITEM, status="submitted", seq=100)
    asyncio.run(component.handle(request(payload)))
    again = asyncio.run(component.handle(request(payload)))
    assert len(plugin.transport.sent) == 1
    assert b'"skipped": 1' in again.body


def test_missing_seq_keeps_old_behaviour():
    """轮询路径没有 seq，仍按 id+status 去重。"""
    component, plugin = build()
    asyncio.run(component.handle(request(ITEM)))
    again = asyncio.run(component.handle(request(ITEM)))
    assert len(plugin.transport.sent) == 1
    assert b'"skipped": 1' in again.body
