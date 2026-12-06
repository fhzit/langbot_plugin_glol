# Changelog

## 1.2.0

- 「推送使用的机器人 UUID」这个手填输入框改成 `bot-selector`：「发送机器人」现在直接从面板里选，和 Sentry 告警推送插件一致，不用再去别处复制 UUID。
- 配置键从 `bot_uuid` 改为 `bot`（与 manifest 字段同名）。**旧配置里已经填过 `bot_uuid` 的会自动沿用**，不需要重新选。
- 内部代码仍通过 `config.bot_uuid` 读取（保留为只读别名），原有推送逻辑不受影响。

## 1.1.1

- 修复专属 Worker 下后台推送发不出：`initialize()` 里用 `asyncio.create_task` 起的轮询循环，在调用结束后拿不到 Host API 授权，第一次 `send_message` 就抛 `Plugin invocation has ended`。轮询改由 Core 的定时任务驱动（`@schedule_handler("poll_feedback")`），每次都是一次完整调用，`send_message` 有授权作用域。
- 修复专属 Worker 的 `initialize()` 读到空配置后把已填配置冲成默认值：现在读到空字典时沿用上一次快照；首次就为空则保留默认对象并跳过降级告警，等第一次带配置的调用再生效（不再误报「群号/白名单为空」）。

## 1.1.0

- 新增 Webhook 组件（`/plugins/webhooks/<安装 ID>/feedback`）：站点主动推送新反馈时秒级送达白名单群，与轮询共用去重记录。**需要 LangBot ≥ 4.12.0。**
- 新增 `webhook_token` 配置项：不填则 Webhook 一律 401，轮询不受影响。
- 声明 `bot.read` / `bot.message.send` 能力：LangBot 4.12 起 `send_message` 按能力授权，未声明会被拒绝。

## 1.0.1

- 「优先适配器名」默认留空：只在多机器人时按适配器名筛选，单机器人部署直接用它。写死适配器名在宿主自定义命名（如 `qqofficial-omni`）时会导致选不到机器人。

## 1.0.0

首个版本，从 AstrBot 版 `astrbot_plugin_glol` 移植。

- `/在线人数`：联机在线、全站在线、今日访客、用户总数，附 24 小时新增与待处理反馈数。
- `/反馈列表`：待处理反馈队列，Markdown 表格。
- `/桂林状态`：接口连通性、凭证、轮询与推送目标自检。
- 定时轮询反馈队列并推送到白名单群；按 `<id>:<status>` 去重，状态变化会再推一次。
- 首次启动只播种不发消息，避免装好插件刷屏。
- 群消息监听记录「群 → 机器人」映射，主动推送时按真实通道选机器人，匹配不到就失败关闭。
- 长文本按行切分多条发送，不截断丢内容。
