import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { describe, test } from "node:test"

const frontendDir = path.resolve(import.meta.dirname, "../../..")

describe("PlanCanvas Screen 1 & Canvas Shell", () => {
  test("covers C1-C5, bot draft materialization, implicit single-stage synthesis, redaction, and bilingual parity", () => {
    const script = `import { mock } from "bun:test"; import { deepEqual, equal } from "node:assert/strict"; import { renderToStaticMarkup } from "react-dom/server";
const [R, RQ, CL, AX] = await Promise.all(["react", "@tanstack/react-query", "./src/client/index.ts", "axios"].map((p) => import(p)));
let states = [], refs = [], si = 0, ri = 0;
const calls = { listQueries: [], listReq: [], detailQueries: [], detailReq: [], create: [], materialize: [], update: [], candidatesReq: [], availReq: [], nav: [], toasts: [], inv: [] };
mock.module("react", () => ({ ...R, useId: () => "pc-id", useEffect: () => {}, useRef: (init) => (refs[ri++] ??= { current: init }), useState: (init) => { const i = si++; if (!(i in states)) states[i] = typeof init === "function" ? init() : init; return [states[i], (v) => { states[i] = typeof v === "function" ? v(states[i]) : v; }]; } }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
mock.module("sonner", () => ({ toast: { error: (m) => calls.toasts.push(m), info: (m) => calls.toasts.push(m), success: (m) => calls.toasts.push(m) } }));

const baseG = { description: "", priority: 0, origin: "web", revision: 1, created_at: "2026-12-01" };
const mockData = {
  goals: [
    { ...baseG, id: "g-active", title: "采购协作带教试点", target_start: "2026-12-14", target_end: "2026-12-25", status: "active", owner_name: "陈墨", stage_count: 1, current_stage_index: 1, current_stage_title: null, progress_percent: 40, blocked_count: 0, pending_approval_count: 0 },
    { ...baseG, id: "g-blk", title: "客户门户改版", target_start: "2026-12-01", target_end: "2027-01-30", status: "active", owner_name: "陈墨", stage_count: 3, current_stage_index: 1, current_stage_title: "需求梳理", progress_percent: 70, blocked_count: 1, pending_approval_count: 0 },
    { ...baseG, id: "g-wait", title: "数据看板二期", target_start: "2026-01-05", target_end: "2026-02-20", status: "draft", owner_name: "周屿", stage_count: 2, progress_percent: 0, blocked_count: 0, pending_approval_count: 2 },
    { ...baseG, id: "g-bot-single", title: "采购协作试点上线", target_start: "2026-12-14", target_end: "2026-12-25", status: "draft", owner_name: "陈墨", origin: "bot", is_bot_draft: true, draft_card_id: "card-single", draft_is_group: false },
    { ...baseG, id: "g-bot-group", title: "跨部门联动草稿", target_start: "2026-12-14", target_end: "2026-12-25", status: "draft", owner_name: "陈墨", origin: "bot", is_bot_draft: true, draft_card_id: "card-group", draft_is_group: true },
  ],
  detail: {
    ...baseG, id: "g-active", title: "采购协作带教试点", description: "单阶段存量项目说明", target_start: "2026-12-14", target_end: "2026-12-25", status: "active", owner_name: "陈墨", visibility_mode: "department_scoped", stages: [],
    works: [{ id: "w1", title: "前端交互", window_start: "2026-12-14", window_end: "2026-12-25", work_kind: "execution", status: "in_progress" }, { id: "w2", title: "隐身成员工作", window_start: "2026-12-14", window_end: "2026-12-25", work_kind: "co_design", status: "open" }],
    commitments: [{ id: "c1", work_id: "w1", employee_name: "Alex", allocation_percent: 40, person_redacted: false }, { id: "c2", work_id: "w2", employee_name: "SecretHiddenName", allocation_percent: 20, person_redacted: true }],
  },
  draftDetail: {
    ...baseG, id: "g-draft", title: "采购协作试点", description: "", target_start: "2026-12-14", target_end: "2027-01-15", status: "draft", can_manage: true, owner_name: "陈墨", visibility_mode: "open",
    stages: [{ id: "s1", title: "做出小样", stage_goal: "做出能演示的小样", window_start: "2026-12-21", window_end: "2027-01-01", sort_order: 0, is_implicit: false, work_ids: ["dw1", "dw2", "dw3"] }],
    works: [
      { id: "dw1", parent_work_id: "s1", title: "前端交互", window_start: "2026-12-21", window_end: "2027-01-01", work_kind: "execution", allocation_percent: 40, status: "open", draft_spec: { candidate_id: "e-alex", candidate_name: "Alex", mentor_employee_id: "e-zheng", mentor_name: "郑岚", mentor_days_per_week: 0.5, mentor_checked: true } },
      { id: "dw2", parent_work_id: "s1", title: "后端接口", window_start: "2026-12-21", window_end: "2027-01-01", work_kind: "execution", allocation_percent: 40, status: "open", draft_spec: { candidate_id: "e-zheng", candidate_name: "郑岚" } },
      { id: "dw3", parent_work_id: "s1", title: "上线保障", window_start: "2026-12-21", window_end: "2027-01-01", work_kind: "execution", allocation_percent: 20, status: "open", draft_spec: { candidate_id: "e-wu", candidate_name: "吴棠" } },
    ],
    commitments: [],
  },
  availPeople: {
    goal_id: "g-draft", window_start: "2026-12-14", window_end: "2027-01-15",
    people: [{ employee_id: "e-cheng", display_name: "程野", cross_department: true, approver_manager_name: "韩霁", free_percent: 60, free_days_per_week: 3, baseline_load_percent: 10, regular_cap_percent: 70 }],
    work_assessments: {
      dw1: { work_id: "dw1", candidate_id: "e-alex", candidate_name: "Alex", needs_mentoring: true, default_mentor: { mentor_employee_id: "e-zheng", mentor_name: "郑岚", mentor_days_per_week: 0.5, mentor_checked: true } },
      dw2: { work_id: "dw2", candidate_id: "e-zheng", candidate_name: "郑岚", projected_load_percent: 130, blocked_over_100: true, overload_reason: "郑岚已排 90%，再加每周 2 天会到 130%，不能发出" },
      dw3: { work_id: "dw3", candidate_id: "e-wu", candidate_name: "吴棠", availability_unknown: true },
    },
  },
  workCands: {
    work_id: "dw2", work_title: "后端接口", stage_title: "做出小样", window_start: "2026-12-21", window_end: "2027-01-01", allocation_percent: 40, required_capability_names: ["后端开发"],
    recommended: [
      { employee_id: "e-cheng", display_name: "程野", cross_department: true, approver_manager_name: "韩霁", capability_status: "confirmed", free_days_per_week: 3, reason_summary: "后端开发 · 已确认 · 有 2 条近期记录 · 其他部门，还需他的经理 韩霁 同意", recommended: true },
      { employee_id: "e-su", display_name: "苏禾", capability_status: "tentative", no_recent_record: true, needs_mentoring: true, default_mentor: { mentor_employee_id: "e-cheng", mentor_name: "程野", mentor_days_per_week: 0.5, mentor_checked: true }, free_days_per_week: 0, needs_sprint_quota: true, overload_reason: "加上后到 90%，需明确勾选「用赶工额度」", reason_summary: "后端开发 · 暂定 · 没有近期记录（不等于不会）", recommended: true },
      { employee_id: "e-zheng", display_name: "郑岚", capability_status: "confirmed", blocked_over_100: true, overload_reason: "已排 90%，再加每周 2 天会到 130%，不能发出", reason_summary: "后端开发 · 已确认", recommended: true },
    ],
    candidates: [],
  },
};
mockData.workCands.candidates = mockData.workCands.recommended;
let activeGoalDetail = mockData.detail;
let detailState = { isPending: false, isError: false, error: null };
mock.module("@tanstack/react-query", () => ({
  ...RQ,
  useQueryClient: () => ({ invalidateQueries: async (arg) => calls.inv.push(arg) }),
  useQuery: (o) => o.queryKey[2] === "goals"
    ? (calls.listQueries.push(o), { isPending: false, isError: false, data: mockData.goals, refetch: async () => {} })
    : o.queryKey[2] === "goal" && o.queryKey[4] === "available-people"
      ? { isPending: false, isError: false, data: o.enabled ? mockData.availPeople : undefined }
      : o.queryKey[2] === "goal" && o.queryKey[4] === "work-candidates"
        ? { isPending: false, isError: false, data: mockData.workCands }
        : o.queryKey[2] === "goal"
          ? (calls.detailQueries.push(o), { ...(detailState.isError ? { ...detailState, data: undefined } : { isPending: false, isError: false, data: activeGoalDetail }), refetch: async () => {} })
          : { isPending: false, isError: false, data: undefined },
  useMutation: (o) => ({ isPending: false, mutate: async (arg) => { o.onMutate?.(arg); try { const r = await o.mutationFn(arg); await o.onSuccess?.(r, arg); } catch (e) { o.onError?.(e, arg); } finally { o.onSettled?.(); } } }),
}));
mock.module("@/client", () => ({
  ...CL,
  CollabService: {
    listCollabGoals: async (req) => (calls.listReq.push(req), { data: mockData.goals }),
    createCollabGoal: async ({ body }) => (calls.create.push(body), { data: { ...body, id: "g-created", status: "draft", revision: 1, created_at: "2026-12-13" } }),
    materializeCollabDraftCard: async ({ path }) => (calls.materialize.push(path.card_id), { data: { id: "g-mat-1", status: "draft" } }),
    getCollabGoalDetail: async (req) => (calls.detailReq.push(req), { data: activeGoalDetail }),
    updateCollabGoal: async (req) => (calls.update.push(req.body), { data: activeGoalDetail }),
    listAvailablePeople: async (req) => (calls.availReq.push(req), { data: mockData.availPeople }),
    listWorkCandidates: async (req) => (calls.candidatesReq.push(req), { data: mockData.workCands }),
  },
}));
const [{ PlanListPage }, { PlanCanvasShell }, H, zhCollab, enCollab] = await Promise.all(["./src/components/PlanCanvas/PlanListPage.tsx", "./src/components/PlanCanvas/PlanCanvasShell.tsx", "./src/components/PlanCanvas/planCanvasHelpers.ts", "./src/i18n/locales/zh-CN/collab.json", "./src/i18n/locales/en/collab.json"].map((p) => import(p)));
deepEqual(Object.keys(zhCollab.default.planCanvas).sort(), Object.keys(enCollab.default.planCanvas).sort());
equal(H.formatDaysPerWeek(40) + "," + H.formatDaysPerWeek(10), "2,0.5");
equal(H.formatPlanDateRange("2026-12-14", "2026-12-25", "2026") + "|" + H.formatPlanDateRange("2026-12-01", "2027-01-30", "2026"), "12-14 → 12-25|2026-12-01 → 2027-01-30");
equal(H.validateManualPlanInput({ title: "A", targetStart: "2027-03-10", targetEnd: "2027-03-01" }), "collab.errDateOrder");
equal(H.validateManualPlanInput({ title: "A", targetStart: "2027-03-01", targetEnd: "2027-03-10" }), null);
deepEqual(H.deriveGoalStatusBadge({ status: "draft", origin: "bot", pending_approval_count: 2 }), { tone: "amber", key: "collab.planCanvas.statusPendingConfirm", count: 2 });
deepEqual(H.deriveGoalStatusBadge({ status: "draft", origin: "bot", pending_approval_count: 0 }), { tone: "neutral", key: "collab.planCanvas.statusBotDraft" });
for (const rem of [2, 1]) deepEqual(H.deriveGoalStatusBadge({ ...mockData.goals[2], pending_approval_count: 1, pending_approver_count: rem }), { tone: "amber", key: "collab.planCanvas.statusPendingConfirm", count: rem });
H.setStagedMaterials("o1", [{ name: "a.pdf", size: 1, type: "application/pdf", file: {} }], "u1");
equal([H.getStagedMaterials("o1", "u1").length, H.getStagedMaterials("o1", "u2").length].join(","), "1,0");
H.clearStagedMaterials(); equal(H.getStagedMaterials("o1", "u1").length, 0);

const walk = (n, fn) => { if (n && typeof n === "object") { if (Array.isArray(n)) n.forEach((c) => walk(c, fn)); else { fn(n); walk(n.props?.children, fn); } } };
const byId = (n, id) => { let r = null; walk(n, (e) => { if (!r && e.props?.["data-testid"] === id) r = e; }); return r; };
const renderList = () => { si = 0; ri = 0; return PlanListPage({ orgId: "o1", userId: "u1", onNavigate: (d) => calls.nav.push(d) }); };

// C1: Screen 1 renders list + zero legacy controls + executes include_bot_drafts & plan_scope queryFn
let tree = renderList();
equal(await calls.listQueries[0].queryFn(), mockData.goals);
deepEqual(calls.listReq.at(-1), { path: { org_id: "o1" }, query: { include_bot_drafts: true, plan_scope: true } });
let html = renderToStaticMarkup(tree);
for (const legacy of ["plan-goal-tree", "command-center-quarter-select", "plan-kr-card", "plan-docs-card", "北极星", "季度"]) equal(html.includes(legacy), false, "must not expose legacy: " + legacy);
for (const expected of ["项目计划", "采购协作带教试点", "1/1", "1/3 需求梳理", "1 项卡住", "等 2 人确认", "草稿 · 助手起草，未发出"]) equal(html.includes(expected), true, "missing: " + expected);
equal(html.includes("collab."), false);

// C2-C3: Prompt fallback + arbitrary dates + bot draft materialization/group route
const tick = () => new Promise((r) => setTimeout(r, 10));
byId(tree, "plan-ai-prompt-input").props.onChange({ target: { value: "跨季度采购试点\\n请安排两人" } });
tree = renderList(); byId(tree, "plan-ai-draft-btn").props.onClick(); tree = renderList();
equal(Boolean(byId(tree, "plan-ai-fallback-notice")) && byId(tree, "plan-ai-prompt-input").props.value === "跨季度采购试点\\n请安排两人", true);
const [titleIn, descIn, startIn, endIn] = ["plan-create-title", "plan-create-desc", "plan-create-start", "plan-create-end"].map((id) => byId(tree, id));
deepEqual([titleIn.props.value, descIn.props.value], ["跨季度采购试点", "跨季度采购试点\\n请安排两人"]);
startIn.props.onChange({ target: { value: "2027-02-03" } }); endIn.props.onChange({ target: { value: "2027-03-19" } });
tree = renderList(); byId(tree, "plan-manual-create-dialog").props.children.props.onSubmit({ preventDefault: () => {} }); await tick();
deepEqual([calls.create[0].target_start, calls.create[0].target_end, calls.nav.at(-1)?.href], ["2027-02-03", "2027-03-19", "/plan/goal/g-created"]);
byId(tree, "plan-list-open-g-bot-single").props.onClick({ stopPropagation: () => {} }); await tick();
deepEqual([calls.materialize, calls.nav.at(-1)?.href], [["card-single"], "/plan/goal/g-mat-1"]);
byId(tree, "plan-list-open-g-bot-group").props.onClick({ stopPropagation: () => {} });
equal(calls.nav.at(-1)?.href, "/plan/schedule?draft=card-group");
// C4: Canvas shell implicit stage, plan_scope detail, 403 UI, redaction, and English locale parity
const expandAll = (n) => {
  if (!n || typeof n !== "object") return n;
  if (Array.isArray(n)) return n.map(expandAll);
  if (typeof n.type === "function") return expandAll(n.type(n.props));
  return n.props?.children !== undefined ? { ...n, props: { ...n.props, children: expandAll(n.props.children) } } : n;
};
states = []; refs = []; si = 0; ri = 0; const canvasTree = expandAll(PlanCanvasShell({ orgId: "o1", goalId: "g-active", onNavigate: (d) => calls.nav.push(d) }));
equal(await calls.detailQueries.at(-1).queryFn(), mockData.detail);
deepEqual(calls.detailReq.at(-1), { path: { org_id: "o1", goal_id: "g-active" }, query: { plan_scope: true } });
si = 0; ri = 0; const canvasHtml = renderToStaticMarkup(PlanCanvasShell({ orgId: "o1", goalId: "g-active", onNavigate: (d) => calls.nav.push(d) }));
equal(Boolean(byId(canvasTree, "plan-canvas-stage-implicit-0")) && canvasHtml.includes("前端交互") && canvasHtml.includes("Alex") && canvasHtml.includes("每周 2 天") && canvasHtml.includes("隐身成员工作") && canvasHtml.includes(i18n.t("collab.redactedPerson")), true);
equal(canvasHtml.includes("SecretHiddenName") || canvasHtml.includes("collab."), false);
byId(canvasTree, "plan-canvas-schedule-btn").props.onClick(); equal(calls.nav.at(-1)?.href, "/plan/schedule?project=g-active");
detailState = { isPending: false, isError: true, error: new AX.AxiosError("Forbidden", "ERR_BAD_REQUEST", undefined, undefined, { status: 403, statusText: "Forbidden", headers: new AX.AxiosHeaders(), config: { headers: new AX.AxiosHeaders() }, data: {} }) };
si = 0; ri = 0; const forbTree = PlanCanvasShell({ orgId: "o1", goalId: "g-secret", onNavigate: () => {} });
equal(Boolean(byId(forbTree, "plan-canvas-forbidden") && byId(forbTree, "plan-canvas-back-btn")), true);
detailState = { isPending: false, isError: false, error: null };
await i18n.changeLanguage("en");
states = []; refs = []; si = 0; ri = 0; const enListHtml = renderToStaticMarkup(renderList()); states = []; refs = []; si = 0; ri = 0; const enCanvasHtml = renderToStaticMarkup(PlanCanvasShell({ orgId: "o1", goalId: "g-active", onNavigate: () => {} }));
equal(enListHtml.includes("Project Plans") && !enListHtml.includes("collab.") && enCanvasHtml.includes("Single stage") && !enCanvasHtml.includes("collab."), true);

// C1-C6 Draft Canvas, Mentoring Toggle, Drag/Quick-Assign, Drawer Sprint Quota, Stage Extend, and Undo
await i18n.changeLanguage("zh-CN");
deepEqual(H.buildMentorToggleDraftSpec({ candidate_id: "e1", mentor_employee_id: "m1", mentor_name: "M1" }, false), { candidate_id: "e1", mentor_checked: false });
const swapped = H.buildAssigneeDraftSpec({ candidate_id: "e1", mentor_checked: false }, { employee_id: "e2", display_name: "E2", default_mentor: { mentor_employee_id: "m2", mentor_name: "M2", mentor_days_per_week: 0.5, mentor_checked: true } });
deepEqual([swapped.candidate_id, swapped.mentor_employee_id, swapped.mentor_checked], ["e2", "m2", true]);
equal(H.isStageOutOfBounds({ window_start: "2026-12-21", window_end: "2027-01-20" }, "2026-12-14", "2027-01-15"), true);
const readyCheck = H.validateDraftSendReadiness(mockData.draftDetail.works, mockData.availPeople.work_assessments);
equal(readyCheck.blockedWorks.map((w) => w.id).join(","), "dw2");

activeGoalDetail = mockData.draftDetail; states = []; refs = [];
const renderDraft = () => { si = 0; ri = 0; return PlanCanvasShell({ orgId: "o1", goalId: "g-draft", onNavigate: () => {} }); };
let dTree = expandAll(renderDraft());
let dHtml = renderToStaticMarkup(renderDraft());
for (const expTxt of ["做出小样", "做出能演示的小样", "郑岚带", "忙闲未知", "会到 130%", "这段时间有空的人", "程野"]) equal(dHtml.includes(expTxt), true, "draft canvas missing: " + expTxt);
equal(dHtml.includes("collab."), false);

// Toggle mentor off -> draft_spec clears mentor; select dw2 -> drawer shows AI recs + sprint guard + >100% block
byId(dTree, "plan-work-mentor-toggle-dw1").props.onChange({ target: { checked: false } }); await tick();
equal(calls.update.at(-1).upsert_works[0].draft_spec.mentor_checked, false);
equal("mentor_employee_id" in calls.update.at(-1).upsert_works[0].draft_spec, false);

byId(dTree, "plan-work-select-dw2").props.onClick();
dTree = expandAll(renderDraft());
const drawer = byId(dTree, "plan-candidate-drawer");
equal(Boolean(drawer) && Boolean(byId(dTree, "plan-canvas-board")), true);
equal(byId(dTree, "plan-candidate-select-e-zheng").props.disabled, true);
equal(byId(dTree, "plan-candidate-select-e-su").props.disabled, true);
byId(dTree, "plan-candidate-sprint-e-su").props.onChange({ target: { checked: true } });
dTree = expandAll(renderDraft());
equal(byId(dTree, "plan-candidate-select-e-su").props.disabled, false);
byId(dTree, "plan-candidate-select-e-cheng").props.onClick(); await tick();
equal(calls.update.at(-1).upsert_works[0].draft_spec.candidate_id, "e-cheng");

// Pool quick-assign + Undo restores previous snapshot
byId(dTree, "plan-pool-person-e-cheng").props.onClick(); await tick();
dTree = expandAll(renderDraft());
equal(byId(dTree, "plan-undo-btn").props.disabled, false);
byId(dTree, "plan-undo-btn").props.onClick(); await tick();
equal(calls.update.at(-1).extend_project_dates, true);

// C6 Stage dates out of project bounds -> highlights OOB + Extend Project button sends extend_project_dates=true
byId(dTree, "plan-stage-dates-btn-s1").props.onClick();
dTree = expandAll(renderDraft());
byId(dTree, "plan-stage-end-input-s1").props.onChange({ target: { value: "2027-01-25" } });
dTree = expandAll(renderDraft());
byId(dTree, "plan-stage-dates-save-s1").props.onClick();
dTree = expandAll(renderDraft());
equal(Boolean(byId(dTree, "plan-stage-oob-alert-s1")), true);
byId(dTree, "plan-stage-extend-project-btn-s1").props.onClick(); await tick();
equal(calls.update.at(-1).extend_project_dates, true);
equal(calls.update.at(-1).upsert_stages[0].window_end, "2027-01-25");
`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
