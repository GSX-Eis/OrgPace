<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/orgpace-logo-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/orgpace-logo-light.svg" />
    <img src="docs/assets/readme/orgpace-logo-light.svg" alt="OrgPace logo" width="72" height="72" />
  </picture>
</p>

<h1 align="center">OrgPace</h1>

<p align="center">
  <strong>Stop scheduling projects from guesswork spreadsheets.</strong><br />
  An open-source, self-hosted capability &amp; scheduling engine — turning real work into live team profiles, elastic capacity, and conflict-free cross-team delivery.
</p>

<p align="center">
  <a href="#90s-demo">🎬 90s Demo</a> ·
  <a href="#highlights">✨ Highlights</a> ·
  <a href="#integrations">🔌 Integrations &amp; AI</a> ·
  <a href="#quick-start">🚀 Quick Start</a> ·
  <a href="#docs">📚 Docs</a> ·
  <a href="#community">💬 Community</a> ·
  <a href="README_CN.md">简体中文</a>
</p>

<p align="center">
  <a href="https://github.com/GSX-Eis/OrgPace/releases"><img src="https://img.shields.io/github/v/release/GSX-Eis/OrgPace?label=Release&amp;color=2563EB" alt="Release" /></a>
  <a href="https://github.com/GSX-Eis/OrgPace/actions/workflows/test-backend.yml"><img src="https://img.shields.io/github/actions/workflow/status/GSX-Eis/OrgPace/test-backend.yml?branch=master&amp;label=CI" alt="CI Status" /></a>
  <a href="https://github.com/GSX-Eis/OrgPace/actions/workflows/test-docker-compose.yml"><img src="https://img.shields.io/github/actions/workflow/status/GSX-Eis/OrgPace/test-docker-compose.yml?branch=master&amp;label=Deploy%20Check" alt="Deploy Check Status" /></a>
  <a href="https://github.com/GSX-Eis/OrgPace/commits/master"><img src="https://img.shields.io/github/last-commit/GSX-Eis/OrgPace/master?label=Last%20Commit" alt="Last Commit" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-blue.svg" alt="Apache-2.0 License" /></a>
  <img src="https://img.shields.io/badge/Self--Hosted-Docker%20Compose-2496ED.svg" alt="Self-Hosted with Docker Compose" />
  <img src="https://img.shields.io/badge/Bilingual-EN%20%2F%20%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-0EA5E9.svg" alt="Bilingual EN and ZH" />
</p>

<a id="90s-demo"></a>

https://github.com/user-attachments/assets/c7d4a1d5-883c-410e-8ed3-0ec6eef90d0c

<p align="center"><em>Where did the project stall? Do we have real capacity? What if plans shift? — Let OrgPace schedule it.</em></p>

<a id="highlights"></a>

## ✨ Highlights

### 1. 🧩 Real Work to Capability Profiles · 💬 Ask Who Knows &amp; Who's Free

![Real work to capability profiles and instant staffing lookup](docs/assets/readme/diagram-01-capability-loop-en.svg)

- 📥 **Zero-form profiles**: Connect Jira, Excel, or CSV logs so real deliveries become traceable capability records — reviewed by employees and confirmed by managers.
- 💬 **Ask in plain language**: Query the **Web AI Assistant, Slack, or Feishu** for week-level, evidence-backed candidate matches in seconds.

### 2. 📊 8-Week Elastic Capacity · 🔒 Privacy-Safe Cross-Team Scheduling

![8-week elastic capacity and privacy-safe cross-team scheduling](docs/assets/readme/diagram-02-elastic-privacy-en.svg)

- 🛡️ **Protect core experts**: Visualize regular commitments and buffer headroom over an 8-week horizon so hidden overload never sneaks in.
- 🤝 **Cross-team staffing without snooping**: Requesters only see feasibility and earliest start date; resource managers compare options and **confirm in the web workbench with one click**.

### 3. ⚡ Auto-Scheduling · 🎓 Expert-Junior Pairing · 🔄 Lightweight Re-Planning

![Auto-scheduling, expert-junior pairing, and lightweight re-planning](docs/assets/readme/diagram-03-schedule-replan-en.svg)

- 🗓️ **Conflict-free multi-phase plans**: Turn project goals and dependencies into ready-to-run timelines automatically.
- 🎓 **Break single-expert bottlenecks**: Split overloaded senior roles into light expert oversight paired with hands-on junior execution.
- 🔄 **Minimal-disruption re-planning**: Absorb leave or upstream delays in seconds while protecting target delivery dates.

<a id="integrations"></a>

## 🔌 Integrations &amp; AI

> [!NOTE]
> **No API key is required to explore core features.** **All IM channels connect outbound with no public inbound webhook URL.**

| Category | Supported Now |
| :--- | :--- |
| 📂 **Data Sources** | **Jira Cloud** (API Token) · **Jira Data Center** (PAT / Basic Auth) · **Excel (`.xlsx`)** · **CSV** |
| 💬 **Collaboration Channels** | **Web Workbench (`EN / 简体中文`)** · **Slack** (Socket Mode + Block Kit profile confirmation cards &amp; DM attachments) · **Feishu** (outbound persistent connection + interactive cards) · **WeCom** (outbound persistent connection + DM assistant &amp; approval reminders) |
| 🔑 **AI Subscription (OAuth)** | **ChatGPT / OpenAI Codex Subscription** (OAuth login, no separate API credits required) |
| ☁️ **Cloud Model APIs** | **OpenAI** · **Anthropic Claude** (API Key) · **DeepSeek** · **Kimi / Moonshot** (Global / China / **Kimi Coding**) · **Qwen / Alibaba Bailian** (CN / SG / US) · **OpenRouter** (configured per organization in **Settings → Models**, encrypted at rest) |
| 🖥️ **Local &amp; Custom Models** | **Ollama** (local or self-hosted) · **OpenAI-Compatible API** (any `http`/`https` endpoint; configure only when enabling AI drafting or assistant chat) |

<a id="quick-start"></a>

## 🚀 Quick Start

Spin up OrgPace locally in minutes with Docker and Docker Compose (`>= 2.24.4`). Recommend at least **20 GiB** of free disk space (avoid building with `< 15 GiB` free). First build typically takes **3–8 minutes**; restarts take seconds.

```bash
git clone https://github.com/GSX-Eis/OrgPace.git
cd OrgPace
cp .env.example .env
docker compose up -d --wait
```

> **Note:** `.env.example` starts OrgPace locally with ready-to-use synthetic demo data. For production or internet-facing servers, initialize secrets with `./install.sh` and follow [docs/deploy.md](docs/deploy.md) (`ZH`).

Open **<http://localhost:8000>** in your browser (switch `中文 / EN` anytime from the top-right corner). Run `docker compose down` to stop while keeping data, or `docker compose down -v` to reset the demo database.

<details>
<summary>Demo Accounts (seeded automatically with <code>.env.example</code>)</summary>

All organizations, members, and work records in `examples/demo-org/` are 100% synthetic:

| Role | Email | Password |
| :--- | :--- | :--- |
| **Org Admin** | `admin@demo.example.com` | `demo-password-2026` |
| **Department Manager** | `manager.platform@demo.example.com` | `demo-password-2026` |
| **Employee** | `employee.platform@demo.example.com` | `demo-password-2026` |
| **Platform Superuser** | `admin@example.com` | `changethis` |

</details>

<a id="docs"></a>

## 📚 Documentation &amp; License

- **Documentation:** [English Docs Index](docs/README_EN.md) · [中文文档索引 (`ZH`)](docs/README.md) · [Development Guide (`EN / ZH`)](docs/development.md) · [Production Deployment (`ZH`)](docs/deploy.md) · [Docker Compose Guide (`ZH`)](docs/deployment-docker-compose.md) · [Admin Guide (`ZH`)](docs/admin-guide.md) · [Manager Guide (`ZH`)](docs/manager-guide.md) · [Employee Guide (`ZH`)](docs/employee-guide.md) · [Extending Guide (`ZH`)](docs/extending.md)
- **License:** Licensed under the [Apache License 2.0](LICENSE) (see [NOTICE](NOTICE)), retaining upstream [MIT attribution](licenses/full-stack-fastapi-template-MIT.txt). Third-party dependency details are in [docs/licenses.md](docs/licenses.md) (`ZH`).

<a id="community"></a>

## 💬 Community &amp; Contributing

- **Discussions &amp; Q&amp;A:** Ask questions, share feedback, or discuss workflow ideas in [GitHub Discussions](https://github.com/GSX-Eis/OrgPace/discussions).
- **Issues &amp; Feature Requests:** Report bugs or propose features via our [Issue Templates](https://github.com/GSX-Eis/OrgPace/issues/new/choose).
- **Releases:** Track version updates and changelogs on [GitHub Releases](https://github.com/GSX-Eis/OrgPace/releases).
- **Contributing:** Read [CONTRIBUTING.md](CONTRIBUTING.md) and our [Code of Conduct](CODE_OF_CONDUCT.md) before opening a pull request.
- **Security:** Please report vulnerabilities privately following [SECURITY.md](SECURITY.md).
