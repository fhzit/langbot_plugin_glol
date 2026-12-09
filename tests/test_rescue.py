"""捞人：分钟解析、错误码映射、渲染、运营群闸门。"""

import asyncio
import sys

sys.path.insert(0, "/opt/data/workspace/langbot_plugin_glol")

from lib.config import GlolConfig
from lib.format import (
    format_rescue_error,
    format_rescue_home,
    format_rescue_request,
    format_rescue_result,
)
from lib.rescue import MAX_MINUTES, MIN_MINUTES, PendingRequest, RescueError, parse_minutes


# ---------------------------------------------------------------- 分钟解析
def test_parse_accepts_range():
    for n in (1, 5, 15, 30):
        assert parse_minutes(str(n)) == n


def test_parse_rejects_out_of_range():
    for bad in ("0", "31", "-1", "999"):
        try:
            parse_minutes(bad)
        except RescueError as exc:
            assert exc.code == "bad_minutes"
        else:
            raise AssertionError(f"应当拒绝 {bad}")


def test_parse_rejects_non_integer():
    """5.5 不能悄悄四舍五入成 6 —— 和用户打出来的数字对不上。"""
    for bad in ("5.5", "abc", "", "  ", "5m", None):
        try:
            parse_minutes(bad)
        except RescueError as exc:
            assert exc.code == "bad_minutes"
        else:
            raise AssertionError(f"应当拒绝 {bad!r}")


def test_bounds_match_server():
    """客户端与服务端的范围必须一致。"""
    from lib import rescue as mod

    assert MIN_MINUTES == 1
    assert MAX_MINUTES == 30


# ---------------------------------------------------------------- 错误渲染
def test_error_text_known_codes():
    assert "不在线" in format_rescue_error("not_online")
    assert "没有位置记录" in format_rescue_error("no_history")
    assert "令牌" in format_rescue_error("no_token")
    assert "超时" in format_rescue_error("expired")
    for code in ("not_online", "no_history", "expired", "not_found", "forbidden", "network"):
        text = format_rescue_error(code)
        assert "{" not in text, f"{code} 模板没填完: {text}"


def test_error_bad_minutes_shows_range():
    text = format_rescue_error("bad_minutes")
    assert "1" in text and "30" in text


def test_error_ambiguous_lists_candidates():
    text = format_rescue_error("ambiguous", candidates=["Waffing", "waffing2"])
    assert "Waffing" in text and "waffing2" in text
    assert "多个" in text


def test_error_unknown_code_falls_back():
    text = format_rescue_error("something_weird", "细节")
    assert "something_weird" in text


# ---------------------------------------------------------------- 结果渲染
def test_render_success():
    text = format_rescue_result("Waffing", 5, 5.0, moved={"x": -4, "y": 1, "z": 0}, by="群管A")
    assert "成功" in text
    assert "Waffing" in text
    assert "5 分钟前" in text
    assert "群管A" in text
    assert "-4, 0" in text


def test_render_notes_short_history():
    """实际回溯明显小于申请值时要说清楚。"""
    text = format_rescue_result("W", 20, 3.2, moved={"x": 0, "z": 0}, by="A")
    assert "实际回溯" in text
    assert "3.2" in text


def test_render_omits_effective_when_close():
    text = format_rescue_result("W", 5, 5.2, moved={"x": 0, "z": 0}, by="A")
    assert "实际回溯" not in text


def test_render_request_card():
    req = PendingRequest(
        id="rs_1",
        player_name="Waffing",
        minutes=5,
        effective_minutes=5.0,
        target={"x": -12, "y": 1, "z": 4},
        current={"x": -4, "y": 1, "z": 0},
        requested_at=0,
    )
    text = format_rescue_request(req)
    assert "申请" in text
    assert "Waffing" in text
    assert "-12, 4" in text
    assert "-4, 0" in text


# ---------------------------------------------------------------- 配置闸门
def test_ops_groups_parsed():
    cfg = GlolConfig.from_mapping({"ops_group_ids": "111, 222\n333"})
    assert cfg.ops_group_ids == ["111", "222", "333"]


def test_ops_groups_empty_by_default():
    cfg = GlolConfig.from_mapping({})
    assert cfg.ops_group_ids == []


def test_rt_ready_requires_token():
    assert GlolConfig.from_mapping({}).rt_ready is False
    assert GlolConfig.from_mapping({"rt_admin_token": "x"}).rt_ready is True


def test_ops_gate_denies_when_unconfigured():
    """没配运营群时必须拒绝（捞人能改玩家位置，不能默认放开）。"""
    from main import GlolPlugin

    plugin = GlolPlugin()
    plugin.plugin_config = GlolConfig.from_mapping({})
    plugin._config_loaded = True
    plugin._signature = plugin.plugin_config.signature()

    class Sess:
        launcher_type = "group"
        launcher_id = "123"

    denied = asyncio.run(plugin.ops_gate(Sess()))
    assert denied and "未启用" in denied


def test_ops_gate_denies_other_group():
    from main import GlolPlugin

    plugin = GlolPlugin()
    plugin.plugin_config = GlolConfig.from_mapping({"ops_group_ids": "999"})
    plugin._config_loaded = True
    plugin._signature = plugin.plugin_config.signature()
    plugin.get_config = lambda: {"ops_group_ids": "999"}  # type: ignore[assignment]

    class Sess:
        launcher_type = "group"
        launcher_id = "123"

    denied = asyncio.run(plugin.ops_gate(Sess()))
    assert denied and "不是运营管理群" in denied


def test_ops_gate_allows_ops_group():
    from main import GlolPlugin

    plugin = GlolPlugin()
    cfg = GlolConfig.from_mapping({"ops_group_ids": "123"})
    plugin.plugin_config = cfg
    plugin._config_loaded = True
    plugin._signature = cfg.signature()
    plugin.get_config = lambda: {"ops_group_ids": "123"}  # type: ignore[assignment]

    class Sess:
        launcher_type = "group"
        launcher_id = "123"

    assert asyncio.run(plugin.ops_gate(Sess())) is None


def test_operator_name_prefers_nickname():
    from main import GlolPlugin

    class Sess:
        sender_name = "群管A"
        sender_id = "12345"

    assert GlolPlugin.operator_name(Sess()) == "群管A"


def test_operator_name_falls_back_to_id():
    from main import GlolPlugin

    class Sess:
        sender_id = "12345"

    assert GlolPlugin.operator_name(Sess()) == "12345"


# ---------------------------------------------------------------- 目标解析（UID / 回家）
def test_parse_identifier_uid():
    from lib.rescue import parse_identifier

    name, uid = parse_identifier("104383")
    assert uid == "104383" and name == "104383"


def test_parse_identifier_name_with_spaces():
    from lib.rescue import parse_identifier

    name, uid = parse_identifier("  螺蛳粉 变态辣  ")
    assert uid is None
    assert name == "螺蛳粉 变态辣"


def test_parse_identifier_empty():
    from lib.rescue import parse_identifier

    assert parse_identifier("") == ("", None)
    assert parse_identifier(None) == ("", None)


def test_home_words():
    from lib.rescue import HOME_WORDS

    for word in ("回家", "home", "回城"):
        assert word in HOME_WORDS
    assert "20" not in HOME_WORDS


def test_format_home_mentions_square():
    text = format_rescue_home("螺蛳粉变态辣", moved={"x": -844, "z": 208}, by="群管A")
    assert "中心广场" in text
    assert "螺蛳粉变态辣" in text
    assert "分钟前" not in text, "回家不该再写回退几分钟"
