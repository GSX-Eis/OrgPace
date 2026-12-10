# Phase 4 智能规划与默认切流验收清单

本文档归纳 Phase 4（微内核协作规划大脑与默认切流）上线后可验证的能力边界、双模式矩阵与 `nere236` 按需实环境验收步骤。

## 1. Phase 4 核心能力范围
- **一站式 Goal 创建与动态拆活**：支持在 `/assistant` 对话中通过 `new_goal` 一次性提出新目标、动态工作项、依赖与结对建议，先生成大白话网页确认卡（`/collab?draft=...`），用户确认后原子落库生效。
- **瓶颈诊断与跨 Goal 联动置换**：基于沙盒推演自动识别关键能力瓶颈与可用人手；多目标联动调整通过 `patch_group_id` 组提交，全部同意同步生效，任一拒绝/过期/撤回整组回滚并对外隐藏私人拒绝理由。
- **RT Feedback 自动预警与一键最小重排**：员工请假或负荷变动触发后台实时评估；预警站内信经脱敏授权跳转至 `/assistant?collab_goal=<id>&rt_event=<tok>`，提供一键只读重排草稿生成，确认前零静默修改。
- **默认切流与旧入口退役收敛**：协同空间以 `/collab` 为默认主工作台；原 `/capacity` 下历史需求/项目/借调/旧规划/延期审批等退役入口已下线并平滑重定向至 `/collab`（或 `/reviews?type=workload` / `/capacity?tab=mine`）；`/capacity` 仅保留个人/团队负荷、请假、周负荷沿用与 26 周预测策略且保持 100% 可写。

## 2. 双模式（Visibility × Approval）验证矩阵

| 可见范围模式 | 确认路由模式 | 预期行为与脱敏边界 |
| :--- | :--- | :--- |
| `open` | `direct_consent` | 跨部门可见排期明细与能力负载；涉事成员本人直接同意/拒绝，`patch_group_id` 任意拒绝整组回滚，私人理由仅本人可见。 |
| `open` | `manager_routed` | 跨部门确认按管辖与目标角色双轨路由至部门经理与本人共同确认；能力/工作交集仍受只读核验保护。 |
| `department_scoped` | `direct_consent` | 跨部门明细与人名脱敏为统计结论/匿名阶段；未授权 RT 预警跳转仅加载脱敏上下文且不泄露跨部门私有信息。 |
| `department_scoped` | `manager_routed` | 部门隔离与经理审批双约束生效；Bot 工具 `inspect_graph` / `submit_patch_for_confirmation` 遇到跨部门受限信息返回 `withheld` 提示而非越权生成承诺。 |

## 3. 按需 `nere236` 实环境验收检查项
1. **默认导航核验**：以管理员及部门经理登录，确认侧边栏「协作」空间优先展示「目标与协作 (`/collab`)」与「AI 助手 (`/assistant`)」。
2. **旧入口重定向与个人/团队负荷可写核验**：访问历史协同/规划书签（如 `/capacity?tab=outgoing`、`/capacity?tab=projects`）确认平滑重定向至 `/collab`（`tab=assignments` 跳转 `mine`、`tab=approvals` 跳转 `/reviews?type=workload`）无 404/白屏报错；在 `/capacity` 默认团队视图与 `/capacity?tab=mine` 确认个人周负荷申报、请假、预测与负荷修正入口正常可用。
3. **RT Feedback 端到端链路**：在测试协作目标为员工录入重叠排期并申报请假，等待站内信收到协作预警通知，点击跳转助手后验证预警横幅与一键最小重排确认卡生成，核验提交前既有承诺保持不变。
