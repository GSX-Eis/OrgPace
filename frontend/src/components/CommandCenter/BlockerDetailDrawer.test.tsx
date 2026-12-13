import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { describe, test } from "node:test"

const frontendDir = path.resolve(import.meta.dirname, "../../..")

describe("CommandCenter BlockerDetailDrawer", () => {
  test("enforces redaction, permissions, terminal/healthy states, suggestion scoping, list-to-detail switch, and bilingual i18n", () => {
    const script = `import { mock } from "bun:test";
import { deepEqual, equal } from "node:assert/strict";
import { renderToStaticMarkup } from "react-dom/server";
const [R, RQ, CL, WP] = await Promise.all([import("react"), import("@tanstack/react-query"), import("./src/client/index.ts"), import("./src/components/Common/WorkbenchPrimitives.tsx")]);
let states = [], si = 0, calls = [], toasts = [];
mock.module("react", () => ({ ...R, useId: () => "bd-id", useState: (i) => { const x = si++; if (!(x in states)) states[x] = typeof i === "function" ? i() : i; return [states[x], (v) => { states[x] = typeof v === "function" ? v(states[x]) : v; }]; } }));
const i18n = (await import("./src/i18n/index.ts")).default;
await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
mock.module("sonner", () => ({ toast: { success: (m, o) => toasts.push({ kind: "ok", m, o }), error: (m) => toasts.push({ kind: "err", m }) } }));
mock.module("@/components/Common/WorkbenchPrimitives", () => ({ ...WP, SideDrawer: ({ open, title, children }) => open ? R.createElement("div", { "data-testid": "side-drawer" }, R.createElement("h2", null, title), children) : null }));
mock.module("@/components/CommandCenter/BlockerDrawerSubpanels", () => ({ BlockerDelayPanel: (p) => R.createElement("div", { "data-testid": "mock-delay-subpanel" }, p.projectId), BlockerWorkloadPanel: (p) => R.createElement("div", { "data-testid": "mock-workload-subpanel" }, p.projectId) }));
mock.module("@tanstack/react-query", () => ({ ...RQ, useQueryClient: () => ({ cancelQueries: async () => {}, invalidateQueries: async () => {} }), useMutation: (o) => ({ isPending: false, variables: undefined, mutate: async (arg) => { const res = await o.mutationFn(arg); await o.onSuccess?.(res, arg); } }) }));
const sFn = (k) => (p) => { calls.push([k, p.path.suggestion_id ?? p.path.work_id]); return Promise.resolve({ data: {} }); };
mock.module("@/client", () => ({ ...CL, CollabService: { completeCollabWork: sFn("complete"), adoptDispatchSuggestion: sFn("adopt"), ignoreDispatchSuggestion: sFn("ignore"), restoreDispatchSuggestion: sFn("restore") } }));
const [{ buildWeeklyGanttModel }, { BlockerDetailDrawer }] = await Promise.all([import("./src/components/CommandCenter/weeklyGantt.ts"), import("./src/components/CommandCenter/BlockerDetailDrawer.tsx")]);
const walk = (n, fn) => { if (n && typeof n === "object") { if (Array.isArray(n)) n.forEach((c) => walk(c, fn)); else { fn(n); walk(n.props?.children, fn); } } };
const byId = (n, id) => { let r = null; walk(n, (e) => { if (!r && e.props?.["data-testid"] === id) r = e; }); return r; };
const W0 = "2026-12-07";
const works = [["w1", "仓储接口改造", W0, "2026-12-11", "in_progress"], ["w2", "分拣规则引擎联调", W0, "2026-12-18", "open"], ["w3", "压测与灰度", "2026-12-21", "2026-12-29", "open"], ["w4", "已完成准备", W0, "2026-12-09", "done"], ["w5", "已取消项", W0, "2026-12-09", "cancelled"], ["w6", "常规绿色任务", "2026-12-14", "2026-12-18", "open"]].map(([id, title, window_start, window_end, status]) => ({ id, title, window_start, window_end, status }));
const gdOpen = new Map([["p1", { id: "p1", title: "华东仓配系统升级", target_start: W0, target_end: "2026-12-25", status: "active", owner_name: "周岚", plan_goal_id: "pg1", plan_goal_title: "仓配履约提速", can_manage: true, visibility_mode: "open", works }]]);
const schedOpen = { visibility_mode: "open", person_names: { e1: "周岚" }, goals: [{ goal_id: "p1", target_start: W0, target_end: "2026-12-25", milestone_start: W0, milestone_end: "2026-12-29", projected_delivery_date: "2026-12-29", works: [{ work_id: "w2", goal_id: "p1", milestone_start: W0, milestone_end: "2026-12-18", people: [{ person_id: "e1", role_in_work: "execution", segments: [] }] }] }] };
const depOpen = { visibility_mode: "open", project_critical_paths: { p1: ["w1", "w2", "w3"] }, work_dependencies: [{ relation_id: "d1", relation_type: "work_dependency", source_id: "w1", target_id: "w2", kind: "finish_to_start" }, { relation_id: "d2", relation_type: "work_dependency", source_id: "w2", target_id: "w3", kind: "finish_to_start" }, { relation_id: "d3", relation_type: "work_dependency", source_id: "w4", target_id: "w6", kind: "finish_to_start" }] };
const loadsOpen = [{ project_id: "p1", title: "华东仓配系统升级", plan_goal_id: "pg1", owner_name: "周岚", visible_member_count: 2, member_dots: [{ employee_id: "e1", display_name: "周岚", status: "free", load_percent: 80 }] }];
const sugs = [{ id: "s2", project_id: "p1", work_id: "w2", suggestion_kind: "load_rebalance", fingerprint: "s2", status: "pending", is_critical: true, auto_executable: false, action_summary: "调配支援w2", reason: "关键路径延期", expected_benefit: "提前2天", affected_people: [{ employee_id: "e1", display_name: "周岚", role: "assignee" }], created_at: "2026-12-10T00:00:00Z" }, { id: "s4", project_id: "p1", work_id: "w2", suggestion_kind: "wake_downstream", fingerprint: "s4", status: "ignored", auto_executable: true, action_summary: "已忽略建议", created_at: "2026-12-10T00:00:00Z" }, { id: "s3", project_id: "p2", work_id: "wx", suggestion_kind: "load_rebalance", fingerprint: "s3", status: "pending", action_summary: "其他项目无关建议", created_at: "2026-12-10T00:00:00Z" }];
const mkModel = (ex = {}) => buildWeeklyGanttModel({ windowStartIso: W0, goalDetailsById: gdOpen, scheduleOutput: schedOpen, dependencyOutput: depOpen, projectLoads: loadsOpen, ...ex });
const ren = (p = {}) => { si = 0; return BlockerDetailDrawer({ open: true, onOpenChange: () => {}, mode: "detail", onModeChange: () => {}, orgId: "o1", model: mkModel(), selectedRowId: "work:w2", goalDetailsById: gdOpen, scheduleOutput: schedOpen, dependencyOutput: depOpen, projectLoads: loadsOpen, suggestions: sugs, onOpenAudit: () => calls.push(["audit"]), ...p }); };
// 1. Redacted department_scoped mode leaks zero hidden names or UUIDs
const redSched = { ...schedOpen, visibility_mode: "department_scoped", has_redacted_cross_department: true, person_names: {} };
const redDep = { visibility_mode: "department_scoped", has_redacted_cross_department: true, project_critical_paths: { p1: ["w2"] }, work_dependencies: [{ relation_id: "rx", relation_type: "work_dependency", source_id: "redacted:hidden-uuid-99", target_id: "w2", kind: "finish_to_start" }] };
const redLoads = [{ project_id: "p1", title: "华东仓配系统升级", has_redacted_cross_department: true, member_dots: [{ employee_id: "e1", display_name: "周岚", status: "free", load_percent: 80 }, { employee_id: "redacted", display_name: "hidden-secret-name", status: "blocked", load_percent: 95 }, { employee_id: "secret-uuid-1", display_name: "redacted:hidden", status: "full", load_percent: 110 }] }];
const redSugs = [{ ...sugs[0], affected_people: [{ employee_id: "redacted", display_name: "隐身张三", role: "assignee" }] }];
const redTree = ren({ model: mkModel({ scheduleOutput: redSched, dependencyOutput: redDep, projectLoads: redLoads }), scheduleOutput: redSched, dependencyOutput: redDep, projectLoads: redLoads, suggestions: redSugs });
const redHtml = renderToStaticMarkup(redTree);
equal(byId(redTree, "blocker-owner-badge") === null && Boolean(byId(redTree, "blocker-redacted-member-chip")) && redHtml.includes(i18n.t("collab.redactedNotice")), true);
for (const leak of ["hidden-uuid-99", "secret-uuid-1", "hidden-secret-name", "隐身张三"]) equal(redHtml.includes(leak), false, "leaked: " + leak);
// 2. Permissions x binding matrix ([false,false], [false,true], [true,false]) & 3. Terminal done/cancelled items & 4. Healthy non-blocker green item
for (const [manage, bound] of [[false, false], [false, true], [true, false]]) {
  const id = bound ? "pg1" : null;
  const gd = new Map([["p1", { ...gdOpen.get("p1"), can_manage: manage, plan_goal_id: id, plan_goal_title: bound ? "仓配履约提速" : null }]]);
  const loads = [{ ...loadsOpen[0], plan_goal_id: id }];
  const tree = ren({ goalDetailsById: gd, projectLoads: loads, model: mkModel({ goalDetailsById: gd, projectLoads: loads }) });
  equal(Boolean(byId(tree, "blocker-mark-complete-btn")), manage);
  equal(Boolean(byId(tree, "blocker-go-plan-goal-btn")), true);
  equal(byId(tree, "blocker-archive-decision-btn").props.disabled, !bound);
}
equal(byId(ren({ visibleCanvasProjectIds: new Set(["other"]) }), "blocker-go-plan-goal-btn"), null);
equal(Boolean(byId(ren({ visibleCanvasProjectIds: new Set(["p1"]) }), "blocker-go-plan-goal-btn")), true);
for (const sid of ["work:w4", "work:w5"]) {
  const tt = ren({ selectedRowId: sid });
  equal(byId(tt, "blocker-mark-complete-btn") === null && byId(tt, "blocker-why-alert") === null && Boolean(byId(tt, "blocker-why-terminal")), true);
}
const okTree = ren({ selectedRowId: "work:w6" });
equal(byId(okTree, "blocker-why-alert") === null && byId(okTree, "blocker-status-badge") === null && Boolean(byId(okTree, "blocker-why-normal") && byId(okTree, "blocker-mark-complete-btn") && byId(okTree, "blocker-dep-chain")), true);
// 5. Suggestion scoping, mutations, footer actions, subpanel toggles, list->detail switch & i18n
let picked = null, switchedMode = null;
let dTree = ren({ onMarkComplete: (wid, pid) => calls.push(["mark", wid, pid]), onGoToPlanGoal: (gid, pid) => calls.push(["goal", gid, pid]), onAddWork: (pid) => calls.push(["addWork", pid]), onInviteMember: (pid, wid) => calls.push(["invite", pid, wid]), onArchiveDecision: (pid, gid, title) => calls.push(["archive", pid, gid, title]) });
const dHtml = renderToStaticMarkup(dTree);
equal(dHtml.includes("调配支援w2") && !dHtml.includes("其他项目无关建议") && dHtml.includes("采纳后通知负责人并记审计") && dHtml.includes("周岚"), true);
for (const id of ["blocker-adopt-s2", "blocker-ignore-s2", "blocker-restore-s4"]) await byId(dTree, id).props.onClick();
for (const id of ["blocker-mark-complete-btn", "blocker-go-plan-goal-btn", "blocker-add-work-btn", "blocker-invite-member-btn", "blocker-archive-decision-btn", "blocker-audit-btn"]) byId(dTree, id).props.onClick();
deepEqual(calls, [["adopt", "s2"], ["ignore", "s2"], ["restore", "s4"], ["mark", "w2", "p1"], ["goal", "pg1", "p1"], ["addWork", "p1"], ["invite", "p1", "w2"], ["archive", "p1", "pg1", "华东仓配系统升级"], ["audit"]]);
equal(toasts[0]?.o?.action?.label, i18n.t("collab.dispatch.viewAudit"));
byId(dTree, "toggle-delay-subpanel").props.onClick();
byId(dTree, "toggle-workload-subpanel").props.onClick();
equal(renderToStaticMarkup(ren()).includes("mock-delay-subpanel") && renderToStaticMarkup(ren()).includes("mock-workload-subpanel"), true);
const listTree = ren({ mode: "list", onSelectBlockerRow: (x) => { picked = x.rowId; }, onModeChange: (m) => { switchedMode = m; } });
const listHtml = renderToStaticMarkup(listTree);
equal(listHtml.includes("分拣规则引擎联调") && listHtml.includes("压测与灰度") && !listHtml.includes("已完成准备"), true);
byId(listTree, "blocker-list-item-w2").props.onClick();
deepEqual([picked, switchedMode], ["work:w2", "detail"]);
// B1: Non-modal SideDrawer without overlay & B2: Healthy & bilingual detail+list zero raw-key checks
const side = ren({ selectedRowId: "work:w2" });
equal(side.props.modal, false); equal(side.props.showOverlay, false);
for (const locale of ["zh-CN", "en"]) {
  await i18n.changeLanguage(locale);
  const healthy = ren({ selectedRowId: "work:w6" });
  const html = renderToStaticMarkup(healthy);
  equal(html.includes("12-14 ~ 12-18") && html.includes(i18n.t("collab.blockerDrawer.sectionImpact")), true);
  for (const id of ["blocker-section-impact", "blocker-section-people", "blocker-drawer-footer"]) equal(Boolean(byId(healthy, id)), true);
  for (const out of [html, renderToStaticMarkup(ren({ mode: "list" }))]) equal(out.includes("collab.blockerDrawer.") || out.includes("collab."), false);
}
// B1/B3: requestedSubpanel syncs workload/delay subpanels & empty ctx mounts global BlockerWorkloadPanel
states = [];
equal(renderToStaticMarkup(ren({ requestedSubpanel: "workload", requestedSubpanelKey: "k1" })).includes("mock-workload-subpanel"), true);
equal(renderToStaticMarkup(ren({ requestedSubpanel: "delay", requestedSubpanelKey: "k2" })).includes("mock-delay-subpanel"), true);
states = [];
const emptyHtml = renderToStaticMarkup(ren({ selectedRowId: null, model: { isEmpty: true, weekSpan: 8, windowStartIso: W0, windowEndIso: W0, totalDays: 56, todayPct: null, months: [], weeks: [], rows: [] } }));
equal(emptyHtml.includes("mock-workload-subpanel") && Boolean(byId(ren({ selectedRowId: null, model: { isEmpty: true, weekSpan: 8, windowStartIso: W0, windowEndIso: W0, totalDays: 56, todayPct: null, months: [], weeks: [], rows: [] } }), "blocker-list-empty")), true);
// NERE-2481 CB2: missing/stale work deep-link displays notice in zh-CN & en and hides mark-complete button
for (const locale of ["zh-CN", "en"]) {
  await i18n.changeLanguage(locale);
  for (const extra of [{ selectedRowId: null, missingWorkId: "removed" }, { selectedRowId: "work:removed" }]) {
    const missTree = ren(extra);
    const missHtml = renderToStaticMarkup(missTree);
    equal(Boolean(byId(missTree, "blocker-missing-work-notice")), true);
    equal(byId(missTree, "blocker-mark-complete-btn"), null);
    equal(missHtml.includes(i18n.t("collab.blockerDrawer.workNotFound")) && !missHtml.includes("collab."), true);
  }
}
process.exit(0);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, `${res.stdout}\n${res.stderr}`)
  })
})
