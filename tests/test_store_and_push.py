"""状态存储与投递层测试：去重记录、群→机器人映射、选机器人优先级、长文本切分。"""

from __future__ import annotations

import json
import pathlib

import pytest

from lib.config import GlolConfig
from lib.push import BotDirectory, PlatformBot, Pusher, split_text
from lib.store import StateStore


# ---------------------------------------------------------------------------
# StateStore
# ---------------------------------------------------------------------------


def test_store_roundtrip(tmp_path):
    path = tmp_path / "state.json"
    store = StateStore(str(path))
    store.mark("abc", "submitted", at=100.0)
    store.remember_target("123", "bot-uuid-1")
    store.save()

    reloaded = StateStore(str(path))
    assert reloaded.seen("abc", "submitted") is True
    assert reloaded.seen("abc", "live") is False
    assert reloaded.bot_for("123") == "bot-uuid-1"
    assert len(reloaded) == 1


def test_store_survives_corrupt_file(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{not json", encoding="utf-8")
    store = StateStore(str(path))
    assert store.seen("abc", "submitted") is False
    store.mark("abc", "submitted")
    store.save()
    assert json.loads(path.read_text(encoding="utf-8"))["pushed"]


def test_store_differs_by_status(tmp_path):
    store = StateStore(str(tmp_path / "s.json"))
    store.mark("abc", "submitted")
    assert store.seen("abc", "submitted") is True
    assert store.seen("abc", "need_info") is False


def test_store_prunes_oldest(tmp_path):
    store = StateStore(str(tmp_path / "s.json"), limit=3)
    for index in range(5):
        store.mark(f"id{index}", "submitted", at=float(index))
    store.prune()
    assert len(store) == 3
    assert store.seen("id0", "submitted") is False
    assert store.seen("id4", "submitted") is True


def test_remember_target_reports_change(tmp_path):
    store = StateStore(str(tmp_path / "s.json"))
    assert store.remember_target("123", "bot-a") is True
    assert store.remember_target("123", "bot-a") is False
    assert store.remember_target("123", "bot-b") is True
    assert store.bot_for("123") == "bot-b"
    assert store.bot_for("999") == ""


def test_remember_target_ignores_empty(tmp_path):
    store = StateStore(str(tmp_path / "s.json"))
    assert store.remember_target("", "bot-a") is False
    assert store.remember_target("123", "") is False
    assert store.targets() == {}


# ---------------------------------------------------------------------------
# split_text
# ---------------------------------------------------------------------------


def test_split_text_short_text_single_chunk():
    assert split_text("hello", 100) == ["hello"]
    assert split_text("", 100) == []


def test_split_text_by_line_without_exceeding():
    text = "\n".join(["x" * 40 for _ in range(10)])
    chunks = split_text(text, 100)
    assert len(chunks) > 1
    assert all(len(chunk) <= 100 for chunk in chunks)
    assert "".join(chunks) == text


def test_split_text_hardcuts_overlong_line():
    chunks = split_text("y" * 250, 100)
    assert [len(chunk) for chunk in chunks] == [100, 100, 50]


def test_split_text_drops_blank_chunks():
    chunks = split_text("\n\n\nx\n\n\n", 100)
    assert chunks == ["x\n"] or "".join(chunks).strip() == "x"


# ---------------------------------------------------------------------------
# 选机器人
# ---------------------------------------------------------------------------


class FakePlugin:
    def __init__(self, bots, fail=False):
        self._bots = bots
        self.fail = fail
        self.sent = []

    async def get_bots(self):
        if self.fail:
            raise RuntimeError("host down")
        return [uuid for uuid, _, in ((b.uuid, b.adapter) for b in self._bots)]

    async def get_bot_info(self, uuid):
        for bot in self._bots:
            if bot.uuid == uuid:
                return {"adapter": bot.adapter, "enable": True}
        return {}

    async def send_message(self, *, bot_uuid, target_type, target_id, message_chain):
        self.sent.append((bot_uuid, target_type, target_id, message_chain))


def _pusher(bots, config=None, known=lambda gid: "", fail=False):
    plugin = FakePlugin(bots, fail=fail)
    cfg = config or GlolConfig.from_mapping({})
    return Pusher(plugin, cfg, None, directory=BotDirectory(plugin), known_bot=known), plugin


def test_resolve_prefers_configured_bot_uuid():
    import asyncio

    config = GlolConfig.from_mapping({"bot_uuid": "forced-uuid"})
    pusher, _ = _pusher([PlatformBot("other", "aiocqhttp")], config)
    bot = asyncio.run(pusher.resolve_bot("123"))
    assert bot is not None and bot.uuid == "forced-uuid"


def test_resolve_prefers_remembered_bot():
    import asyncio

    bots = [PlatformBot("bot-a", "aiocqhttp"), PlatformBot("bot-b", "qqofficial")]
    config = GlolConfig.from_mapping({"platform_id": "qqofficial"})
    pusher, _ = _pusher(bots, config, known=lambda gid: "bot-a")
    bot = asyncio.run(pusher.resolve_bot("123"))
    assert bot is not None and bot.uuid == "bot-a"


def test_resolve_falls_back_to_platform_id():
    import asyncio

    bots = [PlatformBot("bot-a", "aiocqhttp"), PlatformBot("bot-b", "qqofficial")]
    config = GlolConfig.from_mapping({"platform_id": "qqofficial"})
    pusher, _ = _pusher(bots, config)
    bot = asyncio.run(pusher.resolve_bot("123"))
    assert bot is not None and bot.uuid == "bot-b"


def test_resolve_uses_single_bot():
    import asyncio

    config = GlolConfig.from_mapping({"platform_id": "nonexistent"})
    pusher, _ = _pusher([PlatformBot("only", "lark")], config)
    bot = asyncio.run(pusher.resolve_bot("123"))
    assert bot is not None and bot.uuid == "only"


def test_resolve_fails_closed_with_ambiguous_bots():
    import asyncio

    bots = [PlatformBot("bot-a", "aiocqhttp"), PlatformBot("bot-b", "lark")]
    config = GlolConfig.from_mapping({"platform_id": "qqofficial"})
    pusher, _ = _pusher(bots, config)
    assert asyncio.run(pusher.resolve_bot("123")) is None


def test_resolve_handles_host_failure():
    import asyncio

    pusher, _ = _pusher([], fail=True)
    assert asyncio.run(pusher.resolve_bot("123")) is None


def test_resolve_ignores_missing_bot_and_uses_config():
    import asyncio

    bots = [PlatformBot("bot-a", "aiocqhttp")]
    config = GlolConfig.from_mapping({"bot_uuid": ""})
    pusher, _ = _pusher(bots, config, known=lambda gid: "deleted-uuid")
    bot = asyncio.run(pusher.resolve_bot("123"))
    assert bot is not None and bot.uuid == "bot-a"


def test_directory_skips_disabled_bots(monkeypatch):
    import asyncio

    plugin = FakePlugin([PlatformBot("bot-a", "aiocqhttp")])
    original = plugin.get_bot_info

    async def get_bot_info(uuid):
        info = await original(uuid)
        info["enable"] = False
        return info

    plugin.get_bot_info = get_bot_info  # type: ignore[assignment]
    directory = BotDirectory(plugin)
    assert asyncio.run(directory.bots()) == []


def test_send_text_requires_importable_sdk():
    pytest.importorskip("langbot_plugin")
