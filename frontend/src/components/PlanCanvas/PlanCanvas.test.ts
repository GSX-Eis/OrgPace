import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { describe, test } from "node:test"

const frontendDir = path.resolve(import.meta.dirname, "../../..")

describe("PlanCanvas Screen 1 & Canvas Shell", () => {
  test("covers C1-C5, bot draft materialization, implicit single-stage synthesis, redaction, and bilingual parity", () => {
    const script = `import { mock } from "bun:test";
import { deepEqual, equal } from "node:assert/strict";
import { renderToStaticMarkup } from "react-dom/server";
const [R, RQ, CL] = await Promise.all([
  import("react"),
  import("@tanstack/react-query"),
  import("./src/client/index.ts"),
]);
let states = [], refs = [], si = 0, ri = 0;
const calls = { listQueries: [], listReq: [], create: [], materialize: [], nav: [], toasts: [], inv: [] };
mock.module("react", () => ({
  ...R,
  useId: () => "pc-id",
  useEffect: () => {},
  useRef: (init) => { const i = ri++; if (!(i in refs)) refs[i] = { current: init }; return refs[i]; },
  useState: (init) => { const i = si++; if (!(i in states)) states[i] = typeof init === "function" ? init() : init; return [states[i], (v) => { states[i] = typeof v === "function" ? v(states[i]) : v; }]; },
}));
const i18n = (await import("./src/i18n/index.ts")).default;
await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
mock.module("sonner", () => ({ toast: { error: (m) => calls.toasts.push(m), info: (m) => calls.push(m) } }));

const mockData = {
  goals: [
    { id: "g-active", title: "采购协作带教试点", description: "", target_start: "2026-12-14", target_end: "2026-12-25", priority: 0, status: "active", owner_name: "陈墨", origin: "web", revision: 1, created_at: "2026-12-01", stage_count: 1, current_stage_index: 1, current_stage_title: null, progress_percent: 40, blocked_count: 0, pending_approval_count: 0 },
    { id: "g-blk", title: "客户门户改版", description: "", target_start: "2026-12-01", target_end: "2027-01-30", priority: 0, status: "active", owner_name: "陈墨", origin: "web", revision: 1, created_at: "2026-12-01", stage_count: 3, current_stage_index: 1, current_stage_title: "需求梳理", progress_percent: 70, blocked_count: 1, pending_approval_count: 0 },
    { id: "g-wait", title: "数据看板二期", description: "", target_start: "2026-01-05", target_end: "2026-02-20", priority: 0, status: "draft", owner_name: "周屿", origin: "web", revision: 1, created_at: "2026-12-01", stage_count: 2, progress_percent: 0, blocked_count: 0, pending_approval_count: 2 },
    { id: "g-bot-single", title: "采购协作试点上线", description: "", target_start: "2026-12-14", target_end: "2026-12-25", priority: 0, status: "draft", owner_name: "陈墨", origin: "bot", revision: 1, created_at: "2026-12-01", is_bot_draft: true, draft_card_id: "card-single", draft_is_group: false },
    { id: "g-bot-group", title: "跨部门联动草稿", description: "", target_start: "2026-12-14", target_end: "2026-12-25", priority: 0, status: "draft", owner_name: "陈墨", origin: "bot", revision: 1, created_at: "2026-12-01", is_bot_draft: true, draft_card_id: "card-group", draft_is_group: true },
  ],
  detail: {
    id: "g-active", title: "采购协作带教试点", description: "单阶段存量项目说明", target_start: "2026-12-14", target_end: "2026-12-25", priority: 0, status: "active", owner_name: "陈墨", origin: "web", revision: 1, created_at: "2026-12-01", visibility_mode: "department_scoped",
    stages: [],
    works: [{ id: "w1", title: "前端交互", window_start: "2026-12-14", window_end: "2026-12-25", work_kind: "execution", status: "in_progress" }, { id: "w2", title: "隐身成员工作", window_start: "2026-12-14", window_end: "2026-12-25", work_kind: "co_design", status: "open" }],
    commitments: [{ id: "c1", work_id: "w1", employee_name: "Alex", allocation_percent: 40, person_redacted: false }, { id: "c2", work_id: "w2", employee_name: "SecretHiddenName", allocation_percent: 20, person_redacted: true }],
  },
};

mock.module("@tanstack/react-query", () => ({
  ...RQ,
  useQueryClient: () => ({ invalidateQueries: async (arg) => calls.inv.push(arg) }),
  useQuery: (o) => {
    const k = o.queryKey;
    if (k[2] === "goals") { calls.listQueries.push(o); return { isPending: false, isError: false, data: mockData.goals, refetch: async () => {} }; }
    if (k[2] === "goal") return { isPending: false, isError: false, data: mockData.detail, refetch: async () => {} };
    return { isPending: false, isError: false, data: undefined };
  },
  useMutation: (o) => ({
    isPending: false,
    mutate: async (arg) => {
      o.onMutate?.(arg);
      try { const res = await o.mutationFn(arg); await o.onSuccess?.(res, arg); }
      catch (e) { o.onError?.(e, arg); }
      finally { o.onSettled?.(); }
    },
  }),
}));

mock.module("@/client", () => ({
  ...CL,
  CollabService: {
    listCollabGoals: async (request) => { calls.listReq.push(request); return { data: mockData.goals }; },
    createCollabGoal: async ({ body }) => { calls.create.push(body); return { data: { ...body, id: "g-created", status: "draft", revision: 1, created_at: "2026-12-13" } }; },
    materializeCollabDraftCard: async ({ path }) => { calls.materialize.push(path.card_id); return { data: { id: "g-mat-1", status: "draft" } }; },
    getCollabGoalDetail: async () => ({ data: mockData.detail }),
  },
}));

const [{ PlanListPage }, { PlanCanvasShell }, H, zhCollab, enCollab] = await Promise.all([
  import("./src/components/PlanCanvas/PlanListPage.tsx"),
  import("./src/components/PlanCanvas/PlanCanvasShell.tsx"),
  import("./src/components/PlanCanvas/planCanvasHelpers.ts"),
  import("./src/i18n/locales/zh-CN/collab.json"),
  import("./src/i18n/locales/en/collab.json"),
]);

// 1. Bilingual key parity for planCanvas
deepEqual(Object.keys(zhCollab.default.planCanvas).sort(), Object.keys(enCollab.default.planCanvas).sort());

// 2. Helper unit assertions (status badges, dates, days/wk, validation, implicit stages)
equal(H.formatDaysPerWeek(40), "2");
equal(H.formatDaysPerWeek(10), "0.5");
equal(H.formatPlanDateRange("2026-12-14", "2026-12-25", "2026"), "12-14 → 12-25");
equal(H.formatPlanDateRange("2026-12-01", "2027-01-30", "2026"), "2026-12-01 → 2027-01-30");
equal(H.validateManualPlanInput({ title: "A", targetStart: "2027-03-10", targetEnd: "2027-03-01" }), "collab.errDateOrder");
equal(H.validateManualPlanInput({ title: "A", targetStart: "2027-03-01", targetEnd: "2027-03-10" }), null);
deepEqual(H.deriveGoalStatusBadge({ status: "draft", origin: "bot", pending_approval_count: 2 }), { tone: "amber", key: "collab.planCanvas.statusPendingConfirm", count: 2 });
deepEqual(H.deriveGoalStatusBadge({ status: "draft", origin: "bot", pending_approval_count: 0 }), { tone: "neutral", key: "collab.planCanvas.statusBotDraft" });

// 3. Staged materials cache isolated by (orgId, userId) and cleared on logout/login
H.setStagedMaterials("o1", [{ name: "a.pdf", size: 1, type: "application/pdf", file: {} }], "u1");
equal(H.getStagedMaterials("o1", "u1").length, 1);
equal(H.getStagedMaterials("o1", "u2").length, 0);
H.clearStagedMaterials();
equal(H.getStagedMaterials("o1", "u1").length, 0);

const walk = (n, fn) => { if (n && typeof n === "object") { if (Array.isArray(n)) n.forEach((c) => walk(c, fn)); else { fn(n); walk(n.props?.children, fn); } } };
const byId = (n, id) => { let r = null; walk(n, (e) => { if (!r && e.props?.["data-testid"] === id) r = e; }); return r; };
const renderList = () => { si = 0; ri = 0; return PlanListPage({ orgId: "o1", userId: "u1", onNavigate: (d) => calls.nav.push(d) }); };

// C1: Screen 1 renders list + zero legacy controls + executes include_bot_drafts queryFn
let tree = renderList();
equal(await calls.listQueries[0].queryFn(), mockData.goals);
deepEqual(calls.listReq.at(-1), { path: { org_id: "o1" }, query: { include_bot_drafts: true } });
let html = renderToStaticMarkup(tree);
for (const legacy of ["plan-goal-tree", "command-center-quarter-select", "plan-kr-card", "plan-docs-card", "北极星", "季度"]) {
  equal(html.includes(legacy), false, "must not expose legacy: " + legacy);
}
for (const expected of ["项目计划", "采购协作带教试点", "1/1", "1/3 需求梳理", "1 项卡住", "等 2 人确认", "草稿 · 助手起草，未发出"]) {
  equal(html.includes(expected), true, "missing: " + expected);
}
equal(html.includes("collab."), false);

// C2: Prompt fallback preserves typed text across dialog open/cancel and creates with arbitrary dates
byId(tree, "plan-ai-prompt-input").props.onChange({ target: { value: "跨季度采购试点\\n请安排两人" } });
tree = renderList();
byId(tree, "plan-ai-draft-btn").props.onClick();
tree = renderList();
equal(Boolean(byId(tree, "plan-ai-fallback-notice")), true);
equal(byId(tree, "plan-ai-prompt-input").props.value, "跨季度采购试点\\n请安排两人");
const [titleIn, descIn, startIn, endIn] = ["plan-create-title", "plan-create-desc", "plan-create-start", "plan-create-end"].map((id) => byId(tree, id));
equal(titleIn.props.value, "跨季度采购试点");
equal(descIn.props.value, "跨季度采购试点\\n请安排两人");
startIn.props.onChange({ target: { value: "2027-02-03" } });
endIn.props.onChange({ target: { value: "2027-03-19" } });
tree = renderList();
byId(tree, "plan-manual-create-dialog").props.children.props.onSubmit({ preventDefault: () => {} });
await new Promise((r) => setTimeout(r, 10));
deepEqual([calls.create[0].target_start, calls.create[0].target_end, calls.nav.at(-1)?.href], ["2027-02-03", "2027-03-19", "/plan/goal/g-created"]);

// C3: Bot draft click routes single -> materialize -> /plan/goal/$goalId, group -> /plan/schedule?draft=...
byId(tree, "plan-list-open-g-bot-single").props.onClick({ stopPropagation: () => {} });
await new Promise((r) => setTimeout(r, 10));
deepEqual(calls.materialize, ["card-single"]);
equal(calls.nav.at(-1)?.href, "/plan/goal/g-mat-1");
byId(tree, "plan-list-open-g-bot-group").props.onClick({ stopPropagation: () => {} });
equal(calls.nav.at(-1)?.href, "/plan/schedule?draft=card-group");

// C4: Canvas shell synthesizes 1 implicit stage for legacy project and redacts cross-dept names
si = 0; ri = 0;
const canvasTree = PlanCanvasShell({ orgId: "o1", goalId: "g-active", onNavigate: (d) => calls.nav.push(d) });
const canvasHtml = renderToStaticMarkup(canvasTree);
equal(Boolean(byId(canvasTree, "plan-canvas-stage-implicit-0")), true);
equal(canvasHtml.includes("前端交互") && canvasHtml.includes("Alex") && canvasHtml.includes("每周 2 天"), true);
equal(canvasHtml.includes("隐身成员工作") && canvasHtml.includes(i18n.t("collab.redactedPerson")), true);
equal(canvasHtml.includes("SecretHiddenName"), false);
equal(canvasHtml.includes("collab."), false);
byId(canvasTree, "plan-canvas-schedule-btn").props.onClick();
equal(calls.nav.at(-1)?.href, "/plan/schedule?project=g-active");

// English locale parity check (zero raw keys)
await i18n.changeLanguage("en");
si = 0; ri = 0;
const enListHtml = renderToStaticMarkup(renderList());
si = 0; ri = 0;
const enCanvasHtml = renderToStaticMarkup(PlanCanvasShell({ orgId: "o1", goalId: "g-active", onNavigate: () => {} }));
equal(enListHtml.includes("Project Plans") && !enListHtml.includes("collab."), true);
equal(enCanvasHtml.includes("Single stage") && !enCanvasHtml.includes("collab."), true);
`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
