"""反馈推送编排测试：去重、播种、限流、多目标失败隔离。"""

from __future__ import annotations

import asyncio

from lib.client import FeedbackItem, GlolError
from lib.config import GlolConfig
from lib.feedback import FeedbackPusher
from lib.store import StateStore


class FakeClient:
    """按预设返回反馈队列，或抛错。"""

    def __init__(self, items=None, error=None):
        self.items = items or []
        self.error = error
        self.calls = 0

    async def pending_feedback(self):
        self.calls += 1
        if self.error:
            raise self.error
        return list(self.items)


def make_item(fid="id1", status="submitted", ts=1000):
    return FeedbackItem(
        id=fid,
        kind="其他",
        title=f"标题{fid}",
        body="正文",
        status=status,
        submitted_at=ts,
        nickname="玩家",
    )


def build(items, sends, config=None, store=None):
    """构造 pusher；``sends`` 是 ``group_id -> 结果`` 的映射或可调用对象。"""
    cfg = config or GlolConfig.from_mapping({"group_ids": "123456789", "bridge_token": "t"})
    client = FakeClient(items)
    store = store or StateStore()
    calls = []

    async def send(group_id, text):
        calls.append((group_id, text))
        if callable(sends):
            return sends(group_id, text)
        return sends.get(group_id, (True, ""))

    pusher = FeedbackPusher(cfg, client, store, send)
    return pusher, client, store, calls


def test_push_new_item():
    pusher, _, store, calls = build([make_item()], {})
    outcome = asyncio.run(pusher.run_once())
    assert outcome.pushed == 1
    assert outcome.failed == 0
    assert len(calls) == 1
    assert "标题id1" in calls[0][1]
    assert store.seen("id1", "submitted") is True


def test_second_poll_does_not_repush():
    pusher, _, _, calls = build([make_item()], {})
    asyncio.run(pusher.run_once())
    asyncio.run(pusher.run_once())
    assert len(calls) == 1


def test_status_change_pushes_again():
    pusher, client, _, calls = build([make_item()], {})
    asyncio.run(pusher.run_once())
    client.items = [make_item(status="need_info")]
    asyncio.run(pusher.run_once())
    assert len(calls) == 2


def test_unwanted_status_skipped():
    pusher, _, _, calls = build([make_item(status="live")], {})
    outcome = asyncio.run(pusher.run_once())
    assert outcome.pushed == 0
    assert calls == []


def test_seed_marks_without_sending():
    pusher, _, store, calls = build([make_item("a"), make_item("b")], {})
    outcome = asyncio.run(pusher.run_once(seed_only=True))
    assert outcome.skipped == 2
    assert calls == []
    assert store.seen("a", "submitted") is True


def test_seed_not_applied_when_fetch_fails():
    cfg = GlolConfig.from_mapping({"group_ids": "123456789", "bridge_token": "t"})
    client = FakeClient(error=GlolError("network", "boom"))
    store = StateStore()
    sent = []

    async def send(group_id, text):
        sent.append(group_id)
        return True, ""

    outcome = asyncio.run(FeedbackPusher(cfg, client, store, send).run_once(seed_only=True))
    assert outcome.errors
    assert sent == []
    assert len(store) == 0


def test_push_limit_caps_items():
    items = [make_item(f"id{i}", ts=i) for i in range(10)]
    cfg = GlolConfig.from_mapping(
        {"group_ids": "123456789", "bridge_token": "t", "feedback_push_limit": 3}
    )
    pusher, _, _, calls = build(items, {}, config=cfg)
    outcome = asyncio.run(pusher.run_once())
    assert outcome.pushed == 3
    assert len(calls) == 3
    # 先推最旧的
    assert "标题id0" in calls[0][1]


def test_partial_target_failure_still_marks_pushed():
    cfg = GlolConfig.from_mapping(
        {"group_ids": "111111111,222222222", "bridge_token": "t"}
    )
    sends = {"111111111": (True, ""), "222222222": (False, "适配器不可用")}
    pusher, _, store, calls = build([make_item()], sends, config=cfg)
    outcome = asyncio.run(pusher.run_once())
    assert outcome.pushed == 1
    assert outcome.failed == 0
    assert any("222222222" in error for error in outcome.errors)
    assert store.seen("id1", "submitted") is True


def test_all_targets_failing_keeps_item_unpushed():
    cfg = GlolConfig.from_mapping({"group_ids": "111111111", "bridge_token": "t"})
    pusher, _, store, _ = build([make_item()], {"111111111": (False, "boom")}, config=cfg)
    outcome = asyncio.run(pusher.run_once())
    assert outcome.failed == 1
    assert outcome.pushed == 0
    assert store.seen("id1", "submitted") is False


def test_send_exception_is_isolated():
    cfg = GlolConfig.from_mapping(
        {"group_ids": "111111111,222222222", "bridge_token": "t"}
    )

    def sends(group_id, text):
        if group_id == "111111111":
            raise RuntimeError("network down")
        return True, ""

    pusher, _, _, _ = build([make_item()], sends, config=cfg)
    outcome = asyncio.run(pusher.run_once())
    assert outcome.pushed == 1
    assert any("network down" in error for error in outcome.errors)


def test_empty_whitelist_reports_error():
    cfg = GlolConfig.from_mapping({"group_ids": "", "bridge_token": "t"})
    pusher, _, _, calls = build([make_item()], {}, config=cfg)
    outcome = asyncio.run(pusher.run_once())
    assert outcome.pushed == 0
    assert outcome.skipped == 1
    assert calls == []
    assert any("白名单" in error for error in outcome.errors)


def test_no_bridge_token_is_noop():
    cfg = GlolConfig.from_mapping({"group_ids": "123456789"})
    pusher, client, _, calls = build([make_item()], {}, config=cfg)
    outcome = asyncio.run(pusher.run_once())
    assert outcome.pushed == 0
    assert client.calls == 0
    assert calls == []


def test_concurrent_run_is_skipped():
    cfg = GlolConfig.from_mapping({"group_ids": "123456789", "bridge_token": "t"})
    store = StateStore()
    events = []

    class SlowClient(FakeClient):
        async def pending_feedback(self):
            events.append("start")
            await asyncio.sleep(0.05)
            events.append("end")
            return [make_item()]

    async def send(group_id, text):
        return True, ""

    pusher = FeedbackPusher(cfg, SlowClient(), store, send)

    async def scenario():
        first = asyncio.ensure_future(pusher.run_once())
        await asyncio.sleep(0.01)
        second = await pusher.run_once()
        await first
        return second

    second = asyncio.run(scenario())
    assert second.busy is True
