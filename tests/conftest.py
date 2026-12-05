"""测试引导：把插件根目录放进 ``sys.path``，让 ``main`` 与 ``lib.*`` 可导入。

被测代码只依赖 aiohttp 与（延迟导入的）``langbot_plugin``；需要 SDK 的用例用
``pytest.importorskip("langbot_plugin")`` 在用例内部跳过，这样没有 SDK 的环境
仍然能跑业务逻辑测试。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent  # 仓库根目录（含 main.py、lib/、components/）

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture()
def plugin_root() -> Path:
    """插件根目录，供组件发现测试用。"""
    return ROOT
