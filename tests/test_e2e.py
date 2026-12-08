"""端到端：命令组件对真实数据源渲染出可读文案，白名单外直接拒绝。

站点接口用一个后台线程里的标准库 HTTP 服务模拟：命令执行在独立的
``asyncio.run`` 里跑，如果用 aiohttp 的 web 服务，事件循环一结束服务就没了，
测试会全部退化成超时而不是真的验证渲染。
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

pytest.importorskip("langbot_plugin")

from langbot_plugin.api.entities.builtin.provider.session import LauncherTypes, Session
from langbot_plugin.utils.discover.engine import ComponentDiscoveryEngine

import main as plugin_main
from lib.config import GlolConfig

ROOT = Path(__file__).resolve().parents[1]


class _Handler(BaseHTTPRequestHandler):
    """按路径返回预置 JSON；``/api/admin/*`` 校验 Cookie，``/api/bridge/*`` 校验 Bearer。"""

    def log_message(self, *args):  # noqa: D102 - 静音访问日志
        return

    def _json(self, payload, status=200, cookie=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if cookie:
            self.send_header("Set-Cookie", f"{cookie}; Path=/")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - http.server 接口
        path = urlparse(self.path).path
        authorized = "glol_session=session-value" in (self.headers.get("Cookie") or "")
        if path == "/api/live":
            return self._json({"online": 13, "mp": 5})
        if path in ("/api/admin/stats", "/api/admin/overview"):
            if not authorized:
                return self._json({"error": "unauthorized"}, status=401)
            if path.endswith("/stats"):
                return self._json({"total": 1024, "new_24h": 6, "pending": 3})
            return self._json({"visitors": {"current": 128}})
        if path == "/api/bridge/pending":
            if self.headers.get("Authorization") != "Bearer t0ken":
                return self._json({"error": "unauthorized"}, status=401)
            return self._json(
                [
                    {
                        "id": "2ca8d7dc-d24c-4f19-9ea5-2b3f0b1a8c77",
                        "kind": "其他",
                        "title": "游戏没声音感觉有点单调",
                        "status": "submitted",
                        "submitted_at": 1795498520,
                        "submitter_nickname": "申",
                    }
                ]
            )
        if path == "/api/feedback/2ca8d7dc-d24c-4f19-9ea5-2b3f0b1a8c77":
            if self.headers.get("Authorization") != "Bearer t0ken":
                return self._json({"error": "unauthorized"}, status=401)
            return self._json(
                {
                    "id": "2ca8d7dc-d24c-4f19-9ea5-2b3f0b1a8c77",
                    "kind": "游戏 bug",
                    "title": "游戏没声音感觉有点单调",
                    "body": "关掉音乐后完全没声音",
                    "status": "need_info",
                    "submitted_at": 1795498520,
                    "updated_at": 1795498600,
                    "lat": 25.282548,
                    "lon": 110.279689,
                    "multica_issue": "01a2118e-f2cf-7d5c-8c60-3952dbd7aa46",
                    "nickname": "申",
                    "submitter_uid": "625545c2",
                    "has_view_shot": True,
                    "photos": [{"n": 1, "mime": "image/jpeg", "bytes": 100}],
                    "events": [
                        {"status": "need_info", "message": "麻烦补一张图", "created_at": 1795498600}
                    ],
                    "messages": [
                        {
                            "author_kind": "agent",
                            "author_name": "协调人",
                            "body": "麻烦补一张图",
                            "created_at": 1795498600,
                        }
                    ],
                    "view": {"mode": "walk", "x": 1, "z": 2, "yaw": 90},
                }
            )
        return self._json({"error": "not found"}, status=404)

    def do_POST(self):  # noqa: N802 - http.server 接口
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        if path == "/api/auth/login":
            return self._json({"ok": True}, cookie="glol_session=session-value/addquote")
        return self._json({"error": "not found"}, status=404)


class StubPlugin:
    """把真实的服务层接到本地站点上。"""

    def __init__(self, base_url, group_ids="123456789", **extra):
        mapping = {
            "base_url": base_url,
            "group_ids": group_ids,
            "bridge_token": "t0ken",
            "admin_email": "admin@example.com",
            "admin_password": "secret",
            "message_prefix": "网上桂林",
            "cache_seconds": 0,
        }
        mapping.update(extra)
        self.plugin_config = GlolConfig.from_mapping(mapping)
        self._client = plugin_main.GlolClient(self.plugin_config, None)
        self._stats = plugin_main.StatsService(self._client, self.plugin_config, None)
        self.store = SimpleNamespace(remember_target=lambda *a: False, save=lambda: None)

    async def services(self):
        return self.plugin_config, self._client, self._stats

    async def refresh_config(self):
        return self.plugin_config

    async def gate(self, session):
        return await plugin_main.GlolPlugin.gate(self, session)

    async def push_group_ids(self):
        return list(self.plugin_config.group_ids)

    def pushed_count(self):
        return 0

    is_group = staticmethod(plugin_main.GlolPlugin.is_group)
    group_id = staticmethod(plugin_main.GlolPlugin.group_id)


def group_session(group_id="123456789"):
    return Session(launcher_type=LauncherTypes.GROUP, launcher_id=group_id, bot_uuid="bot-1")


def person_session():
    return Session(launcher_type=LauncherTypes.PERSON, launcher_id="10001", bot_uuid="bot-1")


def load_command(rel_path: str):
    engine = ComponentDiscoveryEngine()
    cwd = os.getcwd()
    os.chdir(ROOT)
    try:
        manifest = engine.load_component_manifest(str(ROOT / rel_path))
        cls = manifest.get_python_component_class()
    finally:
        os.chdir(cwd)
    return cls()


class CommandContext:
    """最小 ExecuteContext 替身：只实现 SDK 的 ``_execute`` 真正用到的部分。"""

    def __init__(self, session, crt_params=None):
        self.session = session
        self.crt_params = list(crt_params or [])
        self.crt_command = ""
        self.params = []
        self.command_text = ""

    def shift(self):
        """与 ``ExecuteContext.shift`` 同语义：游标吃掉当前参数。"""
        self.crt_command = self.crt_params[0] if self.crt_params else ""
        self.crt_params = self.crt_params[1:] if self.crt_params else []
        return self


def run_command(rel_path: str, stub, session, crt_params=None):
    component = load_command(rel_path)
    component.plugin = stub
    asyncio.run(component.initialize())
    context = CommandContext(session, crt_params)

    async def scenario():
        # 走 SDK 的 _execute：这样 "*" 兜底是否真被命中由运行时自己的逻辑决定，
        # 而不是测试替它选子命令。
        return [item async for item in component._execute(context)]

    return asyncio.run(scenario())


@pytest.fixture(scope="module")
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()


def test_stats_command_renders_all_numbers(site):
    stub = StubPlugin(site)
    text = run_command("components/commands/stats.yaml", stub, group_session())[0].text
    assert "**网上桂林 · 实时数据**" in text
    assert "- **联机在线**：5 人" in text
    assert "- **全站在线**：13 人" in text
    assert "- **今日访客**：128 人" in text
    assert "- **用户总数**：1024 人" in text
    assert "24 小时新增 6 人" in text
    assert "待处理反馈 3 条" in text


def test_stats_command_refuses_other_group(site):
    stub = StubPlugin(site)
    text = run_command("components/commands/stats.yaml", stub, group_session("999999999"))[0].text
    assert "本群未授权" in text


def test_stats_command_refuses_private_by_default(site):
    stub = StubPlugin(site)
    text = run_command("components/commands/stats.yaml", stub, person_session())[0].text
    assert "请在群聊中使用" in text


def test_stats_command_allows_private_when_configured(site):
    stub = StubPlugin(site, allow_private="true")
    text = run_command("components/commands/stats.yaml", stub, person_session())[0].text
    assert "**网上桂林 · 实时数据**" in text


def test_stats_degrades_without_admin_account(site):
    stub = StubPlugin(site, admin_email="", admin_password="")
    text = run_command("components/commands/stats.yaml", stub, group_session())[0].text
    assert "- **联机在线**：5 人" in text
    assert "- **今日访客**：— 人" in text
    assert "需要管理员账号" in text


def test_feedback_command_renders_table(site):
    stub = StubPlugin(site)
    text = run_command("components/commands/feedback.yaml", stub, group_session())[0].text
    assert "**待处理反馈**" in text
    assert "| 编号 | 标题 | 类型 | 状态 | 提交人 | 用户 ID | 时间 |" in text
    assert "从新到旧" in text
    assert "游戏没声音感觉有点单调" in text
    assert "已收到，正在确认细节" in text
    # 编号列只显示前 8 位，并提示可以用它查详情
    assert "| 2ca8d7dc " in text
    assert "/反馈列表 <编号>" in text


def test_feedback_detail_command_by_short_id(site):
    stub = StubPlugin(site)
    text = run_command(
        "components/commands/feedback.yaml", stub, group_session(), crt_params=["2ca8d7dc"]
    )[0].text
    assert "**反馈详情**" in text
    assert "| 编号 | 2ca8d7dc-d24c-4f19-9ea5-2b3f0b1a8c77 |" in text
    assert "游戏 bug" in text
    assert "需要补充信息" in text
    assert "625545c2" in text
    assert "关掉音乐后完全没声音" in text
    assert "麻烦补一张图" in text
    # 视角深链用配置里的站点地址（这里是本地桩），只断言形态
    assert "?view=" in text


def test_feedback_detail_command_by_full_uuid(site):
    stub = StubPlugin(site)
    text = run_command(
        "components/commands/feedback.yaml",
        stub,
        group_session(),
        crt_params=["2ca8d7dc-d24c-4f19-9ea5-2b3f0b1a8c77"],
    )[0].text
    assert "**反馈详情**" in text
    assert "| 编号 | 2ca8d7dc-d24c-4f19-9ea5-2b3f0b1a8c77 |" in text


def test_feedback_detail_command_reports_missing_id(site):
    stub = StubPlugin(site)
    text = run_command(
        "components/commands/feedback.yaml", stub, group_session(), crt_params=["*-"]
    )[0].text
    # 前缀命中不了、也不是完整 UUID → 当成编号直接查，站点 404 → 可读提示
    assert "读取反馈详情失败" in text


def test_feedback_detail_command_reports_unknown_id(site):
    stub = StubPlugin(site)
    text = run_command(
        "components/commands/feedback.yaml",
        stub,
        group_session(),
        crt_params=["ffffffff-1111-2222-3333-444444444444"],
    )[0].text
    assert "读取反馈详情失败" in text
    assert "没有这个编号的反馈" in text


def test_feedback_command_without_token_explains(site):
    stub = StubPlugin(site, bridge_token="")
    text = run_command("components/commands/feedback.yaml", stub, group_session())[0].text
    assert "反馈队列未启用" in text


def test_feedback_command_reports_http_error(site):
    stub = StubPlugin(site, bridge_token="wrong")
    text = run_command("components/commands/feedback.yaml", stub, group_session())[0].text
    assert "读取反馈队列失败" in text


def test_status_command_reports_configuration(site):
    stub = StubPlugin(site)
    text = run_command("components/commands/status.yaml", stub, group_session())[0].text
    assert "**网上桂林插件状态**" in text
    assert "**公开接口**：正常" in text
    assert "**推送目标**：1 个会话" in text
