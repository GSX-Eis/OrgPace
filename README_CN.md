<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/orgpace-logo-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/orgpace-logo-light.svg" />
    <img src="docs/assets/readme/orgpace-logo-light.svg" alt="知程 OrgPace 标志" width="72" height="72" />
  </picture>
</p>

<h1 align="center">告别靠表格拍脑袋排期。</h1>

<p align="center">
  知程（OrgPace）是开源、可自托管的企业能力与项目排期引擎——把真实工作沉淀为能力档案，用人性化弹性负载打通跨部门卡点，让每一个项目按期落地。
</p>

<p align="center">
  <a href="#90秒演示">90秒演示</a> ·
  <a href="#核心亮点">核心亮点</a> ·
  <a href="#产品界面">产品界面</a> ·
  <a href="#接入生态">接入生态</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#文档索引">文档索引</a> ·
  <a href="#社区与贡献">社区与贡献</a> ·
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

## 核心亮点

1. **不用填表，真实工作自动沉淀为能力档案**
   团队里谁真正擅长什么，不该靠口头打听或过时的 HR 表格。知程直接接入你的 Jira、Excel 与 CSV 工作记录，把每一次真实交付整理成清晰可追溯的能力档案；员工过目补充、经理确认生效，随着项目推进持续生长，越用越准。

2. **谁会、谁有空，问一句就知道**
   下两周要上线新接口，团队里谁能扛、手上又不忙？不用翻十张表、也不用群里挨个问。在内置双语 AI 助手或飞书、企微、Slack 里直接用大白话提问，知程结合真实能力档案与实时负载，几秒给出有事实依据、精确到周的候选人答复。

3. **更人性化的弹性负载，谁忙谁闲一眼看清**
   把团队按 100% 塞满的静态计划，往往一碰需求变更就全线崩盘。知程提供直观的 8 周团队弹性负载视图与远期余量预测，把常规投入和缓冲空间摆在明面上——既保护核心骨干不陷入隐性过载，也让管理者一眼看清真正能承接新任务的窗口。

4. **跨部门隐私排期，AI 给方案、负责人一键拍板**
   跨团队要人最耗心的，不是缺人，是反复试探与信息不透明。需求方提出目标与时间窗，无需窥探对方个人日程，即可查清目标部门能否承接、最早何时启动；资源方经理在系统生成的「直接安排 / 安排新人 / 分阶段」等多套方案中对比微调，一键确认即生效落地。

5. **自动排期、专家带新人与突发轻重排**
   输入项目目标与阶段依赖，自动生成无冲突的多阶段排期；当核心专家满载形成瓶颈时，智能拆解为「专家轻度把关 + 新人主力执行」，既破除卡点又让新人在实战中沉淀能力证明；遇到临时请假或上游延期，秒级全局透视卡点并做最小扰动重排，稳稳守住交付日。

<a id="产品界面"></a>

## 产品界面

<p align="center">
  <a href="docs/assets/readme/05-capacity-workload-zh.png">
    <img src="docs/assets/readme/05-capacity-workload-zh.png" alt="实时团队弹性负载与远期余量预测（简体中文桌面界面）" width="100%" />
  </a>
  <br />
  <sub><strong>实时弹性负载与远期余量预测</strong> — 一眼看清每周投入、弹性缓冲空间与真正可承接新任务的排期窗口。</sub>
</p>

<table>
  <tr>
    <td width="50%" align="center">
      <a href="docs/assets/readme/07-assistant-zh.png"><img src="docs/assets/readme/07-assistant-zh.png" alt="双语 AI 工作助手（中文界面）" /></a><br />
      <sub><strong>双语 AI 工作助手</strong> — 用大白话直接问「谁会、谁有空」，几秒给出有工作事实支撑的候选人推荐。</sub>
    </td>
    <td width="50%" align="center">
      <a href="docs/assets/readme/08-cross-team-project-zh.png"><img src="docs/assets/readme/08-cross-team-project-zh.png" alt="跨部门多角色项目排期（中文界面）" /></a><br />
      <sub><strong>跨部门多角色项目排期</strong> — 统筹多部门分阶段角色需求、前置依赖、最早启动时间与变更影响提示。</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="docs/assets/readme/03-my-profile-zh.png"><img src="docs/assets/readme/03-my-profile-zh.png" alt="能力档案（中文界面）" /></a><br />
      <sub><strong>可追溯的能力档案</strong> — 从真实交付中持续沉淀能力证明，告别繁琐手工填表。</sub>
    </td>
    <td width="50%" align="center">
      <a href="docs/assets/readme/04-reviews-zh.png"><img src="docs/assets/readme/04-reviews-zh.png" alt="待审批中心（中文界面）" /></a><br />
      <sub><strong>待审批中心</strong> — 在同一队列对比并一键确认画像更新、负荷调整与跨部门排期方案。</sub>
    </td>
  </tr>
</table>

<a id="接入生态"></a>

## 接入生态

> [!NOTE]
> **无需配置 API Key 即可体验核心功能。** 能力档案、审批确认、弹性负载视图、跨部门隐私排期与多角色项目管理均开箱即用。**所有 IM 通道均无需公网入站回调地址**，内网私有化环境即可直连。

| 类别 | 支持范围 | 状态与说明 |
| :--- | :--- | :--- |
| **数据源** | **Jira Cloud**（API Token）、**Jira Data Center**（PAT / 账号密码）、**CSV / XLSX** 工作记录与花名册导入 | ✅ **现已可用** — 支持定时增量同步与一键导入 |
| **协同入口** | **Web 工作台**（EN / 简体中文）、**飞书**（出站长连接 + 交互确认卡）、**企业微信**（出站长连接 + 私聊助手与审批提醒）、**Slack**（Socket Mode + Block Kit 画像确认卡与私聊附件） | ✅ **现已可用** — 均无需公网入站回调，填入企业应用凭据即可接入 |
| **规划中入口** | **Microsoft Teams** | 🚧 **即将支持** |
| **AI 模型提供方（云端 API）** | **OpenAI**、**Anthropic Claude**（API Key）、**DeepSeek**、**通义千问 · 阿里云百炼**（中国/新加坡/美国区）、**Moonshot · Kimi**（国际版、中国版、Kimi Coding）、**OpenRouter** | ✅ **现已可用** — 按企业在网页端「管理 → 模型」配置，密钥加密存储 |
| **本地 / 兼容 / 订阅模型** | **Ollama**（本地或自建服务）、**OpenAI 兼容端点**（自定义 `http`/`https` 接口）、**ChatGPT 订阅**（OAuth 登录） | ✅ **现已可用** — 按需开启，随用随配 |

<a id="快速开始"></a>

## 快速开始

确保本地已安装 Docker 与 Docker Compose（`>= 2.24.4`），建议预留至少 **20 GiB** 可用磁盘空间（低于 15 GiB 请勿构建）。首次启动构建通常耗时 **3–8 分钟**，后续重启可在数秒内完成。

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

## 文档索引与许可证

- **使用与开发文档：** [文档索引](docs/README.md) · [English Docs Index](docs/README_EN.md) · [开发指南（EN / ZH）](docs/development.md) · [生产部署指南](docs/deploy.md) · [Docker Compose 快速说明](docs/deployment-docker-compose.md) · [管理员指南](docs/admin-guide.md) · [经理指南](docs/manager-guide.md) · [员工指南](docs/employee-guide.md) · [扩展开发指南](docs/extending.md)
- **许可证：** 本项目按 [Apache License 2.0](LICENSE) 开源（见 [NOTICE](NOTICE)），并保留上游 [MIT 许可证说明](licenses/full-stack-fastapi-template-MIT.txt)。第三方依赖核验说明见[依赖许可证核验](docs/licenses.md)。

<a id="社区与贡献"></a>

## 社区与贡献

- **讨论与问答：** 部署咨询、场景交流与功能探讨请前往 [GitHub Discussions](https://github.com/GSX-Eis/OrgPace/discussions)。
- **缺陷反馈与需求建议：** 通过 [Issue 模板](https://github.com/GSX-Eis/OrgPace/issues/new/choose) 提交结构化反馈。
- **版本发布：** 在 [GitHub Releases](https://github.com/GSX-Eis/OrgPace/releases) 查看历史版本与变更说明。
- **参与贡献：** 提交代码或文档前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [行为准则](CODE_OF_CONDUCT.md)。
- **安全披露：** 如发现安全漏洞，请按 [SECURITY.md](SECURITY.md) 指引通过私密通道报告，勿在公开 Issue 中披露。
