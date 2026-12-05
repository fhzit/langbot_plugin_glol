"""主插件测试：配置热重载、白名单闸门、群→机器人记忆、轮询播种。

这些用例不需要宿主：``GlolPlugin`` 的宿主交互都收敛在 ``get_config`` /
``get_bots`` / ``send_message`` 三个方法上，桩掉即可。
"""

from __future__ import annotations

import asyncio
import pathlib

import pytest

pytest.importorskip("langbot_plugin")

from langbot_plugin.api.entities.builtin.provider.session import LauncherTypes, Session

import main as plugin_main
from lib.config import GlolConfig


class HostStub(plugin_main.GlolPlugin):
    """把宿主交互换成可控桩。"""

    def __init__(self, config=None, bots=None, data_dir=None):
        self._config = dict(config or {})
        self._bots = bots if bots is not None else ["bot-1"]
        self.sent = []
        if data_dir:
            self._data_dir = data_dir
        # 不调 super().__init__ 之外的部分：直接复用真实构造逻辑
        super().__init__()

    def get_config(self):
        return dict(self._config)

    async def get_bots(self):
        return list(self._bots)

    async def get_bot_info(self, uuid):
        return {"adapter": "aiocqhttp", "enable": True}

    async def send_message(self, *, bot_uuid, target_type, target_id, message_chain):
        self.sent.append((bot_uuid, target_type, target_id))


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    """把插件数据目录指到临时目录，避免污染仓库。"""
    monkeypatch.setattr(plugin_main, "data_dir", lambda: str(tmp_path))
    return tmp_path


def group_session(group_id="123456789", bot_uuid="bot-1"):
    return Session(launcher_type=LauncherTypes.GROUP, launcher_id=group_id, bot_uuid=bot_uuid)


def test_initialize_refreshes_config_and_warns(data_dir):
    plugin = HostStub({"group_ids": "123456789", "feedback_poll_seconds": 0})
    asyncio.run(plugin.initialize())
    assert plugin.plugin_config.group_ids == ["123456789"]
    assert plugin.client is not None
    # 不再自己起裸后台任务：轮询由 Core 的定时任务驱动，
    # 裸 asyncio.create_task 在专属 Worker 里拿不到 Host API 授权。
    assert not hasattr(plugin, "_poll_task")


def test_schedule_handler_is_registered():
    """轮询入口必须以 schedule_handler 形式暴露，Core 才会调度它。"""
    from main import GlolPlugin

    assert "poll_feedback" in GlolPlugin.schedule_handler_keys()
    handler = GlolPlugin.get_schedule_handler(GlolPlugin, "poll_feedback")
    assert handler is not None and callable(handler)


def test_initialize_with_empty_config_does_not_wipe_settings(data_dir):
    """专属 Worker 的 initialize() 读不到配置时，不能把已填配置冲成默认值。"""
    plugin = HostStub({"group_ids": "123456789"})
    asyncio.run(plugin.refresh_config())
    assert plugin.plugin_config.group_ids == ["123456789"]

    # 模拟 SDK bug：下一次调用拿到空配置
    plugin._config = {}
    asyncio.run(plugin.refresh_config())
    assert plugin.plugin_config.group_ids == ["123456789"], "空配置不得覆盖已有快照"


def test_refresh_config_rebuilds_only_on_change(data_dir):
    plugin = HostStub({"group_ids": "123456789"})
    asyncio.run(plugin.refresh_config())
    first_client = plugin.client
    asyncio.run(plugin.refresh_config())
    assert plugin.client is first_client

    plugin._config = {"group_ids": "987654321"}
    asyncio.run(plugin.refresh_config())
    assert plugin.client is not first_client
    assert plugin.plugin_config.group_ids == ["987654321"]


def test_gate_refuses_unknown_group(data_dir):
    plugin = HostStub({"group_ids": "123456789"})
    asyncio.run(plugin.refresh_config())
    reason = asyncio.run(plugin.gate(group_session("999999999")))
    assert reason is not None and "本群未授权" in reason


def test_gate_remembers_bot_for_group(data_dir):
    plugin = HostStub({"group_ids": "123456789"})
    asyncio.run(plugin.refresh_config())
    assert asyncio.run(plugin.gate(group_session("123456789", bot_uuid="bot-xyz"))) is None
    assert plugin.store.bot_for("123456789") == "bot-xyz"
    assert pathlib.Path(data_dir / "state.json").exists()


def test_gate_private_defaults_to_refuse(data_dir):
    plugin = HostStub({"group_ids": "123456789"})
    asyncio.run(plugin.refresh_config())
    session = Session(launcher_type=LauncherTypes.PERSON, launcher_id="10001")
    reason = asyncio.run(plugin.gate(session))
    assert reason is not None and "请在群聊中使用" in reason


def test_gate_private_allowed_when_configured(data_dir):
    plugin = HostStub({"group_ids": "123456789", "allow_private": "true"})
    asyncio.run(plugin.refresh_config())
    session = Session(launcher_type=LauncherTypes.PERSON, launcher_id="10001")
    assert asyncio.run(plugin.gate(session)) is None


def test_pusher_sends_to_whitelisted_groups(data_dir):
    plugin = HostStub(
        {"group_ids": "123456789,987654321", "bridge_token": "t", "platform_id": "aiocqhttp"},
        bots=["bot-1"],
    )
    asyncio.run(plugin.refresh_config())

    class Client:
        async def pending_feedback(self):
            from lib.client import FeedbackItem

            return [
                FeedbackItem(
                    id="f1", kind="其他", title="标题", body="正文",
                    status="submitted", submitted_at=1000, nickname="玩家",
                )
            ]

    plugin.pusher.client = Client()
    outcome = asyncio.run(plugin.pusher.run_once())
    assert outcome.pushed == 1
    assert {item[2] for item in plugin.sent} == {"123456789", "987654321"}
    assert all(item[0] == "bot-1" for item in plugin.sent)


def test_pusher_reports_when_no_bot_matches(data_dir):
    plugin = HostStub({"group_ids": "123456789", "bridge_token": "t"}, bots=[])
    asyncio.run(plugin.refresh_config())

    class Client:
        async def pending_feedback(self):
            from lib.client import FeedbackItem

            return [
                FeedbackItem(
                    id="f1", kind="其他", title="标题", body="正文",
                    status="submitted", submitted_at=1000, nickname="玩家",
                )
            ]

    plugin.pusher.client = Client()
    outcome = asyncio.run(plugin.pusher.run_once())
    assert outcome.pushed == 0
    assert outcome.failed == 1
    assert any("机器人" in error for error in outcome.errors)


def test_seed_marks_history_without_sending(data_dir):
    plugin = HostStub({"group_ids": "123456789", "bridge_token": "t"})
    asyncio.run(plugin.refresh_config())

    class Client:
        async def pending_feedback(self):
            from lib.client import FeedbackItem

            return [
                FeedbackItem(id=f"f{i}", kind="其他", title="t", body="b", status="submitted")
                for i in range(3)
            ]

    plugin.pusher.client = Client()
    outcome = asyncio.run(plugin.pusher.run_once(seed_only=True))
    assert outcome.skipped == 3
    assert plugin.sent == []
    assert len(plugin.store) == 3


def test_config_snapshot_survives_empty_background_config(data_dir):
    """后台任务读到空配置时，沿用最后一次快照，而不是退回全是默认值。"""
    plugin = HostStub({"group_ids": "123456789", "message_prefix": "自定前缀"})
    asyncio.run(plugin.refresh_config())
    plugin._config = {}  # 模拟后台任务的 get_config()
    config = asyncio.run(plugin.refresh_config())
    assert config.message_prefix == "自定前缀"
    assert config.group_ids == ["123456789"]
