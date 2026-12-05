"""统一日志入口：插件各模块共用同一个 logger。

LangBot 不向插件注入日志对象，这里用标准库 logging 起一个具名 logger，
宿主通过 root logger 的 handler 收集输出。
"""

from __future__ import annotations

import logging

logger = logging.getLogger("langbot_plugin_glol")
