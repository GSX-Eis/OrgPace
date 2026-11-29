# ADR-0056：Slack Socket Mode 协同入口

状态：拟采纳；文档查阅日期：**2026-11-29**（仅指查阅官方协议与功能文档日期，非实机验证日期）。
本 ADR 确定知程（OrgPace）Slack 协同入口的架构、协议、安全与验收边界，对齐 [ADR-0022](0022-im-entrances.md) 的「无需公网入站回调」自托管设计。本期全程采用离线 Mock Slack（HTTP + WebSocket）验收，不代表已接通真实 Slack 工作区；本地与 CI 均严禁入库或打印真实凭据。

## 决策总览

沿用单实例 `im` Compose 服务（`python -m app.im`），以 Slack Socket Mode 出站长连接接收私聊消息与交互回调，以 Slack Web API 完成发送、卡片更新、会话核验、用户信息查询与私有文件下载，无需开放公网入站端口。

| 维度 | Slack 入口方案 |
| --- | --- |
| 入站通道 | 出站 WSS（`POST apps.connections.open` 获取临时 `wss://` 地址），即时回发 `envelope_id` ACK |
| 收私聊文本 / 附件 | 订阅 `message.im` 后接收 `events_api`（`channel_type == "im"`，`subtype` 仅放行空值与 `file_share`）；可选订阅非 DM 事件时仅回私聊引导 |
| 收卡片动作回调 | 启用 Interactivity 后接收 `interactive`（`payload.type == "block_actions"`），经 `conversations.info` 核实 `is_im == true` |
| 主动推送 / 回复卡片 | `chat.postMessage` 发送纯文本或 Block Kit 卡片；`chat.update` 清除已处理卡片按钮 |
| 所需凭据与依赖 | 同 App/单工作区绑定的 `xapp-` 与 `xoxb-`；复用仓库已有 `httpx` + `websockets` |

## 1. 无公网入站回调、凭据与依赖选型

- **协议选型**：采用 Slack Socket Mode（`apps.connections.open` + Web API `auth.test`、`chat.postMessage`、`chat.update`、`conversations.info`、`users.info` 及私有文件下载）。明确不实现公网 Events API HTTP Webhook、Slash Commands 与 Modal 弹窗表单。
- **凭据模型与同安装绑定**：企业管理员仅需配置 **App-Level Token**（`xapp-` 前缀，需含 `connections:write`）与 **Bot User OAuth Token**（`xoxb-` 前缀），且两者必须归属于**同一个 Slack App 与单工作区安装**。保存时校验前缀格式，经网页安全输入框、`SecretStr`、`SecretSafeRoute` 加密落盘；变更凭据或停用时自动取消待发通知（`cancel_pending`）。`test_connection` 先调用 `auth.test` 核验 Bot Token 并提取非空 `team_id`、`bot_id`（缺省回退 `user_id`）及可选 `app_id`/`api_app_id`，再调用 `apps.connections.open` 核验 App-Level Token；任一步骤失败或安装/应用身份不一致时拒绝建连并抛 `ImError("credentials")`。
- **零新增第三方依赖**：直接复用后端既有 `httpx`（BSD-3-Clause）与 `websockets`（BSD-3-Clause），不引入 `slack-sdk` 或 `slack-bolt`，严格兼容 Apache-2.0 许可证。
- **日志与错误脱敏**：注册 `logging.Filter` 拦截含 `xapp-`、`xoxb-` 或 `apps.connections.open` 的 HTTP 客户端日志，WebSocket 使用 `CRITICAL` 级别私有 logger；异常统一映射为固定 `ImError` 分类码（如 `credentials`、`rate_limited`、`timeout`、`network`、`unavailable`、`invalid_response`、`recipient_unavailable`），绝不透传上游响应正文、WSS URL 或令牌。

## 2. 私聊与频道隔离及 App 级多租户边界

- **消息隔离与事件订阅边界**：`events_api` 仅处理 `event.type == "message"`；忽略带 `bot_id` 或 `user == bot_user_id` 的机器人自发消息，以及除 `None` 和 `file_share` 外的其余 `subtype`（如 `bot_message`、`message_changed`、`message_deleted`）。仅 `event.channel_type == "im"` 进入绑定与对话。非 DM 会话（`channel`、`group`、`mpim`）默认不订阅消息事件（未订阅时 Slack 不会下发此类事件）；仅当管理员按需额外开启对应事件订阅与历史权限并收到非 DM 消息时，适配器统一仅回复「请私聊我」，绝不进入绑定、附件下载或对话。
- **回调二次核验**：`block_actions` 回调不信任前端或载荷自带会话类型，必须由服务端调用 `conversations.info` 核验 `channel.is_im is True`；非私聊回调一律拒绝执行业务动作。
- **App 级连接与单工作区/单企业校验**：Slack [App-level tokens](https://docs.slack.dev/authentication/tokens/#app-level-tokens) 作用于 App 全量安装而非单个工作区，且 [Socket Mode](https://docs.slack.dev/apis/events-api/using-socket-mode/) 在同一 App 的多条连接间不保证固定的工作区投递亲和性，因此**不能把一条 WSS 连接本身当作独立工作区的身份凭证**。在本期单实例、单企业连接模型下：
  - 严禁同一 Slack App / 工作区安装（`team_id:bot_id`、`api_app_id`/`app_id` 或 `app_token` 指纹）跨多个知程企业复用，连接阶段即拦截重复配置；不支持单连接多工作区或跨企业事件路由。
  - 绝不采信载荷字段来选择 `org_id`，`org_id` 严格取自服务端当前已启用的企业连接；经可信 Socket Mode 连接收到的工作区/应用安装元数据（如 `team_id` / `team.id`、`api_app_id`、`authorizations`）**仅用于与服务端已登记安装身份做一致性核验**——若缺失、与已核实身份不匹配或无法确认，一律拒绝并丢弃事件，绝不进入绑定、对话或动作。
- **事件去重**：`event_id` 优先取平台稳定事件 ID（动作回调取稳定组合键或缺省回退 `envelope_id`），以 `f"{identity}:{event_id}"` 写入 `im_event` 实现幂等去重；`identity` 由 `test_connection` 核实的 `f"{team_id}:{bot_id}"` 构成。

## 3. Block Kit 交互卡与 3 秒内 ACK 约束

- **3 秒内即时 ACK**：Slack Socket Mode 要求收到投递信封后 3 秒内确认。适配器在读帧协程收到任何含 `envelope_id` 的帧时，**立即**经 WebSocket 回发 `{"envelope_id": envelope_id}`，绝不等待 Pi 模型回合或数据库事务；因此 `Adapter.answer_callback` 保持幂等 no-op。
- **卡片结构与纯文本防注入**：`render` 使用 Block Kit `section`（正文固定 `type: "plain_text"`，禁用 `mrkdwn` 以防止链接/格式注入）+ `actions` 按钮块（最多 3 个动作按钮，`value` 仅携带 22 字节随机短 token `token_urlsafe(16)`，不含业务 JSON、请求 ID 或邮箱）+ 可选 `url` 链接按钮块；`chat.postMessage` 的顶层通知/无障碍兜底 `text` 与 `send_text` 单独发送的文本（按 3000 字符分段）同样严格保持纯文本语义，不解析为 `mrkdwn` 块或交互组件。
- **保守预算与降级**：沿用平台保守预算——正文长度 > 3000 字符或序列化 JSON > 10 KiB 时，降级发送「内容较长，请在网页查看完整内容并操作。」，且**不展示任何动作或确认按钮**，避免用户对截断预览做不可逆确认。
- **按钮清理**：交互动作处理完成后，`clear_buttons` 调用 `chat.update` 将原消息块替换为仅含 `plain_text`「已处理，请查看后续消息。」的无按钮卡片。

## 4. App 前置配置、必需 Scopes 与账号绑定策略

- **Slack App 前置配置（必选）**：
  - **Socket Mode**：开启 Socket Mode，并签发带 `connections:write` 的 App-Level Token（`xapp-`）。
  - **App Home**：开启 **Messages Tab**（允许用户在机器人 Messages 标签页发起私聊）。
  - **Event Subscriptions**：开启事件订阅，至少订阅 Bot Event `message.im`（私聊消息）。
  - **Interactivity & Shortcuts**：开启交互能力，以使 `block_actions` 卡片按钮回调经 Socket Mode 下发。
- **Bot Scopes 分层清单**：
  - **最小必需 Bot Scopes（仅 DM 核心闭环，不扩大默认消息读取范围）**：`im:history`（接收 `message.im` 私聊消息）、`im:read`（调用 `conversations.info` 核实 `is_im`）、`chat:write`（发送与更新私聊消息/卡片）、`users:read` 与 `users:read.email`（可选读取工作邮箱用于自动绑定）、`files:read`（鉴权下载私聊附件与图片）。
  - **可选频道/群聊私聊引导扩展（默认不申请）**：Slack [message events](https://docs.slack.dev/reference/events/message/) 按会话类型拆分事件与权限。未在 Event Subscriptions 订阅 `message.channels` / `message.groups` / `message.mpim` 并授予对应 `channels:history` / `groups:history` / `mpim:history` 时，应用不会收到非 DM 消息；仅当管理员按需显式开启后，机器人才能在被拉入的频道/群聊回复「请私聊我」。
- **双轨账号绑定**：
  - **一次性绑定码（基线）**：员工在网页「设置 → 连接与集成」生成 6 位绑定码，私聊发送「绑定 123456」完成绑定；失败限频、过期与解绑复用 `im/binding.py`。
  - **企业邮箱自动绑定（可选）**：`email_auto_bind` 默认开启且支持管理员在网页开关。当 `Slack.enterprise_email` 调用 `users.info` 返回 `ok is True`、非已停用/非机器人账号（`deleted is not True` 且 `is_bot is not True`）且 `profile.email` 为有效邮箱时，复用 `binding.bind_email` 在同企业内匹配唯一在职员工账号。若缺失 `users:read` / `users:read.email`（`missing_scope`）、邮箱为空、无匹配、账号已停用或同企业多员工邮箱冲突，一律安全降级回绑定码引导；绝不采信员工在聊天中自报的邮箱。

## 5. 私聊附件与图片安全边界

一期同步支持私聊文件与图片输入（[ADR-0037](0037-chat-attachments.md)），并强制执行以下防 SSRF 与资源限制：

- **私聊前置门禁**：仅 `channel_type == "im"` 的消息允许读取 `files` 列表（`url_private_download` 优先，缺省回退 `url_private`）；若因启用可选频道订阅而收到非 DM 附件，直接回复「请私聊我」，零文件请求出网。
- **防 SSRF 与重定向剥头**：
  - 下载前校验 URL 必须为 `https`、无 `userinfo`、端口限 443（或默认 443）、主机名严格匹配 `files.slack.com` 或 `*.slack.com`，拒绝 IP 字面量、`localhost`、内网与回环地址（仅离线测试环境通过受控的本地模拟映射验收，生产逻辑绝不放宽校验）。
  - 客户端固定 `follow_redirects=False`；处理有限跳转（最多 3 跳）时每跳重校验 HTTPS 与允许主机列表（`files.slack.com` / `*.slack.com` / `*.slack-edge.com`），**跨主机跳转必须剥离 `Authorization` 请求头**以防 Bot Token 泄露，任何非法跳转立即拒载。
- **大小、类型与权限校验**：
  - 复用 `bot/attachments.py`（`size_limit` / `save_bytes`）契约：预检元数据 `size` 与响应 `Content-Length`，并以流式分块读取实时中止超限传输（图片 ≤ 5 MiB、文件 ≤ 10 MiB、单会话 ≤ 50 个、按人保留期内总量 ≤ 200 MiB），校验图片文件头魔数（PNG/JPEG/WebP/GIF）；
  - 拦截 HTTP 401/403 或响应 `Content-Type` 为 `text/html`（缺失 `files:read` 或凭据失效时 Slack 常返回 200 HTML 登录页），提示管理员补齐文件权限，绝不把 HTML 入库或送入模型上下文。

## 6. 管理员与功能能力边界

- **配置与管理助手边界**：Slack 入口配置仅在网页端完成；管理助手（`admin_assistant`）对 Slack **仅支持只读状态查询与连接测试**，修改入口设置继续保持仅允许飞书。
- **功能排除项**：
  - 管理员每日待办推送（`ADMIN_TODOS`）本期维持仅飞书，不向 Slack 推送；四类协作决策与审批（员工协作、负荷调整、延期审批、方案接受）**仅限网页端**，不开放给任何 IM 入口（含飞书与 Slack）。
  - 协作规划工具（`bot/tools.py`）维持既有的 `("web", "feishu")` 渠道范围，本期不扩展至 Slack。
- **会话与平台登记**：`Platform`、`BotSession.channel`、四张 IM 表及 `bot_session` CHECK 约束纳入 `"slack"`，完整复用 `im/actions.py`、`im/notifications.py` 的提醒投递、重试与 `cancel_pending` 机制；聊天原文不作为业务证据保存，受限正文不进入 IM。

## 7. 重连退避、单条故障隔离与多连接行为

- **网关故障隔离与退避重置**：严格沿用 `im/gateway.py` 的用户级串行 + 跨用户并发隔离模型、取消路径保护（等待已派发线程完成而不中途撕裂连接）与进入正常轮询后清零 `restart_delays[(org_id, "slack")]` 机制。单用户消息处理抛出 `ImError` 或 `HTTPException` 仅隔离在单条消息内，不拖垮整条企业 Socket Mode 连接，也不取消同批其他用户响应。
- **断连重连**：收到 Socket Mode `type == "disconnect"` 帧或网络/5xx 异常时按可重试错误处理并进入有上限（最大 60 秒）指数退避重连；`credentials` 错误停止重试直至配置更新。
- **多连接与防重复配置**：Slack 官方允许单个 App 同时建立最多 10 条 Socket Mode WebSocket 连接，事件按集群随机分发至任一活跃连接而非广播。因此本项目维持单实例 `im` 服务约束（不可通过多副本扩容），并由 `Gateway.identities` 拦截同一 Slack App / 工作区安装跨多个知程企业重复配置。

## 8. 出网域名、平台数据留存与验收边界

- **出网域名放行**：无需公网入站端口；部署服务器须放行出站 TCP 443 访问：
  - `slack.com:443`（Web API 与 `apps.connections.open`）；
  - `files.slack.com:443` 及合规跨主机文件 CDN（`*.slack-edge.com:443`）；
  - `apps.connections.open` 动态返回的 WSS 主机 443 端口（不将单一 WSS 节点域名写死为永久静态白名单）。
- **平台数据留存与驻留**：经 Slack 收发的文本、Block Kit 卡片与私聊文件会经由并留存于 Slack 服务器及用户终端，不受知程平台聊天保留期删除动作影响。依据 Slack [官方方案与功能说明](https://slack.com/help/articles/115003205446-Slack-plans-and-features)：**数据驻留区域选择**仅 **Business+ 及以上**付费计划支持（否则默认存于美国）；**自定义消息与文件留存期限策略**从 **Pro 及以上**计划起支持（Free 计划默认历史可见上限为 90 天并按平台规则定期清理）。管理员启用入口前须勾选「数据外发知晓」提示，并自行核对所在工作区计划与组织合规政策。
- **离线验收与实机核验边界**：本期全套研发与测试均使用**离线 Mock Slack（HTTP + WebSocket）**完成，未进行真实 Slack 工作区联调。上线前需由部署者使用测试工作区与合成账号实机核验以下事项（严禁将真实凭据写入仓库、日志或工单）：
  1. 已开启 Socket Mode、App Home Messages Tab、Event Subscriptions（`message.im`）与 Interactivity，且 `connections:write` 与最小必需 Bot Scopes 在真实工作区发布后生效；
  2. 部署出口网络可达 `slack.com:443`、`files.slack.com:443` 与动态返回的 WSS 443 端口；
  3. 真实私聊收发、`block_actions` 按钮点击与 `chat.update` 清除按钮，以及安装身份（`team_id` / `api_app_id`）不一致时的拒绝行为；
  4. （仅当管理员显式扩展订阅 `message.channels` / `message.groups` / `message.mpim` 及对应 `*-history` Scope 时）验证频道/群聊仅回复「请私聊我」引导；
  5. `users:read.email` 权限开通前后企业邮箱自动绑定与回退绑定码分支；
  6. 真实私聊 `url_private_download` 重定向链、文件大小拦截与 Block Kit 卡片渲染预算。

## 收益与代价

- **收益**：在零公网入站回调与零新增第三方 SDK 依赖的前提下完成 Slack 协同闭环，复用已有网关故障隔离、附件配额与加密存储底座，通过安装身份一致性校验防 App 级跨企业混用，并通过严格的 URL/重定向剥头校验阻断 SSRF 与 Bot Token 泄露面。
- **代价与约束**：Socket Mode 依赖出站长连接可达性与单实例 `im` 服务模型（暂不支持多副本横向扩容）；默认最小权限仅覆盖 DM 私聊，若需在频道/群聊引导私聊须由管理员额外开启对应事件订阅与历史 Scope；真实工作区协议边界需部署者按上述核验清单实机确认。
