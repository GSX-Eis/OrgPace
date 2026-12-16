import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { describe, test } from "node:test"

const frontendDir = path.resolve(import.meta.dirname, "../../..")

describe("PlanCanvas Screen 1 & Canvas Shell", () => {
  test("covers C1-C5, bot draft materialization, implicit single-stage synthesis, redaction, and bilingual parity", () => {
    const script = `import { mock } from "bun:test"; import { deepEqual, equal } from "node:assert/strict"; import { renderToStaticMarkup } from "react-dom/server";
const [R, RQ, CL, AX] = await Promise.all(["react", "@tanstack/react-query", "./src/client/index.ts", "axios"].map((p) => import(p)));
let states = [], refs = [], si = 0, ri = 0, curKey = "root";
const fiberMap = new Map(), calls = { listQueries: [], listReq: [], detailQueries: [], detailReq: [], create: [], materialize: [], update: [], applyAi: [], botSession: [], candidatesReq: [], availReq: [], nav: [], toasts: [], inv: [] };
const getF = (k) => { let f = fiberMap.get(k); if (!f) { f = { s: [], r: [], si: 0, ri: 0 }; fiberMap.set(k, f); } return f; };
mock.module("react", () => ({ ...R, useId: () => "pc-id", useEffect: () => {}, useLayoutEffect: () => {}, useSyncExternalStore: (_s, g) => g(), useRef: (init) => { const f = getF(curKey); return (f.r[f.ri++] ??= { current: init }); }, useState: (init) => { const f = getF(curKey), i = f.si++; if (!(i in f.s)) f.s[i] = typeof init === "function" ? init() : init; return [f.s[i], (v) => { f.s[i] = typeof v === "function" ? v(f.s[i]) : v; }]; } }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
mock.module("sonner", () => ({ toast: { error: (m) => calls.toasts.push(m), info: (m) => calls.toasts.push(m), success: (m) => calls.toasts.push(m) } }));

const baseG = { description: "", priority: 0, origin: "web", revision: 1, created_at: "2026-12-01" }, mockData = {
  goals: [{ ...baseG, id: "g-active", title: "采购协作带教试点", target_start: "2026-12-14", target_end: "2026-12-25", status: "active", owner_name: "陈墨", stage_count: 1, current_stage_index: 1, current_stage_title: null, progress_percent: 40, blocked_count: 0, pending_approval_count: 0 }, { ...baseG, id: "g-blk", title: "客户门户改版", target_start: "2026-12-01", target_end: "2027-01-30", status: "active", owner_name: "陈墨", stage_count: 3, current_stage_index: 1, current_stage_title: "需求梳理", progress_percent: 70, blocked_count: 1, pending_approval_count: 0 }, { ...baseG, id: "g-wait", title: "数据看板二期", target_start: "2026-01-05", target_end: "2026-02-20", status: "draft", owner_name: "周屿", stage_count: 2, progress_percent: 0, blocked_count: 0, pending_approval_count: 2 }, { ...baseG, id: "g-bot-single", title: "采购协作试点上线", target_start: "2026-12-14", target_end: "2026-12-25", status: "draft", owner_name: "陈墨", origin: "bot", is_bot_draft: true, draft_card_id: "card-single", draft_is_group: false }, { ...baseG, id: "g-bot-group", title: "跨部门联动草稿", target_start: "2026-12-14", target_end: "2026-12-25", status: "draft", owner_name: "陈墨", origin: "bot", is_bot_draft: true, draft_card_id: "card-group", draft_is_group: true }],
  detail: { ...baseG, id: "g-active", title: "采购协作带教试点", description: "单阶段存量项目说明", target_start: "2026-12-14", target_end: "2026-12-25", status: "active", owner_name: "陈墨", visibility_mode: "department_scoped", stages: [], works: [{ id: "w1", title: "前端交互", window_start: "2026-12-14", window_end: "2026-12-25", work_kind: "execution", status: "in_progress" }, { id: "w2", title: "隐身成员工作", window_start: "2026-12-14", window_end: "2026-12-25", work_kind: "co_design", status: "open" }], commitments: [{ id: "c1", work_id: "w1", employee_name: "Alex", allocation_percent: 40, person_redacted: false }, { id: "c2", work_id: "w2", employee_name: "SecretHiddenName", allocation_percent: 20, person_redacted: true }] },
  draftDetail: { ...baseG, id: "g-draft", title: "采购协作试点", description: "", target_start: "2026-12-14", target_end: "2027-01-15", status: "draft", can_manage: true, owner_name: "陈墨", visibility_mode: "open", stages: [{ id: "s1", title: "做出小样", stage_goal: "做出能演示的小样", window_start: "2026-12-21", window_end: "2027-01-01", sort_order: 0, is_implicit: false, work_ids: ["dw1", "dw2", "dw3"] }], works: [{ id: "dw1", parent_work_id: "s1", title: "前端交互", window_start: "2026-12-21", window_end: "2027-01-01", work_kind: "execution", allocation_percent: 40, status: "open", draft_spec: { candidate_id: "e-alex", candidate_name: "Alex", mentor_employee_id: "e-zheng", mentor_name: "郑岚", mentor_days_per_week: 0.5, mentor_checked: true } }, { id: "dw2", parent_work_id: "s1", title: "后端接口", window_start: "2026-12-21", window_end: "2027-01-01", work_kind: "execution", allocation_percent: 40, status: "open", draft_spec: { candidate_id: "e-zheng", candidate_name: "郑岚" } }, { id: "dw3", parent_work_id: "s1", title: "上线保障", window_start: "2026-12-21", window_end: "2027-01-01", work_kind: "execution", allocation_percent: 20, status: "open", draft_spec: { candidate_id: "e-wu", candidate_name: "吴棠" } }], commitments: [] },
  availPeople: { goal_id: "g-draft", window_start: "2026-12-14", window_end: "2027-01-15", people: [{ employee_id: "e-cheng", display_name: "程野", cross_department: true, approver_manager_name: "韩霁", free_percent: 60, free_days_per_week: 3, baseline_load_percent: 10, regular_cap_percent: 70 }], work_assessments: { dw1: { work_id: "dw1", candidate_id: "e-alex", candidate_name: "Alex", needs_mentoring: true, default_mentor: { mentor_employee_id: "e-zheng", mentor_name: "郑岚", mentor_days_per_week: 0.5, mentor_checked: true } }, dw2: { work_id: "dw2", candidate_id: "e-zheng", candidate_name: "郑岚", projected_load_percent: 130, blocked_over_100: true, overload_reason: "郑岚已排 90%，再加每周 2 天会到 130%，不能发出" }, dw3: { work_id: "dw3", candidate_id: "e-wu", candidate_name: "吴棠", availability_unknown: true } } },
  workCands: { work_id: "dw2", work_title: "后端接口", stage_title: "做出小样", window_start: "2026-12-21", window_end: "2027-01-01", allocation_percent: 40, required_capability_names: ["后端开发"], recommended: [{ employee_id: "e-cheng", display_name: "程野", cross_department: true, approver_manager_name: "韩霁", capability_status: "confirmed", free_days_per_week: 3, reason_summary: "后端开发 · 已确认 · 有近期记录 · 其他部门，还需他的经理 韩霁 同意", recommended: true }, { employee_id: "e-su", display_name: "苏禾", capability_status: "tentative", no_recent_record: true, needs_mentoring: true, default_mentor: { mentor_employee_id: "e-cheng", mentor_name: "程野", mentor_days_per_week: 0.5, mentor_checked: true }, free_days_per_week: 0, needs_sprint_quota: true, overload_reason: "加上后到 90%，需明确勾选「用赶工额度」", reason_summary: "后端开发 · 暂定 · 没有近期记录（不等于不会）", recommended: true }, { employee_id: "e-zheng", display_name: "郑岚", capability_status: "confirmed", blocked_over_100: true, overload_reason: "已排 90%，再加每周 2 天会到 130%，不能发出", reason_summary: "后端开发 · 已确认", recommended: true }], candidates: [] },
  availFetching: false,
};
mockData.workCands.candidates = mockData.workCands.recommended;
let activeGoalDetail = mockData.detail, detailState = { isPending: false, isError: false, error: null }, updateGoalHandler = null, sideMessages = [], botTurnHandler = null, applyAiHandler = null, uploadAttHandler = null;
mock.module("@tanstack/react-query", () => ({
  ...RQ,
  useQueryClient: () => ({ invalidateQueries: async (arg) => calls.inv.push(arg), setQueryData: (k, u) => { if (Array.isArray(k) && k[0] === "plan-side-chat-messages") sideMessages = typeof u === "function" ? u(sideMessages) : u; } }),
  useQuery: (o) => o.queryKey[0] === "plan-side-chat-session" ? { isPending: false, isError: false, data: "side-sess-1" } : o.queryKey[0] === "plan-side-chat-messages" ? { isPending: false, isError: false, data: sideMessages } : o.queryKey[2] === "goals" ? (calls.listQueries.push(o), { isPending: false, isError: false, data: mockData.goals, refetch: async () => {} }) : o.queryKey[2] === "goal" && o.queryKey[4] === "available-people" ? { isPending: false, isFetching: Boolean(mockData.availFetching), isError: false, data: o.enabled ? mockData.availPeople : undefined } : o.queryKey[2] === "goal" && o.queryKey[4] === "work-candidates" ? { isPending: false, isError: false, data: mockData.workCands } : o.queryKey[2] === "goal" ? (calls.detailQueries.push(o), { ...(detailState.isError ? { ...detailState, data: undefined } : { isPending: false, isError: false, data: activeGoalDetail }), refetch: async () => {} }) : { isPending: false, isError: false, data: undefined },
  useMutation: (o) => { const run = async (arg) => { o.onMutate?.(arg); try { const r = await o.mutationFn(arg); await o.onSuccess?.(r, arg); return r; } catch (e) { o.onError?.(e, arg); throw e; } finally { o.onSettled?.(); } }; return { isPending: false, mutateAsync: run, mutate: (arg) => { void run(arg).catch(() => {}); } }; },
}));
mock.module("@/client", () => ({ ...CL, BotService: { createSession: async (req) => (calls.botSession.push(req), { data: { session_id: "bot-sess-1" } }), listMessages: async () => ({ data: sideMessages }), uploadAttachment: async (req) => uploadAttHandler ? uploadAttHandler(req) : ({ data: { id: "att-1", filename: "a.txt", size_bytes: 10, content_type: "text/plain" } }), downloadAttachment: async () => ({ data: new Blob() }) }, CollabService: { listCollabGoals: async (req) => (calls.listReq.push(req), { data: mockData.goals }), createCollabGoal: async ({ body }) => (calls.create.push(body), { data: { ...body, id: "g-created", status: "draft", revision: 1, created_at: "2026-12-13" } }), materializeCollabDraftCard: async ({ path }) => (calls.materialize.push(path.card_id), { data: { id: "g-mat-1", status: "draft" } }), getCollabGoalDetail: async (req) => (calls.detailReq.push(req), { data: activeGoalDetail }), updateCollabGoal: async (req) => (calls.update.push(req.body), updateGoalHandler ? updateGoalHandler(req.body) : { data: activeGoalDetail }), applyPlanAiChanges: async (req) => (calls.applyAi.push(req.body), applyAiHandler ? applyAiHandler(req.body) : { data: { status: req.body.action === "cancel" ? "cancelled" : "confirmed", goal: activeGoalDetail, highlighted_work_ids: [] } }), listAvailablePeople: async (req) => (calls.availReq.push(req), { data: mockData.availPeople }), listWorkCandidates: async (req) => (calls.candidatesReq.push(req), { data: mockData.workCands }) } }));
globalThis.fetch = async () => botTurnHandler ? botTurnHandler() : new Response("Service Unavailable", { status: 503 });
const [{ PlanListPage }, { PlanCanvasShell }, { PlanSideChat }, { PlanChangeDiffCard }, H, zhCollab, enCollab] = await Promise.all(["./src/components/PlanCanvas/PlanListPage.tsx", "./src/components/PlanCanvas/PlanCanvasShell.tsx", "./src/components/PlanCanvas/PlanSideChat.tsx", "./src/components/PlanCanvas/PlanChangeDiffCard.tsx", "./src/components/PlanCanvas/planCanvasHelpers.ts", "./src/i18n/locales/zh-CN/collab.json", "./src/i18n/locales/en/collab.json"].map((p) => import(p)));
deepEqual(Object.keys(zhCollab.default.planCanvas).sort(), Object.keys(enCollab.default.planCanvas).sort());
equal(H.formatDaysPerWeek(40) + "," + H.formatDaysPerWeek(10), "2,0.5"); equal(H.formatPlanDateRange("2026-12-14", "2026-12-25", "2026") + "|" + H.formatPlanDateRange("2026-12-01", "2027-01-30", "2026"), "12-14 → 12-25|2026-12-01 → 2027-01-30");
equal([H.validateManualPlanInput({ title: "A", targetStart: "2027-03-10", targetEnd: "2027-03-01" }), H.validateManualPlanInput({ title: "A", targetStart: "2027-03-01", targetEnd: "2027-03-10" })].join("|"), "collab.errDateOrder|");
deepEqual([H.deriveGoalStatusBadge({ status: "draft", origin: "bot", pending_approval_count: 2 }), H.deriveGoalStatusBadge({ status: "draft", origin: "bot", pending_approval_count: 0 })], [{ tone: "amber", key: "collab.planCanvas.statusPendingConfirm", count: 2 }, { tone: "neutral", key: "collab.planCanvas.statusBotDraft" }]);
for (const rem of [2, 1]) deepEqual(H.deriveGoalStatusBadge({ ...mockData.goals[2], pending_approval_count: 1, pending_approver_count: rem }), { tone: "amber", key: "collab.planCanvas.statusPendingConfirm", count: rem });
H.setStagedMaterials("o1", [{ name: "a.pdf", size: 1, type: "application/pdf", file: {} }], "u1"); equal([H.getStagedMaterials("o1", "u1").length, H.getStagedMaterials("o1", "u2").length].join(","), "1,0"); H.clearStagedMaterials(); equal(H.getStagedMaterials("o1", "u1").length, 0);

const resetFibers = () => fiberMap.clear(), walk = (n, fn) => { if (n && typeof n === "object") { if (Array.isArray(n)) n.forEach((c) => walk(c, fn)); else { fn(n); walk(n.props?.children, fn); } } }, byId = (n, id) => { let r = null; walk(n, (e) => { if (!r && e.props?.["data-testid"] === id) r = e; }); return r; }, renderList = () => { curKey = "list"; const f = getF(curKey); f.si = 0; f.ri = 0; return PlanListPage({ orgId: "o1", userId: "u1", onNavigate: (d) => calls.nav.push(d) }); }, renderShell = (goalId, onNavigate = () => {}) => { curKey = "shell:" + goalId; const f = getF(curKey); f.si = 0; f.ri = 0; return PlanCanvasShell({ orgId: "o1", goalId, onNavigate }); }, tick = () => new Promise((r) => setTimeout(r, 10)), expandAll = (n, path = curKey) => { if (!n || typeof n !== "object") return n; if (Array.isArray(n)) return n.map((c, idx) => expandAll(c, path + "[" + idx + "]")); if (typeof n.type === "function") { const fk = path + ":" + (n.type.name || "fn") + ":" + (n.key ?? ""); const prev = curKey; curKey = fk; const f = getF(fk); f.si = 0; f.ri = 0; const out = n.type(n.props); curKey = prev; return expandAll(out, fk); } return n.props?.children !== undefined ? { ...n, props: { ...n.props, children: expandAll(n.props.children, path) } } : n; };
let tree = renderList(); equal(await calls.listQueries[0].queryFn(), mockData.goals); deepEqual(calls.listReq.at(-1), { path: { org_id: "o1" }, query: { include_bot_drafts: true, plan_scope: true } });
let html = renderToStaticMarkup(tree); for (const legacy of ["plan-goal-tree", "command-center-quarter-select", "plan-kr-card", "plan-docs-card", "北极星", "季度"]) equal(html.includes(legacy), false, "must not expose legacy: " + legacy); for (const expected of ["项目计划", "采购协作带教试点", "1/1", "1/3 需求梳理", "1 项卡住", "等 2 人确认", "草稿 · 助手起草，未发出"]) equal(html.includes(expected), true, "missing: " + expected); equal(html.includes("collab."), false);
byId(tree, "plan-ai-prompt-input").props.onChange({ target: { value: "跨季度采购试点\\n请安排两人" } }); tree = renderList(); await byId(tree, "plan-ai-draft-btn").props.onClick(); await tick(); tree = renderList(); equal(Boolean(byId(tree, "plan-ai-fallback-notice")) && byId(tree, "plan-ai-prompt-input").props.value === "跨季度采购试点\\n请安排两人", true);
const [titleIn, descIn, startIn, endIn] = ["plan-create-title", "plan-create-desc", "plan-create-start", "plan-create-end"].map((id) => byId(tree, id)); deepEqual([titleIn.props.value, descIn.props.value], ["跨季度采购试点", "跨季度采购试点\\n请安排两人"]);
startIn.props.onChange({ target: { value: "2027-02-03" } }); endIn.props.onChange({ target: { value: "2027-03-19" } }); tree = renderList(); byId(tree, "plan-manual-create-dialog").props.children.props.onSubmit({ preventDefault: () => {} }); await tick(); deepEqual([calls.create[0].target_start, calls.create[0].target_end, calls.nav.at(-1)?.href], ["2027-02-03", "2027-03-19", "/plan/goal/g-created"]);
byId(tree, "plan-list-open-g-bot-single").props.onClick({ stopPropagation: () => {} }); await tick(); deepEqual([calls.materialize, calls.nav.at(-1)?.href], [["card-single"], "/plan/goal/g-mat-1"]); byId(tree, "plan-list-open-g-bot-group").props.onClick({ stopPropagation: () => {} }); equal(calls.nav.at(-1)?.href, "/plan/schedule?draft=card-group");
resetFibers(); const canvasTree = expandAll(renderShell("g-active", (d) => calls.nav.push(d))); equal(await calls.detailQueries.at(-1).queryFn(), mockData.detail); deepEqual(calls.detailReq.at(-1), { path: { org_id: "o1", goal_id: "g-active" }, query: { plan_scope: true } });
resetFibers(); const canvasHtml = renderToStaticMarkup(renderShell("g-active", (d) => calls.nav.push(d))); equal(Boolean(byId(canvasTree, "plan-canvas-stage-implicit-0")) && canvasHtml.includes("前端交互") && canvasHtml.includes("Alex") && canvasHtml.includes("每周 2 天") && canvasHtml.includes("隐身成员工作") && canvasHtml.includes(i18n.t("collab.redactedPerson")) && !canvasHtml.includes("SecretHiddenName") && !canvasHtml.includes("collab."), true);
{ const work = { ...mockData.detail.works[0], draft_spec: null }; activeGoalDetail = { ...mockData.detail, status: "active", works: [work], commitments: [{ work_id: work.id, person_redacted: true }] }; resetFibers(); const html = renderToStaticMarkup(renderShell("g-active")); equal(html.includes(i18n.t("collab.planCanvas.workUnassigned")), true); equal(html.includes(i18n.t("collab.redactedPerson")), true); activeGoalDetail = { ...activeGoalDetail, works: [{ ...work, has_execution_commitment: true }] }; resetFibers(); const execHtml = renderToStaticMarkup(renderShell("g-active")); equal(execHtml.includes(i18n.t("collab.planCanvas.workUnassigned")), false); equal(execHtml.includes(i18n.t("collab.redactedPerson")), true); activeGoalDetail = mockData.detail; }
byId(canvasTree, "plan-canvas-schedule-btn").props.onClick(); equal(calls.nav.at(-1)?.href, "/plan/schedule?project=g-active");
detailState = { isPending: false, isError: true, error: new AX.AxiosError("Forbidden", "ERR_BAD_REQUEST", undefined, undefined, { status: 403, statusText: "Forbidden", headers: new AX.AxiosHeaders(), config: { headers: new AX.AxiosHeaders() }, data: {} }) }; resetFibers(); const forbTree = renderShell("g-secret"); equal(Boolean(byId(forbTree, "plan-canvas-forbidden") && byId(forbTree, "plan-canvas-back-btn")), true);
detailState = { isPending: false, isError: false, error: null }; await i18n.changeLanguage("en"); resetFibers(); const enListHtml = renderToStaticMarkup(renderList()); resetFibers(); const enCanvasHtml = renderToStaticMarkup(renderShell("g-active")); equal(enListHtml.includes("Project Plans") && !enListHtml.includes("collab.") && enCanvasHtml.includes("Single stage") && !enCanvasHtml.includes("collab."), true);
await i18n.changeLanguage("zh-CN"); deepEqual(H.buildMentorToggleDraftSpec({ candidate_id: "e1", mentor_employee_id: "m1", mentor_name: "M1" }, false), { candidate_id: "e1", mentor_checked: false });
const swapped = H.buildAssigneeDraftSpec({ candidate_id: "e1", mentor_checked: false }, { employee_id: "e2", display_name: "E2", default_mentor: { mentor_employee_id: "m2", mentor_name: "M2", mentor_days_per_week: 0.5, mentor_checked: true } }); deepEqual([swapped.candidate_id, swapped.mentor_employee_id, swapped.mentor_checked], ["e2", "m2", true]);
equal(H.isStageOutOfBounds({ window_start: "2026-12-21", window_end: "2027-01-20" }, "2026-12-14", "2027-01-15"), true); equal(H.validateDraftSendReadiness(mockData.draftDetail.works, mockData.availPeople.work_assessments).blockedWorks.map((w) => w.id).join(","), "dw2");
activeGoalDetail = mockData.draftDetail; resetFibers(); const renderDraft = () => renderShell("g-draft");
let dTree = expandAll(renderDraft()), dHtml = renderToStaticMarkup(renderDraft()); for (const expTxt of ["做出小样", "做出能演示的小样", "郑岚带", "忙闲未知", "会到 130%", "这段时间有空的人", "程野"]) equal(dHtml.includes(expTxt), true, "draft canvas missing: " + expTxt); equal(dHtml.includes("collab."), false);
byId(dTree, "plan-work-mentor-toggle-dw1").props.onChange({ target: { checked: false } }); await tick(); equal([calls.update.at(-1).upsert_works[0].draft_spec.mentor_checked, "mentor_employee_id" in calls.update.at(-1).upsert_works[0].draft_spec].join(","), "false,false");
byId(dTree, "plan-work-select-dw2").props.onClick(); dTree = expandAll(renderDraft()); equal(Boolean(byId(dTree, "plan-candidate-drawer")) && Boolean(byId(dTree, "plan-canvas-board")), true); equal([byId(dTree, "plan-candidate-select-e-zheng").props.disabled, byId(dTree, "plan-candidate-select-e-su").props.disabled].join(","), "true,true");
byId(dTree, "plan-candidate-sprint-e-su").props.onChange({ target: { checked: true } }); dTree = expandAll(renderDraft()); equal(byId(dTree, "plan-candidate-select-e-su").props.disabled, false); byId(dTree, "plan-candidate-select-e-cheng").props.onClick(); await tick(); equal(calls.update.at(-1).upsert_works[0].draft_spec.candidate_id, "e-cheng");
byId(dTree, "plan-pool-person-e-cheng").props.onClick(); await tick(); dTree = expandAll(renderDraft()); equal(byId(dTree, "plan-undo-btn").props.disabled, false); byId(dTree, "plan-undo-btn").props.onClick(); await tick(); equal(calls.update.at(-1).extend_project_dates, true);
byId(dTree, "plan-stage-dates-btn-s1").props.onClick(); dTree = expandAll(renderDraft()); byId(dTree, "plan-stage-end-input-s1").props.onChange({ target: { value: "2027-01-25" } }); dTree = expandAll(renderDraft()); byId(dTree, "plan-stage-dates-save-s1").props.onClick(); dTree = expandAll(renderDraft()); equal(Boolean(byId(dTree, "plan-stage-oob-alert-s1")), true);
byId(dTree, "plan-stage-extend-project-btn-s1").props.onClick(); await tick(); equal([calls.update.at(-1).extend_project_dates, calls.update.at(-1).upsert_stages[0].window_end, calls.update.at(-1).upsert_works[0].window_end].join(","), "true,2027-01-25,2027-01-25");
const prevAvail = mockData.availPeople; mockData.availPeople = undefined; resetFibers(); calls.toasts.length = 0; const chkBtn = byId(expandAll(renderDraft()), "plan-check-send-btn"); if (!chkBtn.props.disabled) await chkBtn.props.onClick(); equal(calls.toasts.some((msg) => msg.includes("检查通过")), false);
const dw2Orig = mockData.draftDetail.works[1]; activeGoalDetail = { ...mockData.draftDetail, works: [mockData.draftDetail.works[0], { ...dw2Orig, allocation_percent: 40, draft_spec: { candidate_id: "e-zheng", sprint_quota_confirmed: true } }, mockData.draftDetail.works[2]] }; mockData.availPeople = { work_assessments: {} }; resetFibers(); byId(expandAll(renderDraft()), "plan-work-select-dw2").props.onClick(); byId(expandAll(renderDraft()), "plan-drawer-days-3").props.onClick(); byId(expandAll(renderDraft()), "plan-drawer-apply-schedule").props.onClick(); await tick(); equal([calls.update.at(-1).upsert_works[0].allocation_percent, calls.update.at(-1).upsert_works[0].draft_spec.sprint_quota_confirmed === true].join(","), "60,false"); mockData.availPeople = prevAvail;
const matSpec = H.buildAssigneeDraftSpec({ assignments: [{ employee_id: "e-old", role_in_work: "execution" }, { employee_id: "e-co", role_in_work: "co_design" }] }, { employee_id: "e-new", display_name: "New" }); equal([(matSpec.assignments ?? []).some((r) => r.employee_id === "e-old"), (matSpec.assignments ?? []).some((r) => r.employee_id === "e-co")].join(","), "false,true");
activeGoalDetail = { ...mockData.draftDetail, works: [{ ...dw2Orig, draft_spec: { assignments: [{ employee_id: "e-zheng", employee_name: "郑岚", role_in_work: "execution" }] } }] }; resetFibers(); const matHtml = renderToStaticMarkup(renderDraft()); equal(matHtml.includes("郑岚") && !matHtml.includes("＋ 缺人"), true);
const beforeUndo = mockData.draftDetail, afterUndo = { ...beforeUndo, title: "改标题", works: [...beforeUndo.works, { ...beforeUndo.works[0], id: "other-editor-added" }] }; equal((H.buildGoalUndoPatch(afterUndo, beforeUndo).delete_work_ids ?? []).includes("other-editor-added"), false);
resetFibers(); activeGoalDetail = mockData.draftDetail; byId(expandAll(renderDraft()), "plan-add-stage-btn").props.onClick(); await tick(); equal(calls.update.at(-1).upsert_stages[0].window_start, "2027-01-02");
const origCrypto = Object.getOwnPropertyDescriptor(globalThis, "crypto"); try { Object.defineProperty(globalThis, "crypto", { configurable: true, value: {} }); equal(/^[\\da-f]{8}(?:-[\\da-f]{4}){3}-[\\da-f]{12}$/i.test(H.newLocalNodeId()), true); } finally { if (origCrypto) Object.defineProperty(globalThis, "crypto", origCrypto); else Reflect.deleteProperty(globalThis, "crypto"); }

// Reviewer R2 #2: stale cache blocked while isFetching + stage move clears sprint_quota_confirmed
const savedPlan = mockData.draftDetail, scheduled = { ...savedPlan.works[0], draft_spec: { candidate_id: "e-alex", sprint_quota_confirmed: true } };
activeGoalDetail = { ...savedPlan, revision: 2, works: [scheduled] };
mockData.availPeople = { work_assessments: { [scheduled.id]: { work_id: scheduled.id, blocked_over_100: false } } };
mockData.availFetching = true; resetFibers(); calls.toasts.length = 0;
const send = byId(expandAll(renderDraft()), "plan-check-send-btn"); if (!send.props.disabled) await send.props.onClick();
equal(calls.toasts.some((message) => message.includes("检查通过")), false);
byId(expandAll(renderDraft()), "plan-stage-dates-btn-s1").props.onClick();
byId(expandAll(renderDraft()), "plan-stage-start-input-s1").props.onChange({ target: { value: "2026-12-22" } });
byId(expandAll(renderDraft()), "plan-stage-dates-save-s1").props.onClick(); await tick();
equal(calls.update.at(-1).upsert_works[0].draft_spec.sprint_quota_confirmed === true, false);
mockData.availFetching = false; mockData.availPeople = prevAvail;

// Reviewer R2 #4: legacy assignments match exact employee_id + schedule syncs execution row & keeps reviewer
const legacyWork = { ...mockData.draftDetail.works[0], draft_spec: { assignments: [{ employee_id: "e-reviewer", role_in_work: "reviewer" }, { employee_id: "e-executor", role_in_work: "execution" }] } };
const displayed = H.resolveDraftAssignees(legacyWork, { candidate_id: "e-executor", candidate_name: "执行人" });
deepEqual(displayed.filter((x) => x.display_name === "执行人").map((x) => x.employee_id), ["e-executor"]);
const syncedSched = H.buildScheduleDraftSpec({ assignments: [{ employee_id: "e-reviewer", role_in_work: "reviewer", allocation_percent: 20 }, { employee_id: "e-executor", role_in_work: "execution", allocation_percent: 20, start_date: "2026-12-21", end_date: "2027-01-01" }] }, false, { allocationPercent: 60, windowStart: "2026-12-22", windowEnd: "2027-01-02" });
deepEqual([syncedSched.assignments[0].allocation_percent, syncedSched.assignments[1].allocation_percent, syncedSched.assignments[1].start_date], [20, 60, "2026-12-22"]);

// Reviewer R2 #5: UndoEntry preserves concurrent scalar edits & refuses cascade-deleting stage with others' work
const base = mockData.draftDetail, w0 = base.works[0], localEdit = H.buildUndoEntry(base, { upsert_works: [{ ...w0, title: "我的修改" }] }), latest = { ...base, revision: 3, title: "另一位经理的新标题" };
const revert = H.buildGoalUndoPatch(latest, localEdit); equal(revert?.title ?? latest.title, latest.title);
const created = { id: "my-new-stage", title: "新阶段", window_start: base.target_start, window_end: base.target_end }, localAdd = H.buildUndoEntry(base, { upsert_stages: [created] });
const withOtherWork = { ...latest, stages: [...base.stages, created], works: [...base.works, { ...w0, id: "other-editor-added", parent_work_id: created.id }] };
equal((H.buildGoalUndoPatch(withOtherWork, localAdd)?.delete_stage_ids ?? []).includes(created.id), false);

// Reviewer R3 #1: OOB addStage defers request & prompts 一键延长项目; materialization preserves nested child
const nestedChild = { ...mockData.draftDetail.works[1], id: "nested-c", parent_work_id: "dw1" };
const nestedRoot = { ...mockData.draftDetail.works[0], parent_work_id: null };
const implicitDraft = { ...mockData.draftDetail, stages: [], works: [nestedRoot, nestedChild] };
activeGoalDetail = implicitDraft; resetFibers();
const updatesBeforeAdd = calls.update.length;
byId(expandAll(renderDraft()), "plan-add-stage-btn").props.onClick(); await tick();
equal(calls.update.length, updatesBeforeAdd);
equal(renderToStaticMarkup(renderDraft()).includes("一键延长项目"), true);
byId(expandAll(renderDraft()), "plan-add-stage-extend-project-btn").props.onClick(); await tick();
const addExt = calls.update.at(-1);
equal([addExt?.extend_project_dates, addExt?.upsert_stages?.length, addExt?.upsert_works?.length, addExt?.upsert_works?.[0]?.id].join(","), "true,2,1,dw1");
activeGoalDetail = mockData.draftDetail; resetFibers();
byId(expandAll(renderDraft()), "plan-add-stage-btn").props.onClick(); await tick();
equal([calls.update.at(-1)?.extend_project_dates, calls.update.at(-1)?.upsert_stages?.[0]?.window_start].join(","), "false,2027-01-02");

// Reviewer R3 #2: undo materialized stage deletes stage atomically and restores root parent_work_id=null
const prevImpl = { ...mockData.draftDetail, stages: [], revision: 1 }, rootW = { ...prevImpl.works[0], parent_work_id: null }; prevImpl.works = [rootW];
const matSt = { id: "materialized", title: "改了标题", window_start: prevImpl.target_start, window_end: prevImpl.target_end }, movedW = { ...rootW, parent_work_id: matSt.id };
const undoMatEntry = H.buildUndoEntry(prevImpl, { upsert_stages: [matSt], upsert_works: [movedW] }); undoMatEntry.afterRevision = 2;
const savedMat = { ...prevImpl, revision: 2, stages: [matSt], works: [movedW] }, undoMatBody = H.buildGoalUndoPatch(savedMat, undoMatEntry);
deepEqual(undoMatBody?.delete_stage_ids, [matSt.id]); equal(undoMatBody?.upsert_works?.[0].parent_work_id, null);

// Continuous consecutive undo refreshes next stack top's afterRevision to server's new revision
updateGoalHandler = (body) => {
  equal(body.expected_revision, activeGoalDetail.revision);
  activeGoalDetail = { ...activeGoalDetail, revision: activeGoalDetail.revision + 1 };
  return { data: activeGoalDetail };
};
activeGoalDetail = { ...mockData.draftDetail, revision: 1 }; resetFibers();
let cu = expandAll(renderDraft()); byId(cu, "plan-work-mentor-toggle-dw1").props.onChange({ target: { checked: false } }); await tick();
cu = expandAll(renderDraft()); byId(cu, "plan-work-select-dw2").props.onClick(); cu = expandAll(renderDraft()); byId(cu, "plan-pool-person-e-cheng").props.onClick(); await tick();
equal(activeGoalDetail.revision, 3);
cu = expandAll(renderDraft()); byId(cu, "plan-undo-btn").props.onClick(); await tick();
equal([calls.update.at(-1).expected_revision, activeGoalDetail.revision].join(","), "3,4");
cu = expandAll(renderDraft()); byId(cu, "plan-undo-btn").props.onClick(); await tick();
equal([calls.update.at(-1).expected_revision, activeGoalDetail.revision].join(","), "4,5");

// Reviewer Inc #1: pendingNewStage locks baseRevision and invalidates stale extend-project confirmation on refresh
updateGoalHandler = null;
activeGoalDetail = { ...implicitDraft, revision: 1 };
resetFibers();
byId(expandAll(renderDraft()), "plan-add-stage-btn").props.onClick();
const newTitle = "另一位经理的新工作标题";
activeGoalDetail = { ...activeGoalDetail, revision: 2, works: [
  { ...activeGoalDetail.works[0], title: newTitle }, ...activeGoalDetail.works.slice(1),
] };
const count = calls.update.length;
const confirm = byId(expandAll(renderDraft()), "plan-add-stage-extend-project-btn");
if (confirm && !confirm.props.disabled) await confirm.props.onClick();
await tick();
const submitted = calls.update[count];
if (submitted?.expected_revision === 2) {
  const root = submitted.upsert_works?.find((w) => w.id === activeGoalDetail.works[0].id);
  equal(root?.title ?? newTitle, newTitle);
}

// Reviewer Inc #2: consecutive undo refuses to carry revision across interleaved remote edit
const applyPatch = (body) => {
  equal(body.expected_revision, activeGoalDetail.revision);
  activeGoalDetail = { ...activeGoalDetail, title: body.title ?? activeGoalDetail.title,
    revision: activeGoalDetail.revision + 1 };
  return { data: activeGoalDetail };
};
updateGoalHandler = applyPatch;
activeGoalDetail = { ...mockData.draftDetail, title: "起始标题", revision: 1 };
resetFibers();
byId(expandAll(renderDraft()), "plan-title-edit-btn").props.onClick();
byId(expandAll(renderDraft()), "plan-title-input").props.onChange({ target: { value: "本地改标题" } });
byId(expandAll(renderDraft()), "plan-title-input").props.onKeyDown({ key: "Enter" });
await tick();
equal(activeGoalDetail.revision, 2);
activeGoalDetail = { ...activeGoalDetail, title: "他人改标题", revision: 3 };
byId(expandAll(renderDraft()), "plan-work-mentor-toggle-dw1").props.onChange({ target: { checked: false } });
await tick();
equal(activeGoalDetail.revision, 4);
byId(expandAll(renderDraft()), "plan-undo-btn").props.onClick(); await tick();
equal(activeGoalDetail.revision, 5);
const undo = byId(expandAll(renderDraft()), "plan-undo-btn");
if (!undo.props.disabled) await undo.props.onClick();
await tick();
equal(activeGoalDetail.title, "他人改标题");
updateGoalHandler = null;

// Reviewer R2 #6 followStage dirty check
activeGoalDetail = { ...mockData.draftDetail, works: [mockData.draftDetail.works[0], { ...mockData.draftDetail.works[1], window_start: "2026-12-21", window_end: "2027-01-01", draft_spec: { candidate_id: "e-zheng", follow_stage: false } }] };
resetFibers(); byId(expandAll(renderDraft()), "plan-work-select-dw2").props.onClick(); byId(expandAll(renderDraft()), "plan-drawer-follow-stage").props.onClick();
equal(Boolean(byId(expandAll(renderDraft()), "plan-drawer-apply-schedule")), true);

// NERE-2534 B4: undo deleted stage restores full stage + child work subtree
const removedStage = { id: "s-del", title: "Stage", window_start: "2027-01-04", window_end: "2027-01-10" };
const child = { ...removedStage, id: "w-del", parent_work_id: "s-del" };
const undoSubtree = H.buildGoalUndoPatch({ revision: 5, stages: [], works: [] }, H.buildUndoEntryFromDiff({ revision: 4, stages: [removedStage], works: [child] }, { revision: 5, stages: [], works: [] }));
deepEqual(undoSubtree?.upsert_stages?.map((s) => s.id), ["s-del"]);
deepEqual(undoSubtree?.upsert_works?.map((w) => [w.id, w.parent_work_id]), [["w-del", "s-del"]]);

// NERE-2534 C4 + B7 + B8: closed dialog 503 preserves exact raw text (incl whitespace/newlines); partial attachment failure warns clearly & keeps remaining valid files + text
const originalRaw = "  scope\\n\\nrequirements  ";
equal(H.buildPromptFallbackDraft(originalRaw).description, originalRaw);
resetFibers(); H.clearStagedMaterials(); calls.toasts.length = 0; botTurnHandler = null;
const findDlg = (root) => { let hit = null; walk(root, (e) => { if (!hit && typeof e.props?.open === "boolean" && byId(e, "plan-manual-create-dialog")) hit = e; }); return hit; };
let listTree = renderList();
equal(findDlg(listTree)?.props.open, false);
equal(byId(listTree, "plan-ai-fallback-notice"), null);
byId(listTree, "plan-ai-prompt-input").props.onChange({ target: { value: originalRaw } }); listTree = renderList();
await byId(listTree, "plan-ai-draft-btn").props.onClick(); await tick(); listTree = renderList();
equal(findDlg(listTree)?.props.open, true);
equal(Boolean(byId(listTree, "plan-ai-fallback-notice")) && byId(listTree, "plan-create-desc").props.value === originalRaw, true);
equal(Boolean(byId(listTree, "plan-create-start").props.value && byId(listTree, "plan-create-end").props.value), true);
byId(listTree, "plan-create-start").props.onChange({ target: { value: "2027-04-01" } }); byId(listTree, "plan-create-end").props.onChange({ target: { value: "2027-05-15" } });
findDlg(listTree)?.props.onOpenChange(false); listTree = renderList();
equal(findDlg(listTree)?.props.open, false);
H.setStagedMaterials("o1", [{ name: "bad.exe", size: 1, type: "", file: { name: "bad.exe" } }, { name: "ok.pptx", size: 1, type: "", file: { name: "ok.pptx" } }], "u1");
let turnBodies = [];
uploadAttHandler = (req) => req.body.file.name === "bad.exe" ? Promise.reject(new Error("unsupported type")) : Promise.resolve({ data: { id: "att-pptx", filename: "ok.pptx", size_bytes: 1, content_type: "application/octet-stream" } });
botTurnHandler = (opts) => { turnBodies.push(JSON.parse(opts?.body || "{}")); return new Response(JSON.stringify({ type: "final", response: { messages: [{ type: "plan_card", title: "AI草案", fields: [], link: "/plan/goal/11111111-1111-1111-1111-111111111111" }], steps: [] } }) + "\\n", { status: 200 }); };
resetFibers(); listTree = renderList();
let fileInput = null; walk(listTree, (e) => { if (!fileInput && e.type === "input" && e.props?.type === "file") fileInput = e; });
equal(String(fileInput?.props?.accept || "").includes(".docx,.pptx"), true);
await byId(listTree, "plan-ai-draft-btn").props.onClick(); await tick();
equal(calls.toasts.some((m) => String(m).includes("bad.exe") && String(m).includes("DOCX/PPTX")), true);
equal(calls.nav.at(-1)?.href, "/plan/goal/11111111-1111-1111-1111-111111111111");
uploadAttHandler = null;

// NERE-2534 C1/C5 & B6 PlanSideChat: collapse/expand, diff confirm -> AI highlight + undo, swap keeps card on failure & cancels only after replacement, bilingual zero-Chinese structured cards, and 3-way compare
const aiAddedWork = { id: "dw-ai-test", parent_work_id: "s1", title: "测试", window_start: "2026-12-21", window_end: "2027-01-01", work_kind: "execution", allocation_percent: 20, status: "open", draft_spec: { candidate_id: "e-lin", candidate_name: "林雾" } };
sideMessages = [{ role: "assistant", payload: { messages: [
  { type: "plan_change_card", card_id: "diff-1", goal_id: "g-draft", title: "Draft Goal", before_start_date: "2026-12-21", after_start_date: "2026-12-22", diffs: [
    { kind: "project_dates", change_type: "updated", label: "project_dates", before_window: "2026-12-21..2027-01-01", after_window: "2026-12-22..2027-01-01" },
    { kind: "stage", change_type: "added", label: "Stage A", after_stage_goal: "Deliver", after_window: "2026-12-22..2026-12-28" },
    { kind: "work", change_type: "added", label: "QA", stage_title: "Stage A", after_window: "2026-12-22..2026-12-28", after_assignee_state: "assigned", after_assignee_name: "Lin", after_allocation_percent: 20, after_mentor_name: "Chen", work_id: "dw-ai-test" },
  ], affected_people: ["Lin"], target_work_id: "dw-ai-test", status: "pending" },
  { type: "plan_compare_card", card_id: "cmp-1", goal_id: "g-draft", title: "Draft Goal", options: [
    { key: "fastest", label: "Fast", duration_days: 14, peak_load_percent: 90, mentor_pair_count: 1, unassigned_count: 0, summary: "", work_diffs: [{ work_title: "QA", window_start: "2026-12-22", window_end: "2026-12-28", assignee_state: "assigned", assignee_name: "Lin" }], differences: [] },
    { key: "balanced", label: "Balanced", duration_days: 21, peak_load_percent: 60, mentor_pair_count: 1, unassigned_count: 0, summary: "", work_diffs: [{ work_title: "QA", window_start: "2026-12-29", window_end: "2027-01-04", assignee_state: "unassigned" }], differences: [] },
    { key: "mentoring", label: "Mentor", duration_days: 21, peak_load_percent: 70, mentor_pair_count: 2, unassigned_count: 0, summary: "", work_diffs: [], differences: [] },
  ], status: "pending" },
], steps: [] } }];
activeGoalDetail = { ...mockData.draftDetail, revision: 1 };
applyAiHandler = (b) => {
  if (b.card_id === "diff-1" && b.action === "confirm") {
    activeGoalDetail = { ...mockData.draftDetail, revision: 2, works: [...mockData.draftDetail.works, aiAddedWork] };
    return { data: { status: "confirmed", goal: activeGoalDetail, highlighted_work_ids: ["dw-ai-test"] } };
  }
  return { data: { status: b.action === "cancel" ? "cancelled" : "confirmed", goal: activeGoalDetail, highlighted_work_ids: [] } };
};
updateGoalHandler = (b) => {
  activeGoalDetail = { ...activeGoalDetail, revision: activeGoalDetail.revision + 1, works: activeGoalDetail.works.filter((w) => !(b.delete_work_ids ?? []).includes(w.id)) };
  return { data: activeGoalDetail };
};
resetFibers(); calls.applyAi.length = 0;
botTurnHandler = () => new Response(JSON.stringify({ detail: "fail" }), { status: 503 });
let dSide = expandAll(renderDraft());
equal(Boolean(byId(dSide, "plan-side-chat") && byId(dSide, "plan-side-quick-fastest") && byId(dSide, "plan-diff-card-diff-1") && byId(dSide, "plan-compare-card-cmp-1")), true);
await byId(dSide, "plan-diff-swap-diff-1").props.onClick(); await tick();
equal(calls.applyAi.some((c) => c.card_id === "diff-1" && c.action === "cancel"), false);
botTurnHandler = () => new Response(JSON.stringify({ type: "final", response: { messages: [{ type: "plan_change_card", card_id: "diff-2", goal_id: "g-draft", target_work_id: "dw-ai-test", title: "Draft Goal", diffs: [], status: "pending" }], steps: [] } }) + "\\n", { status: 200 });
await byId(expandAll(renderDraft()), "plan-diff-swap-diff-1").props.onClick(); await tick();
equal(calls.applyAi.some((c) => c.card_id === "diff-1" && c.action === "cancel"), true);
botTurnHandler = null;
sideMessages[0].payload.messages[0].status = "pending";
// NERE-2751 CB4: an unverified card is shown (even read-only) and the side-chat fallback never submits it
const unvCard = { type: "plan_change_card", card_id: "read-only", goal_id: "g1", title: "调换", status: "pending", diffs: [], displaced_projects: [], impact_unverified: true };
equal(byId(expandAll(R.createElement(PlanChangeDiffCard, { card: unvCard })), "plan-diff-unverified-lock-read-only")?.props.role, "alert");
equal(byId(expandAll(R.createElement(PlanChangeDiffCard, { card: { ...unvCard, status: "confirmed" } })), "plan-diff-unverified-lock-read-only"), null);
sideMessages[0].payload.messages[0].impact_unverified = true;
const appliedBefore = calls.applyAi.length;
await byId(expandAll(renderDraft()), "plan-diff-confirm-diff-1").props.onClick(); await tick();
equal(calls.applyAi.length, appliedBefore);
delete sideMessages[0].payload.messages[0].impact_unverified;
await byId(expandAll(renderDraft()), "plan-diff-confirm-diff-1").props.onClick(); await tick();
dSide = expandAll(renderDraft());
equal(Boolean(byId(dSide, "plan-work-ai-badge-dw-ai-test")) && !byId(dSide, "plan-undo-btn").props.disabled, true);
await byId(dSide, "plan-undo-btn").props.onClick(); await tick();
dSide = expandAll(renderDraft());
equal(Boolean(byId(dSide, "plan-work-ai-badge-dw-ai-test")) || activeGoalDetail.works.some((w) => w.id === "dw-ai-test"), false);
byId(dSide, "plan-compare-option-cmp-1-balanced").props.onClick(); dSide = expandAll(renderDraft());
await byId(dSide, "plan-compare-confirm-cmp-1").props.onClick(); await tick();
equal(calls.applyAi.at(-1)?.option_key, "balanced");
await i18n.changeLanguage("en");
const [enDiffCard, enCompareCard] = sideMessages[0].payload.messages;
const enDiffHtml = renderToStaticMarkup(expandAll(PlanChangeDiffCard({ card: { ...enDiffCard, status: "pending" }, onConfirm: () => {}, onSwap: () => {}, onCancel: () => {} })));
const enCompareHtml = renderToStaticMarkup(expandAll(PlanChangeDiffCard({ card: enCompareCard, onConfirm: () => {}, onCancel: () => {} })));
equal(enCompareHtml.includes("Balanced load") && enCompareHtml.includes("14d · Peak 90%") && enDiffHtml.includes("Project Timeline"), true);
equal(/[一-鿿]/.test(enDiffHtml + enCompareHtml), false);
const win = "2027-01-04 → 2027-01-08";
const move = { ...enDiffCard, diffs: [
  { kind: "work", change_type: "updated", label: "Test", before: "Stage A / " + win, after: "Stage B / " + win, stage_title: "Stage B", before_stage_title: "Stage A", after_stage_title: "Stage B", before_window: win, after_window: win, before_assignee_state: "assigned", after_assignee_state: "assigned", before_assignee_name: "Alex", after_assignee_name: "Alex", before_allocation_percent: 20, after_allocation_percent: 20 },
  { kind: "stage", change_type: "updated", label: "Stage B", before: win, after: win, before_title: "Stage A", after_title: "Stage B", before_window: win, after_window: win },
] };
const moved = renderToStaticMarkup(expandAll(PlanChangeDiffCard({ card: move })));
equal(moved.includes("Stage A / ") && moved.includes("Stage B / ") && moved.includes("Stage A · 2027") && moved.includes("Stage B · 2027"), true);
const comboRename = { ...enDiffCard, diffs: [
  { kind: "stage", change_type: "updated", label: "Stage Two", before: win, after: win, before_title: "Stage 2", after_title: "Stage Two", before_stage_goal: "Old Goal", after_stage_goal: "New Goal", before_window: win, after_window: win },
  { kind: "work", change_type: "updated", label: "New Task", stage_title: "Stage Two", before: "Old Task", after: "New Task", before_title: "Old Task", after_title: "New Task", before_window: win, after_window: win, before_assignee_state: "unassigned", after_assignee_state: "unassigned", before_allocation_percent: 20, after_allocation_percent: 20 },
  { kind: "work", change_type: "updated", label: "Active Rename", before: "Active Old", after: "Active New", before_title: "Active Old", after_title: "Active New", before_window: win, after_window: win },
] };
const comboHtml = renderToStaticMarkup(expandAll(PlanChangeDiffCard({ card: comboRename })));
equal(["Stage 2", "Stage Two", "Old Goal", "New Goal", "Old Task", "New Task", "Active Old", "Active New"].every((s) => comboHtml.includes(s)), true);
const addAndExtend = { ...enDiffCard, diffs: [{
  kind: "summary" as const, change_type: "updated" as const, label: "Renamed",
  before: "Alice", after: "Alice + Bob",
  before_title: "Original", after_title: "Renamed",
  before_window: "2026-04-20→2026-04-29",
  after_window: "2026-04-20→2026-05-01",
}] };
const shownAddAndExtend = renderToStaticMarkup(expandAll(PlanChangeDiffCard({ card: addAndExtend })));
equal(["Original", "Renamed", "Alice + Bob", "2026-04-29", "2026-05-01"].every((value) => shownAddAndExtend.includes(value)), true);
await i18n.changeLanguage("zh-CN");
byId(dSide, "plan-side-chat-collapse").props.onClick(); dSide = expandAll(renderDraft());
equal(Boolean(byId(dSide, "plan-side-chat-expand")) && !byId(dSide, "plan-side-chat"), true);
byId(dSide, "plan-side-chat-expand").props.onClick(); dSide = expandAll(renderDraft());
equal(Boolean(byId(dSide, "plan-side-chat")), true);
const sideOnlyHtml = renderToStaticMarkup(dSide);
equal(sideOnlyHtml.includes("AI 帮你排") && !sideOnlyHtml.includes("collab."), true);
`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })

  test("NERE-2535 Screen 4: PublishPlanModal preview, gating, rejection_mode, and publish", () => {
    const script = `import { mock } from "bun:test"; import { deepEqual, equal } from "node:assert/strict"; import { renderToStaticMarkup } from "react-dom/server";
const [R, RQ, CL] = await Promise.all(["react", "@tanstack/react-query", "./src/client/index.ts"].map((p) => import(p)));
const fiberMap = new Map(), calls = { preview: [], publish: [], toasts: [], inv: [], onPub: [] }; let curKey = "root";
const getF = (k) => { let f = fiberMap.get(k); if (!f) { f = { s: [], r: [], si: 0, ri: 0 }; fiberMap.set(k, f); } return f; };
mock.module("react", () => ({ ...R, useId: () => "pm-id", useEffect: () => {}, useLayoutEffect: () => {}, useSyncExternalStore: (_s, g) => g(), useRef: (init) => { const f = getF(curKey); return (f.r[f.ri++] ??= { current: init }); }, useState: (init) => { const f = getF(curKey), i = f.si++; if (!(i in f.s)) f.s[i] = typeof init === "function" ? init() : init; return [f.s[i], (v) => { f.s[i] = typeof v === "function" ? v(f.s[i]) : v; }]; } }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
mock.module("sonner", () => ({ toast: { error: (m) => calls.toasts.push(m), success: (m) => calls.toasts.push(m) } }));
mock.module("@/components/ui/dialog", () => ({ Dialog: ({ open, children }) => (open ? children : null), DialogContent: ({ children, ...p }) => R.createElement("div", p, children), DialogHeader: ({ children }) => R.createElement("div", null, children), DialogTitle: ({ children }) => R.createElement("h2", null, children), DialogDescription: ({ children }) => R.createElement("p", null, children), DialogFooter: ({ children }) => R.createElement("div", null, children) }));
let previewData = { goal_id: "g1", goal_title: "采购试点", rejection_mode: "vacate_one", can_publish: false, blocked_over_100: true, needs_elastic_confirm: true, has_sprint_quota: true, blocking_reasons: ["郑岚在 2026-12-21 将达到 130%"], invitations: [{ work_id: "w1", work_title: "后端接口", stage_title: "阶段1", stage_index: 1, employee_id: "e1", employee_name: "程野", role_in_work: "execution", cross_department: true, allocation_percent: 40, days_per_week: 2, window_start: "2026-12-21", window_end: "2026-12-25", requires_manager_approval: true, approver_manager_name: "韩霁", needs_sprint_quota: true }, { work_id: "w1", work_title: "后端接口", stage_title: "阶段1", stage_index: 1, employee_id: "e2", employee_name: "郑岚", role_in_work: "mentor", mentee_name: "程野", allocation_percent: 10, days_per_week: 0.5, window_start: "2026-12-21", window_end: "2026-12-25", blocked_over_100: true, overload_reason: "超 100%" }], unassigned_works: [{ work_id: "w2", work_title: "灰度发布", stage_title: "阶段2", stage_index: 2 }] };
mock.module("@tanstack/react-query", () => ({ ...RQ, useQueryClient: () => ({ invalidateQueries: async (arg) => calls.inv.push(arg) }), useQuery: (o) => o.enabled ? (calls.preview.push(o.queryKey), { isPending: false, isError: false, data: previewData, refetch: async () => {} }) : { isPending: false, isError: false, data: undefined }, useMutation: (o) => ({ isPending: false, mutate: async (arg) => { const r = await o.mutationFn(arg); await o.onSuccess?.(r, arg); } }) }));
mock.module("@/client", () => ({ ...CL, CollabService: { ...CL.CollabService, previewCollabGoalPublish: async () => ({ data: previewData }), publishCollabGoal: async (req) => (calls.publish.push(req), { data: { goal: { id: "g1", status: "active" }, patches: [{ id: "p1" }], rejection_mode: req.body.rejection_mode, unassigned_work_ids: ["w2"] } }) } }));
const [{ PublishPlanModal }, { StageColumn }, zhCollab, enCollab] = await Promise.all([import("./src/components/PlanCanvas/PublishPlanModal.tsx"), import("./src/components/PlanCanvas/StageColumn.tsx"), import("./src/i18n/locales/zh-CN/collab.json"), import("./src/i18n/locales/en/collab.json")]);
deepEqual(Object.keys(zhCollab.default.publishModal).sort(), Object.keys(enCollab.default.publishModal).sort());
const walk = (n, fn) => { if (n && typeof n === "object") { if (Array.isArray(n)) n.forEach((c) => walk(c, fn)); else { fn(n); walk(n.props?.children, fn); } } }, byId = (n, id) => { let r = null; walk(n, (e) => { if (!r && e.props?.["data-testid"] === id) r = e; }); return r; }, expandAll = (n, path = "m") => { if (!n || typeof n !== "object") return n; if (Array.isArray(n)) return n.map((c, i) => expandAll(c, path + "[" + i + "]")); if (typeof n.type === "function") { const fk = path + ":" + (n.type.name || "f"); const prev = curKey; curKey = fk; const f = getF(fk); f.si = 0; f.ri = 0; const out = n.type(n.props); curKey = prev; return expandAll(out, fk); } return n.props?.children !== undefined ? { ...n, props: { ...n.props, children: expandAll(n.props.children, path) } } : n; };
const renderModal = () => { curKey = "root"; const f = getF(curKey); f.si = 0; f.ri = 0; return expandAll(PublishPlanModal({ orgId: "o1", goalId: "g1", goalTitle: "采购试点", expectedRevision: 4, open: true, onOpenChange: () => {}, onPublished: (g) => calls.onPub.push(g) })); };
let tree = renderModal(), html = renderToStaticMarkup(tree);
equal(["发出「采购试点」？", "本人同意才算数", "需 韩霁 同意", "其他部门", "带教 程野", "灰度发布", "郑岚在 2026-12-21 将达到 130%", "collab."].every((s, idx) => idx < 7 ? html.includes(s) : !html.includes(s)) && byId(tree, "publish-plan-submit-btn").props.disabled, true);
// Over-100% hard lock stays disabled even when can_publish is true and elastic is checked
previewData = { ...previewData, can_publish: true, blocked_over_100: false, blocking_reasons: [] };
byId(renderModal(), "publish-plan-sprint-checkbox").props.onChange({ target: { checked: true } });
equal(byId(renderModal(), "publish-plan-submit-btn").props.disabled, true);
byId(renderModal(), "publish-plan-sprint-checkbox").props.onChange({ target: { checked: false } });
// Blocker 1: elastic quota requires both checkbox AND non-empty reason
previewData = { ...previewData, invitations: previewData.invitations.map((it) => ({ ...it, needs_sprint_quota: true, blocked_over_100: false })), can_publish: true, blocked_over_100: false, has_sprint_quota: true, needs_elastic_confirm: false, blocking_reasons: [] };
byId(renderModal(), "publish-plan-sprint-checkbox").props.onChange({ target: { checked: true } });
equal(byId(renderModal(), "publish-plan-submit-btn").props.disabled, true);
byId(renderModal(), "publish-plan-sprint-checkbox").props.onChange({ target: { checked: false } });
previewData = { ...previewData, needs_elastic_confirm: true, has_sprint_quota: true, can_publish: true };
equal(byId(renderModal(), "publish-plan-submit-btn").props.disabled, true);
byId(renderModal(), "publish-plan-sprint-checkbox").props.onChange({ target: { checked: true } });
byId(renderModal(), "publish-plan-elastic-reason").props.onChange({ target: { value: "保障关键里程碑交付" } });
byId(renderModal(), "publish-mode-all-or-nothing").props.onChange();
equal(byId(tree = renderModal(), "publish-plan-submit-btn").props.disabled, false);
await byId(tree, "publish-plan-submit-btn").props.onClick();
deepEqual(calls.publish[0], { path: { org_id: "o1", goal_id: "g1" }, body: { rejection_mode: "all_or_nothing", allow_elastic: true, elastic_reason: "保障关键里程碑交付", expected_revision: 4 } });
await i18n.changeLanguage("en");
previewData = { ...previewData, can_publish: false, blocking_reasons: ["Includes hidden or departed members; please re-select before publishing"] };
const english = renderToStaticMarkup(renderModal());
equal(english.includes("hidden or departed employees"), true);
equal(english.includes("departed members"), false);
await i18n.changeLanguage("zh-CN");
previewData = { ...previewData, blocking_reasons: ["林清 · 人员交接：负荷已超 100%，不能发出"] };
equal(renderToStaticMarkup(renderModal()).includes("林清 · 人员交接"), true);
const mHtml = renderToStaticMarkup(expandAll(StageColumn({ stage: { id: "st-1", title: "阶段1", stage_goal: "", window_start: "2026-12-14", window_end: "2026-12-25", sort_order: 0, work_ids: ["wm-1"] }, stageIndex: 0, works: [{ id: "wm-1", title: "接口开发", deliverable: "d", window_start: "2026-12-14", window_end: "2026-12-18", status: "planned", allocation_percent: 40, work_kind: "execution" }], commitmentsByWorkId: new Map([["wm-1", [{ id: "mc-1", work_id: "wm-1", employee_id: "e2", employee_name: "郑岚", role_in_work: "mentor", allocation_percent: 10, start_date: "2026-12-14", end_date: "2026-12-18", status: "active", person_redacted: false }]]]), assessments: {}, projectStart: "2026-12-14", projectEnd: "2026-12-25", editable: false, selectedWorkId: null, onSaveStage: () => {}, onAddWork: () => {}, onSelectWork: () => {}, onDropPerson: () => {}, onToggleMentor: () => {}, onExtendProject: () => {} })));
equal(calls.onPub[0]?.status === "active" && mHtml.includes("待指派") && mHtml.includes("郑岚带") && mHtml.includes("0.5"), true);
`
    const r = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(r.status, 0, r.stderr || r.stdout)
  })

  test("NERE-2536 Screen 5: active board/timeline toggle, 6 work states, feedback modal, and AI watch side chat", () => {
    const script = `import { mock } from "bun:test"; import { deepEqual, equal } from "node:assert/strict"; import { renderToStaticMarkup } from "react-dom/server";
const [R, RQ, CL] = await Promise.all(["react", "@tanstack/react-query", "./src/client/index.ts"].map((p) => import(p)));
const fiberMap = new Map(), calls = { previewStuck: [], applyAi: [], complete: [], feedback: [], inv: [] }; let curKey = "root";
const getF = (k) => { let f = fiberMap.get(k); if (!f) { f = { s: [], r: [], si: 0, ri: 0 }; fiberMap.set(k, f); } return f; };
mock.module("react", () => ({ ...R, useId: () => "s5-id", useEffect: () => {}, useLayoutEffect: () => {}, useSyncExternalStore: (_s, g) => g(), useRef: (init) => { const f = getF(curKey); return (f.r[f.ri++] ??= { current: init }); }, useState: (init) => { const f = getF(curKey), i = f.si++; if (!(i in f.s)) f.s[i] = typeof init === "function" ? init() : init; return [f.s[i], (v) => { f.s[i] = typeof v === "function" ? v(f.s[i]) : v; }]; } }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
mock.module("sonner", () => ({ toast: { error: () => {}, success: () => {}, info: () => {} } }));
mock.module("@/components/Profile/QueryState", () => ({ ProfileError: () => null, ProfileLoading: () => null }));
mock.module("@/components/ui/dialog", () => ({ Dialog: ({ open, children }) => (open ? children : null), DialogContent: ({ children, ...p }) => R.createElement("div", p, children), DialogHeader: ({ children }) => R.createElement("div", null, children), DialogTitle: ({ children }) => R.createElement("h2", null, children), DialogDescription: ({ children }) => R.createElement("p", null, children), DialogFooter: ({ children }) => R.createElement("div", null, children) }));
mock.module("@/components/Chat/ChatComposer", () => ({ ChatComposer: ({ placeholder }) => R.createElement("div", { "data-testid": "chat-composer" }, placeholder) }));
mock.module("@/components/Chat/ChatMessages", () => ({ ChatMessages: ({ messages, renderMessage }) => R.createElement("div", null, messages.map((m, i) => R.createElement("div", { key: i }, renderMessage(m)))) }));
let swapTurnIdx = 0;
mock.module("@/components/Chat/useStreamingTurn", () => ({
	useStreamingTurn: (opts?: {
		onComplete?: (
			id: string,
			user: unknown,
			res: unknown,
		) => void;
	}) => ({
		text: "",
		tools: [],
		stopped: false,
		isPending: false,
		run: async (_req: unknown, user: unknown) => {
			const idx = swapTurnIdx++;
			opts?.onComplete?.(
				"sess-act-1",
				{ role: "user", payload: user },
				{
					messages:
						idx === 0
							? [
									{
										type: "plan_change_card",
										card_id: "unrelated-card",
										goal_id: "g-act",
										target_work_id: "w4",
										status: "pending",
										candidate_ids: ["e9"],
										diffs: [
											{
												label: "上线保障",
												kind: "summary",
												change_type: "updated",
												before: "吴棠",
												after: "吴棠 + 新人",
											},
										],
									},
									{
										type: "plan_change_card",
										card_id: "remove-assignee",
										goal_id: "g-act",
										target_work_id: "w3",
										status: "pending",
										candidate_ids: [],
										diffs: [
											{
												label: "后端接口",
												kind: "summary",
												change_type: "updated",
												before: "程野",
												after: "缺人",
											},
										],
									},
									{
										type: "plan_change_card",
										card_id: "mixed-removal-and-add",
										goal_id: "g-act",
										target_work_id: "w3",
										status: "pending",
										change_kind: null,
										candidate_ids: ["e9"],
										replace_employee_ids: ["e-cheng"],
										diffs: [
											{
												label: "后端接口",
												work_id: "w3",
												kind: "summary",
												change_type: "updated",
												before: "程野",
												after: "缺人",
											},
											{
												label: "上线保障",
												work_id: "w4",
												kind: "summary",
												change_type: "updated",
												before: "吴棠",
												after: "吴棠 + 新人",
											},
										],
									},
								]
							: [
									{
										type: "plan_change_card",
										card_id: "replace-2",
										goal_id: "g-act",
										target_work_id: "w3",
										change_kind: "replace_person",
										status: "pending",
										candidate_ids: ["e-new"],
										replace_employee_ids: ["e-cheng"],
										diffs: [
											{
												label: "后端接口",
												work_id: "w3",
												kind: "summary",
												change_type: "updated",
												before: "程野",
												after: "林雾（每周 2 天）",
											},
										],
									},
								],
					steps: [],
				},
			);
		},
		stop: () => {},
	}),
}));
const msgCache = new Map();
const activeDetail = {
  id: "g-act", title: "采购协作试点", description: "", target_start: "2026-12-14", target_end: "2027-01-15",
  expected_end_date: "2027-01-17", delay_days: 2, status: "active", owner_name: "陈墨", can_manage: true, revision: 2,
  stages: [
    { id: "st1", title: "摸清需求", stage_goal: "确认最小流程", window_start: "2026-12-14", window_end: "2026-12-18", status: "completed", progress_percent: 100, work_ids: ["w1"] },
    { id: "st2", title: "做出小样", stage_goal: "演示小样", window_start: "2026-12-21", window_end: "2027-01-01", status: "in_progress", progress_percent: 50, work_ids: ["w2", "w3"] },
    { id: "st3", title: "上线验收", stage_goal: "正式上线", window_start: "2027-01-04", window_end: "2027-01-15", status: "not_started", progress_percent: 0, work_ids: ["w4", "w5", "w6"] },
  ],
  works: [
    { id: "w1", parent_work_id: "st1", title: "采购访谈", window_start: "2026-12-14", window_end: "2026-12-18", status: "done", display_status: "completed", work_kind: "execution" },
    { id: "w2", parent_work_id: "st2", title: "前端交互", window_start: "2026-12-21", window_end: "2027-01-01", status: "in_progress", display_status: "in_progress", work_kind: "execution", required_capabilities: [{ key: "fe" }] },
    { id: "w3", parent_work_id: "st2", title: "后端接口", window_start: "2026-12-21", window_end: "2027-01-01", status: "in_progress", display_status: "stuck", delay_days: 2, work_kind: "execution" },
    { id: "w4", parent_work_id: "st3", title: "上线保障", window_start: "2027-01-04", window_end: "2027-01-15", status: "open", display_status: "accepted", work_kind: "execution" },
    { id: "w5", parent_work_id: "st3", title: "测试", window_start: "2027-01-04", window_end: "2027-01-15", status: "open", display_status: "waiting_confirm", pending_assignees: ["林雾"], work_kind: "execution" },
    { id: "w6", parent_work_id: "st3", title: "采购验收", window_start: "2027-01-04", window_end: "2027-01-15", status: "open", display_status: "missing_person", work_kind: "execution" },
  ],
  commitments: [
    { id: "c1", work_id: "w1", employee_id: "e1", employee_name: "周屿", allocation_percent: 40, status: "done", person_redacted: false },
    { id: "c2", work_id: "w2", employee_id: "e2", employee_name: "Alex", allocation_percent: 40, status: "active", can_complete: true, can_submit_feedback: false, person_redacted: false },
    { id: "c3", work_id: "w3", employee_id: "e3", employee_name: "程野", allocation_percent: 40, status: "active", person_redacted: false },
    { id: "c4", work_id: "w4", employee_id: "e4", employee_name: "吴棠", allocation_percent: 20, status: "active", person_redacted: false },
  ],
  stuck_alerts: [{ work_id: "w3", work_title: "后端接口", delay_days: 2, next_stage_id: "st3", next_stage_title: "阶段 3", projected_next_stage_start: "2027-01-06", message: "后端接口晚 2 天，阶段 3 会推迟到 01-06 开始。怎么处理？" }],
};
mock.module("@tanstack/react-query", () => ({
  ...RQ,
  useQueryClient: () => ({
    invalidateQueries: async (k) => calls.inv.push(k),
    setQueryData: (k, u) => { const key = JSON.stringify(k); const next = typeof u === "function" ? u(msgCache.get(key)) : u; msgCache.set(key, next); },
  }),
  useQuery: (o) => {
    const k = o.queryKey;
    if (k[0] === "plan-side-chat-session") return { isPending: false, isError: false, data: "sess-act-1" };
    if (k[0] === "plan-side-chat-messages") return { isPending: false, isError: false, data: msgCache.get(JSON.stringify(k)) ?? [] };
    if (k[0] === "assignment-feedback-capabilities") return { isPending: false, isError: false, isSuccess: true, data: [{ key: "fe", name: "前端开发" }] };
    if (k.includes("plan-scope")) return { isPending: false, isError: false, data: activeDetail };
    if (k[0] === "capabilities") return { isPending: false, isError: false, data: { schema_version: { id: "v1", version: 1, levels: ["L1", "L2"] }, data: [{ id: "cap1", code: "BE-01", name: "Go 服务开发", category: "后端工程", description: "高并发服务", rubric: {}, employee_count: 3 }] } };
    if (k[0] === "capacity" && k[1] === "o1" && k[2] === "me") return { isPending: false, isError: false, data: sidebarWeek ? { weeks: [sidebarWeek] } : undefined };
    return { isPending: false, isError: false, data: undefined };
  },
  useMutation: (o) => { const run = async (v) => { try { const r = await o.mutationFn(v); await o.onSuccess?.(r, v); return r; } catch (e) { o.onError?.(e, v); throw e; } }; return { isPending: false, mutateAsync: run, mutate: (v) => { void run(v).catch(() => {}); } }; },
}));
let completeAttempt = 0;
mock.module("@/client", () => ({
  ...CL,
  CapabilitiesService: { readCapabilities: async () => ({ data: { data: [{ key: "fe", name: "前端开发" }] } }) },
  CollabService: {
    ...CL.CollabService,
    getCollabGoalDetail: async () => ({ data: activeDetail }),
    previewStuckAction: async (req) => { calls.previewStuck.push(req); const d = req.body.action === "delay_next_stage", s = Boolean(req.body.exclude_candidate_ids?.length); return { data: { type: "plan_change_card", stuck_action: d ? "delay_next_stage" : "add_person", card_id: d ? "card-del-1" : s ? "card-add-2" : "card-add-1", goal_id: "g-act", title: "采购协作试点", before_end_date: d ? "2027-01-17" : null, after_end_date: d ? "2027-01-15" : null, target_work_id: d ? null : "w3", candidate_ids: d ? [] : s ? ["e-zhao"] : ["e-su"], diffs: [{ label: "后端接口", kind: "summary", change_type: "updated", before: "程野", after: s ? "程野 + 赵云（每周 2 天）" : "程野 + 苏禾（每周 2 天）" }], consent_people: [s ? "赵云" : "苏禾"], notice_only_people: ["程野"], status: "pending" } }; },
    applyPlanAiChanges: async (req) => (calls.applyAi.push(req.body), { data: { status: "confirmed", goal: activeDetail, highlighted_work_ids: ["w3"] } }),
    completeCollabCommitment: async (req) => { calls.complete.push(req.path.commitment_id); if (++completeAttempt === 1) { activeDetail.commitments[1].can_complete = false; activeDetail.commitments[1].can_submit_feedback = true; throw new Error("409"); } return { data: {} }; },
    createCommitmentFeedback: async (req) => (calls.feedback.push(req), { data: "req-1" }),
  },
}));
const [{ PlanCanvasShell }, zhCollab, enCollab] = await Promise.all([import("./src/components/PlanCanvas/PlanCanvasShell.tsx"), import("./src/i18n/locales/zh-CN/collab.json"), import("./src/i18n/locales/en/collab.json")]);
deepEqual(Object.keys(zhCollab.default.planCanvas).sort(), Object.keys(enCollab.default.planCanvas).sort());
const walk = (n, fn) => { if (n && typeof n === "object") { if (Array.isArray(n)) n.forEach((c) => walk(c, fn)); else { fn(n); walk(n.props?.children, fn); } } }, byId = (n, id) => { let r = null; walk(n, (e) => { if (!r && e.props?.["data-testid"] === id) r = e; }); return r; }, expandAll = (n, path = "s5") => { if (!n || typeof n !== "object") return n; if (Array.isArray(n)) return n.map((c, i) => expandAll(c, path + "[" + i + "]")); if (typeof n.type === "function") { const fk = path + ":" + (n.type.name || "f"); const prev = curKey; curKey = fk; const f = getF(fk); f.si = 0; f.ri = 0; const out = n.type(n.props); curKey = prev; return expandAll(out, fk); } return n.props?.children !== undefined ? { ...n, props: { ...n.props, children: expandAll(n.props.children, path) } } : n; };
const renderShell = () => { curKey = "root"; const f = getF(curKey); f.si = 0; f.ri = 0; return expandAll(PlanCanvasShell({ orgId: "o1", goalId: "g-act", onNavigate: () => {} })); };

let tree = renderShell(), html = renderToStaticMarkup(tree);
equal(["预计 01-17 完成", "晚 2 天", "时间线视图", "正常", "卡住", "已同意", "等确认", "林雾", "缺人", "标记完成并写反馈", "AI 帮你盯", "后端接口晚 2 天"].every((s) => html.includes(s)), true);
equal(["泳道", "关键路径", "临界虚线", "collab."].every((bad) => !html.includes(bad)), true);
equal(Boolean(byId(tree, "plan-mini-stage-progress")) && Boolean(byId(tree, "plan-canvas-board")), true);

// Toggle to timeline view
byId(tree, "plan-view-toggle-btn").props.onClick();
tree = renderShell(); html = renderToStaticMarkup(tree);
equal(Boolean(byId(tree, "plan-timeline-view")) && !byId(tree, "plan-canvas-board") && html.includes("画布视图") && html.includes("标记完成并写反馈"), true);
byId(tree, "plan-view-toggle-btn").props.onClick();
tree = renderShell();

// Delay date diff & swap add-person excluding previous candidate
const tick = () => new Promise((r) => setTimeout(r, 0));
byId(tree, "plan-side-stuck-delay").props.onClick(); await tick();
tree = renderShell(); html = renderToStaticMarkup(tree);
equal(!byId(tree, "plan-diff-swap-card-del-1") && html.includes("01-17") && html.includes("01-15"), true);
byId(tree, "plan-side-stuck-add").props.onClick(); await tick();
tree = renderShell(); html = renderToStaticMarkup(tree);
equal(Boolean(byId(tree, "plan-diff-swap-card-add-1")) && html.includes("苏禾（需本人同意）、程野"), true);
byId(tree, "plan-diff-swap-card-add-1").props.onClick(); await tick(); await tick();
tree = renderShell();
equal(calls.previewStuck.filter((r) => r.body.action === "add_person").length === 2, true);
deepEqual(calls.previewStuck[2]?.body.exclude_candidate_ids, ["e-su"]);
equal(calls.applyAi.some((b) => b.card_id === "card-add-1" && b.action === "cancel"), true);
byId(tree, "plan-diff-confirm-card-add-2").props.onClick(); await tick();
equal(calls.applyAi.some((b) => b.card_id === "card-add-2" && b.action === "confirm"), true);

// Feedback modal 409 retry keeps modal open & uses updated live commitment
byId(tree, "plan-work-feedback-btn-w2").props.onClick();
tree = renderShell();
const findForm = (n) => { let fm = null; walk(n, (e) => { if (!fm && e.type === "form") fm = e; }); return fm; };
const fdStub = { get: () => "Alex 独立完成前端交互页面与多状态联调交付验收。", getAll: () => ["fe"] };
const origFD = globalThis.FormData; globalThis.FormData = function() { return fdStub; };
findForm(byId(tree, "work-feedback-modal")).props.onSubmit({ preventDefault: () => {}, currentTarget: {} }); await tick();
equal(calls.complete.length === 1 && calls.feedback.length === 0, true);
tree = renderShell();
const modal2 = byId(tree, "work-feedback-modal");
equal(Boolean(modal2), true);
findForm(modal2).props.onSubmit({ preventDefault: () => {}, currentTarget: {} }); await tick();
globalThis.FormData = origFD;
deepEqual(calls.complete, ["c2"]);
deepEqual(calls.feedback[0]?.body, { text: "Alex 独立完成前端交互页面与多状态联调交付验收。", capability_keys: ["fe"] });

// Ignore stuck alert locally
byId(tree, "plan-side-stuck-ignore").props.onClick();
tree = renderShell();
equal(!byId(tree, "plan-side-stuck-add") && renderToStaticMarkup(tree).includes("暂不调整"), true);

// Commit 5 #4: natural-language replace card swap keeps replace intent (zero add_person preview or cancel)
const msgKey0 = [...msgCache.keys()][0];
msgCache.get(msgKey0).push({ role: "assistant", payload: { messages: [{ type: "plan_change_card", card_id: "replace-1", goal_id: "g-act", title: "Change assigned member", target_work_id: "w3", change_kind: "replace_person", candidate_ids: ["e-replace"], replace_employee_ids: ["e-cheng"], status: "pending", diffs: [{ label: "后端接口", kind: "summary", change_type: "updated", before: "程野", after: "韩星" }] }], steps: [] } });
tree = renderShell();
const pvBeforeSwap = calls.previewStuck.length;
byId(tree, "plan-diff-swap-replace-1").props.onClick();
await tick(); await tick();
equal(calls.previewStuck.length, pvBeforeSwap);
equal(calls.applyAi.some((b) => b.card_id === "replace-1" && b.action === "cancel"), false);
byId(tree, "plan-diff-swap-replace-1").props.onClick();
await tick(); await tick();
equal(calls.applyAi.some((b) => b.card_id === "replace-1" && b.action === "cancel"), true);

// Commit 5 #3: concurrent completion + feedback loss locks original selectedCid and never falls back to Robin (c5)
calls.feedback.length = 0; completeAttempt = 0;
activeDetail.commitments[1].can_complete = true; activeDetail.commitments[1].can_submit_feedback = false;
activeDetail.commitments.push({ id: "c5", work_id: "w2", employee_id: "e5", employee_name: "Robin", status: "done", can_complete: false, can_submit_feedback: true, person_redacted: false });
tree = renderShell();
byId(tree, "plan-work-feedback-btn-w2").props.onClick();
tree = renderShell();
const fbFD = { get: () => "Alex 并发测试校验，确认不会把反馈错发给同任务的另一位同事。", getAll: () => ["fe"] };
const origFD2 = globalThis.FormData; globalThis.FormData = function() { return fbFD; };
findForm(byId(tree, "work-feedback-modal")).props.onSubmit({ preventDefault: () => {}, currentTarget: {} });
activeDetail.commitments[1].can_complete = false; activeDetail.commitments[1].can_submit_feedback = false;
await tick();
tree = renderShell();
findForm(byId(tree, "work-feedback-modal")).props.onSubmit({ preventDefault: () => {}, currentTarget: {} });
await tick();
globalThis.FormData = origFD2;
deepEqual(calls.feedback.map((req) => req.path.commitment_id), []);
`
    const r = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(r.status, 0, r.stderr || r.stdout)
  })
})

describe("ScheduleOverview, SpacePanel & Section 4 Jargon Sweep", () => {
  test("renders timeline stage statuses, unknown/load heatmap, C3 redaction, conflict shift_week preview, and hides completed onboarding nav", () => {
    const script = `import { mock } from "bun:test"; import { deepEqual, equal } from "node:assert/strict"; import { renderToStaticMarkup } from "react-dom/server"; import fs from "node:fs"; import path from "node:path";
const [R, RQ, CL] = await Promise.all(["react", "@tanstack/react-query", "./src/client/index.ts"].map((p) => import(p)));
const fiberMap = new Map(), invalidations = [], calls = { preview: [], nav: [], sess: [], submitDraft: [] }; let curKey = "root", sideMessages = [], setupDone = false;
const getF = (k) => { let f = fiberMap.get(k); if (!f) { f = { s: [], r: [], si: 0, ri: 0 }; fiberMap.set(k, f); } return f; };
mock.module("react", () => ({ ...R, useId: () => "ov-id", useEffect: () => {}, useLayoutEffect: () => {}, useInsertionEffect: () => {}, useContext: (c) => c?._currentValue, useMemo: (fn) => fn(), useCallback: (fn) => fn, useSyncExternalStore: (_s, g) => g(), useRef: (init) => { const f = getF(curKey); return (f.r[f.ri++] ??= { current: init }); }, useState: (init) => { const f = getF(curKey), i = f.si++; if (!(i in f.s)) f.s[i] = typeof init === "function" ? init() : init; return [f.s[i], (v) => { f.s[i] = typeof v === "function" ? v(f.s[i]) : v; }]; } }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
let pathname = "/plan", search = {};
mock.module("@tanstack/react-router", () => ({ createFileRoute: () => (o) => ({ options: o, useSearch: () => search }), redirect: () => {}, Link: (p) => R.createElement("a", p, p.children), useLocation: (o) => { const loc = { pathname, search, hash: "" }; return o?.select ? o.select(loc) : loc; }, useNavigate: () => () => {}, useSearch: () => search }));
mock.module("@/hooks/useAuth", () => ({ default: () => ({ user: { id: "u1" } }) }));
const schedData = {
  visibility_mode: "department_scoped",
  goals: [{ goal_id: "g1", title: "采购试点", target_start: "2026-12-14", target_end: "2027-01-10", status: "active" }],
  goal_stages: { g1: [{ id: "s1", title: "阶段Done", window_start: "2026-12-14", window_end: "2026-12-20", status: "completed" }, { id: "s2", title: "阶段卡住", window_start: "2026-12-21", window_end: "2026-12-28", status: "stuck" }, { id: "s3", title: "阶段进行", window_start: "2026-12-29", window_end: "2027-01-04", status: "in_progress" }, { id: "s4", title: "阶段未始", window_start: "2027-01-05", window_end: "2027-01-10", status: "not_started" }] },
  conflict_alerts: [{ person_id: "p2", person_name: "郑岚", week_start: "2026-12-21", total_load_percent: 120, project_count: 2, target_goal_id: "g1", target_goal_title: "采购试点", target_work_id: "w2", target_work_title: "后端接口" }],
};
const wkBase = { regular_used_percent: 0, elastic_used_percent: 0, regular_cap_percent: 70, elastic_cap_percent: 100, free_regular_percent: 0, used_forecast: false };
const loadData = {
  visibility_mode: "department_scoped", has_redacted_cross_department: true,
  person_names: { p1: "程野", p2: "郑岚", p3: "吴棠", p4: "其他部门成员（细节已隐藏）" },
  person_weeks: [
    { ...wkBase, person_id: "p1", week_start: "2026-12-21", total_load_percent: 60, is_overloaded: false, is_insufficient_data: false },
    { ...wkBase, person_id: "p2", week_start: "2026-12-21", total_load_percent: 100, is_overloaded: true, is_insufficient_data: false },
    { ...wkBase, person_id: "p3", week_start: "2026-12-21", total_load_percent: 0, is_overloaded: false, is_insufficient_data: true },
    { ...wkBase, person_id: "p4", week_start: "2026-12-21", total_load_percent: 85, is_overloaded: false, is_insufficient_data: false },
  ],
};
const draftCard = { card_id: "card-group", title: "跨项目联动方案", goal_title: "采购试点", is_group: true, submittable: true, members: [{ goal_id: "g1", goal_title: "采购试点", note: "后端改期" }] };
const auditRec = { id: "11111111-1111-1111-1111-111111111111", event_action: "collab.dispatch_adopted", action: "collab_dispatch_adopted", trigger: "wake_downstream", actor: "A", timestamp: "2026-12-13T00:00:00Z", mode: "suggest", affected_projects: [{ project_id: "g1", title: "采购试点" }], affected_people: [] };
const patchItem = { id: "p-no-goal", goal_id: "g1", patch_kind: "propose", status: "pending", proposer_user_id: "u2", ops: [], approvals: [] };
let draftPreviewData = { committable: true, is_feasible: true, hard_findings: [], soft_risks: [], verdict: "feasible", feasibility: { withheld: false }, displaced_projects: [], safe_alternatives: [] };
let pendingPatchesData = [patchItem];
let altPreviewData = { committable: true, is_feasible: true, load_impact: [{ employee_id: "e-safe", employee_name: "陈安", week_start: "2026-12-21", before_percent: 20, after_percent: 60, load_state: "regular" }] };
let altReq = null, workloadWindowStart = "";
mock.module("@tanstack/react-query", () => ({
  ...RQ,
  useQueryClient: () => ({ invalidateQueries: async (arg) => invalidations.push(arg?.queryKey ?? []), setQueryData: (_k, u) => { sideMessages = typeof u === "function" ? u(sideMessages) : u; } }),
  useQuery: (o) => {
    const k = o.queryKey;
    if (k[0] === "plan-side-chat-session") return { isPending: false, isError: false, data: "s-ov" };
    if (k[0] === "plan-side-chat-messages") return { isPending: false, isError: false, data: sideMessages };
    if (k[2] === "goals") return { isPending: false, isError: false, data: [{ id: "g1", title: "采购试点", target_start: "2026-12-14", target_end: "2027-01-10", status: "active" }], refetch: async () => {} };
    if (k[2] === "schedule-overview") return { isPending: false, isError: false, data: schedData, refetch: async () => {} };
    if (k[2] === "workload-overview") { workloadWindowStart = k[3]; } if (k[2] === "workload-overview") return { isPending: false, isError: false, data: loadData, refetch: async () => {} };
    if (k[2] === "draft-card") return { isPending: false, isError: false, data: draftCard };
    if (k[2] === "draft-preview") return { isPending: false, isError: false, data: draftPreviewData };
    if (k[2] === "dispatch-audit" || k[2] === "dispatch-audits") return { isPending: false, isError: false, data: { items: [auditRec], count: 1 } };
    if (k[2] === "patches") return { isPending: false, isError: false, isSuccess: true, data: pendingPatchesData };
    if (k[2] === "alt-preview") { altReq = k[4]; return { isPending: false, isError: false, data: altPreviewData }; }
    if (k[2] === "patch") return { isPending: false, isError: false, data: patchItem };
    if (k[0] === "capabilities") return { isPending: false, isError: false, data: { schema_version: { id: "v1", version: 1, levels: ["L1", "L2"] }, data: [{ id: "cap1", code: "BE-01", name: "Go 服务开发", category: "后端工程", description: "高并发服务", rubric: {}, employee_count: 3 }] } };
    if (k[0] === "capacity" && k[1] === "o1" && k[2] === "me") return { isPending: false, isError: false, data: sidebarWeek ? { weeks: [sidebarWeek] } : undefined };
    return { isPending: false, isError: false, data: undefined };
  },
  useMutation: (o) => { const run = async (v) => o.onSuccess?.(await o.mutationFn(v), v); return { isPending: false, mutateAsync: run, mutate: (v) => void run(v) }; },
}));
mock.module("@/client", () => ({ ...CL, BotService: { createSession: async (req) => (calls.sess.push(req), { data: { session_id: "s-ov" } }), listMessages: async () => ({ data: [] }) }, CollabService: { ...CL.CollabService, submitCollabDraftCard: async (req) => (calls.submitDraft.push(req.path.card_id), { data: { patches: [{ id: "pat-1", goal_id: "g1" }] } }), previewStuckAction: async (req) => (calls.preview.push(req), { data: { type: "plan_change_card", stuck_action: "shift_week", card_id: "c-sw", goal_id: "g1", title: "采购试点", target_work_id: "w2", diffs: [{ label: "后端接口", kind: "summary", change_type: "updated", before: "12-21", after: "12-28" }], consent_people: [], notice_only_people: ["郑岚"], status: "pending" } }) } }));
let roles = ["org_admin"], employeeId = "e1", sidebarUnread = 0, sidebarWeek = null;
mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ org: { id: "o1", name: "星澜科技" }, roles, employeeId, memberships: [], setOrg: () => {} }) }));
mock.module("@/hooks/useSetup", () => ({ useSetup: () => ({ data: { all_milestones_completed: setupDone } }) }));
mock.module("@/hooks/useInbox", () => ({ useInbox: () => ({ data: { unread_count: sidebarUnread } }) }));
mock.module("@/hooks/usePendingApprovals", () => ({ usePendingApprovals: () => ({ capacity: { data: { enabled: true } }, totalCount: 0 }) }));
mock.module("@/hooks/useAssistantWorkspace", () => ({ useAssistantWorkspace: () => ({ searchMode: undefined }) }));
mock.module("@/components/ui/dialog", () => ({
  Dialog: (p) => p.open ? R.createElement("div", { "data-dialog-open": "true" }, p.children) : null,
  DialogContent: (p) => R.createElement("div", p, p.children),
  DialogHeader: (p) => R.createElement("div", p, p.children),
  DialogTitle: (p) => R.createElement("h3", p, p.children),
  DialogDescription: (p) => R.createElement("p", p, p.children),
  DialogFooter: (p) => R.createElement("div", p, p.children),
}));
mock.module("@/components/Common/WorkbenchPrimitives", () => ({
  HelpTip: () => null,
  WorkspacePage: (p) => R.createElement("div", p, p.children),
  SectionCard: (p) => R.createElement("section", p, p.children),
  SideDrawer: (p) => R.createElement("aside", { "data-testid": "side-drawer" }, R.createElement("h2", null, p.title), p.children),
}));

const [{ ScheduleOverview }, { useWorkspaceNavigation }] = await Promise.all(["./src/components/PlanCanvas/ScheduleOverview.tsx", "./src/components/Sidebar/SpacePanel.tsx"].map((p) => import(p)));
const walk = (n, fn) => { if (n && typeof n === "object") { if (Array.isArray(n)) n.forEach((c) => walk(c, fn)); else { fn(n); walk(n.props?.children, fn); } } }, byId = (n, id) => { let r = null; walk(n, (e) => { if (!r && e.props?.["data-testid"] === id) r = e; }); return r; }, expandAll = (n, path = "ov") => { if (!n || typeof n !== "object") return n; if (Array.isArray(n)) return n.map((c, i) => expandAll(c, path + "[" + i + "]")); if (typeof n.type === "function") { const fk = path + ":" + (n.type.name || "f"); const prev = curKey; curKey = fk; const f = getF(fk); f.si = 0; f.ri = 0; const out = n.type(n.props); curKey = prev; return expandAll(out, fk); } return n.props?.children !== undefined ? { ...n, props: { ...n.props, children: expandAll(n.props.children, path) } } : n; };
const renderOv = (extra = {}) => { curKey = "ov-root"; const f = getF(curKey); f.si = 0; f.ri = 0; return expandAll(ScheduleOverview({ orgId: "o1", onSearchChange: () => {}, onNavigateCommandCenter: (d) => calls.nav.push(d), ...extra })); };
const tree = renderOv(), html = renderToStaticMarkup(tree);
equal(["排期总览", "阶段Done", "阶段卡住", "60%", "85%", "100%", "未确认", "「忙闲未知」不算有空", "其他部门员工（细节已隐藏）", "AI 帮你看", "看改动", "SecretProject"].every((s, idx) => idx < 11 ? html.includes(s) : !html.includes(s)), true);
equal(html.includes('data-load-state="unconfirmed"') && !html.includes('data-load-state="full"'), true);
let stageBtn = null; walk(byId(tree, "schedule-project-timeline"), (e) => { if (!stageBtn && e.type === "button" && e.props?.["data-stage-status"]) stageBtn = e; });
stageBtn.props.onClick();
equal(calls.nav.at(-1)?.params?.goalId, "g1");
await byId(tree, "schedule-conflict-preview").props.onClick();
equal(calls.sess.at(-1)?.query?.goal_id, "g1");
equal(calls.preview.at(-1)?.body?.action, "shift_week");

// NERE-2695 #1: strict 100% (elastic) vs >100% (over_limit) + 3-level dept grouping & collapse
for (const [load, regular, elastic, expected] of [
  [65, 60, 100, "elastic"],
  [71, 70, 100, "elastic"],
  [100, 70, 100, "elastic"],
  [105, 70, 100, "over_limit"],
]) {
  Object.assign(loadData.person_weeks[3], { total_load_percent: load, regular_cap_percent: regular, elastic_cap_percent: elastic, is_overloaded: load > 100 });
  const markup = renderToStaticMarkup(renderOv());
  const cell = markup.match(new RegExp('data-load-state="([^"]+)"[\\\\s\\\\S]{0,700}?>' + load + "%<"));
  equal(cell?.[1], expected, "load " + load);
}
// NERE-2751 CB1: backend over_limit (cap shrunk by leave) wins; 100% on a full cap stays elastic, only >100% is the absolute lock
for (const [pct, cap, state, locked] of [[90, 80, "over_limit", true], [100, 80, "over_limit", true], [100, 100, "elastic", false], [105, 100, "over_limit", true]]) {
  Object.assign(loadData.person_weeks[3], { total_load_percent: pct, elastic_cap_percent: cap, is_overloaded: pct > cap, load_state: state });
  equal(byId(renderOv(), "schedule-cell-p4-2026-12-21").props.disabled, !locked, "CB1 " + pct + "/" + cap);
}
// NERE-2751 CB1: ring tier follows the backend tier, else the person's cap and the org regular quota; the over-limit hint quotes the cap
for (const [total, regular, cap, state, expected] of [[65, 60, 100, "elastic", "elastic"], [75, 80, 100, "regular", "regular"], [90, 70, 80, undefined, "over_limit"], [90, 70, 80, "over_limit", "over_limit"], [65, 60, 100, undefined, "elastic"], [75, 80, 100, undefined, "regular"]]) {
  Object.assign(loadData.person_weeks[3], { total_load_percent: total, regular_cap_percent: regular, elastic_cap_percent: cap, load_state: state, is_overloaded: total > cap });
  const cell = byId(renderOv(), "schedule-cell-p4-2026-12-21");
  equal(renderToStaticMarkup(cell).match(/data-load-state="([^"]+)"/)?.[1], expected, "CB1 tier " + [total, regular, cap, state]);
  if (expected === "over_limit") {
    cell.props.onClick();
    const modal = renderToStaticMarkup(byId(renderOv(), "schedule-over-limit-dialog"));
    equal(modal.includes("总负荷超过 100% 的分配不可保存"), false);
    equal(modal.includes("可用上限 " + cap + "%"), true);
  }
}
Object.assign(loadData.person_weeks[3], { regular_cap_percent: 70, elastic_cap_percent: 100 });
delete loadData.person_weeks[3].load_state;
// NERE-2695 B2: a forecast-only week is not a hold; real hold_percent drives the dashed ring, group pill and over-limit click guidance
Object.assign(loadData.person_weeks[0], { total_load_percent: 80, used_forecast: true, load_state: "unconfirmed" });
equal(renderToStaticMarkup(renderOv()).includes("预占 1"), false);
Object.assign(loadData.person_weeks[0], { total_load_percent: 80, used_forecast: false, hold_percent: 20 });
delete loadData.person_weeks[0].load_state;
const holdHtml = renderToStaticMarkup(renderOv());
equal(holdHtml.includes("预占 1") && holdHtml.includes('stroke-dasharray="4 2"'), true);
Object.assign(loadData.person_weeks[0], { total_load_percent: 60, hold_percent: 0 });
Object.assign(loadData.person_weeks[3], { total_load_percent: 105, is_overloaded: true });
equal(byId(renderOv(), "schedule-cell-p4-2026-12-21").props.disabled, false);
byId(renderOv(), "schedule-cell-p4-2026-12-21").props.onClick();
const overDlg = renderToStaticMarkup(renderOv());
equal(overDlg.includes("schedule-over-limit-dialog") && overDlg.includes("周超负荷，不可保存") && overDlg.includes("发起跨部门借调"), true);
Object.assign(loadData.person_weeks[3], { total_load_percent: 100 });
equal(byId(renderOv(), "schedule-cell-p4-2026-12-21").props.disabled, true);
Object.assign(loadData.person_weeks[3], { total_load_percent: 85, is_overloaded: false });
loadData.person_department_paths = { p1: ["研发中心", "研发一部"], p2: ["研发中心", "研发二部"], p3: ["研发中心", "研发二部"], p4: ["研发中心", "研发二部"] };
loadData.redacted_department_summaries = [{ department_id: "d-qa", department_name: "测试部", department_path: ["质量中心", "测试部"], employee_count: 50, load_min_percent: 40, load_max_percent: 65, available_borrow_count: 4, manager_approval_required: true }];
const grpTree = renderOv(), grpHtml = renderToStaticMarkup(grpTree);
equal(grpHtml.includes("研发中心 › 研发二部") && grpHtml.includes("区间 40%–65%") && grpHtml.includes("可借调 4 人") && !grpHtml.includes("SecretExternalPerson"), true);
byId(grpTree, "schedule-borrow-btn-d-qa").props.onClick();
equal(renderToStaticMarkup(renderOv()).includes("manager_of_person") && renderToStaticMarkup(renderOv()).includes("self_consent"), true);
// NERE-2756 CB6: the borrow dialog hands the summary week (Monday of the workload window start) to the plan page
const dialog = byId(renderOv(), "schedule-borrow-dialog");
let go;
walk(dialog, (e) => {
  if (e.type === "button" && e.props.children === i18n.t("collab.planCanvas.scheduleBorrowGotoPlan")) go = e;
});
go.props.onClick();
const start = new Date(workloadWindowStart + "T00:00:00Z");
start.setUTCDate(start.getUTCDate() - (start.getUTCDay() + 6) % 7);
equal(calls.nav.at(-1)?.search?.borrowWeek, start.toISOString().slice(0, 10));
// NERE-2695 #2: S5 critical path hard-lock banner & modal (no <details>, hard-locked disabled, 0 auto-execute)
pendingPatchesData = [{ ...patchItem, displaced_projects: [{ goal_id: "g-crit", project_name: "账单结算 v2", is_critical_path: true, delay_workdays: 5, goal_owner_name: "周总", goal_owner_approval_missing: true, affected_employee_names: ["郑岚"] }], safe_alternatives: [{ kind: "visible_employee", employee_id: "e-safe", employee_name: "陈安", available_percent: 40, delay_workdays: 0 }] }];
const s5Tree = renderOv(), s5Html = renderToStaticMarkup(s5Tree);
equal(Boolean(byId(s5Tree, "schedule-critical-path-banner")) && s5Html.includes("账单结算 v2") && s5Html.includes("5 个工作日") && Boolean(byId(s5Tree, "schedule-critical-path-badge-p2")), true);
byId(s5Tree, "schedule-critical-path-open-btn").props.onClick();
const s5ModalTree = renderOv(), s5ModalHtml = renderToStaticMarkup(s5ModalTree);
equal(byId(s5ModalTree, "schedule-critical-hard-lock-btn").props.disabled, true);
equal(s5ModalHtml.includes("陈安") && s5ModalHtml.includes("保持原状") && !s5ModalHtml.includes("<details") && !/auto-execute/i.test(s5ModalHtml), true);
pendingPatchesData = [patchItem];
// NERE-2695 B5: drafts feed the same S5 banner and each project keeps its own people, delay and owner approval
const mkD = (id, name, days, owner, missing, emp) => ({ goal_id: id, project_name: name, is_critical_path: true, delay_workdays: days, goal_owner_name: owner, goal_owner_approval_missing: missing, affected_employee_names: [emp] });
const dA = mkD("g-a", "项目甲", 1, "甲负责人", false, "程野"), dB = mkD("g-b", "项目乙", 5, "乙负责人", true, "郑岚");
draftPreviewData = { ...draftPreviewData, displaced_projects: [dB] };
const b5Draft = renderOv({ draftCardId: "card-group" });
pendingPatchesData = [{ ...patchItem, displaced_projects: [dA, dB] }];
const b5Banner = renderToStaticMarkup(byId(renderOv(), "schedule-critical-path-banner"));
deepEqual([!!byId(b5Draft, "schedule-critical-path-banner"), !!byId(b5Draft, "schedule-critical-path-badge-p2"), b5Banner.includes("项目乙"), b5Banner.includes("5 个工作日"), b5Banner.includes("乙负责人"), b5Banner.includes("甲负责人")], [true, true, true, true, true, false]);
// NERE-2695 B6: a visible alternative previews the original ops with the over-limit person swapped (read-only); a department alternative carries only the department id
const swapOp = { op: "upsert_commitment", commitment: { commitment_id: "c-hot", person_id: "e-hot", person_name: "郑岚", work_id: "w2", allocation_percent: 20, start_date: "2026-12-21", end_date: "2026-12-25" } };
const safeAlts = [{ kind: "visible_employee", employee_id: "e-safe", employee_name: "陈安", available_percent: 40 }, { kind: "redacted_department_borrow", department_id: "d-qa", department_name: "测试部", available_borrow_count: 4 }];
pendingPatchesData = [{ ...patchItem, ops: [swapOp], displaced_projects: [dB], safe_alternatives: safeAlts, load_impact: [{ employee_id: "e-hot", employee_name: "郑岚", week_start: "2026-12-21", exceeds_effective_cap: true }] }];
byId(renderOv(), "schedule-critical-safe-alt-select-0").props.onClick();
const altHtml = renderToStaticMarkup(renderOv());
deepEqual([altReq?.single?.ops[0].commitment.person_id, swapOp.commitment.person_id, altHtml.includes("schedule-critical-alt-preview") && altHtml.includes("20% → 60%"), altHtml.includes("陈安（空闲 40%")], ["e-safe", "e-hot", true, true]);
equal(byId(renderOv(), "schedule-critical-hard-lock-btn").props.disabled, true);
byId(renderOv(), "schedule-critical-safe-alt-select-1").props.onClick();
const borrowNav = calls.nav.at(-1);
deepEqual([borrowNav?.to, borrowNav?.search?.borrowFrom, borrowNav?.href], ["/plan/schedule", "d-qa", "/plan/schedule?tab=workload&borrowFrom=d-qa&borrowWeek=" + start.toISOString().slice(0, 10)]);
// NERE-2751 CB5: a proposal's alternative only swaps people ITS OWN impact names, never another proposal's
const opOf = (id) => ({ op: "upsert_commitment", commitment: { commitment_id: "c-" + id, person_id: id, person_name: id, work_id: "w2", allocation_percent: 20, start_date: "2026-12-21", end_date: "2026-12-25" } });
const dE0 = mkD("g-p", "项目P", 2, "P负责人", true, "E0名"), dE1 = mkD("g-q", "项目Q", 3, "Q负责人", true, "E1名");
pendingPatchesData = [
  { ...patchItem, id: "p-p", ops: [opOf("e-0"), opOf("e-1")], displaced_projects: [dE0], safe_alternatives: safeAlts, load_impact: [{ employee_id: "e-0", employee_name: "E0名", week_start: "2026-12-21", exceeds_effective_cap: true }, { employee_id: "e-1", employee_name: "E1名", week_start: "2026-12-21", exceeds_effective_cap: false }] },
  { ...patchItem, id: "p-q", goal_id: "g2", ops: [opOf("e-1")], displaced_projects: [dE1], load_impact: [{ employee_id: "e-1", employee_name: "E1名", week_start: "2026-12-21", exceeds_effective_cap: true }] },
];
byId(renderOv(), "schedule-critical-path-open-btn").props.onClick();
byId(renderOv(), "schedule-critical-safe-alt-select-0").props.onClick();
renderToStaticMarkup(renderOv());
deepEqual(altReq?.single?.ops.map((o) => o.commitment.person_id), ["e-safe", "e-1"]);
pendingPatchesData = [patchItem];
pendingPatchesData = [patchItem];
draftPreviewData = { ...draftPreviewData, displaced_projects: [] };
// NERE-2695 final round. B2: the over-limit borrow entry skips departments with no slots and lets the user pick among the rest
const prevSums = loadData.redacted_department_summaries;
Object.assign(loadData.person_weeks[1], { total_load_percent: 105, is_overloaded: true });
loadData.redacted_department_summaries = [{ department_id: "d-full", department_name: "测试部", available_borrow_count: 0 }];
equal(byId(renderOv(), "schedule-over-limit-borrow-btn").props.disabled, true);
loadData.redacted_department_summaries = [{ department_id: "d-full", department_name: "测试部", available_borrow_count: 0 }, { department_id: "d-free", department_name: "数据部", available_borrow_count: 4 }, { department_id: "d-two", department_name: "运维部", available_borrow_count: 2 }];
byId(renderOv(), "schedule-cell-p2-2026-12-21").props.onClick();
byId(renderOv(), "schedule-over-limit-borrow-btn").props.onClick();
const borrowDlg = renderToStaticMarkup(byId(renderOv(), "schedule-borrow-dialog"));
equal(borrowDlg.includes("发起跨部门借调 · 数据部") && borrowDlg.includes("schedule-borrow-dept-select") && borrowDlg.includes("运维部") && !borrowDlg.includes("测试部"), true);
loadData.redacted_department_summaries = prevSums;
Object.assign(loadData.person_weeks[1], { total_load_percent: 100 });
// B3: redacted same-week rows merge and keep the highest tier, so the lock matches the table
draftPreviewData = { ...draftPreviewData, load_impact: [{ is_redacted: true, week_start: "2026-12-21", load_state: "regular" }, { is_redacted: true, week_start: "2026-12-21", load_state: "over_limit", exceeds_hard_cap: true }] };
const redTree = renderOv({ draftCardId: "card-group" });
equal(renderToStaticMarkup(byId(redTree, "draft-load-impact-table")).includes('data-load-state="over_limit"'), true);
equal(byId(redTree, "schedule-draft-submit-btn").props.disabled, true);
draftPreviewData = { ...draftPreviewData, load_impact: [] };
// B5: a pending card from the shared side-chat cache feeds the banner, and its own confirm is hard-locked until goal_owner approves
const aiRisk = { goal_id: "g2", project_name: "关键项目", is_critical_path: true, delay_workdays: 5, goal_owner_approval_missing: true, affected_employee_names: ["郑岚"] };
sideMessages = [{ role: "assistant", payload: { steps: [], messages: [{ type: "plan_change_card", card_id: "ai-replace", goal_id: "g1", title: "调换", status: "pending", diffs: [], displaced_projects: [aiRisk], safe_alternatives: [{ kind: "visible_employee", employee_id: "e-chat", employee_name: "周宁", available_percent: 30 }] }] } }];
const aiTree = renderOv(), aiBanner = renderToStaticMarkup(byId(aiTree, "schedule-critical-path-banner"));
equal(aiBanner.includes("关键项目") && aiBanner.includes("5 个工作日"), true);
equal(byId(aiTree, "plan-diff-confirm-ai-replace").props.disabled, true);
equal(Boolean(byId(aiTree, "plan-diff-owner-lock-ai-replace")) && Boolean(byId(aiTree, "plan-diff-cancel-ai-replace")), true);
// NERE-2751 CB4: impact_unverified fails closed even with no displaced project
const keepSide = sideMessages;
sideMessages = [{ role: "assistant", payload: { steps: [], messages: [{ type: "plan_change_card", card_id: "ai-unv", goal_id: "g1", title: "调换", status: "pending", diffs: [], displaced_projects: [], impact_unverified: true }] } }];
const unvTree = renderOv();
equal(byId(unvTree, "plan-diff-confirm-ai-unv").props.disabled, true);
equal(Boolean(byId(unvTree, "plan-diff-unverified-lock-ai-unv")) && !byId(unvTree, "plan-diff-owner-lock-ai-unv") && Boolean(byId(unvTree, "plan-diff-cancel-ai-unv")), true);
const { isConfirmLocked } = await import("./src/components/PlanCanvas/PlanChangeDiffCard.tsx");
deepEqual([isConfirmLocked({ type: "plan_change_card", impact_unverified: false, displaced_projects: [] }), isConfirmLocked({ type: "plan_change_card", impact_unverified: true }), isConfirmLocked({ type: "plan_compare_card", options: [] })], [false, true, false]);
sideMessages = keepSide;
// B6: a chat-only candidate has no previewable proposal, so there is no switched message
byId(renderOv(), "schedule-critical-path-open-btn").props.onClick();
byId(renderOv(), "schedule-critical-safe-alt-select-0").props.onClick();
const chatAlt = renderToStaticMarkup(renderOv());
equal(chatAlt.includes("来自对话卡") && !chatAlt.includes("已切换至安全替代方案"), true);
sideMessages = [];
// B6: with nothing swappable (req === null) there is no switched message either
pendingPatchesData = [{ ...patchItem, ops: [{ op: "upsert_commitment", commitment: { commitment_id: "cn", person_id: "p9", work_id: "w2", allocation_percent: 20, start_date: "2026-12-21", end_date: "2026-12-25" } }], displaced_projects: [dB], safe_alternatives: safeAlts, load_impact: [{ employee_id: "p2", week_start: "2026-12-21", exceeds_effective_cap: true }] }];
byId(renderOv(), "schedule-critical-path-open-btn").props.onClick();
byId(renderOv(), "schedule-critical-safe-alt-select-0").props.onClick();
const noSwap = renderToStaticMarkup(renderOv());
equal(noSwap.includes("没有可替换的超负荷员工分配") && !noSwap.includes("已切换至安全替代方案"), true);
// B6: draft candidates preview the full linked draft (both members), not a null source
const riskC = { goal_id: "g3", project_name: "项目丙", is_critical_path: true, delay_workdays: 5, goal_owner_approval_missing: true };
const altE = { kind: "visible_employee", employee_id: "e-safe", employee_name: "陈安", available_percent: 40 };
const opW = { op: "upsert_commitment", commitment: { commitment_id: "cw", person_id: "p2", work_id: "w2", allocation_percent: 20, start_date: "2026-12-21", end_date: "2026-12-25" } };
const prevMembers = draftCard.members;
draftCard.members = [{ goal_id: "g1", goal_title: "项目甲", ops: [opW] }, { goal_id: "g2", goal_title: "项目乙", ops: [{ op: "remove_commitment", commitment_id: "cx" }] }];
pendingPatchesData = [patchItem];
draftPreviewData = { ...draftPreviewData, load_impact: [{ employee_id: "p2", week_start: "2026-12-21", exceeds_effective_cap: true }], displaced_projects: [riskC], safe_alternatives: [altE] };
const dProps = { draftCardId: "card-group" };
byId(renderOv(dProps), "schedule-critical-path-open-btn").props.onClick();
byId(renderOv(dProps), "schedule-critical-safe-alt-select-0").props.onClick();
renderOv(dProps);
deepEqual(altReq?.group?.members.map((m) => m.goal_id), ["g1", "g2"]);
draftCard.members = prevMembers;
draftPreviewData = { ...draftPreviewData, load_impact: [], displaced_projects: [], safe_alternatives: [] };
// B6: linked pending patches of one project preview as one group and carry the source group id
const gm = { ...patchItem, patch_group_id: "grp", displaced_projects: [riskC], safe_alternatives: [altE] };
pendingPatchesData = [
  { ...gm, id: "pa", goal_id: "g1", ops: [opW], load_impact: [{ employee_id: "p2", week_start: "2026-12-21", exceeds_effective_cap: true }] },
  { ...gm, id: "pb", goal_id: "g1", ops: [{ op: "remove_commitment", commitment_id: "cx" }] },
];
byId(renderOv(), "schedule-critical-path-open-btn").props.onClick();
byId(renderOv(), "schedule-critical-safe-alt-select-0").props.onClick();
renderOv();
deepEqual(altReq?.group?.members.map((m) => m.goal_id), ["g1", "g1"]);
equal(altReq?.group?.source_patch_group_id, "grp");
pendingPatchesData = [patchItem];
// Final polish. B5: the chat-card warning names only projects that still lack goal_owner approval, the banner keeps every delay
sideMessages = [{ role: "assistant", payload: { steps: [], messages: [{ type: "plan_change_card", card_id: "mixed-owner", goal_id: "g1", title: "调换", status: "pending", diffs: [], displaced_projects: [{ goal_id: "ga", project_name: "已签的甲项目", delay_workdays: 1, goal_owner_approval_missing: false }, { goal_id: "gb", project_name: "缺签的乙项目", delay_workdays: 5, goal_owner_approval_missing: true }] }] } }];
const mixTree = renderOv(), mixWarn = renderToStaticMarkup(byId(mixTree, "plan-diff-owner-lock-mixed-owner"));
equal(!mixWarn.includes("已签的甲项目") && mixWarn.includes("缺签的乙项目") && byId(mixTree, "plan-diff-confirm-mixed-owner").props.disabled === true && renderToStaticMarkup(byId(mixTree, "schedule-critical-path-banner")).includes("已签的甲项目"), true);
sideMessages = [];
// B6a: the alternative preview only claims zero impact when it is feasible and leaves no critical-path delay
const riskE = { goal_id: "g-risk", project_name: "项目乙", is_critical_path: true, delay_workdays: 5, goal_owner_approval_missing: true };
const opE = { op: "upsert_commitment", commitment: { commitment_id: "c1", person_id: "p2", work_id: "w2", allocation_percent: 20, start_date: "2026-12-21", end_date: "2026-12-25" } };
const altV = { kind: "visible_employee", employee_id: "e-safe", employee_name: "陈安", available_percent: 40 };
const impactV = [{ employee_id: "p2", week_start: "2026-12-21", exceeds_effective_cap: true }];
pendingPatchesData = [{ ...patchItem, ops: [opE], displaced_projects: [riskE], safe_alternatives: [altV], load_impact: impactV }];
byId(renderOv(), "schedule-critical-path-open-btn").props.onClick();
byId(renderOv(), "schedule-critical-safe-alt-select-0").props.onClick();
const altMarkup = () => renderToStaticMarkup(byId(renderOv(), "schedule-critical-alt-preview"));
const prevAltPv = altPreviewData;
altPreviewData = { ...prevAltPv, is_feasible: false, committable: true, displaced_projects: [] };
const altBlocked = altMarkup();
altPreviewData = { ...prevAltPv, is_feasible: true, committable: true, displaced_projects: [riskE] };
const altDelayed = altMarkup();
altPreviewData = { ...prevAltPv, is_feasible: true, committable: true, displaced_projects: [] };
const altClean = altMarkup();
deepEqual([altBlocked.includes("暂无法直接发出"), altBlocked.includes("原关键路径零变更"), altDelayed.includes("5 个工作日"), altDelayed.includes("原关键路径零变更"), altClean.includes("原关键路径零变更")], [true, false, true, false, true]);
deepEqual([altBlocked.includes("可以发出"), altDelayed.includes("可以发出"), altDelayed.includes("5 个工作日"), altDelayed.includes("缺少项目负责人"), altClean.includes("可以发出")], [false, false, true, true, true]);
equal(byId(renderOv(), "schedule-critical-hard-lock-btn").props.disabled, true);
altPreviewData = prevAltPv;
// B6b: a redacted or trimmed pending group never sends a preview request and falls back to the read-only hint
altReq = "untouched";
const redOp = { op: "upsert_commitment", commitment: { person_id: "redacted", person_redacted: true } };
const gr = { ...patchItem, patch_group_id: "grp2", displaced_projects: [riskE], safe_alternatives: [altV] };
pendingPatchesData = [{ ...gr, id: "ra", goal_id: "g1", ops: [opE], load_impact: impactV }, { ...gr, id: "rb", goal_id: "g2", ops: [redOp] }];
byId(renderOv(), "schedule-critical-path-open-btn").props.onClick();
byId(renderOv(), "schedule-critical-safe-alt-select-0").props.onClick();
const trimmed = renderToStaticMarkup(renderOv());
equal(altReq === null && trimmed.includes("来自对话卡") && !trimmed.includes("已切换至安全替代方案"), true);
const fullC = opE.commitment;
for (const bad of [{ has_redacted_cross_department: true, ops: [opE] }, { ops: [{ op: "upsert_commitment", commitment: { ...fullC, person_redacted: true } }] }, { ops: [{ op: "upsert_commitment", commitment: { ...fullC, source_id: "redacted" } }] }, { ops: [{ op: "upsert_commitment", commitment: { ...fullC, allocation_percent: undefined } }] }, { ops: [] }]) {
  altReq = "untouched";
  pendingPatchesData = [{ ...gr, id: "ra", goal_id: "g1", ops: [opE], load_impact: impactV }, { ...gr, id: "rb", goal_id: "g2", ...bad }];
  byId(renderOv(), "schedule-critical-safe-alt-select-0").props.onClick();
  renderOv();
  equal(altReq, null, JSON.stringify(bad));
}
// NERE-2751 CB5: the same candidate under two proposals keeps one entry per proposal, so each preview opens its own source
const candidate = { ...patchItem, ops: [opE], safe_alternatives: [altV], displaced_projects: [riskE], load_impact: impactV };
pendingPatchesData = [{ ...candidate, id: "q", goal_id: "g2", has_redacted_cross_department: true }, { ...candidate, id: "p", goal_id: "g1" }];
altReq = null;
byId(renderOv(), "schedule-critical-path-open-btn").props.onClick();
const previewed = [0, 1].map((index) => {
  const option = byId(renderOv(), "schedule-critical-safe-alt-select-" + index);
  if (!option) return undefined;
  option.props.onClick();
  renderOv();
  return altReq?.single?.goal_id;
});
equal(previewed.includes("g1"), true, JSON.stringify(previewed));
// NERE-2751 CB5: the card names its proposal, bound one-to-one to the preview request it opens
const pickEach = (field) => [0, 1].map((index) => {
  altReq = null;
  const card = byId(renderOv(), "schedule-critical-safe-alt-card-" + index);
  const text = renderToStaticMarkup(card);
  byId(card, "schedule-critical-safe-alt-select-" + index).props.onClick();
  renderOv();
  return [text, field(altReq)];
});
pendingPatchesData = [{ ...candidate, id: "p", goal_id: "g1", goal_title: "提案甲" }, { ...candidate, id: "q", goal_id: "g2", goal_title: "提案乙" }];
byId(renderOv(), "schedule-critical-path-open-btn").props.onClick();
deepEqual(pickEach((r) => r?.single?.goal_id).map(([t, g], i) => [t.includes(["提案甲", "提案乙"][i]), g]), [[true, "g1"], [true, "g2"]]);
pendingPatchesData = [{ ...candidate, id: "a1", goal_id: "g1", goal_title: "联动甲", patch_group_id: "ga" }, { ...candidate, id: "b1", goal_id: "g2", goal_title: "联动乙", patch_group_id: "gb" }];
byId(renderOv(), "schedule-critical-path-open-btn").props.onClick();
deepEqual(pickEach((r) => r?.group?.members.map((m) => m.goal_id)).map(([t, g], i) => [t.includes(["联动甲", "联动乙"][i]), g]), [[true, ["g1"]], [true, ["g2"]]]);
const { draftSourceLabel } = await import("./src/components/PlanCanvas/ScheduleRouteDrawers.tsx");
deepEqual([draftSourceLabel(undefined), draftSourceLabel({ card_id: "c", goal_id: "g9", goal_title: " ", title: "草稿标题" }), draftSourceLabel({ card_id: "c", goal_title: "", title: "组", is_group: true, members: [{ goal_id: "g1", goal_title: "甲" }, { goal_id: "g2", goal_title: "甲" }, { goal_id: "g3", goal_title: "乙" }] })], [undefined, "草稿标题", "甲 / 乙"]);
pendingPatchesData = [patchItem];
// Blocker 4 regression: overlapping stages get distinct style.top offsets
const first = schedData.goal_stages.g1[0];
schedData.goal_stages.g1 = [first, { ...first, id: "s-overlap" }];
const offsets = [];
walk(byId(renderOv(), "schedule-project-timeline"), (e) => {
  if (e.props?.["data-stage-status"]) offsets.push(e.props.style.top);
});
equal(offsets.length, 2);
equal(new Set(offsets).size, 2);
// Blocker 1 & 2 + NERE-2695 #3: DraftGroupDrawer default-unchecked checkbox, withdraw disclosure, hard-lock block
const dTree = renderOv({ draftCardId: "card-group" }), dHtml = renderToStaticMarkup(dTree);
equal(Boolean(byId(dTree, "schedule-draft-drawer")) && dHtml.includes("跨项目联动方案") && dHtml.includes("POST /patches/{id}/withdraw"), true);
equal(byId(dTree, "draft-confirm-checkbox").props.checked, false);
equal(byId(dTree, "schedule-draft-submit-btn").props.disabled, true);
byId(dTree, "draft-confirm-checkbox").props.onChange({ target: { checked: true } });
const dCheckedTree = renderOv({ draftCardId: "card-group" });
equal(byId(dCheckedTree, "schedule-draft-submit-btn").props.disabled, false);
await byId(dCheckedTree, "schedule-draft-submit-btn").props.onClick();
// NERE-2695 B3: the table shows real per-person before/after from load_impact, including a normal 40% -> 60% with no warnings
draftPreviewData = { ...draftPreviewData, load_impact: [{ employee_id: "p2", employee_name: "郑岚", week_start: "2026-12-21", before_percent: 40, after_percent: 60, load_state: "regular" }, { employee_id: "p3", employee_name: "吴棠", week_start: "2026-12-21", before_percent: 80, after_percent: 100, load_state: "elastic" }, { is_redacted: true, week_start: "2026-12-21", load_state: "regular" }] };
const liHtml = renderToStaticMarkup(byId(renderOv({ draftCardId: "card-group" }), "draft-load-impact-table"));
equal(["40% → 60%", "80% → 100%", "郑岚", "吴棠", 'data-load-state="elastic"'].every((x) => liHtml.includes(x)) && !liHtml.includes("未检测到") && !liHtml.includes("undefined"), true);
draftPreviewData = { ...draftPreviewData, load_impact: [] };
// NERE-2695 B4: confirmation is bound to the previewed fingerprint
const prevDraftPreview = draftPreviewData;
draftPreviewData = { ...draftPreviewData, graph_fingerprint: "fp-1" };
byId(renderOv({ draftCardId: "card-group" }), "draft-confirm-checkbox").props.onChange({ target: { checked: true } });
equal(byId(renderOv({ draftCardId: "card-group" }), "draft-confirm-checkbox").props.checked, true);
draftPreviewData = { ...draftPreviewData, graph_fingerprint: "fp-2", soft_risks: [{ code: "elastic_quota_used", person_id: "p2", week_start: "2026-12-21", message: "Elastic", details: { total_load: 85, regular_cap: 70, elastic_cap: 100 } }] };
const dStaleTree = renderOv({ draftCardId: "card-group" });
equal(byId(dStaleTree, "draft-confirm-checkbox").props.checked, false);
equal(byId(dStaleTree, "schedule-draft-submit-btn").props.disabled, true);
draftPreviewData = prevDraftPreview;
equal(calls.submitDraft.includes("card-group"), true);
draftPreviewData = { ...draftPreviewData, hard_findings: [{ code: "over_capacity", severity: "error", message: "over 100%", person_id: "p2", week_start: "2026-12-21", details: { person_name: "郑岚", before_percent: 80, after_percent: 110, load_state: "over_limit" } }], displaced_projects: [{ goal_id: "g-crit", project_name: "账单结算 v2", is_critical_path: true, delay_workdays: 5, goal_owner_name: "周总", goal_owner_approval_missing: true }] };
const dBlkTree = renderOv({ draftCardId: "card-group" });
equal(byId(dBlkTree, "schedule-draft-submit-btn").props.disabled, true);
equal(Boolean(byId(dBlkTree, "draft-critical-path-card")) && renderToStaticMarkup(dBlkTree).includes("80% → 110%"), true);
const aTree = renderOv({ highlightedAuditId: auditRec.id });
equal(Boolean(byId(aTree, "schedule-audit-drawer")) && renderToStaticMarkup(aTree).includes("采用 AI 建议的调整"), true);
const pTree = renderOv({ activeTab: "approvals", selectedPatchId: "p-no-goal" });
equal(renderToStaticMarkup(pTree).includes("收件箱"), true);
curKey = "ov-refresh"; const fr = getF(curKey); fr.si = 0; fr.ri = 0;
const view = ScheduleOverview({ orgId: "o1", activeTab: "approvals", selectedPatchId: "p-no-goal", onSearchChange() {}, onNavigateCommandCenter() {} });
let panel;
walk(view, (e) => { if (e.type?.name === "CollabApprovalPanel") panel = e; });
invalidations.length = 0;
await panel.props.onRefresh();
for (const query of [["collab", "o1", "patches", "all", true], ["collab", "o1", "patch", "p-no-goal"], ["collab", "o1", "new-goal-patches", "g1"]]) {
  equal(invalidations.some((prefix) => prefix.every((key, idx) => key === query[idx])), true);
}

const navBefore = useWorkspaceNavigation();
equal(navBefore.space === "daily" && navBefore.adminEntry?.to === "/admin/rules", true);
deepEqual(navBefore.groups.map((g) => g.title), ["助手与收件箱", "项目与排期", "负荷", "员工与架构"]);
deepEqual(navBefore.groups[1].items.map((i) => i.title), ["项目", "排期总览"]);
for (const [nr, eid] of [[["dept_manager"], "e1"], [["employee"], "e1"], [["employee"], null]]) {
  roles = nr; employeeId = eid; pathname = "/plan"; search = {};
  const nav = useWorkspaceNavigation(), urls = nav.groups.flatMap((g) => g.items).map((i) => i.to);
  equal(nav.space === "daily" && nav.adminEntry === undefined && !urls.some((u) => u.startsWith("/admin") || u === "/onboarding") && !nav.dailyHome.to.startsWith("/admin"), true);
}
roles = ["org_admin"]; employeeId = "e1"; pathname = "/admin/rules"; search = { tab: "approval" }; equal(useWorkspaceNavigation().space, "admin");
roles = ["dept_manager"]; equal(useWorkspaceNavigation().space === "daily" && useWorkspaceNavigation().adminEntry === undefined, true);
roles = ["org_admin"]; employeeId = "e1"; pathname = "/capacity"; search = {};
for (const [locale, expected] of [["zh-CN", "负荷"], ["en", "Workload"]]) { await i18n.changeLanguage(locale); equal(useWorkspaceNavigation().pageTitle, expected); }
await i18n.changeLanguage("zh-CN"); search = { tab: "mine" };
const navMine = useWorkspaceNavigation();
equal(navMine.space === "daily" && navMine.groups[2].items.some((i) => i.title === "我的负荷") && navMine.groups[3].items.some((i) => i.title === "我的能力画像"), true);
pathname = "/onboarding"; search = {}; equal(useWorkspaceNavigation().groups[1].items.find((i) => i.to === "/onboarding")?.dot, true);
setupDone = true; equal(useWorkspaceNavigation().groups[1].items.find((i) => i.to === "/onboarding")?.dot, false);
const { SpacePanel, resolveDailyHomeDestination } = await import("./src/components/Sidebar/SpacePanel.tsx");
roles = ["employee"]; employeeId = "e1"; pathname = "/inbox"; search = {};
for (const count of [0, 3]) {
  sidebarUnread = count;
  const inbox = renderToStaticMarkup(R.createElement(SpacePanel, { ...useWorkspaceNavigation(), hideUser: true })).split("<a ").find((l) => l.includes('to="/inbox"'))?.split("</a>")[0] ?? "";
  equal(inbox.includes("G I") && inbox.includes(">3</span>") === (count === 3), true);
}
sidebarUnread = 0;
for (const [status, cap, expected] of [["confirmed", 60, "over_limit"], ["stale", 100, "unconfirmed"]]) {
  sidebarWeek = { platform_percent: 40, other_percent: 25, capacity_percent: cap, status };
  equal(useWorkspaceNavigation().groups.flatMap((g) => g.items).find((i) => i.to === "/capacity" && i.search?.tab === "mine")?.workload?.state, expected);
}
sidebarWeek = null;
for (const [eid, expectedTo] of [[null, "/inbox"], ["e1", "/assistant"]]) {
  roles = ["employee"]; employeeId = eid; pathname = "/settings"; search = {};
  let dailyHome;
  function ReadDailyHome() { dailyHome = useWorkspaceNavigation().dailyHome; return null; }
  renderToStaticMarkup(R.createElement(ReadDailyHome));
  equal(dailyHome.to, expectedTo);
}
equal(resolveDailyHomeDestination({ isAdmin: false, managesEmployees: false, hasEmployee: false, hasOrg: false }).to, "/assistant");
const [{ AdminPermissionBoundary }, { Route: RulesRoute }, { Route: AuditRoute }, { Route: DataAiRoute }] = await Promise.all(["./src/components/Admin/AdminTabs.tsx", "./src/routes/_layout/admin.rules.tsx", "./src/routes/_layout/admin.audit.tsx", "./src/routes/_layout/admin.data-ai.tsx"].map((p) => import(p)));
roles = ["dept_manager"]; employeeId = "e1";
for (const [p, s, comp] of [["/admin/audit", {}, AuditRoute.options.component], ["/admin/data-ai", { tab: "sources" }, DataAiRoute.options.component], ["/admin/rules", { tab: "approval" }, RulesRoute.options.component]]) {
  pathname = p; search = s; const h = renderToStaticMarkup(R.createElement(comp)); equal(h.includes('data-testid="admin-permission-boundary"') && h.includes("返回日常工作台"), true, p);
}
for (const tabVal of [undefined, "dictionary"]) {
  pathname = "/admin/rules"; search = tabVal ? { tab: tabVal } : {};
  const dictHtml = renderToStaticMarkup(R.createElement(RulesRoute.options.component));
  equal(dictHtml.includes("Go 服务开发") && !dictHtml.includes('data-testid="admin-permission-boundary"'), true, String(tabVal));
  for (const forbidden of ["审批规则", "负荷与需求规则", "定期提醒", "编辑词典", "保存", "新增能力"]) equal(dictHtml.includes(forbidden), false, String(tabVal) + ":" + forbidden);
}
equal(renderToStaticMarkup(R.createElement(AdminPermissionBoundary)).includes("企业管理空间 · 低频配置"), true);
roles = ["org_admin"]; pathname = "/plan"; search = {};

const badZh = ["泳道", "临界虚线", "调度指挥台", "目标与协作", "基线承诺", "软预占", "提交门", "待确认补丁", "脱敏", "瓶颈识别", "能力缺口", "变更集", "北极星", "战略视角", "人周"];
const badEn = ["swimlane", "command center", "baseline commitment", "soft reservation", "commit gate", "redacted", "bottleneck", "capability gap", "changeset", "north star"];
const walkV = (o) => typeof o === "string" ? [o] : Array.isArray(o) ? o.flatMap(walkV) : o && typeof o === "object" ? Object.values(o).flatMap(walkV) : [];
for (const ns of ["collab", "common", "inbox", "bot", "audit"]) {
  const zhV = walkV(JSON.parse(fs.readFileSync(path.join("./src/i18n/locales/zh-CN", ns + ".json"), "utf8"))).join("\\n");
  const enV = walkV(JSON.parse(fs.readFileSync(path.join("./src/i18n/locales/en", ns + ".json"), "utf8"))).join("\\n").toLowerCase();
  for (const w of badZh) equal(zhV.includes(w), false, "zh " + ns + ": " + w);
  for (const w of badEn) equal(enV.includes(w), false, "en " + ns + ": " + w);
}
const driftZh = [/(?<!生)成员/, /人员/, /同事/, /利用率/, /超载/, /排期冲突/, /冲刺额度/, /动用弹性/, /弹性空间/, /平时\\s*70%\\s*上限/, /暂留/, /组织(?!架构)/];
for (const file of fs.readdirSync("./src/i18n/locales/zh-CN").filter((f) => f.endsWith(".json"))) {
  const txt = walkV(JSON.parse(fs.readFileSync(path.join("./src/i18n/locales/zh-CN", file), "utf8"))).join("\\n");
  for (const rx of driftZh) equal(rx.test(txt), false, "NERE-2692 drift in " + file + ": " + rx);
}
equal([i18n.t("common.nav.spaces.org"), i18n.t("common.nav.groups.membersAndOrg"), i18n.t("common.nav.titles.capacityAndWorkload")].join("|"), "企业|员工与架构|负荷");
const tEn = i18n.getFixedT("en");
equal([tEn("common.nav.groups.membersAndOrg"), tEn("common.nav.groups.capabilitiesAndRules"), tEn("common.nav.items.reviews"), tEn("common.nav.items.capacityRules"), tEn("common.nav.titles.capacityAndWorkload")].join("|"), "Employees & Org|Rules & Capability Dictionary|Approvals|Workload & Demand Rules|Workload");
const { StageColumn } = await import("./src/components/PlanCanvas/StageColumn.tsx");
const renderStage = (work, assessment) => {
  curKey = "st-cb8-" + work.id; const f = getF(curKey); f.si = 0; f.ri = 0;
  return renderToStaticMarkup(expandAll(StageColumn({
    stage: { id: "st-1", title: "阶段1", stage_goal: "目标", window_start: "2026-12-14", window_end: "2026-12-25", sort_order: 0, work_ids: [work.id] },
    stageIndex: 0, works: [work], commitmentsByWorkId: new Map(), assessments: { [work.id]: assessment },
    projectStart: "2026-12-14", projectEnd: "2026-12-25", editable: true, selectedWorkId: null,
    onSaveStage: () => {}, onAddWork: () => {}, onSelectWork: () => {}, onDropPerson: () => {}, onToggleMentor: () => {},
  })));
};
const mentorOvHtml = renderStage(
  { id: "w-m-ov", title: "带教超载项", window_start: "2026-12-14", window_end: "2026-12-18", allocation_percent: 40, work_kind: "execution", status: "open", is_stage: false, draft_spec: { candidate_id: "e1", candidate_name: "李明", mentor_employee_id: "m1", mentor_checked: true } },
  { work_id: "w-m-ov", candidate_id: "e1", candidate_name: "李明", projected_load_percent: 40, participant_peak_load_percent: 110, blocked_over_100: true },
);
equal(mentorOvHtml.includes("带教人会到 110%") && !mentorOvHtml.includes("会到 40%"), true);
const redOvHtml = renderStage(
  { id: "w-r-ov", title: "脱敏超载项", window_start: "2026-12-14", window_end: "2026-12-18", allocation_percent: 40, work_kind: "execution", status: "open", is_stage: false, draft_spec: { candidate_id: "e1", candidate_name: "李明", mentor_checked: true } },
  { work_id: "w-r-ov", candidate_id: "e1", candidate_name: "李明", projected_load_percent: 40, participant_peak_load_percent: null, blocked_over_100: true },
);
equal(redOvHtml.includes("有人超负荷") && !redOvHtml.includes("100%") && !redOvHtml.includes("40%"), true);
const mixedWork = {
  id: "w-mixed", title: "共同设计", allocation_percent: 40,
  window_start: "2026-12-14", window_end: "2026-12-18",
  work_kind: "execution", status: "open", is_stage: false,
  draft_spec: { candidate_id: "e1", mentor_employee_id: "m1", mentor_checked: true, assignments: [{ employee_id: "e2", role_in_work: "co_design" }] },
};
const mixedAssessment = { work_id: mixedWork.id, candidate_id: "e1", blocked_over_100: true };
const visible = renderStage(mixedWork, { ...mixedAssessment, projected_load_percent: 40, participant_peak_load_percent: 130 });
equal(visible.includes("参与人会到 130%"), true);
equal(visible.includes("带教人会到 130%"), false);
const redacted = renderStage({ ...mixedWork, draft_spec: { candidate_id: "e1" } }, { ...mixedAssessment, projected_load_percent: 110, participant_peak_load_percent: null });
equal(redacted.includes("有人超负荷") && !redacted.includes("110%"), true);
const coDesignOnly = {
  ...mixedWork,
  id: "w-co-design-only",
  draft_spec: {
    ...mixedWork.draft_spec,
    mentor_days_per_week: 0,
    assignments: [{ employee_id: "m1", role_in_work: "co_design", allocation_percent: 40 }],
  },
};
const coDesignAlert = renderStage(coDesignOnly, {
  ...mixedAssessment, work_id: coDesignOnly.id,
  projected_load_percent: 40, participant_peak_load_percent: 130,
});
equal(coDesignAlert.includes("参与人会到 130%"), true);
equal(coDesignAlert.includes("带教人会到 130%"), false);
const dualRoleSamePerson = {
  ...mixedWork,
  id: "w-dual-role-same",
  draft_spec: {
    ...mixedWork.draft_spec,
    mentor_days_per_week: 0.5,
    assignments: [{ employee_id: "m1", role_in_work: "co_design", allocation_percent: 40 }],
  },
};
const dualRoleAlert = renderStage(dualRoleSamePerson, {
  ...mixedAssessment, work_id: dualRoleSamePerson.id,
  projected_load_percent: 40, participant_peak_load_percent: 130,
});
equal(dualRoleAlert.includes("参与人会到 130%"), true);
equal(dualRoleAlert.includes("带教人会到 130%"), false);
const uncheckedDefaultMentor = {
  ...mixedWork,
  id: "w-unchecked-default-mentor",
  draft_spec: { candidate_id: "e1", mentor_checked: false },
};
const uncheckedMentorAlert = renderStage(uncheckedDefaultMentor, {
  ...mixedAssessment,
  work_id: uncheckedDefaultMentor.id,
  projected_load_percent: 40,
  participant_peak_load_percent: 130,
  default_mentor: { mentor_employee_id: "m1", mentor_name: "M1", mentor_checked: true },
});
equal(uncheckedMentorAlert.includes("参与人会到 130%"), true);
equal(uncheckedMentorAlert.includes("带教人会到 130%"), false);
`
    const r = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(r.status, 0, r.stderr || r.stdout)
  })
})
