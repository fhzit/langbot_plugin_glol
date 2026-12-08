# langbot_plugin_glol

在授权的 QQ 群里查询 **网上桂林（桂林OL）** 的运营数据，并把玩家提交的新反馈自动推送到群里。

面向 [LangBot 4](https://github.com/langbot-app/LangBot)。同作者还有一个 AstrBot 版：
[`astrbot_plugin_glol`](https://github.com/fhzit/astrbot_plugin_glol)，两者取数与文案逻辑一致。

## 功能

| 指令 | 作用 |
| --- | --- |
| `/在线人数` | 联机在线人数、全站在线、今日访客、用户总数，附 24 小时新增与待处理反馈数 |
| `/反馈列表` | 待处理反馈队列（Markdown 表格：编号、标题、类型、状态、提交人、用户 ID、时间） |
| `/反馈列表 <编号>` | 单条反馈的完整信息：核心字段、正文、状态时间线、对话、工单链接、游戏视角深链（编号可只填前 8 位） |
| `/桂林状态` | 插件自检：接口连通性、凭证配置、轮询间隔、推送目标数、已推送记录数 |
| `/捞人 <用户名> <分钟>` | 把卡住的玩家送回 1-30 分钟前的位置（仅运营管理群） |

反馈由站点通过 Webhook 主动推来（秒级），轮询默认关闭、仅作兜底。首次启动默认**只记录不发送**，装好插件不会刷几十条历史反馈。

## 数据来源

| 数据 | 接口 | 凭证 |
| --- | --- | --- |
| 联机在线 / 全站在线 | `GET /api/live` | 无（公开） |
| 用户总数 / 待处理反馈数 | `GET /api/admin/stats` | 管理员账号 |
| 今日访客 | `GET /api/admin/overview?from&to` | 管理员账号 |
| 反馈队列 | `GET /api/bridge/pending` | 反馈队列令牌 |

**联机在线 ≠ 全站在线**：前者是联机服里真正 join 的玩家数（站点首页「联机模式」卡），后者是 5 分钟内有活跃会话的人数，包含只浏览网页的人。两个都展示，但不要混用。

所有请求都是只读 GET（登录除外）。插件不落业务数据、不改站点状态；`bridge_token` 在站点上本来能改反馈状态，插件只发 GET。

## 安装与配置

1. 在 LangBot 插件市场或本仓库 Release 下载 `.lbpkg`，装进 LangBot。
2. 打开插件配置，按需填：
   - **站点地址**：默认 `https://glol.rcpd.cc`；
   - **管理员账号 / 密码**：填了才有今日访客与用户总数，留空这两项显示 `—`；
   - **反馈队列令牌**：填了才有自动推送和 `/反馈列表`；
   - **白名单群号**：逗号或换行分隔。留空则所有群都被拒绝。
   - **运营管理群号**：`/捞人` 唯一可用的群。留空表示关闭捞人；它会改动玩家位置，所以不跟白名单群共用。
   - **联机服令牌**：捞人接口的 `x-admin-token`，不填则捞人不可用。
   - **发送机器人**：从下拉里选一个；留空时自动选择（见下），只有一个机器人时留空即可。
3. 把机器人拉进群，在群里发一次 `/在线人数`。
4. （可选）填 `webhook_token` 后启用 Webhook 推送，见下节。

### 指令前缀

LangBot 的指令触发词来自宿主配置 `data/config.yaml` 的 `command.prefix`，默认通常是 `['!', '！']`。**要让 `/在线人数` 生效，需要把 `/` 和 `／` 加进这个列表并重启 LangBot**，否则消息会直接进 LLM，插件完全不会加载。

### 推送用哪个机器人

按顺序：

1. 配置里选中的**发送机器人**（选了就强制用它）；
2. 该群**真实收到过消息**的机器人 —— 插件在群消息与指令里自动记录，最可靠；
3. 适配器名等于**优先适配器名**的机器人（如 `aiocqhttp`、`qqofficial-omni`）；
4. 只有**一个**机器人时直接用它（默认配置下走这条，无需填适配器名）。

都匹配不上就失败关闭并记日志，不会把消息发给别的平台的群。

## Webhook：让站点主动推送（可选）

插件带一个 Webhook 组件，地址形如：

```
https://<你的 webhook_prefix>/plugins/webhooks/<安装 ID>/feedback
```

完整地址在插件详情页的「Webhook 地址」卡片里。站点侧向它 POST 一条反馈 JSON 即可立刻推送到白名单群，不用等轮询：

```bash
curl -X POST '<webhook 地址>' \
  -H 'Content-Type: application/json' \
  -H "X-GLOL-Token: $WEBHOOK_TOKEN" \
  -d '{"id":"2ca8d7dc-...","kind":"其他","title":"游戏没声音","body":"放点背景音乐","status":"submitted","submitted_at":1795498520,"submitter_nickname":"申"}'
```

请求体可以是单条对象、数组，或 `{"items": [...]}`。返回：

```json
{"ok": true, "pushed": 1, "skipped": 0, "failed": 0}
```

要点：

- **必须先在插件配置里填 `webhook_token`**，否则一律 401（地址是公开的，不能裸奔）。
- Webhook 与轮询**共用同一份去重记录**，同时开启不会重复刷群。
- 只推 `feedback_push_statuses` 里的状态；重复的 `id + status` 直接跳过。
- `pushed` 只在至少一个群成功送达时才计数，全部失败不记为已推送。
- **需要 LangBot ≥ 4.12.0**（Webhook 组件是 SDK 0.7.29 新增的）。4.11.x 上组件模块不存在，插件会加载失败。

## 已知限制

- **Webhook 是默认路径**：站点在反馈状态变更后主动推送。轮询（`feedback_poll_seconds`）默认 0 关闭，只有站点无法出站时才需要调回 30 秒以上作兜底。
- `/反馈列表` 用 Markdown 表格。QQ 官方客户端对表格的渲染弱于列表，若在你的客户端退化成竖线文本，那是该端的限制。
- 指令只在群聊里生效（除非开启「允许私聊查询」）。
- 管理员登录失败（账号错或被限流）会退避 5 分钟，避免把站点登录限流打满。

## 开发

```sh
python3 -m venv .venv
.venv/bin/pip install langbot_plugin aiohttp pytest pyyaml
.venv/bin/python -m pytest tests/ -q
```

测试包含：配置解析、状态存储、选机器人优先级、长文本切分、推送去重与播种、真实组件发现（按运行时方式加载 YAML）、端到端（本地 HTTP 服务模拟站点，断言命令输出的文案）。

### 打包

```sh
python -m langbot_plugin.cli.__init__ build --output dist
```

产物为 `fhzit-langbot_plugin_glol-<version>.lbpkg`。推 `v*` 标签时 GitHub Actions 会自动跑测试、打包并附到 Release。

## 许可

MIT
