# ADR-0058：外围双策略切面、员工隐私不变量与旧表五阶段退役

状态：拟采纳（NERE-1653 / NERE-1654 Phase 1 架构冻结，2026-11-29）。
依据：`NERE-6` E8、E21、E27(1)/(7)、E39(6)、E41（D-024）、E51、E52、E54、E55（2026-11-29 大古正式确认选项 A，2026-12-03 `NERE-1999` 强化本人同意红线）。配套微内核架构见 [ADR-0057](0057-scheduling-microkernel.md)。

## 背景

[ADR-0057](0057-scheduling-microkernel.md) 将调度内核抽离为彻底去部门化、零权限、零 DB 的纯内存微内核 `scheduling_core`。但真实企业落地仍必须满足五条不可违反的平台契约：多租户与跨部门隐私隔离（E8 / E52）、非技术用户低门槛交互、员工拒绝协作的心理安全保护（E27(7) / E39(6)）、画像系统独立可开关（E27(1)），以及现网 `capacity_*` / `planning_*` 存量表与代码的零丢数平滑退役。

本 ADR 冻结微内核之外的「命令式策略外壳（Policy Shell）」边界、代码库实核的 **23 张存量表**逐表处置清单及 Phase 1–5 演进与退役风控方案。

## 决策总览

### 1. 外围双策略切面（Policy Shell）

所有租户隔离（`org_id` + 复合外键）、服务端 `Principal` 管辖范围计算（E8）、数据脱敏与审批路由一律由内核外围的组合/应用层切面负责，在企业设置（`capacity_setting` 于 Phase 2 扩展策略字段）中显式配置，**绝不反向渗入 `scheduling_core`**：

| 策略切面 | 可选模式 | 外围行为边界 |
| --- | --- | --- |
| `VisibilityPolicy` | `open`（扁平透明） / `department_scoped`（部门隔离） | `open` 模式下授权协同方可见 `Person` 姓名、能力匹配、排期与余量；`department_scoped` 模式下继承 E8 / E52 / E54(2) 分层边界——**普通跨部门发起方**仅见聚合可行性结论与脱敏排期阶段（`schedule_phases`），隐去他部门人名、员工 ID、匹配人数及个人负荷明细；**获授权的全局规划角色**（企业管理员、获授权跨部门项目负责人）与**本部门及管辖下级部门经理**沿用服务端既有 `Principal` 在授权范围内读取明细并按 `Person` 排期，仍严守租户隔离与拒绝隐私红线 |
| `ApprovalPolicy` | `direct_consent`（本人直签） / `manager_routed`（管辖审批） | `direct_consent` 由被分配员工本人确认承诺；`manager_routed` 依据 `GraphPatch` 涉及人员的组织归属动态路由管辖经理与员工本人确认。**选项 A 强约束（NERE-1999）**：无论 `direct_consent` 或 `manager_routed`，只要协作补丁涉及任何非发起人本人的员工，一律必须经该员工本人确认（`SELF_CONSENT`），禁止管辖经理跳过下属本人确认直接生效，仅保留零人员纯工作项编辑时目标负责人的直接生效语义。两种模式均严守 E21 / E39(2)「**任何人都不能批准自己的请求**」 |

### 2. 非技术用户大白话交互口径

- 底层全部变更收敛为统一 `GraphPatch`，但网页工作台、内置机器人与 IM 确认卡必须面向非技术使用者采用大白话场景语言（如「请假调整」「延期确认」「协作邀请」「负荷提示」），**严禁向终端用户暴露 `WorldGraph`、`GraphPatch`、`RelationEdge`、`CommitmentEdge` 等内部图论术语**。
- 沿用「AI 不替人做承诺」（E27(4)）及「协作、负荷调整、延期审批与方案接受仅限网页端」（NERE-1123 方案 A）交互边界。

### 3. 员工心理安全与拒绝隐私不变量（E27(7) / E39(6)）

- 员工本人拒绝跨部门借调或协作邀请时，**拒绝理由仅员工本人可见**；对外（发起方、目标经理、协作者与汇总视图）一律仅展示「未达成」（或等价中性状态）。
- 员工的拒绝行为与拒绝理由**严禁写入 `evidence` 表、`profile_claim` / `profile_version` 正式画像，或用于任何绩效考核、能力评分与负荷排名**。

### 4. 画像系统独立可开关与只读边界（E27(1)）

- L0 画像域（`profile`、`evidence`、`capability`、`org`）与代码保持对协作/调度模块 **零依赖**；协作/调度模块沿用 E27(1) 默认关闭策略，企业在设置中关闭该模块时，画像平台 100% 独立无感运行。
- `scheduling_core` 仅以只读方式消费已整理的能力等级与状态（`confirmed` / `tentative` / `unverified`），不读取聊天原文或受限自述文本；`PersonNode.collaboration_history` 仅从现有 `work_event` 与 Phase 2 后的 `collab_commitment` 只读派生为无序 `person_id` 集合，不打分、不排序。

### 5. 存量 23 张表逐表清点与去向（零遗漏核查）

经逐行核查当前代码库 `backend/app/domains/capacity/models.py`（20 张表）与 `backend/app/domains/planning/models.py`（3 张表），现网实际共存在 **23 张 `capacity_*` / `planning_*` 表**。

> **与「19 张旧表」概览口径的对齐说明**：E55 概览及前期规划简述中的「19 张旧表」为早期按主干实体族口头归并的概览口径（E55 正文已按表族简写并明确 13 表退役）。本 ADR 不采信口头概览，直接以代码库实际 `__tablename__` 逐表锁定全部 **23 张表**的保留或退役边界，确保零遗漏、零悬空外键：

| 类别 | 数量 | 精确表名清单（代码库 `__tablename__`） | 处置与备注 |
| --- | --- | --- | --- |
| **永久保留 · 个人可用性与预测底座** | **8 张** | `capacity_setting`、`capacity_week`、`capacity_unavailability`、`capacity_week_forecast`、`capacity_forecast_policy`、`capacity_forecast_event`、`capacity_carry_over`、`capacity_carry_over_item` | 作为 `Person.Availability` 长期底座（NERE-1316 / NERE-1373），继续执行 70%/30% 配额弹性、26 周确定性预测与零历史未确认铁律；`capacity_setting` 于 Phase 2 扩展双策略字段 |
| **永久保留 · 负荷修正与收件箱入口** | **2 张** | `capacity_workload_request`、`capacity_inbox_link` | 保留个人负荷修正流程与收件箱关联入口；注意 `capacity_inbox_link` 现存外键 `fk_capacity_inbox_link_extension_request`（字段 `extension_request_id` 指向 `capacity_extension_request`），**必须在 Batch 5b Drop 旧表前解除该外键关联** |
| **分两批退役的旧表** | **13 张** | `capacity_project`、`capacity_demand`、`capacity_demand_dependency`、`capacity_demand_event`、`capacity_assignment`、`capacity_assignment_task`、`capacity_extension_request`、`capacity_proposal`、`capacity_proposal_line`、`capacity_approval`、`planning_case`、`planning_snapshot`、`planning_option` | 随旧部门需求/提议/借调/延期及旧 `planning` 模块分两批安全退役（见下节 Batch 5a / 5b） |

**Phase 2 新增 6 张极简微内核持久化表清单**（均带 `org_id` 与租户复合外键）：
`collab_goal`、`collab_work`、`collab_relation`、`collab_commitment`、`collab_patch`、`collab_patch_approval`。

### 6. Phase 1–5 演进路线与退役迁移风控

| 阶段 | 核心交付与风控边界 |
| --- | --- |
| **Phase 1**（NERE-1653，当前） | 冻结 ADR-0057/0058；落地纯内存 `scheduling_core`（四对象、`GraphPatch`、校验器、三大投影、`CpSatGraphSolver`）与 AST 门禁；通过 14 案历史争夺评测集与新协作场景验真。**0 迁移、0 改旧业务代码与路由、0 删旧测** |
| **Phase 2** | 新增 6 张 `collab_*` 极简表（单一 head Alembic 迁移）、统一 `CommitGate` 事务写入门禁与外围双策略外壳（`VisibilityPolicy` / `ApprovalPolicy`） |
| **Phase 3** | `bot/tools.py` 协同工具收敛为 6 个图原语（严守 [ADR-0044](0044-manager-tool-definition-limit.md) ≤ 29 顶层工具定义上限）；落地 `/collab/outputs/{schedule,workload,dependency}`、`/collab/feasibility` 与双语三视图工作台 |
| **Phase 4** | 默认切流至新微内核并冻结旧 `capacity_demand` 写入入口；完成双策略模式越权对抗探针与 `nere236` 非技术用户实境验收 |
| **Phase 5 · Batch 5a** | **删代码保表**：移除旧部门需求/项目/提议/借调/延期及旧 `planning` 的业务代码、API 路由、前端组件及失效旧测（同步更新受影响测试）；**暂保留 13 张旧表结构与历史数据**以防回滚丢数；保持全库后端覆盖率 ≥ 90% 且基线棘轮零新增失败 |
| **Phase 5 · Batch 5b** | **独立 Alembic Drop 迁移 + E41/D-024 数据检查锁**（不在 Phase 1 提前实现迁移）：经生产/长期环境观测稳定后发起独立清理迁移——在同一事务内对目标 13 张表及 `capacity_inbox_link` 加 `ACCESS EXCLUSIVE` 锁，在任何解绑、`DELETE` 或 Drop 表操作之前逐表检查**全部**将被清理的未归档协商、审批、承诺及审计历史（含已完成、关闭、拒绝、过期、失败等所有终态与非终态记录，绝不因状态已结束而放宽）以及待解绑的 `extension_request_id` 关联；若缺失已核验的归档/恢复保障，立即报错中止并完整回滚迁移事务；确认安全后先解除 `fk_capacity_inbox_link_extension_request` 外键约束，再按外键拓扑逆序 Drop 上述 13 张旧表 |

**回滚与往返方案**：
- Batch 5a 期间若需紧急回退，由于 13 张旧表与存量数据完整保留，仅回退代码提交即可恢复旧链路；
- Batch 5b 执行前必须先在部署侧完成只读备份并在迁移事务内加锁复核：安全空库或仅含无不可逆损失兼容数据的环境，允许 `downgrade()` 重建空表与外键结构完成可逆往返；一旦存在不可逆历史记录或数据完整性风险，迁移与降级均须直接报错拒绝破坏性操作，完整保留数据库现状与审计历史。

## 收益、代价与风险

- **收益**：在单一去部门化内核之上通过可配置切面同时兼容扁平协作、E8/E52 部门隔离与 E54 全局规划角色；8+2 张个人容量与预测表零迁移平滑继承；Batch 5a/5b 两段式退役消除大重构期「删码即丢库、无法回滚」的系统性风险。
- **代价与风险**：
  - Phase 2–4 过渡期内新旧模型并存，需通过 Phase 4 冻结旧写入入口与门禁测试防范双写口径分裂；
  - Batch 5b Drop 表迁移受 E41/D-024 全状态加锁校验门禁保护，缺失已核验归档保障时将阻断执行，且已清理的历史旧表数据不可通过常规 `downgrade()` 自动还原。
