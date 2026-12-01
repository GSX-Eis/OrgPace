# ADR-0057：去部门化纯内存调度微内核

状态：拟采纳（NERE-1653 / NERE-1654 Phase 1 架构冻结，2026-11-29）。
依据：`NERE-6` E54（以人为核心的规划架构）与 E55（2026-11-29 大古正式确认选项 A：向去部门化纯函数微内核演进）。相关前置决策：[ADR-0045](0045-capacity-module.md)、[ADR-0046](0046-agent-planning-capacity.md)、[ADR-0054](0054-solver-port.md)。

## 背景

既有协调与规划架构（`capacity` + `planning`）围绕「部门资源池 + 预先定义的岗位需求单（`CapacityDemand`）」建模，强绑定 `requesting_department_id` / `target_department_id` 与固定的人数/比例槽位。该模式在以下场景存在结构性摩擦：

1. **动态协作与跨部门组队受限**：同一目标往往需要按候选人的复合能力与实际档期动态拆活（例如「资深骨干低比例指导 + 新人高比例执行」或跨团队直接协同），而非预先按部门锁死人数；
2. **多视图口径割裂风险**：排期、个人周负载、逻辑依赖与同人资源竞争若由不同查询各自拼装，容易在推演与反馈调整时出现数据不一致；
3. **重型耦合与测试成本**：模拟计算与数据库会话、权限过滤交织，难以在纯内存中执行毫秒级多轮 What-if 推演。

为此，Phase 1 采用 **Functional Core, Imperative Shell** 范式，先把纯内存调度微内核在独立零依赖包中冻结并验证成立（0 迁移、0 修改旧业务代码），外围策略与旧模块退役另见 [ADR-0058](0058-policy-shell-and-retirement.md)。

## 决策总览

### 1. 独立纯计算包与 L0 架构定位

- 在后端新建独立包 `backend/app/domains/scheduling_core/`，并在 `backend/tests/test_domain_layer_architecture.py` 的 `LAYER_BY_DOMAIN` 注册为 **`"scheduling_core": 0`**（L0 零外向依赖纯计算层）。
- 硬性约束：`result.edges.get("scheduling_core", set()) == set()`（不依赖任何其他 `app.domains.*` 包），且不在任何多节点强连通分量（SCC）中。

### 2. 四大不可变一等对象与 `WorldGraph`

所有核心数据类型均使用 Python 标准库 `@dataclass(frozen=True, slots=True)` 定义，严禁引入 Pydantic、SQLModel、SQLAlchemy 或 FastAPI 模型：

| 对象 | 核心字段与设计约束 |
| --- | --- |
| `PersonNode` | `person_id`、多维 `capabilities`（`CapabilityRecord`: `key`, `level`, `status: Literal["confirmed", "tentative", "unverified"]`, `evidence_count`, `latest_evidence_at`）、`weekly_availability`（`WeeklyAvailability`）、`active_commitments`（既有承诺，与图上承诺按 `commitment_id` 去重防双计）、`collaboration_history: frozenset[str]`（仅记录曾共同合作的 `person_id` 集合，严禁打分或排名）、`active: bool`、`organization_meta`（纯透传不可变元数据，**内核算子严禁读取或用于过滤**） |
| `GoalNode` | `goal_id`、`title`、`target_start`、`target_end`、`priority` |
| `WorkNode` | `work_id`、`goal_id`、`title`、`deliverable`、`required_capabilities`（`CapabilityRequirement`: `key`, `minimum_level`, `required`）、`window_start`、`window_end`、`work_kind`（`execution` / `co_design` / `review_mentoring` / `verification`）、`parent_work_id: str \| None`、`headcount`、`allocation_percent`（`None` 时全内核统一按 `DEFAULT_WORK_ALLOCATION_PERCENT = 70` 估算需求与求解） |
| `RelationEdge` & `CommitmentEdge` | `RelationEdge` 显式存储两类边：**`work_dependency`**（`finish_to_start` / `start_to_start`）与 **`person_collaboration`**（关联 `work_id`，含 `co_create` / `mentor_review` / `handoff` / `parallel`）；`CommitmentEdge` 表达 `person_id -> work_id` 的投入承诺（`allocation_percent`、`start_date`、`end_date`、`role_in_work`）。**第三类依赖 `resource_conflict` 绝不落静态边**，由纯函数按 `(person_id, week_start)` 实时派生 |

`WeeklyAvailability` 完整继承 [ADR-0046](0046-agent-planning-capacity.md)（NERE-1316）确立的 70%/30% 配额弹性模型与零历史诚实原则：
- `effective_regular_cap() = min(capacity_percent, regular_cap_percent)`（默认 `regular_cap_percent = 70`）；
- `effective_elastic_cap() = min(capacity_percent, elastic_cap_percent)`（默认 `elastic_cap_percent = 100`）；
- `effective_other() -> tuple[int | None, bool]` 严格遵守 `confirmed > manager_override > agent_auto` 优先级；若 `other_percent` 与 `forecast_other_percent` 均为 `None`，必须返回 `(None, False)`，严禁假装 0% 空闲。

`WorldGraph` 持有不可变集合 `people`、`goals`、`works`、`relations`、`commitments` 与 `capability_levels`（默认 `("junior", "mid", "senior", "expert")`）。

### 3. `GraphPatch` 不可变沙盒推演引擎

一切协同变更（新建任务、动态拆活/合并、老带新结构调整、人员替换、以及现实世界中断 `RT Feedback` 注入）统一收敛为不可变原语序列 `GraphPatch(ops, note)`，通过纯函数执行：

```python
apply_patch(graph: WorldGraph, patch: GraphPatch) -> WorldGraph
```

- **严格不可变与原子失败**：原 `graph` 永不被就地修改；多步 `op` 执行到中途任一步非法时立即抛出 `PatchError(ValueError)`，原 `graph` 保持 100% 完整，支持 Agent 单轮内毫秒级多分支 What-if 推演。
- **核心原语**：`AddWork`、`RemoveWork`（级联清理引用该 `work_id` 的悬挂 `RelationEdge` 与 `CommitmentEdge`）、`SplitWork`、`MergeWorks`、`ShiftWorkWindow`、`AddRelation`、`RemoveRelation`、`UpsertCommitment`、`RemoveCommitment`、`InjectRTFeedback`（覆盖 `leave` 请假扣减周 `capacity_percent` 并夹逼至 `[0, 100]`、`load_change`、`work_delay`、`person_offboard` 置 `active=False`）。

### 4. 确定性约束校验器 `validate(graph, *, allow_elastic=False, ...)`

`validate` 返回 `ValidationReport(verdict, hard_findings, soft_risks)`。判定优先级固定为：**存在任意 `hard_infeasible` → `"infeasible"`；否则存在任意 `hard_insufficient_data` → `"insufficient_data"`；否则 `"feasible"`**。软风险绝不降级 `verdict`。

- **5 类硬不变量（阻断）**：
  1. `over_capacity`：按 `(person_id, week_start)` 汇总 `WorldGraph.commitments`、去重后的 `PersonNode.active_commitments`、`effective_other()` 与 `external_committed_percent`，默认对照 `effective_regular_cap()`（`allow_elastic=True` 时对照 `effective_elastic_cap()`），超限时输出精确 `week_start` 与 `excess_percent`；
  2. `insufficient_data`：被分配的 `(person_id, week_start)` 缺失周可用性记录或 `effective_other()` 为 `(None, False)` 时诚实阻断；
  3. `dependency_cycle` & `dependency_time_inversion`：`work_dependency` 存在环路（DAG 检测），或 `finish_to_start` 不满足 `dst.window_start > src.window_end`、`start_to_start` 不满足 `dst.window_start >= src.window_start`；并校验单节点时间窗与投入比例合法性（`invalid_time_window` / `invalid_allocation`）；
  4. `inactive_person_assigned`：承诺指向 `active=False` 或不存在的 `person_id`；
  5. `work_decomposition_limit_exceeded`：单 `Goal` 下 `WorkNode` 数超过 `max_works_per_goal`，或 `parent_work_id` 嵌套深度超 `max_work_depth`（含成环），防止 LLM 幻觉拆碎任务。
- **4 类软风险标注（不硬阻断，不写死官僚比例阈值）**：
  1. `unverified_capability_with_mentor`：承担 `Work` 的人员对必需能力缺失、`status == "unverified"` 或等级不足，但在同一 `Work` 或直接父子 `Work` 上存在 `mentor_review` / `co_create` 协作边连接满足该能力的在职人员，且双方在该（或关联）`Work` 上的承诺时间窗存在重叠；
  2. `unverified_capability_solo`：存在上述必需能力缺口，但无满足条件的带教/共创协作者或双方承诺时间窗不重叠；
  3. `elastic_quota_used`：仅在 `allow_elastic=True`、该 `(person_id, week_start)` **未触发 `over_capacity`** 且总负载落在 `(regular_cap, elastic_cap]` 区间时标注 `elastic_used_percent`；物理超限判 `infeasible` 时严禁误报已用弹性；
  4. `forecast_basis_used`：使用预测基线（`used_forecast=True`）而非 `confirmed` 周值时输出温和提示。

### 5. 三大纯函数输出投影与 `diff_impact`

同一 `WorldGraph` 与零部门过滤的 `ProjectionScope`（仅含 `goal_ids`、`person_ids`、`window_start`、`window_end`、`allow_elastic`）驱动三类守恒一致的输出视图 $\text{Output}_i = F_i(\text{WorldGraph}, \text{Scope})$：

- `project_schedule(graph, scope) -> ScheduleProjection`：输出 `Goal -> Work -> Person(role_in_work, segments)` 集成排期、甘特分段、里程碑及各 `Goal` 的 `projected_delivery_date`；
- `project_workload(graph, scope) -> WorkloadProjection`：输出每人每周负载（常规/弹性分栏、`is_overloaded`、`is_insufficient_data`、`used_forecast` 及空闲窗口）、按能力维度的全局产能瓶颈汇总，以及跨界闲置已验证能力人员识别；
- `project_dependency(graph, scope) -> DependencyProjection`：合并 `work_dependencies`、`person_collaborations` 与实时派生的 `resource_conflicts`，计算逻辑关键路径（`logic_critical_path`，CPM）与资源受限关键路径（`resource_constrained_critical_path`）；遇到环路时安全置 `has_cycle=True` 返回空路径而非死循环；
- `diff_impact(before_graph, after_graph, scope) -> ImpactDiff`：精确对比注入 `RT Feedback` 或任意 `GraphPatch` 前后的直接与级联延期天数、新增逻辑阻塞链、新增同人 `resource_conflict` 阻塞链及新增校验阻断项（含 `new_overloaded_weeks`、`new_insufficient_data_weeks`、`inactive_assigned_works`、`inverted_dependencies`、`new_dependency_cycles`）。

### 6. `GraphSolverPort` 与 `CpSatGraphSolver` 适配

- 定义通用协议 `GraphSolverPort.solve(graph, *, allow_elastic=False, max_delay_weeks=8, current_week=None, timeout_seconds=10.0) -> SolveResult`，超时或未证明最优时抛出 `SolverIncompleteError(RuntimeError)`。`SolveResult.graph` 原样保留全部输入工作（含未配齐工作的原始需求窗口）、依赖事实与人员对象，同时提供纯派生方法 `SolveResult.filled_subgraph() -> WorldGraph`（按与 `WorldGraph.all_commitments()` 一致的全局 `commitment_id` 去重优先级同步过滤图级 `commitments` 与人员嵌套 `active_commitments`）返回仅含 `filled_work_ids` 及其内部边与承诺的可行子图。
- `CpSatGraphSolver` 复用现有依赖 `ortools==9.15.6755`（不新增第三方包），以确定性参数（`num_search_workers=1`、`random_seed=0`、`linearization_level=2`）联合建模多 `Work` 时间偏移、前置依赖（禁止在后继未配齐时由前置单独配齐/平移新造混合边倒挂）、多能力达标、`leave-relay` 两段接力合并、周容量与零历史保护；返回前强制对结果图执行 `validate(..., allow_elastic=allow_elastic)`，双端核验涉及已配齐工作（含 `dependency_time_inversion` 的 `source_work_id` / `target_work_id`）、已配齐占用 `(person_id, week_start)` 或成环已配齐节点的硬违反数为 `0`（仅排除非求解职责的 `work_decomposition_limit_exceeded`，保留纯未配齐输入自带违规），命中即抛出 `SolverIncompleteError`。

### 7. AST 零 DB / 零 HTTP / 零权限 / 零部门依赖硬门禁

由 `backend/tests/domains/scheduling_core/test_purity_gate.py` 扫描 `scheduling_core/` 下**全部 `*.py`**（含顶层、函数内延迟 import 与相对 import）：
- **禁止导入**：`sqlalchemy`、`sqlmodel`、`fastapi`、`starlette`、`psycopg`、`procrastinate`、`app.authz`、`app.api`、`app.core`、`app.models` 及除 `app.domains.scheduling_core` 外的任何 `app.*` 模块；
- **唯一第三方库例外**：包内仅 `cpsat_adapter.py` 允许 import `ortools`，其余模块必须保持 100% Python 标准库；
- **禁止部门语义渗入**：AST 拦截内核算子访问或读取 `department_id`、`department` 属性或基于 `organization_meta` 进行过滤；
- 门禁必须附带基于 `tmp_path` 注入违规 import 与部门属性访问的变异反例单测，防止门禁空转。

## 收益、代价与风险

- **收益**：核心推演、校验、三大投影与求解完全纯内存化，天然无 DB 事务锁与越权逻辑污染，支持单轮内快速 What-if 推演并从根本上消除多视图口径割裂；L0 独立包与 AST 门禁可在 CI 中毫秒级阻断退化耦合。
- **代价与风险**：
  - Phase 1 不带持久化与外围接口，需要 Phase 2–4 建设命令式外壳（[ADR-0058](0058-policy-shell-and-retirement.md)）才能承载真实业务流量；
  - 需通过既有 14 案历史争夺评测集全量对标验证 `CpSatGraphSolver` 效果不劣于现网基线，并通过 Spec-First 反例表锁定校验与投影边界。
