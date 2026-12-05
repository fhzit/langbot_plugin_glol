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
    def __init__(self):
        self.seen_keys = set()
        self.saved = 0

    def seen(self, fid, status):
        return (fid, status) in self.seen_keys

    def mark(self, fid, status):
        self.seen_keys.add((fid, status))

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
