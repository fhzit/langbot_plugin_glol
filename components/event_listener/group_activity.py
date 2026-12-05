"""事件监听：记录「哪个群由哪个机器人服务」，供主动推送选机器人。

命令只会在刷新白名单会话时记录一次；群里有人说话（哪怕没触发命令）也记一次，
推送目标才不会因为「装好插件后还没人发过指令」而空着。
"""

from __future__ import annotations

from langbot_plugin.api.definition.components.common.event_listener import EventListener
from langbot_plugin.api.entities import events
from langbot_plugin.api.entities.builtin.platform import message as platform_message


class GroupActivity(EventListener):
    """监听群消息，记录群与机器人的对应关系。"""

    async def initialize(self) -> None:
        await super().initialize()

        @self.handler(events.GroupMessageReceived)
        async def on_group_message(event_context) -> None:
            try:
                event = event_context.event
                group_id = str(getattr(event, "launcher_id", "") or "").strip()
                if not group_id:
                    return

                plugin = self.plugin
                config = await plugin.refresh_config()
                if not config.is_group_allowed(group_id):
                    return

                bot_uuid = ""
                try:
                    bot_uuid = await event_context.get_bot_uuid()
                except Exception:  # noqa: BLE001 - 老宿主可能没有该接口
                    bot_uuid = ""
                if bot_uuid and plugin.store.remember_target(group_id, bot_uuid):
                    plugin.store.save()
            except Exception:  # noqa: BLE001 - 监听器异常绝不能打断消息流
                return
