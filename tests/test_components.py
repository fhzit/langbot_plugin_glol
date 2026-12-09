"""组件发现测试：用真实加载器解析 manifest，验证 YAML 与 attr 对得上。

读文件的测试抓不到 ``spec.execution`` 写错、``attr`` 拼错这类问题；这里让
:class:`ComponentDiscoveryEngine` 按运行时的方式加载组件，再断言命令确实注册了
子命令。
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("langbot_plugin")

from langbot_plugin.api.entities import events
from langbot_plugin.utils.discover.engine import ComponentDiscoveryEngine

ROOT = Path(__file__).resolve().parents[1]


class StubPlugin:
    """最小插件桩：命令组件只需要 ``services`` 与 ``gate``。"""

    def __init__(self, config=None):
        from lib.config import GlolConfig

        self.plugin_config = config or GlolConfig.from_mapping({"group_ids": "123456789"})
        self.store = SimpleNamespace(remember_target=lambda *a: False, save=lambda: None)
        self._text = "stub"

    async def services(self):
        from lib.service import StatsSnapshot

        snapshot = StatsSnapshot()
        service = SimpleNamespace(snapshot=self._snapshot)
        return self.plugin_config, SimpleNamespace(), service

    async def _snapshot(self):
        from lib.service import StatsSnapshot

        return StatsSnapshot()

    async def refresh_config(self):
        return self.plugin_config

    async def gate(self, session):
        return None

    async def push_group_ids(self):
        return list(self.plugin_config.group_ids)

    def pushed_count(self):
        return 0


def load_component(rel_path: str):
    """按运行时的方式解析一个组件 YAML 并返回组件实例。"""
    engine = ComponentDiscoveryEngine()
    cwd = os.getcwd()
    os.chdir(ROOT)
    try:
        manifest = engine.load_component_manifest(str(ROOT / rel_path))
        assert manifest is not None, f"{rel_path} 解析失败"
        cls = manifest.get_python_component_class()
    finally:
        os.chdir(cwd)
    return cls()


def test_command_manifests_load_and_register():
    for rel_path, expected in [
        ("components/commands/stats.yaml", ""),
        ("components/commands/feedback.yaml", ""),
        ("components/commands/status.yaml", ""),
    ]:
        component = load_component(rel_path)
        component.plugin = StubPlugin()
        asyncio.run(component.initialize())
        assert expected in component.registered_subcommands, rel_path


def test_event_listener_manifest_loads_and_registers_handler():
    component = load_component("components/event_listener/group_activity.yaml")
    component.plugin = StubPlugin()
    asyncio.run(component.initialize())
    assert events.GroupMessageReceived in component.registered_handlers
    assert component.registered_handlers[events.GroupMessageReceived]


def test_command_component_names():
    """命令词就是用户在群里输入的那几个字。"""
    import yaml

    expectation = {
        "components/commands/stats.yaml": "在线人数",
        "components/commands/feedback.yaml": "反馈列表",
        "components/commands/status.yaml": "桂林状态",
    }
    for rel_path, name in expectation.items():
        manifest = yaml.safe_load((ROOT / rel_path).read_text(encoding="utf-8"))
        assert manifest["metadata"]["name"] == name
        assert manifest["execution"]["python"]["path"] == Path(rel_path).stem + ".py"
        assert "spec" in manifest, "组件清单必须带 spec，发现引擎要求它存在"


def test_rescue_dispatches_player_name_and_minutes():
    """回归：`/捞人 螺蛳粉变态辣 20` 曾回「未知命令: 螺蛳粉变态辣」。

    LangBot 的 Command._execute 拿**首个参数**当子命令名查 registered_subcommands，
    只注册 "" 的命令一旦带参数就落到 CommandNotFoundError；必须注册 "*" 通配。
    这里用真实分发器跑一遍，处理器换成记录桩，避免真的去调联机服。
    """
    component = load_component("components/commands/rescue.yaml")
    component.plugin = StubPlugin()
    asyncio.run(component.initialize())
    assert "*" in component.registered_subcommands, "带参数的命令必须注册 * 通配"

    from langbot_plugin.api.entities.builtin.command.context import CommandReturn

    seen = []

    async def probe(self, context):
        seen.append(list(context.crt_params))
        yield CommandReturn(text="ok")

    component.registered_subcommands["*"].subcommand = probe

    class Ctx:
        def __init__(self, params):
            self.crt_params = list(params)
            self.crt_command = "捞人"

        def shift(self):
            self.crt_params = self.crt_params[1:]

    async def drive(params):
        ctx = Ctx(params)
        out = []
        async for ret in component._execute(ctx):
            out.append(ret)
        return out

    result = asyncio.run(drive(["螺蛳粉变态辣", "20"]))
    assert result and result[0].text == "ok", f"带参数没分发到处理器: {result}"
    assert seen and seen[0] == ["螺蛳粉变态辣", "20"], "通配分支不能 shift 掉昵称"

    empty = asyncio.run(drive([]))
    assert empty and empty[0].text == "ok", "不带参数时也应进同一个处理器（由它回用法）"
