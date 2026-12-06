"""配置解析测试：manifest 字段名与 dataclass 字段一一对应，畸形取值回落默认值。"""

from __future__ import annotations

import pathlib

import yaml

from lib.config import (
    DEFAULT_BASE_URL,
    DEFAULT_POLL_SECONDS,
    MIN_POLL_SECONDS,
    GlolConfig,
    dropped_group_values,
    normalize_group_ids,
    normalize_statuses,
)

ROOT = pathlib.Path(__file__).resolve().parents[1]
MANIFEST = yaml.safe_load((ROOT / "manifest.yaml").read_text(encoding="utf-8"))

# 只在本插件代码里读取、无需管理员填写的字段。
DERIVED_FIELDS = {"dropped_groups"}


def _manifest_config_names() -> set[str]:
    return {item["name"] for item in MANIFEST["spec"]["config"]}


def test_manifest_fields_match_dataclass():
    """manifest 声明的每个配置项都要有同名 dataclass 字段，反之亦然。"""
    fields = set(GlolConfig.__dataclass_fields__) - DERIVED_FIELDS
    assert _manifest_config_names() == fields


def test_manifest_has_components_and_execution():
    spec = MANIFEST["spec"]
    assert "components" in spec, "缺 spec.components 时 CLI 打包会直接 aborted"
    assert spec["components"]["Command"]["fromDirs"]
    assert MANIFEST["execution"]["python"]["attr"] == "GlolPlugin"


def test_defaults_from_empty_mapping():
    config = GlolConfig.from_mapping({})
    assert config.base_url == DEFAULT_BASE_URL
    assert config.feedback_poll_seconds == DEFAULT_POLL_SECONDS
    assert config.allow_private is False
    assert config.feedback_push is True
    assert config.push_existing_on_first_run is False
    assert config.feedback_push_statuses == ["submitted", "need_info"]


def test_group_ids_accept_mixed_delimiters():
    raw = "123456789， 987654321\n333\nFAA5E6796C7C527E3390074836576CFE"
    assert normalize_group_ids(raw) == [
        "123456789",
        "987654321",
        "333",
        "FAA5E6796C7C527E3390074836576CFE",
    ]


def test_group_ids_drop_umo_and_urls():
    raw = "aiocqhttp:GroupMessage:123456789 https://example.com 12"
    assert normalize_group_ids(raw) == []
    assert dropped_group_values(raw) == [
        "aiocqhttp:GroupMessage:123456789",
        "https://example.com",
        "12",
    ]


def test_base_url_needs_scheme():
    assert GlolConfig.from_mapping({"base_url": "glol.example.com"}).base_url == DEFAULT_BASE_URL
    assert GlolConfig.from_mapping({"base_url": "https://x.test/"}).base_url == "https://x.test"


def test_poll_seconds_clamped_or_disabled():
    assert GlolConfig.from_mapping({"feedback_poll_seconds": 5}).feedback_poll_seconds == MIN_POLL_SECONDS
    # 0 表示只允许手动查询：不启动轮询任务
    disabled = GlolConfig.from_mapping({"feedback_poll_seconds": 0})
    assert disabled.feedback_poll_seconds == 0
    assert disabled.polling_enabled is False
    assert GlolConfig.from_mapping({"feedback_push": False}).polling_enabled is False


def test_statuses_filter_unknown_and_default_when_empty():
    assert normalize_statuses("submitted,need_info,whatever") == ["submitted", "need_info"]
    assert normalize_statuses("") == ["submitted", "need_info"]
    assert normalize_statuses("LIVE") == ["live"]


def test_boolean_strings():
    assert GlolConfig.from_mapping({"allow_private": "true"}).allow_private is True
    assert GlolConfig.from_mapping({"allow_private": "0"}).allow_private is False
    assert GlolConfig.from_mapping({"feedback_push": "off"}).feedback_push is False


def test_statuses_normalized_lowercase():
    config = GlolConfig.from_mapping({"feedback_push_statuses": "Submitted, NEED_INFO"})
    assert config.feedback_push_statuses == ["submitted", "need_info"]


def test_message_prefix_can_be_empty():
    assert GlolConfig.from_mapping({"message_prefix": ""}).message_prefix == ""
    assert GlolConfig.from_mapping({}).message_prefix == "网上桂林"


def test_bot_field_reads_selector_value():
    """面板的 bot-selector 存的就是机器人 UUID，直接写进 bot 字段。"""
    config = GlolConfig.from_mapping({"bot": "bot-abc"})
    assert config.bot == "bot-abc"
    assert config.bot_uuid == "bot-abc", "内部代码仍用 bot_uuid 这个旧名字"


def test_bot_field_accepts_legacy_bot_uuid_key():
    """老配置里填的是 bot_uuid，升级后不能把已选的机器人丢掉。"""
    config = GlolConfig.from_mapping({"bot_uuid": "bot-legacy"})
    assert config.bot == "bot-legacy"
    assert config.bot_uuid == "bot-legacy"


def test_bot_prefers_new_key_over_legacy():
    """两个键同时存在时以新的 bot 为准。"""
    config = GlolConfig.from_mapping({"bot": "new", "bot_uuid": "old"})
    assert config.bot == "new"


def test_bot_empty_by_default():
    config = GlolConfig.from_mapping({})
    assert config.bot == "" and config.bot_uuid == ""


def test_signature_changes_with_config():
    a = GlolConfig.from_mapping({"group_ids": "123456789"})
    b = GlolConfig.from_mapping({"group_ids": "123456789"})
    c = GlolConfig.from_mapping({"group_ids": "987654321"})
    assert a.signature() == b.signature()
    assert a.signature() != c.signature()
