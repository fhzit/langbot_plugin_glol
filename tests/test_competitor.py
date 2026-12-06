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
