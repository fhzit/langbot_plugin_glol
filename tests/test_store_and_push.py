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


def test_store_migrates_legacy_seq_keys(tmp_path):
    """旧版本把 seq 拼进键（id:status:seq）：升级后必须迁移，不能又推一遍。"""
    path = tmp_path / "state.json"
    path.write_text(
        json.dumps({"version": 1, "pushed": {"abc:submitted:1795498520": 100.0}, "targets": {}}),
        encoding="utf-8",
    )
    store = StateStore(str(path))
    assert store.seen("abc", "submitted", 1795498520) is True
    assert store.seen("abc", "submitted") is True
    # 更高的版本号才算新变化
    assert store.seen("abc", "submitted", 1795498521) is False


def test_claim_is_exclusive_across_concurrent_deliveries(tmp_path):
    """站点超时重发同一条 webhook：两路并发时只有一方能发送（线上重复推送）。"""
    store = StateStore(str(tmp_path / "s.json"))
    assert store.claim("abc", "submitted", 1795498520) is True
    assert store.claim("abc", "submitted", 1795498520) is False
    # 发送失败回滚后可以重新抢
    store.release("abc", "submitted", 1795498520)
    assert store.claim("abc", "submitted", 1795498520) is True


def test_claim_and_seen_share_one_key(tmp_path):
    """webhook 带 seq、轮询不带 seq 必须互相看得见，否则会跨路径重复推送。"""
    store = StateStore(str(tmp_path / "s.json"))
    assert store.claim("abc", "submitted", 1795498520) is True
    assert store.seen("abc", "submitted") is True            # 轮询路径：该状态已推过
    assert store.claim("abc", "submitted") is False          # 轮询路径也不能再发
    store.save()

    reloaded = StateStore(str(tmp_path / "s.json"))
    assert reloaded.seen("abc", "submitted", 1795498520) is True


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


# ---------------------------------------------------------------------------
# get_bots() 的返回形状：Core 给字典，SDK 标注说给字符串
# ---------------------------------------------------------------------------


class DictBotsPlugin:
    """Core 的真实行为：get_bots() 返回机器人信息字典列表。"""

    def __init__(self, bots, fail=False):
        self._bots = bots
        self.fail = fail
        self.info_calls = []

    async def get_bots(self):
        if self.fail:
            raise RuntimeError("host down")
        return [{"uuid": b.uuid, "adapter": b.adapter, "enable": True} for b in self._bots]

    async def get_bot_info(self, uuid):
        self.info_calls.append(uuid)
        for bot in self._bots:
            if bot.uuid == uuid:
                return {"uuid": bot.uuid, "adapter": bot.adapter, "enable": True}
        return {}


def test_directory_accepts_bot_dicts_from_core():
    """Core 返回字典时也要能列出机器人（线上就是栽在这里）。"""
    import asyncio

    plugin = DictBotsPlugin([PlatformBot("bot-1", "qqofficial-omni"), PlatformBot("bot-2", "aiocqhttp")])
    directory = BotDirectory(plugin)
    assert asyncio.run(directory.bots()) == [
        PlatformBot("bot-1", "qqofficial-omni"),
        PlatformBot("bot-2", "aiocqhttp"),
    ]
    assert plugin.info_calls == [], "字典已经带了适配器名，不该再回查 get_bot_info"


def test_resolve_works_with_core_dict_bots():
    """字典形态下按适配器名仍能选中机器人。"""
    import asyncio

    plugin = DictBotsPlugin([PlatformBot("bot-1", "qqofficial-omni"), PlatformBot("bot-2", "aiocqhttp")])
    config = GlolConfig.from_mapping({"group_ids": "123456789", "platform_id": "aiocqhttp"})
    pusher = Pusher(plugin, config, None, directory=BotDirectory(plugin))
    bot = asyncio.run(pusher.resolve_bot("123456789"))
    assert bot is not None and bot.uuid == "bot-2"


def test_directory_dict_without_adapter_falls_back_to_info():
    """字典里没带适配器名时才回查一次。"""
    import asyncio

    class NoAdapter:
        async def get_bots(self):
            return [{"uuid": "bot-x"}]

        async def get_bot_info(self, uuid):
            return {"adapter": "aiocqhttp", "enable": True}

    assert asyncio.run(BotDirectory(NoAdapter()).bots()) == [PlatformBot("bot-x", "aiocqhttp")]


def test_directory_still_accepts_plain_uuid_strings():
    """SDK 标注声称的字符串形态继续可用，不能为了修字典把老路径弄坏。"""
    import asyncio

    plugin = FakePlugin([PlatformBot("bot-a", "aiocqhttp")])
    directory = BotDirectory(plugin)
    assert asyncio.run(directory.bots()) == [PlatformBot("bot-a", "aiocqhttp")]



def test_send_text_requires_importable_sdk():
    pytest.importorskip("langbot_plugin")


def test_resolve_prefers_remembered_over_configured_bot():
    """群实际由哪个机器人服务，就用哪个发回去。

    同一个实例同时接 QQ 官方与飞书时，配置里的 bot 只能钉住一个平台；
    如果「记住的」不优先，发到飞书群会拿 QQ 机器人去发，静默失败。
    """
    import asyncio

    bots = [
        PlatformBot("bot-qq", "qqofficial-omni"),
        PlatformBot("bot-lark", "lark-omni"),
    ]
    config = GlolConfig.from_mapping({"bot_uuid": "bot-qq"})
    pusher, _ = _pusher(bots, config, known=lambda gid: "bot-lark")
    bot = asyncio.run(pusher.resolve_bot("oc_79852451b0a49ac6a5f45fcec9505539"))
    assert bot is not None and bot.uuid == "bot-lark"


def test_resolve_configured_bot_still_wins_when_group_unknown():
    """没有任何记忆时，配置里钉死的机器人仍然是兜底。"""
    import asyncio

    bots = [PlatformBot("bot-qq", "qqofficial-omni")]
    config = GlolConfig.from_mapping({"bot_uuid": "bot-qq"})
    pusher, _ = _pusher(bots, config)
    bot = asyncio.run(pusher.resolve_bot("123"))
    assert bot is not None and bot.uuid == "bot-qq"
