<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/orgpace-logo-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/orgpace-logo-light.svg" />
    <img src="docs/assets/readme/orgpace-logo-light.svg" alt="知程 OrgPace 标志" width="72" height="72" />
  </picture>
</p>

<h1 align="center">知程（OrgPace）</h1>

<p align="center">
  <strong>告别靠表格拍脑袋排期。</strong><br />
  开源、可自托管的企业能力与项目排期引擎——把真实工作沉淀为能力档案，用弹性负载和自动排期让每个项目按期落地。
</p>

<p align="center">
  <a href="#90秒演示">🎬 90秒演示</a> ·
  <a href="#核心亮点">✨ 核心亮点</a> ·
  <a href="#接入生态">🔌 接入生态与 AI</a> ·
  <a href="#快速开始">🚀 快速开始</a> ·
  <a href="#文档索引">📚 文档索引</a> ·
  <a href="#社区与贡献">💬 社区与贡献</a> ·
  <a href="README.md">English</a>
</p>

<p align="center">
  <a href="https://github.com/GSX-Eis/OrgPace/releases"><img src="https://img.shields.io/github/v/release/GSX-Eis/OrgPace?label=Release&amp;color=2563EB" alt="版本发布" /></a>
  <a href="https://github.com/GSX-Eis/OrgPace/actions/workflows/test-backend.yml"><img src="https://img.shields.io/github/actions/workflow/status/GSX-Eis/OrgPace/test-backend.yml?branch=master&amp;label=CI" alt="CI 状态" /></a>
  <a href="https://github.com/GSX-Eis/OrgPace/actions/workflows/test-docker-compose.yml"><img src="https://img.shields.io/github/actions/workflow/status/GSX-Eis/OrgPace/test-docker-compose.yml?branch=master&amp;label=Deploy%20Check" alt="部署检查状态" /></a>
  <a href="https://github.com/GSX-Eis/OrgPace/commits/master"><img src="https://img.shields.io/github/last-commit/GSX-Eis/OrgPace/master?label=Last%20Commit" alt="最近提交" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-blue.svg" alt="Apache-2.0 License" /></a>
  <img src="https://img.shields.io/badge/Self--Hosted-Docker%20Compose-2496ED.svg" alt="Docker Compose 私有化部署" />
  <img src="https://img.shields.io/badge/Bilingual-EN%20%2F%20%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-0EA5E9.svg" alt="全站中英双语" />
</p>

<a id="90秒演示"></a>

https://github.com/user-attachments/assets/a8b68a20-c98e-41fc-9d96-9b8a639211af

<p align="center"><em>项目又卡在哪儿了？关键人手够不够？临时变了怎么重排？——让知程来排。</em></p>

<a id="核心亮点"></a>

## ✨ 核心亮点

### 1. 🧩 真实工作沉淀能力 · 💬 问一句就知道谁会谁有空

![真实工作沉淀能力档案与对话秒查候选人示意图](docs/assets/readme/diagram-01-capability-loop-zh.svg)

- 📥 **不用填表**：直连 Jira、Excel 或 CSV 工作记录，真实交付自动沉淀为能力档案，员工过目、经理确认即生效。
- 💬 **随口一问**：在 **Web AI 助手、Slack 或飞书**用大白话提问，几秒给出有工作事实支撑、精确到周的候选人答复。

### 2. 📊 8 周弹性负载 · 🔒 跨部门隐私排期

![8 周团队弹性负载与跨部门隐私排期示意图](docs/assets/readme/diagram-02-elastic-privacy-zh.svg)

- 🛡️ **保护骨干不过载**：8 周弹性负载视图与远期余量预测把常规投入与缓冲空间摆在明面上，新需求窗口一眼看清。
- 🤝 **不窥探日程也能要人**：需求方只看能否承接与最早启动日；资源方在多套方案中对比微调，**在网页工作台一键确认**。

### 3. ⚡ 自动排期 · 🎓 专家带新人 · 🔄 突发轻重排

![自动排期、专家带新人与突发轻重排示意图](docs/assets/readme/diagram-03-schedule-replan-zh.svg)

- 🗓️ **多阶段自动排程**：输入项目目标与前置依赖，自动生成无冲突的多阶段排期。
- 🎓 **破除单点瓶颈**：核心专家满载时智能拆解为「专家轻度把关 + 新人主力执行」，边交付边沉淀能力。
- 🔄 **突发秒级轻重排**：遇到临时请假或上游延期，秒级全局透视卡点并最小扰动重排，稳稳守住交付日。

<a id="接入生态"></a>

## 🔌 接入生态与 AI

> [!NOTE]
> **无需配置 API Key 即可体验核心功能** · **所有 IM 通道出站直连，无需公网入站回调**

| 类别 | 现已支持 |
| :--- | :--- |
| 📂 **工作数据源** | **Jira Cloud**（API Token）· **Jira Data Center**（PAT / 账号密码）· **Excel (`.xlsx`)** · **CSV** |
| 💬 **团队协同软件** | **Web 工作台（EN / 简体中文）** · **Slack**（Socket Mode + Block Kit 画像确认卡与私聊附件）· **飞书（Feishu）**（出站长连接 + 交互确认卡）· **企业微信（WeCom）**（出站长连接 + 私聊助手与审批提醒） |
| 🔑 **AI 订阅直连** | **ChatGPT / OpenAI Codex 订阅**（OAuth 登录即用，无需另购 API 额度） |
| ☁️ **云端模型 API** | **OpenAI** · **Anthropic Claude**（API Key）· **DeepSeek** · **Kimi / Moonshot**（国际 / 国内 / **Kimi Coding**）· **通义千问 · 阿里云百炼**（中/新/美区）· **OpenRouter**（按企业在网页端 **设置 → 模型** 配置，密钥加密存储） |
| 🖥️ **本地与自建模型** | **Ollama**（本地或自建服务）· **OpenAI 兼容接口**（任意 `http`/`https` 端点；启用 AI 起草或助手对话时按需配置） |

<a id="快速开始"></a>

## 🚀 快速开始

确保本地已安装 Docker 与 Docker Compose（`>= 2.24.4`），建议预留至少 **20 GiB** 可用磁盘空间（低于 15 GiB 请勿构建）。首次构建通常耗时 **3–8 分钟**，后续重启数秒即可完成。

```bash
git clone https://github.com/GSX-Eis/OrgPace.git
cd OrgPace
cp .env.example .env
docker compose up -d --wait
```

> **提示：** 默认 `.env.example` 用于本地快速体验与演示。正式生产或暴露公网部署前，请使用 `./install.sh` 初始化密钥并遵循[生产部署指南](docs/deploy.md)。

服务就绪后在浏览器打开 **<http://localhost:8000>**（右上角可随时切换 `中文 / EN`）。日常停止可执行 `docker compose down` 保留数据，如需清空本地演示库可执行 `docker compose down -v`。

<details>
<summary>合成演示账号（使用 <code>.env.example</code> 启动时自动加载）</summary>

`examples/demo-org/` 中的组织、成员与任务记录均为 100% 合成数据：

| 身份 | 邮箱 | 密码 |
| :--- | :--- | :--- |
| **企业管理员** | `admin@demo.example.com` | `demo-password-2026` |
| **部门经理** | `manager.platform@demo.example.com` | `demo-password-2026` |
| **普通员工** | `employee.platform@demo.example.com` | `demo-password-2026` |
| **平台超管** | `admin@example.com` | `changethis` |

</details>

<a id="文档索引"></a>

## 📚 文档索引与许可证

- **使用与开发文档：** [文档索引](docs/README.md) · [English Docs Index](docs/README_EN.md) · [开发指南（EN / ZH）](docs/development.md) · [生产部署指南](docs/deploy.md) · [Docker Compose 快速说明](docs/deployment-docker-compose.md) · [管理员指南](docs/admin-guide.md) · [经理指南](docs/manager-guide.md) · [员工指南](docs/employee-guide.md) · [扩展开发指南](docs/extending.md)
- **许可证：** 本项目按 [Apache License 2.0](LICENSE) 开源（见 [NOTICE](NOTICE)），并保留上游 [MIT 许可证说明](licenses/full-stack-fastapi-template-MIT.txt)。第三方依赖核验说明见[依赖许可证核验](docs/licenses.md)。

<a id="社区与贡献"></a>

## 💬 社区与贡献

- **讨论与问答：** 部署咨询、场景交流与功能探讨请前往 [GitHub Discussions](https://github.com/GSX-Eis/OrgPace/discussions)。
- **缺陷反馈与需求建议：** 通过 [Issue 模板](https://github.com/GSX-Eis/OrgPace/issues/new/choose) 提交结构化反馈。
- **版本发布：** 在 [GitHub Releases](https://github.com/GSX-Eis/OrgPace/releases) 查看历史版本与变更说明。
- **参与贡献：** 提交代码或文档前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [行为准则](CODE_OF_CONDUCT.md)。
- **安全披露：** 如发现安全漏洞，请按 [SECURITY.md](SECURITY.md) 指引通过私密通道报告，勿在公开 Issue 中披露。
