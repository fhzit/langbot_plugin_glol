"""南宁在线人数：载荷解析、渲染与降级。

真实接口返回 ``{"maxPlayers":3000,"online":99,"solo":79}``，字段口径要与
``guilinol-ops`` 的 competitor-research.mjs 对齐：total = online + solo。
"""

import sys

sys.path.insert(0, "/opt/data/workspace/langbot_plugin_glol")

from lib.competitor import (
    DEFAULT_ENDPOINT,
    CompetitorError,
    NanningClient,
    NanningPopulation,
    parse_payload,
)
from lib.format import format_competitor


def test_parse_real_payload():
    """线上真实载荷要能解析成三个数。"""
    p = parse_payload({"maxPlayers": 3000, "online": 99, "solo": 79})
    assert (p.online, p.solo, p.total) == (99, 79, 178)
    assert p.max_players == 3000


def test_total_is_online_plus_solo():
    """total 由自己相加得出，上游不直接给。"""
    p = parse_payload({"online": 73, "solo": 95})
    assert p.total == 168


def test_solo_defaults_to_zero():
    """老版本接口没有 solo 字段时按 0 处理，不整条报错。"""
    p = parse_payload({"online": 12})
    assert (p.online, p.solo, p.total) == (12, 0, 12)


def test_max_players_optional():
    """maxPlayers 缺失不算错误（只影响上座率显示）。"""
    p = parse_payload({"online": 5, "solo": 1})
    assert p.max_players is None
    assert p.fill_ratio is None


def test_fill_ratio():
    p = parse_payload({"online": 150, "solo": 0, "maxPlayers": 300})
    assert p.fill_ratio == 0.5


def test_fill_ratio_clamped():
    """在线数超过容量（上游改小容量）时上座率封顶 100%，不显示 133%。"""
    p = parse_payload({"online": 400, "solo": 0, "maxPlayers": 300})
    assert p.fill_ratio == 1.0


def test_online_required():
    """缺 online 是无效载荷。"""
    for bad in ({}, {"solo": 5}, {"online": None}, {"online": "abc"}):
        try:
            parse_payload(bad)
        except CompetitorError as exc:
            assert exc.code == "bad_payload"
        else:
            raise AssertionError(f"应当拒绝: {bad}")


def test_negative_and_bool_rejected():
    """负数与布尔值不是合法计数。"""
    for bad in ({"online": -1}, {"online": True}, {"online": 5, "solo": -3}):
        try:
            parse_payload(bad)
        except CompetitorError as exc:
            assert exc.code == "bad_payload"
        else:
            raise AssertionError(f"应当拒绝: {bad}")


def test_non_object_payload_rejected():
    for bad in ([], "x", 5, None):
        try:
            parse_payload(bad)
        except CompetitorError as exc:
            assert exc.code == "bad_payload"
        else:
            raise AssertionError(f"应当拒绝: {bad}")


def test_render_full():
    p = NanningPopulation(online=99, solo=79, total=178, max_players=3000)
    text = format_competitor(p)
    assert "南宁 Online" in text
    assert "99" in text and "79" in text and "178" in text
    # 需求明确：容量数字不展示，只用来算上座率。
    assert "3000" not in text
    assert "上座 3%" in text


def test_render_hides_fill_ratio_when_capacity_unknown():
    p = NanningPopulation(online=10, solo=2, total=12, max_players=None)
    text = format_competitor(p)
    assert "上座" not in text
    assert "12" in text


def test_render_failure_degrades():
    text = format_competitor(None, error="timeout")
    assert "暂时取不到数据" in text
    assert "timeout" in text


def test_default_endpoint():
    assert NanningClient().endpoint == DEFAULT_ENDPOINT
    assert DEFAULT_ENDPOINT == "https://nanningol.com/v1/population"


def test_custom_endpoint_respected():
    """配置里改地址要生效（对方换域名时不用发版）。"""
    client = NanningClient(endpoint="https://example.com/x")
    assert client.endpoint == "https://example.com/x"


def test_blank_endpoint_falls_back():
    assert NanningClient(endpoint="   ").endpoint == DEFAULT_ENDPOINT


# --- 柳州 Online -------------------------------------------------------------

from lib.competitor import (
    LIUZHOU_ENDPOINT,
    LIUZHOU_SITE_NAME,
    LiuzhouClient,
    LiuzhouPopulation,
    parse_liuzhou_payload,
)
from lib.format import format_population_comparison
from lib.client import LiveStats

# 线上真实载荷（2026-12-06 实测）。
LIUZHOU_REAL = {
    "ok": True,
    "buildVersion": "v20261206-8c7dfc4c",
    "uptime": 55493.51,
    "onlineCount": 31,
    "aoiCells": 11,
    "db": {"users": 2960, "activeSessions": 4193, "saves": 2960, "adminUsers": 1},
    "moderation": {"tmsEnabled": True, "region": "ap-guangzhou", "worldChatLocked": False},
}


def test_liuzhou_parse_real_payload():
    """线上真实载荷：在线数与注册用户数都要取到。"""
    p = parse_liuzhou_payload(LIUZHOU_REAL)
    assert p.online == 31
    assert p.users == 2960
    assert p.build_version == "v20261206-8c7dfc4c"


def test_liuzhou_users_optional():
    """缺 db.users 时不算失败，只是不展示。"""
    p = parse_liuzhou_payload({"ok": True, "onlineCount": 7})
    assert p.online == 7
    assert p.users is None


def test_liuzhou_users_nested_not_object():
    """db 不是对象时安全跳过，不抛 TypeError。"""
    p = parse_liuzhou_payload({"onlineCount": 7, "db": "oops"})
    assert p.users is None


def test_liuzhou_requires_online_count():
    for bad in ({}, {"ok": True}, {"onlineCount": None}, {"onlineCount": "abc"}, {"onlineCount": -1}):
        try:
            parse_liuzhou_payload(bad)
        except CompetitorError as exc:
            assert exc.code == "bad_payload", bad
        else:
            raise AssertionError(f"应当拒绝: {bad}")


def test_liuzhou_unhealthy_rejected():
    """对方自报 ok=false 时，带的数字不可信。"""
    try:
        parse_liuzhou_payload({"ok": False, "onlineCount": 31})
    except CompetitorError as exc:
        assert exc.code == "not_ok"
    else:
        raise AssertionError("ok=false 应当判失败")


def test_liuzhou_default_endpoint():
    assert LiuzhouClient().endpoint == LIUZHOU_ENDPOINT
    assert LIUZHOU_ENDPOINT == "https://liuzhou545000.com/api/health"


def test_liuzhou_custom_and_blank_endpoint():
    assert LiuzhouClient(endpoint="https://example.com/h").endpoint == "https://example.com/h"
    assert LiuzhouClient(endpoint="  ").endpoint == LIUZHOU_ENDPOINT


# --- 对比渲染 ---------------------------------------------------------------


def _pair():
    nanning = NanningPopulation(online=23, solo=16, total=39, max_players=3000)
    liuzhou = LiuzhouPopulation(online=31, users=2960)
    return nanning, liuzhou


def test_comparison_shows_both_sites():
    nanning, liuzhou = _pair()
    text = format_population_comparison(nanning, liuzhou)
    assert "南宁 Online" in text and "柳州 Online" in text
    assert "23" in text and "16" in text and "39" in text
    assert "31" in text and "2960" in text


def test_comparison_nanning_above_liuzhou():
    """南宁在上、柳州在下。"""
    nanning, liuzhou = _pair()
    text = format_population_comparison(nanning, liuzhou)
    assert text.index("南宁 Online") < text.index("柳州 Online")


def test_liuzhou_has_no_solo_mode():
    """柳州不分联机/单机，那一段不能出现「单机模式」。"""
    nanning, liuzhou = _pair()
    text = format_population_comparison(nanning, liuzhou)
    liuzhou_part = text[text.index("柳州 Online"):]
    assert "单机" not in liuzhou_part
    assert "合计" not in liuzhou_part


def test_comparison_degrades_independently():
    """一边挂了只影响它自己那一段。"""
    _nanning, liuzhou = _pair()
    text = format_population_comparison(None, liuzhou, nanning_error="timeout")
    assert "暂时取不到数据" in text and "timeout" in text
    assert "31" in text  # 柳州照常显示

    nanning, _liuzhou = _pair()
    text = format_population_comparison(nanning, None, liuzhou_error="http_502")
    assert "http_502" in text
    assert "23" in text  # 南宁照常显示


def test_comparison_both_down():
    text = format_population_comparison(None, None, "timeout", "network")
    assert text.count("暂时取不到数据") == 2
    assert LIUZHOU_SITE_NAME in text


# --- 网上桂林一段 -------------------------------------------------------------


def test_comparison_includes_glol():
    """自家一行要在两张友商之上。"""
    nanning, liuzhou = _pair()
    text = format_population_comparison(nanning, liuzhou, glol=LiveStats(online=57, mp=12))
    assert "网上桂林" in text
    assert text.index("网上桂林") < text.index("南宁 Online")
    assert "57" in text and "12" in text


def test_glol_block_labels_are_site_wording():
    """自家「在线」与「联机服」两项，且不假冒南宁的联机/单机拆分。"""
    text = format_population_comparison(glol=LiveStats(online=57, mp=12))
    glol_part = text[text.index("网上桂林"):text.index("南宁 Online")]
    assert "**在线**：57 人" in glol_part
    assert "**联机服**：12 人" in glol_part
    assert "单机" not in glol_part
    assert "合计" not in glol_part


def test_glol_partial_none_values_are_skipped():
    """只有一个数时不要打印「None 人」。"""
    text = format_population_comparison(glol=LiveStats(online=57, mp=None))
    glol_part = text[text.index("网上桂林"):text.index("南宁 Online")]
    assert "联机服" not in glol_part
    assert "None" not in text


def test_glol_all_none_reports_no_data():
    text = format_population_comparison(glol=LiveStats(online=None, mp=None))
    glol_part = text[text.index("网上桂林"):text.index("南宁 Online")]
    assert "暂无数据" in glol_part


def test_glol_down_does_not_break_others():
    """自家接口挂掉时，两张友商照常显示。"""
    nanning, liuzhou = _pair()
    text = format_population_comparison(nanning, liuzhou, glol=None, glol_error="timeout")
    assert "timeout" in text
    assert "23" in text and "31" in text


def test_all_three_down():
    text = format_population_comparison(None, None, "timeout", "network", None, "http_500")
    assert text.count("暂时取不到数据") == 3


def test_glol_omitted_when_never_requested():
    """老调用方不传也没错误码时，不印「取不到数据」。"""
    nanning, liuzhou = _pair()
    text = format_population_comparison(nanning, liuzhou)
    assert "网上桂林" not in text
    assert text.count("暂时取不到数据") == 0
