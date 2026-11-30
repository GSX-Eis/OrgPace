<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/orgpace-logo-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/orgpace-logo-light.svg" />
    <img src="docs/assets/readme/orgpace-logo-light.svg" alt="OrgPace logo" width="72" height="72" />
  </picture>
</p>

<h1 align="center">Stop scheduling projects from guesswork spreadsheets.</h1>

<p align="center">
  <em>OrgPace is an open-source, self-hosted capability &amp; scheduling engine — turning real work into live team profiles, elastic capacity, and conflict-free cross-team delivery.</em>
</p>

<p align="center">
  <a href="#90s-demo">90s Demo</a> ·
  <a href="#highlights">Highlights</a> ·
  <a href="#product-tour">Product Tour</a> ·
  <a href="#integrations">Integrations</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#docs">Docs</a> ·
  <a href="#community">Community</a> ·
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

## Highlights

1. **Zero-form capability profiles, built from real work**
   Who truly excels at what shouldn't depend on hallway rumors or outdated HR spreadsheets. OrgPace connects directly to Jira, Excel, and CSV work logs to distill real deliveries into clear, traceable capability profiles — reviewed by employees, confirmed by managers, and continuously sharpened as projects ship.

2. **Ask who knows it and who's free — get an answer in seconds**
   Need someone strong to ship a new API over the next two weeks without pulling from overloaded folks? Skip the ten-tab hunt and endless group chats. Ask in plain English or Chinese inside the built-in assistant, Feishu, WeCom, or Slack, and get evidence-backed, week-level candidate recommendations in seconds.

3. **Human-first elastic capacity at a glance**
   Static plans packed to 100% shatter the moment priorities shift. OrgPace gives you an intuitive 8-week elastic workload view and forward headroom forecast that keeps regular commitments and buffer space visible — protecting senior experts from silent overload while showing leaders real windows for new work.

4. **Privacy-safe cross-team scheduling, confirmed with one click**
   The hardest part of cross-team staffing isn't scarcity — it's blind back-and-forth. Requesters share a goal and target window to see whether another team can take it on and how soon it can start, without exposing private individual calendars. Resource managers compare generated options — direct assignment, pairing a junior, or phased delivery — refine them, and confirm in the web workbench with one click.

5. **Auto-scheduling, expert-junior pairing, and lightweight re-planning**
   Enter project goals and phase dependencies to generate conflict-free multi-phase schedules automatically. When senior specialists hit full load, OrgPace splits work into light expert oversight paired with hands-on junior execution — clearing bottlenecks while building verifiable experience records. When leave or upstream delays strike, spot choke points globally in seconds and re-plan with minimal disruption.

<a id="product-tour"></a>

## Product Tour

<p align="center">
  <a href="docs/assets/readme/05-capacity-workload-en.png">
    <img src="docs/assets/readme/05-capacity-workload-en.png" alt="OrgPace Live Elastic Workload &amp; Forward Headroom (English)" width="100%" />
  </a>
  <br />
  <sub><strong>Live Elastic Workload &amp; Forward Headroom</strong> — Spot weekly allocations, protective capacity buffers, and open delivery windows across your team at a glance.</sub>
</p>

<table>
  <tr>
    <td width="50%" align="center">
      <a href="docs/assets/readme/07-assistant-en.png"><img src="docs/assets/readme/07-assistant-en.png" alt="Bilingual Work Assistant (English)" /></a><br />
      <sub><strong>Bilingual Work Assistant</strong> — Ask who has the skills and bandwidth in natural language, backed by real work history and live capacity.</sub>
    </td>
    <td width="50%" align="center">
      <a href="docs/assets/readme/08-cross-team-project-en.png"><img src="docs/assets/readme/08-cross-team-project-en.png" alt="Cross-Team Multi-Role Project Schedule (English)" /></a><br />
      <sub><strong>Cross-Team Multi-Role Scheduling</strong> — Coordinate phased department handoffs, dependencies, earliest start dates, and delay impact in one view.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="docs/assets/readme/03-my-profile-en.png"><img src="docs/assets/readme/03-my-profile-en.png" alt="Capability Profile (English)" /></a><br />
      <sub><strong>Traceable Capability Profiles</strong> — Surface verified strengths grounded in real deliveries, updated continuously without manual form-filling.</sub>
    </td>
    <td width="50%" align="center">
      <a href="docs/assets/readme/04-reviews-en.png"><img src="docs/assets/readme/04-reviews-en.png" alt="Unified Reviews Center (English)" /></a><br />
      <sub><strong>Unified Reviews Center</strong> — Confirm capability updates, workload adjustments, and cross-team commitments in one structured queue.</sub>
    </td>
  </tr>
</table>

<a id="integrations"></a>

## Integrations &amp; Supported Models

> [!NOTE]
> **No API key is required to explore core features.** Capability profiles, approvals, elastic workload planning, cross-team feasibility checks, and project scheduling all work out of the box with zero LLM credentials. **All IM channels connect outbound without requiring a public inbound webhook URL.**

| Category | Supported Options | Status &amp; Notes |
| :--- | :--- | :--- |
| **Data Sources** | **Jira Cloud** (API Token), **Jira Data Center** (PAT / Basic Auth), **CSV / XLSX** work logs &amp; roster imports | ✅ **Available Now** — Scheduled incremental sync or one-click import |
| **Collaboration Channels** | **Web Workbench** (`EN / 简体中文`), **Feishu** (outbound persistent connection + interactive cards), **WeCom** (outbound persistent connection + DM assistant &amp; prompts), **Slack** (Socket Mode + Block Kit confirmation cards &amp; DM attachments) | ✅ **Available Now** — Outbound connections; no public inbound webhook required |
| **Upcoming Channels** | **Microsoft Teams** | 🚧 **Coming Next** |
| **AI Model Providers (Cloud API)** | **OpenAI**, **Anthropic Claude** (API key), **DeepSeek**, **Qwen / Alibaba Bailian** (CN / SG / US endpoints), **Moonshot / Kimi** (International, China, Kimi Coding), **OpenRouter** | ✅ **Available Now** — Configured per organization in **Admin → Models**; encrypted at rest |
| **Local / Custom / Subscription Models** | **Ollama** (self-hosted/local), **OpenAI-compatible APIs** (custom `http`/`https` endpoints), **ChatGPT Subscription** (OAuth login) | ✅ **Available Now** — Optional; enable whenever your team needs AI drafting or assistant chat |

<a id="quick-start"></a>

## Quick Start

Spin up OrgPace locally in minutes with Docker and Docker Compose (`>= 2.24.4`). Recommend at least **20 GiB** of free disk space (avoid building with `< 15 GiB` free). The first build typically takes **3–8 minutes**; subsequent restarts take seconds.

```bash
git clone https://github.com/GSX-Eis/OrgPace.git
cd OrgPace
cp .env.example .env
docker compose up -d --wait
```

> **Note:** `.env.example` starts OrgPace for local evaluation with ready-to-use demo data. When deploying to a production or internet-facing server, initialize secrets with `./install.sh` and follow the [Production Deployment Guide](docs/deploy.md) (`ZH`).

Open **<http://localhost:8000>** in your browser (switch between `中文 / EN` anytime from the top-right corner). Run `docker compose down` to stop while keeping data, or `docker compose down -v` to reset the local demo database.

<details>
<summary>Demo Accounts (automatically seeded with <code>.env.example</code>)</summary>

All organizations, members, and work records in `examples/demo-org/` are 100% synthetic:

| Role | Email | Password |
| :--- | :--- | :--- |
| **Org Admin** | `admin@demo.example.com` | `demo-password-2026` |
| **Department Manager** | `manager.platform@demo.example.com` | `demo-password-2026` |
| **Employee** | `employee.platform@demo.example.com` | `demo-password-2026` |
| **Platform Superuser** | `admin@example.com` | `changethis` |

</details>

<a id="docs"></a>

## Documentation &amp; License

- **Documentation:** [English Docs Index](docs/README_EN.md) · [中文文档索引 (`ZH`)](docs/README.md) · [Development Guide (`EN / ZH`)](docs/development.md) · [Production Deployment (`ZH`)](docs/deploy.md) · [Docker Compose Guide (`ZH`)](docs/deployment-docker-compose.md) · [Admin Guide (`ZH`)](docs/admin-guide.md) · [Manager Guide (`ZH`)](docs/manager-guide.md) · [Employee Guide (`ZH`)](docs/employee-guide.md) · [Extending Guide (`ZH`)](docs/extending.md)
- **License:** Licensed under the [Apache License 2.0](LICENSE) (see [NOTICE](NOTICE)), retaining upstream [MIT attribution](licenses/full-stack-fastapi-template-MIT.txt). Third-party dependency verification details are documented in [docs/licenses.md](docs/licenses.md) (`ZH`).

<a id="community"></a>

## Community &amp; Contributing

- **Discussions &amp; Q&amp;A:** Ask deployment questions, share feedback, or discuss workflow ideas in [GitHub Discussions](https://github.com/GSX-Eis/OrgPace/discussions).
- **Issues &amp; Feature Requests:** Report bugs or propose features via our [Issue Templates](https://github.com/GSX-Eis/OrgPace/issues/new/choose).
- **Releases:** Track version updates and changelogs on [GitHub Releases](https://github.com/GSX-Eis/OrgPace/releases).
- **Contributing:** Read [CONTRIBUTING.md](CONTRIBUTING.md) and our [Code of Conduct](CODE_OF_CONDUCT.md) before opening a pull request.
- **Security:** Please report vulnerabilities privately following [SECURITY.md](SECURITY.md).
