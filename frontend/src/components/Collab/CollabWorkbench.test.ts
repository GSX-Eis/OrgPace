import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { afterEach, describe, test } from "node:test"
import { AxiosError, AxiosHeaders } from "axios"
import i18n, { setLocale } from "@/i18n"
import { Route } from "@/routes/_layout/collab"
import * as A from "./CollabApprovalPanel"
import * as W from "./CollabWorkbench"

const wf = "window_start=2026-12-01&window_end=2026-12-08"
const fd = (q: string) => {
  const f = new FormData()
  for (const [k, v] of new URLSearchParams(q)) f.set(k, v)
  return f
}
const err = (codes: string[]) =>
  new AxiosError("e", undefined, undefined, undefined, {
    status: 409,
    statusText: "",
    headers: new AxiosHeaders(),
    config: { headers: new AxiosHeaders() },
    data: { detail: { message: "Patch payload or scope is invalid", codes } },
  })
afterEach(() => setLocale("zh-CN", { invalidate: false }))

describe("CollabWorkbench", () => {
  test("URL params, payloads, and randomUUID fallback", () => {
    const v = Route.options.validateSearch as (x: unknown) => unknown
    const s = { goal: "g", tab: "workload", patch: "p", draft: "d1" }
    deepEqual(
      [v(s), v({ goal: "g", tab: "x", patch: "", draft: "" })],
      [s, { goal: "g" }],
    )
    const q = fd("start_date=2026-12-01&allocation_percent=80")
    const i = W.buildInviteInput("g", "w1", "e1", "co_design", q, true)
    const { commitment: c } = i.ops[0] as {
      commitment: Record<string, unknown>
    }
    deepEqual([i.allow_elastic, c.person_id, c.work_id], [true, "e1", "w1"])
    deepEqual([c.role_in_work, c.allocation_percent], ["co_design", 80])
    const gs = [{ id: "1" }, { id: "2" }]
    const [rt, rg] = [W.resolveTab, W.resolveGoalId]
    equal(rt("dependency", "p"), "dependency")
    equal(rt(undefined, "p"), "approvals")
    equal(rt(), "schedule")
    deepEqual([rg(gs, "2"), rg(gs, "x"), rg([], "1")], ["2", "1", undefined])
    deepEqual(W.collabKeys.goals("o"), ["collab", "o", "goals"])
    equal(W.localIsoDate(0, new Date(2026, 11, 1, 0, 30, 0)), "2026-12-01")
    equal(W.localIsoDate(1, new Date(2026, 11, 31, 23, 59, 0)), "2027-01-01")
    const g = W.buildGoalInput(fd("title= Q1 &target_start=2026-12-01"))
    deepEqual([g.title, g.context_department_id, g.priority], ["Q1", null, 0])
    const p = W.buildAddWorkInput("g", fd(`title=A&${wf}`), "co_design", "w")
    const op = p.ops[0] as { op: string; work: Record<string, unknown> }
    deepEqual(
      [p.goal_id, op.op, op.work.work_kind],
      ["g", "add_work", "co_design"],
    )
    equal(op.work.allocation_percent, 50)
    const d = Object.getOwnPropertyDescriptor(crypto, "randomUUID")
    Object.defineProperty(crypto, "randomUUID", {
      value: undefined,
      configurable: true,
    })
    try {
      const m = W.buildAddWorkInput("g", fd(`title=M&${wf}`), "execution")
      const id = (m.ops[0] as { work: { work_id: string } }).work.work_id
      equal(typeof id === "string" && id.length > 0, true)
    } finally {
      d
        ? Object.defineProperty(crypto, "randomUUID", d)
        : Reflect.deleteProperty(crypto, "randomUUID")
    }
  })

  test("bilingual date-order check, localized 409 error, and retry", async () => {
    for (const loc of ["zh-CN", "en"] as const) {
      await setLocale(loc, { invalidate: false })
      const t = (k: string) => i18n.t(k)
      let shown: string | null = null
      let resets = 0
      let sent = 0
      const m = { reset: () => resets++, mutate: () => sent++ }
      const setErr = (e: string | null) => {
        shown = e
      }
      const run = (q: string) =>
        W.submitCollabForm(fd(q), ["window_start", "window_end"], t, m, setErr)
      run("window_start=2026-12-08&window_end=2026-12-01")
      deepEqual([shown, resets, sent], [t("collab.errDateOrder"), 1, 0])
      run(wf)
      deepEqual([shown, sent], [null, 1])
      const rej = W.collabErrorMessage(err(["patch_invalid"]), t)
      equal(rej, t("collab.errInvalid"))
      equal(rej?.includes("Patch payload"), false)
      if (loc === "zh-CN") equal(/[A-Za-z]/.test(rej ?? ""), false)
      for (const [codes, key] of [
        [["insufficient_data"], "collab.errInsufficientData"],
        [["over_capacity"], "collab.errOverCapacity"],
        [["over_capacity", "insufficient_data"], "collab.errInsufficientData"],
        [["insufficient_data", "over_capacity"], "collab.errInsufficientData"],
        [
          ["over_regular_cap", "insufficient_data"],
          "collab.errInsufficientData",
        ],
        [["overload", "insufficient_data"], "collab.errInsufficientData"],
        [["over_regular_cap"], "collab.errOverload"],
        [["overload"], "collab.errOverload"],
        [["expired"], "collab.errExpired"],
      ] as const) {
        const msg = W.collabErrorMessage(err([...codes]), t)
        equal(msg, t(key))
        equal(msg?.includes("collab."), false)
      }
      equal(W.collabErrorMessage(err(["weird"]), t), t("common.errors.http409"))
      run(`${wf}&note=retry`)
      deepEqual([shown, sent, W.collabErrorMessage(null, t)], [null, 2, null])
    }
  })

  test("approval partitioning and authoritative feedback/pending helpers", () => {
    const b = {
      goal_id: "g1",
      kind: "propose" as const,
      status: "pending" as const,
      base_revision: 1,
      created_at: "2026-12-01T00:00:00Z",
    }
    const ps = [
      { ...b, id: "p1", proposed_by_user_id: "u2" },
      { ...b, id: "p2", proposed_by_user_id: "u1" },
      { ...b, id: "p3", proposed_by_user_id: "u3", status: "failed" as const },
    ]
    const parts = A.partitionPatches([ps[0]], ps, "u1")
    deepEqual(
      [parts.pending, parts.proposed, parts.other].map((xs) =>
        xs.map((p) => p.id),
      ),
      [["p1"], ["p2"], ["p3"]],
    )
    const mc = (id: string, can: boolean, has: boolean, red = false) => ({
      id,
      work_id: "w1",
      can_submit_feedback: can,
      has_feedback: has,
      person_redacted: red,
    })
    deepEqual(
      A.selectFeedbackCommitments([
        mc("c1", true, false),
        mc("c2", false, true),
        mc("c3", false, false),
        mc("c4", true, false, true),
      ]).map((c) => c.id),
      ["c1", "c2"],
    )
    const ws = [
      {
        id: "w1",
        title: "W",
        window_start: "2026-12-01",
        window_end: "2026-12-05",
        work_kind: "execution" as const,
        status: "done" as const,
        required_capabilities: [{ key: "python" }, { key: "sql" }],
      },
    ]
    deepEqual(A.extractWorkCapabilityKeys(ws, "w1"), ["python", "sql"])
    deepEqual(
      [
        A.isHighlightPatchInGoal("d1", [ps[0]], [ps[1]], [{ id: "d1" }]),
        A.isHighlightPatchInGoal("p1", [ps[0]], [ps[1]], [{ id: "d1" }]),
        A.isHighlightPatchInGoal("p2", [ps[0]], [ps[1]], [{ id: "d1" }]),
        A.isHighlightPatchInGoal("missing", [ps[0]], [ps[1]], [{ id: "d1" }]),
        A.isHighlightPatchInGoal(undefined, [ps[0]], [ps[1]], [{ id: "d1" }]),
      ],
      [true, true, true, false, false],
    )
  })

  test("panel contract: role-gated privacy notice, reason attribution, and 409 refresh cleanup", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test"; import { equal } from "node:assert/strict"; import { AxiosError, AxiosHeaders } from "axios";
const [realReact, realRq] = await Promise.all([import("react"), import("@tanstack/react-query")]);
let states = [], effects = [], si = 0, ei = 0; const st = { pending: [], all: [], mutErr: null, decideFail: false };
mock.module("react", () => ({ ...realReact, useState: (init) => { const i = si++; if (!(i in states)) states[i] = typeof init === "function" ? init() : init; return [states[i], (v) => { states[i] = typeof v === "function" ? v(states[i]) : v }]; }, useEffect: (fn, deps) => { effects.push({ i: ei++, fn, deps }); }, useId: () => "id" }));
mock.module("@tanstack/react-query", () => ({ ...realRq, useQuery: (o) => ({ isPending: false, isError: false, isSuccess: true, data: o.queryKey[2] === "patches" ? (o.queryKey[4] ? st.pending : st.all) : undefined, refetch: async () => {} }), useMutation: (o) => ({ isPending: false, isSuccess: false, error: st.mutErr, reset: () => { st.mutErr = null; }, mutate: async () => { try { if (st.decideFail) throw new AxiosError("e", undefined, undefined, undefined, { status: 409, statusText: "", headers: new AxiosHeaders(), config: { headers: new AxiosHeaders() }, data: { detail: { codes: ["expired"] } } }); await o.onSuccess?.(); } catch (e) { st.mutErr = e; await o.onError?.(e); } } }) }));
mock.module("@/hooks/useAuth", () => ({ default: () => ({ user: { id: "u1" } }) })); mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ roles: ["dept_manager"] }) }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
const { CollabApprovalPanel } = await import("./src/components/Collab/CollabApprovalPanel.tsx");
const { collabErrorMessage } = await import("./src/components/Collab/CollabWorkbench.tsx");
const exp = (n) => (typeof n?.type === "function" && (n.type.name === "FeedbackCard" || n.type.name === "SectionCard") ? n.type(n.props) : null);
const walk = (n, fn) => { if (!n || typeof n !== "object") return; if (Array.isArray(n)) return n.forEach((c) => walk(c, fn)); const x = exp(n); if (x) return walk(x, fn); fn(n); walk(n.props?.children, fn); };
const txt = (n) => (n == null || typeof n === "boolean" ? "" : typeof n === "string" || typeof n === "number" ? String(n) : Array.isArray(n) ? n.map(txt).join(" ") : (exp(n) ? txt(exp(n)) : txt(n.props?.children)));
const find = (n, p) => { let h = null; walk(n, (e) => { if (!h && p(e)) h = e; }); return h; };
const bp = { id: "p1", goal_id: "g1", kind: "propose", status: "pending", base_revision: 1, created_at: "2026-12-01T00:00:00Z", proposed_by_user_id: "u2" };
const render = (gd) => { si = 0; ei = 0; effects = []; const el = CollabApprovalPanel({ orgId: "o1", goalId: "g1", goalDetail: gd, formatError: (e) => collabErrorMessage(e, (k) => i18n.t(k)), onRefresh: async () => { st.pending = []; st.all = [{ ...bp, status: "failed", fail_reason: "expired" }]; } }); effects.forEach((e) => e.fn()); return el; };
const mp = { ...bp, id: "p2", my_pending_roles: ["manager_of_person"], approvals: [{ approval_role: "manager_of_person", decision: "rejected", reason: "MyMgr", approver_user_id: "u1", is_redacted: false }, { approval_role: "goal_owner", decision: "rejected", reason: "OwnerNote", approver_user_id: "u9", is_redacted: false }, { approval_role: "self_consent", decision: "not_reached", reason: null, is_redacted: true }] };
st.pending = [mp]; st.all = [mp];
let tree = render({ commitments: [{ id: "c1", work_id: "w1", employee_name: "Bob", can_submit_feedback: true, has_feedback: false }, { id: "c2", work_id: "w1", employee_name: "Sue", can_submit_feedback: false, has_feedback: true }, { id: "c3", work_id: "w1", employee_name: "OtherDept", can_submit_feedback: false, has_feedback: false }] });
const t0 = txt(tree);
equal(["我的拒绝理由：MyMgr", "拒绝说明：OwnerNote", "未达成", "填写完工反馈", "已提交完工反馈"].every((s) => t0.includes(s)) && !t0.includes("OtherDept"), true);
find(tree, (e) => txt(e).trim() === i18n.t("collab.rejectBtn") && e.props?.onClick).props.onClick(); tree = render();
const mf = find(tree, (e) => e.type === "form");
equal(Boolean(mf) && !txt(mf).includes(i18n.t("collab.rejectPrivacyNotice")) && txt(mf).includes(i18n.t("collab.rejectManagerNotice")), true);
states = []; st.mutErr = null; st.pending = [{ ...bp, my_pending_roles: ["self_consent"] }]; st.all = st.pending; st.decideFail = true;
tree = render(); find(tree, (e) => txt(e).trim() === i18n.t("collab.rejectBtn") && e.props?.onClick).props.onClick(); tree = render();
const sf = find(tree, (e) => e.type === "form"); equal(txt(sf).includes(i18n.t("collab.rejectPrivacyNotice")), true);
await sf.props.onSubmit({ preventDefault: () => {} }); tree = render(); tree = render();
equal(txt(tree).includes(i18n.t("collab.emptyPending")) && find(tree, (e) => e.type === "form") === null && find(tree, (e) => txt(e).trim() === i18n.t("collab.approveBtn") && e.props?.onClick) === null, true);
equal(txt(find(tree, (e) => e.props?.role === "alert")).includes(i18n.t("collab.errExpired")) && states[0] === null && states[1] === "", true);
// Blocker #11: global unfiltered approval card (goalDetail undefined) shows project title + stage_titles
const gp2 = { ...bp, id: "p-global", goal_id: "g-x", goal_title: "跨部门试点项目", stage_titles: { w99: "第1阶段 · 搭架子" }, ops: [{ op: "upsert_commitment", commitment: { work_id: "w99", work_title: "接口联调", person_id: "e1", person_name: "程野", allocation_percent: 40, start_date: "2026-12-14", end_date: "2026-12-18", role_in_work: "execution" } }], my_pending_roles: ["self_consent"] };
states = []; st.mutErr = null; st.pending = [gp2]; st.all = [gp2];
const gTxt = txt(render(undefined));
equal(gTxt.includes("跨部门试点项目") && gTxt.includes("第1阶段 · 搭架子") && gTxt.includes("接口联调") && gTxt.includes("程野"), true);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })

  test("Scheme A CollabWorkbench drawer orchestration, deep-link params, search, loading/error states, and clear context", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test"; import { deepEqual, equal } from "node:assert/strict";
const [realReact, realRq] = await Promise.all([import("react"), import("@tanstack/react-query")]);
let states = [], si = 0, detailKeyLog = [], detailQueryFn = null, planScopeState = undefined;
mock.module("react", () => ({ ...realReact, useState: (init) => { const i = si++; if (!(i in states)) states[i] = typeof init === "function" ? init() : init; return [states[i], (v) => { states[i] = typeof v === "function" ? v(states[i]) : v }]; }, useId: () => "id", useRef: (v) => ({ current: v }) }));
const st = { sched: null, dep: null, goals: [{ id: "g1", title: "Q4 Goal", status: "active", can_manage: true, target_start: "2026-12-01", target_end: "2026-12-14", plan_goal_id: "pg1" }], pendingPatches: [{ id: "p1" }], ganttPending: false, ganttErr: false, failDetailsFor: new Set() };
const detail = { id: "g1", title: "Q4 Goal", status: "active", can_manage: true, target_start: "2026-12-01", target_end: "2026-12-14", plan_goal_id: "pg1", works: [{ id: "w1", title: "Core API", work_kind: "execution", window_start: "2026-12-01", window_end: "2026-12-10", status: "open" }], commitments: [], relations: [] };
mock.module("@tanstack/react-query", () => ({ ...realRq, useQueryClient: () => ({ invalidateQueries: async () => {}, getQueryData: () => undefined }), useQuery: (o) => {
  const k = o.queryKey;
  if (k[2] === "gantt" && k[3] === "details") {
    const ids = k.slice(4).filter(Boolean);
    if (o.enabled !== false) {
      detailKeyLog.push(ids);
      detailQueryFn = o.queryFn;
    }
    const failed = ids.some((id) => st.failDetailsFor.has(id));
    if (failed) return { isPending: false, isError: true, data: undefined, refetch: () => {} };
    return { isPending: false, isError: false, data: ids.map((id) => id === "g1" ? detail : { ...(st.goals.find((g) => g.id === id) ?? { id }), works: [{ id: id === "p2" ? "w2" : "wx", title: id === "p2" ? "Beta Task" : "Task " + id, window_start: "2026-12-01", window_end: "2026-12-05", status: "open" }], commitments: [], relations: [] }), refetch: () => {} };
  }
  if (k[2] === "gantt" && k[3] === "schedule") return { isPending: Boolean(st.ganttPending), isError: Boolean(st.ganttErr), data: st.sched, refetch: () => {} };
  if (k[2] === "gantt" && k[3] === "dependency") return { isPending: Boolean(st.ganttPending), isError: Boolean(st.ganttErr), data: st.dep, refetch: () => {} };
  if (k[2] === "patches") return { isPending: false, isError: false, isSuccess: true, data: k[4] ? st.pendingPatches : [] };
  if (k[2] === "goals") {
    if (k[3] === "plan-scope" && planScopeState) return planScopeState;
    return { isPending: false, isError: false, status: "success", isFetching: false, data: st.goals, refetch: () => {} };
  }
  if (k[2] === "dispatch-overview") return { isPending: false, isError: false, data: { project_loads: [], suggestions: [] }, refetch: () => {} };
  if (k[2] === "dispatch-audits") return { isPending: false, isError: false, data: { items: [], count: 0 }, refetch: () => {} };
  return { isPending: false, isError: false, data: [] };
}, useMutation: () => ({ isPending: false, error: null, reset: () => {}, mutate: () => {} }) }));
const i18n = (await import("./src/i18n/index.ts")).default;
await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
const [{ CollabWorkbench }, { WeeklyGantt }, { BlockerDetailDrawer }, { CollabApprovalPanel }, { AgentSuggestionsPanel }] = await Promise.all([
  import("./src/components/Collab/CollabWorkbench.tsx"),
  import("./src/components/CommandCenter/WeeklyGantt.tsx"),
  import("./src/components/CommandCenter/BlockerDetailDrawer.tsx"),
  import("./src/components/Collab/CollabApprovalPanel.tsx"),
  import("./src/components/CommandCenter/AgentSuggestionsPanel.tsx"),
]);
const walk = (n, fn) => { if (!n || typeof n !== "object") return; if (Array.isArray(n)) return n.forEach((c) => walk(c, fn)); fn(n); walk(n.props?.children, fn); };
const find = (n, p) => { let h = null; walk(n, (e) => { if (!h && p(e)) h = e; }); return h; };
const txt = (n) => (n == null || typeof n === "boolean" ? "" : typeof n === "string" || typeof n === "number" ? String(n) : Array.isArray(n) ? n.map(txt).join(" ") : txt(n.props?.children));

st.sched = { visibility_mode: "open", goals: [{ goal_id: "g1", target_start: "2026-12-01", target_end: "2026-12-14", milestone_start: "2026-12-01", milestone_end: "2026-12-10", works: [] }] };
st.dep = { visibility_mode: "open", logic_critical_path: ["w1"] };

// 1. activeTab routing: schedule keeps all drawers closed; approvals/patch opens approvals drawer & clears params on close; workload/dependency opens BlockerDetailDrawer
si = 0; states = [];
const schedWb = CollabWorkbench({ orgId: "o1", activeTab: "schedule", onSearchChange: () => {} });
equal(find(schedWb, (e) => e.type === WeeklyGantt)?.props.drawerOpenWidth, 0);
equal(find(schedWb, (e) => e.type === BlockerDetailDrawer)?.props.open, false);
equal(find(schedWb, (e) => e.type?.name === "SideDrawer" && e.props?.title === i18n.t("collab.tabApprovals"))?.props.open, false);

const appNav = []; si = 0; states = [];
const appWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", activeTab: "approvals", selectedPatchId: "p1", onSearchChange: (n) => appNav.push(n) });
const appSd = find(appWb, (e) => e.type?.name === "SideDrawer" && e.props?.title === i18n.t("collab.tabApprovals"));
equal(appSd.props.open, true);
equal(find(appWb, (e) => e.type === CollabApprovalPanel)?.props.highlightPatchId, "p1");
equal(find(appWb, (e) => e.type === WeeklyGantt)?.props.drawerOpenWidth, 440);
appSd.props.onOpenChange(false);
deepEqual(appNav[0], { goal: "g1" });

for (const legacyTab of ["workload", "dependency"]) {
  const tabNav = []; si = 0; states = [];
  const wb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", activeTab: legacyTab, onSearchChange: (n) => tabNav.push(n) });
  const bd = find(wb, (e) => e.type === BlockerDetailDrawer);
  equal(bd.props.open, true, legacyTab);
  equal(bd.props.selectedRowId, "work:w1", legacyTab);
  bd.props.onOpenChange(false);
  deepEqual(tabNav[0], { goal: "g1" });
}

// 2. Empty goals shows new-project prompt + WeeklyGantt
const prevGoals = st.goals; st.goals = []; si = 0; states = [];
const emptyWb = CollabWorkbench({ orgId: "o1", onSearchChange: () => {} });
equal(txt(emptyWb).includes(i18n.t("collab.emptyGoals")), true);
equal(Boolean(find(emptyWb, (e) => e.type === WeeklyGantt)), true);
st.goals = prevGoals;

// 3. Loading & error states on gantt queries
st.ganttPending = true; si = 0; states = [];
const pendWb = CollabWorkbench({ orgId: "o1", onSearchChange: () => {} });
equal(Boolean(find(pendWb, (e) => e.type?.name === "ProfileLoading")) && !find(pendWb, (e) => e.type === WeeklyGantt), true);
st.ganttPending = false; st.ganttErr = true; si = 0; states = [];
const errWb = CollabWorkbench({ orgId: "o1", onSearchChange: () => {} });
equal(Boolean(find(errWb, (e) => e.type?.name === "ProfileError")) && !find(errWb, (e) => e.type === WeeklyGantt), true);
st.ganttErr = false;

// 4. Focused project filtered out, clear context, and drawer goToPlanGoal callback
st.goals = [{ id: "p1", title: "Alpha", status: "active", can_manage: true, target_start: "2026-12-01", target_end: "2026-12-14", plan_goal_id: "g1" }, { id: "p2", title: "Beta", status: "active", can_manage: true, target_start: "2026-12-01", target_end: "2026-12-14" }];
const navLog = []; si = 0; states = [];
const nfWb = CollabWorkbench({ orgId: "o1", focusedProjectId: "p1", searchQuery: "NoMatchAnywhere", onSearchChange: () => {}, onNavigateCommandCenter: (t) => navLog.push(t) });
equal(txt(nfWb).includes(i18n.t("collab.commandCenter.projectNotFoundOrFiltered")), true);
si = 0; states = [];
const legWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "p1", selectedPatchId: "patch-9", draftCardId: "draft-2", onSearchChange: () => {}, onNavigateCommandCenter: (t) => navLog.push(t) });
const wg = find(legWb, (e) => e.type === WeeklyGantt);
find(wg.props.toolbarFilterSlot, (e) => e.props?.["aria-label"] === i18n.t("collab.commandCenter.clearContext")).props.onClick();
find(legWb, (e) => e.type === BlockerDetailDrawer).props.onGoToPlanGoal("g1", "p1");
deepEqual([navLog[0]?.to, navLog[0]?.search, navLog[1]?.to], ["/plan/schedule", undefined, "/plan/goal/$goalId"]);
for (const [status, isFetching, expected] of [["success", false, true], ["success", true, false], ["error", false, false]]) {
  planScopeState = { data: [{ id: "p1" }], status, isFetching, isPending: false, isSuccess: status === "success", isError: status === "error" };
  si = 0; states = [];
  const tree = CollabWorkbench({ orgId: "o1", focusedProjectId: "p1", onSearchChange: () => {} });
  equal(find(tree, (e) => e.type === BlockerDetailDrawer).props.visibleCanvasProjectIds.has("p1"), expected);
}
planScopeState = undefined;

// B1: same-route deep-link overrides open local drawer, resets list mode, syncs requestedSubpanel, opens standalone workId & prevents stale row from hijacking focused project
states = []; si = 0;
const props = { orgId: "o1", onSearchChange: () => {} };
let wb = CollabWorkbench(props);
const ganttEl = find(wb, (e) => e.type === WeeklyGantt);
find(ganttEl.props.toolbarActionsSlot, (e) => e.props?.["data-testid"] === "collab-open-dispatch-btn").props.onClick();
si = 0;
wb = CollabWorkbench({ ...props, activeTab: "approvals", selectedPatchId: "p1" });
const approvalsSd = find(wb, (e) => e.type?.name === "SideDrawer" && e.props?.title === i18n.t("collab.tabApprovals"));
const dispatchSd = find(wb, (e) => e.type?.name === "SideDrawer" && e.props?.title === i18n.t("collab.dispatch.panelTitle"));
equal(approvalsSd.props.open, true);
equal(dispatchSd.props.open, false);
equal(find(wb, (e) => e.type === CollabApprovalPanel).props.highlightPatchId, "p1");

si = 0;
wb = CollabWorkbench({ ...props, activeTab: "workload", workId: "wx" });
let bdEl = find(wb, (e) => e.type === BlockerDetailDrawer);
equal(bdEl.props.open, true);
equal(bdEl.props.mode, "detail");
equal(bdEl.props.requestedSubpanel, "workload");
equal(bdEl.props.selectedRowId, "work:wx");
si = 0;
wb = CollabWorkbench({ ...props, activeTab: "dependency", workId: "wx" });
equal(find(wb, (e) => e.type === BlockerDetailDrawer).props.requestedSubpanel, "delay");
si = 0;
wb = CollabWorkbench({ ...props, workId: "wx" });
equal(find(wb, (e) => e.type === BlockerDetailDrawer).props.open, true);
si = 0;
wb = CollabWorkbench({ ...props, focusedProjectId: "p2", workId: "wx" });
find(wb, (e) => typeof e.type === "function" && txt(e).trim() === i18n.t("collab.addWorkBtn") && e.props?.onClick).props.onClick();
si = 0;
wb = CollabWorkbench({ ...props, focusedProjectId: "p2", workId: "wx" });
const addFormFocused = find(wb, (e) => e.type?.name === "FormDrawer" && e.props?.title === i18n.t("collab.addWorkBtn"));
equal(find(addFormFocused, (e) => e.type === "select" && e.props?.["aria-label"] === i18n.t("collab.goalTitle"))?.props?.value, "p2");

// B3: empty projects exposes global workload button & opens BlockerDetailDrawer with requestedSubpanel
st.goals = []; states = []; si = 0;
const emptyWlWb = CollabWorkbench({ orgId: "o1", activeTab: "workload", onSearchChange: () => {} });
equal(Boolean(find(emptyWlWb, (e) => e.props?.["data-testid"] === "collab-open-global-workload-btn")), true);
equal(find(emptyWlWb, (e) => e.type === BlockerDetailDrawer).props.open, true);
equal(find(emptyWlWb, (e) => e.type === BlockerDetailDrawer).props.requestedSubpanel, "workload");

// B4: quarter filter + Invite drawer selecting out-of-quarter project loads its work items
st.goals = [
  { id: "g1", title: "A", status: "active", can_manage: true, target_start: "2026-12-01", target_end: "2026-12-14" },
  { id: "p2", title: "B", status: "active", can_manage: true, target_start: "2027-01-01", target_end: "2027-01-14" },
];
states = []; si = 0;
const pB4 = { orgId: "o1", quarter: "2026 Q4", onSearchChange: () => {} };
let wb4 = CollabWorkbench(pB4);
find(wb4, (e) => typeof e.type === "function" && txt(e).trim() === i18n.t("collab.inviteBtn") && e.props?.onClick).props.onClick();
si = 0; wb4 = CollabWorkbench(pB4);
const form4 = find(wb4, (e) => e.type?.name === "FormDrawer" && e.props?.title === i18n.t("collab.inviteBtn"));
const ps4 = find(form4, (e) => e.type === "select" && e.props?.["aria-label"] === i18n.t("collab.goalTitle"));
if (find(ps4, (e) => e.type === "option" && e.props?.value === "p2")) {
  ps4.props.onChange({ target: { value: "p2" } });
  si = 0; wb4 = CollabWorkbench(pB4);
  const ws4 = find(wb4, (e) => e.type === "select" && e.props?.["aria-label"] === i18n.t("collab.inviteWork"));
  equal(Boolean(find(ws4, (e) => e.type === "option" && e.props?.value === "w2")), true);
}

// B5: focused project still passes all server-visible projects to AgentSuggestionsPanel
states = []; si = 0;
const focusWb = CollabWorkbench({ orgId: "o1", focusedProjectId: "g1", onSearchChange: () => {} });
deepEqual(find(focusWb, (e) => e.type === AgentSuggestionsPanel).props.visibleProjects.map((g) => g.id), ["g1", "p2"]);

// B1 (R2): same-tab navigation between different goals resets list mode & row to target goal, and standalone workId aligns topbar action target
st.goals = [
  { id: "g1", title: "A", status: "active", can_manage: true, target_start: "2026-12-01", target_end: "2026-12-14" },
  { id: "p2", title: "B", status: "active", can_manage: true, target_start: "2026-12-01", target_end: "2026-12-14" },
];
states = []; si = 0;
const rB1 = { orgId: "o1", selectedGoalId: "g1", activeTab: "workload", onSearchChange: () => {} };
let nB1 = CollabWorkbench(rB1);
find(nB1, (e) => e.type === BlockerDetailDrawer).props.onModeChange("list");
si = 0; nB1 = CollabWorkbench(rB1);
si = 0; nB1 = CollabWorkbench({ ...rB1, selectedGoalId: "p2" });
const dB1 = find(nB1, (e) => e.type === BlockerDetailDrawer);
equal(dB1.props.mode, "detail");
equal(dB1.props.selectedRowId, "work:w2");
states = []; si = 0;
const linkB1 = { orgId: "o1", workId: "w2", onSearchChange: () => {} };
nB1 = CollabWorkbench(linkB1);
equal(find(nB1, (e) => e.type === BlockerDetailDrawer).props.selectedRowId, "work:w2");
find(nB1, (e) => typeof e.type === "function" && txt(e).trim() === i18n.t("collab.addWorkBtn") && e.props?.onClick).props.onClick();
si = 0; nB1 = CollabWorkbench(linkB1);
const formB1 = find(nB1, (e) => e.type?.name === "FormDrawer" && e.props?.title === i18n.t("collab.addWorkBtn"));
equal(find(formB1, (e) => e.type === "select" && e.props?.["aria-label"] === i18n.t("collab.goalTitle"))?.props?.value, "p2");

// NERE-2481 CB2: stale/missing work deep-link must not fall back to w2 or show mark-complete
st.goals = [
  { id: "p1", title: "A", status: "active", can_manage: true, target_start: "2026-12-01", target_end: "2026-12-14" },
  { id: "p2", title: "B", status: "active", can_manage: true, target_start: "2026-12-01", target_end: "2026-12-14" },
];
st.sched = { visibility_mode: "open", goals: [{ goal_id: "p2", target_start: "2026-12-01", target_end: "2026-12-14", milestone_start: "2026-12-01", milestone_end: "2026-12-10", works: [] }] };
states = []; si = 0;
const staleWorkWb = CollabWorkbench({ orgId: "o1", focusedProjectId: "p2", workId: "removed", onSearchChange: () => {} });
const staleBd = find(staleWorkWb, (e) => e.type === BlockerDetailDrawer);
equal(staleBd.props.open, true);
equal(staleBd.props.selectedRowId, null);
equal(staleBd.props.missingWorkId, "removed");
equal(find(staleWorkWb, (e) => e.type === WeeklyGantt).props.selectedRowId, null);

// NERE-2481 CB3: focused project isolates ganttDetailsQ from unrelated project failures while overview search remains intact
st.goals = [
  { id: "P", title: "Project P", status: "active", can_manage: true, target_start: "2026-12-01", target_end: "2026-12-14" },
  { id: "Q", title: "Project Q", status: "active", can_manage: true, target_start: "2026-12-01", target_end: "2026-12-14" },
  { id: "R", title: "Project R", status: "active", can_manage: true, target_start: "2026-12-01", target_end: "2026-12-14" },
  { id: "D", title: "Bot Draft", status: "draft", can_manage: true, is_bot_draft: true, target_start: "2026-12-01", target_end: "2026-12-14" },
];
st.sched = { visibility_mode: "open", goals: [{ goal_id: "P", target_start: "2026-12-01", target_end: "2026-12-14", milestone_start: "2026-12-01", milestone_end: "2026-12-10", works: [] }] };
st.failDetailsFor = new Set(["Q"]);
detailKeyLog = [];
states = []; si = 0;
const focusIsoWb = CollabWorkbench({ orgId: "o1", focusedProjectId: "P", searchQuery: "Task", onSearchChange: () => {} });
deepEqual(detailKeyLog, [["P"]]);
equal(Boolean(find(focusIsoWb, (e) => e.type === WeeklyGantt)) && !find(focusIsoWb, (e) => e.type?.name === "ProfileError"), true);
const { CollabService } = await import("./src/client/index.ts");
const origGetDetail = CollabService.getCollabGoalDetail;
const actualCalls = [];
try {
  CollabService.getCollabGoalDetail = async ({ path: { goal_id } }) => {
    actualCalls.push(goal_id);
    if (goal_id === "Q") throw Error("synthetic detail unavailable");
    return { data: { id: goal_id } };
  };
  deepEqual(await detailQueryFn(), [{ id: "P" }]);
  deepEqual(actualCalls, ["P"]);
} finally {
  CollabService.getCollabGoalDetail = origGetDetail;
}

st.failDetailsFor = new Set();
detailKeyLog = [];
states = []; si = 0;
const ovSearchWb = CollabWorkbench({ orgId: "o1", searchQuery: "Task Q", onSearchChange: () => {} });
deepEqual(detailKeyLog, [["P", "Q", "R"]]);
deepEqual(find(ovSearchWb, (e) => e.type === WeeklyGantt).props.autoExpandProjectIds, ["Q"]);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })

  test("CB1/CB4/CB7/CB8 + R2-B1: draft card server preview/submit gating, redacted non-withheld submit, withheld/unsubmittable block, paginated invite, cross-goal reject, same-patch work titles, redaction, and completion lifecycle", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test"; import { deepEqual, equal } from "node:assert/strict"; import { AxiosError, AxiosHeaders } from "axios"; const [R, RQ] = await Promise.all([import("react"), import("@tanstack/react-query")]); let states = [], si = 0, ref = 0, empQuery = null, dqQuery = null, pqQuery = null, focusQuery = null; const effects = [], dec = [], cmp = [], prop = [], nav = [], pvCalls = []; mock.module("react", () => ({ ...R, useState: (i) => { const x = si++; if (!(x in states)) states[x] = typeof i === "function" ? i() : i; return [states[x], (v) => { states[x] = typeof v === "function" ? v(states[x]) : v }]; }, useEffect: (fn) => effects.push(fn), useId: () => "id", useRef: (v) => ({ current: v }) })); const st = { draft: { card_id: "c1", goal_id: "g1", goal_title: "Q4", title: "Draft", ops: [{ op: "upsert_commitment", commitment: { commitment_id: "cm9", person_id: "p1", person_name: "Bob", work_id: "w1", allocation_percent: 80, start_date: "2026-12-01", end_date: "2026-12-05", role_in_work: "execution" } }], note: "Hi", allow_elastic: true, submittable: true, summary_lines: ["STALE_SECRET"] }, draftErr: null, pvState: { isPending: false, isError: false, error: null }, patches: [], newGoalPatches: [], focused: null, cmts: [], preview: { goal_id: "g1", verdict: "feasible", is_feasible: true, committable: true, can_direct_commit: false, graph_fingerprint: "fp", feasibility: { withheld: false, conclusion: null }, hard_findings: [], soft_risks: [] } };
const g1Detail = { id: "g1", title: "Q4", status: "active", target_start: "2026-12-01", target_end: "2026-12-14", works: [{ id: "w1", title: "API", window_start: "2026-12-01", window_end: "2026-12-05", work_kind: "execution", status: "open" }, { id: "w2", title: "UI", window_start: "2026-12-06", window_end: "2026-12-10", work_kind: "co_design", status: "open" }], commitments: [] };
mock.module("@tanstack/react-query", () => ({ ...RQ, useQueryClient: () => ({ invalidateQueries: async () => {} }), useQuery: (o) => { const k = o.queryKey; if (k[2] === "draft-card") { dqQuery = o; return st.draftErr ? { isPending: false, isError: true, error: st.draftErr } : { isPending: false, isError: false, data: st.draft }; } if (k[2] === "draft-preview") { pqQuery = o; return { ...st.pvState, data: st.pvState.isPending || st.pvState.isError ? undefined : st.preview }; } if (k[2] === "goals") return { isPending: false, isError: false, data: [{ id: "g1", title: "Q4", status: "active", target_start: "2026-12-01", target_end: "2026-12-14" }] }; if (k[2] === "gantt" && k[3] === "details") return { isPending: false, isError: false, data: [g1Detail] }; if (k[2] === "gantt" && k[3] === "schedule") return { isPending: false, isError: false, data: { visibility_mode: "open", goals: [] } }; if (k[2] === "gantt" && k[3] === "dependency") return { isPending: false, isError: false, data: { logic_critical_path: [] } }; if (k[2] === "goal") return { isPending: false, isError: false, data: g1Detail }; if (k[2] === "patches") return { isPending: false, isError: false, isSuccess: true, data: st.patches }; if (k[2] === "new-goal-patches") return { isPending: false, isError: false, isSuccess: true, data: st.newGoalPatches }; if (k[2] === "patch") { focusQuery = o; return { isPending: false, isError: false, isSuccess: true, data: o.enabled ? st.focused : undefined }; } if (k[2] === "collaborator-candidates") { if (o.enabled) empQuery = o; return { isPending: false, isError: false, data: [{ id: "p1", display_name: "Bob", department_id: "d1", department_name: "Eng" }] }; } return { isPending: false, isError: false, data: [] }; }, useMutation: (o) => ({ isPending: false, isSuccess: false, error: null, reset: () => {}, mutate: async (v) => { const r = await o.mutationFn(v); await o.onSuccess?.(r, v); } }) })); const C = await import("./src/client/index.ts"); C.CollabService.getCollabDraftCard = async () => ({ data: st.draft }); C.CollabService.previewCollabDraftCard = async (o) => { pvCalls.push(o); return { data: st.preview }; }; C.CollabService.submitCollabDraftCard = async (o) => { prop.push(o); return { data: { id: "np9" } }; }; C.CollabService.decideCollabPatch = async (o) => { dec.push(o); return { data: {} }; }; C.CollabService.completeCollabCommitment = async (o) => { cmp.push(o); return { data: {} }; }; mock.module("@/hooks/useAuth", () => ({ default: () => ({ user: { id: "u1" } }) })); mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ roles: ["dept_manager"] }) })); const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN"); mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) })); const [{ CollabWorkbench }, { CollabApprovalPanel }, { Button }] = await Promise.all([import("./src/components/Collab/CollabWorkbench.tsx"), import("./src/components/Collab/CollabApprovalPanel.tsx"), import("./src/components/ui/button.tsx")]); const exp = (n) => (typeof n?.type === "function" && ["FeedbackCard", "SectionCard", "DraftCardBanner"].includes(n.type.name) ? n.type(n.props) : null); const walk = (n, fn) => { if (!n || typeof n !== "object") return; if (Array.isArray(n)) return n.forEach((c) => walk(c, fn)); fn(n); const x = exp(n); if (x) return walk(x, fn); walk(n.props?.children, fn); }; const all = (n, p) => { const h = []; walk(n, (e) => { if (p(e)) h.push(e); }); return h; }; const txt = (n) => (n == null || typeof n === "boolean" ? "" : typeof n === "string" || typeof n === "number" ? String(n) : Array.isArray(n) ? n.map(txt).join(" ") : (exp(n) ? txt(exp(n)) : txt(n.props?.children))); const subBtn = (n) => all(n, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.draftSubmitBtn"))[0];
states = []; si = 0; const wb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c1", onSearchChange: (n) => nav.push(n) }); const wbBtn = subBtn(wb); equal((await dqQuery.queryFn()).card_id, "c1"); equal((await pqQuery.queryFn()).graph_fingerprint, "fp"); equal(pvCalls.length === 1 && pvCalls[0].path.card_id === "c1" && pqQuery.enabled === true && prop.length === 0, true); equal(["Draft", "使用 30% 弹性配额", "邀请 Bob 参与「API」", i18n.t("collab.draftPreviewFeasible")].every((s) => txt(wb).includes(s)) && !txt(wb).includes("STALE_SECRET"), true); equal(Boolean(wbBtn.props.disabled), false); for (const patch of [{ pvState: { isPending: true, isError: false, error: null } }, { pvState: { isPending: false, isError: true, error: new Error("e") } }, { pvState: { isPending: false, isError: false, error: null }, preview: { ...st.preview, committable: false, is_feasible: false } }, { pvState: { isPending: false, isError: false, error: null }, preview: { ...st.preview, verdict: "withheld", feasibility: { withheld: true, conclusion: null } } }]) { Object.assign(st, patch); si = 0; equal(Boolean(subBtn(CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c1", onSearchChange: () => {} })).props.disabled), true); } st.pvState = { isPending: false, isError: false, error: null }; st.preview = { ...st.preview, verdict: "feasible", committable: true, is_feasible: true, feasibility: { withheld: false, conclusion: null } }; await wbBtn.props.onClick(); equal(prop.length === 1 && prop[0].path.card_id === "c1", true); deepEqual(nav, [{ goal: "g1", tab: "approvals", patch: "np9" }]); st.draft = { ...st.draft, ops: [{ op: "upsert_commitment", commitment: { person_id: "redacted", work_id: "w1", person_redacted: true } }], submittable: true, summary_lines: ["SECRET_LEAK"] }; si = 0; const redWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c1", onSearchChange: (n) => nav.push(n) }); const redTxt = txt(redWb); const redBtn = subBtn(redWb); equal(pqQuery.enabled === true && Boolean(redBtn.props.disabled) === false && redTxt.includes("跨部门成员已脱敏") && !redTxt.includes("SECRET_LEAK"), true); await redBtn.props.onClick(); equal(prop.length === 2 && prop[1].path.card_id === "c1", true); st.preview = { ...st.preview, verdict: "withheld", feasibility: { withheld: true, conclusion: null } }; si = 0; const whWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c1", onSearchChange: () => {} }); equal(Boolean(subBtn(whWb).props.disabled) && txt(whWb).includes(i18n.t("collab.draftPreviewWithheld")), true); st.preview = { ...st.preview, verdict: "feasible", feasibility: { withheld: false, conclusion: null } }; st.draft = { ...st.draft, submittable: false }; si = 0; const unsubWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c1", onSearchChange: () => {} }); const unsubBtn = subBtn(unsubWb); const unsubTxt = txt(unsubWb); equal(pqQuery.enabled === false && Boolean(unsubBtn.props.disabled) && unsubTxt.includes(i18n.t("collab.draftPreviewWithheld")), true); st.draft = { ...st.draft, submittable: true, ops: [{ op: "split_work", source_work_id: "w1", new_works: [{ work_id: "new-a", goal_id: "g1", title: "Alpha", window_start: "2026-12-07", window_end: "2026-12-09" }], new_commitments: [{ commitment_id: "cm-a", person_id: "p1", person_name: "Bob", work_id: "new-a", allocation_percent: 25, start_date: "2026-12-07", end_date: "2026-12-09", role_in_work: "execution" }], new_relations: [{ relation_type: "work_dependency", source_id: "w1", target_id: "new-a" }] }], summary_lines: ["STALE_SPLIT"] }; si = 0; const spWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c1", onSearchChange: () => {} }); const spTxt = txt(all(spWb, (e) => e.props?.["data-draft-card-id"] === "c1")[0]); equal(["Bob", "Alpha", "25%", "2026-12-07", "2026-12-09", "API → Alpha"].every((x) => spTxt.includes(x)) && !spTxt.includes("STALE_SPLIT") && !subBtn(spWb).props.disabled, true); st.draft = { ...st.draft, submittable: false, ops: [{ op: "split_work", source_work_id: "w1", new_works: [{ work_id: "new-a", title: "Alpha" }], new_commitments: [{ person_id: "redacted", work_id: "new-a", person_redacted: true }], new_relations: [] }] }; si = 0; const nrWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c1", onSearchChange: () => {} }); const nrTxt = txt(nrWb); const nrDis = Boolean(subBtn(nrWb).props.disabled); equal(pqQuery.enabled === false && nrDis && nrTxt.includes("Alpha"), true); all(wb, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.inviteBtn"))[0].props.onClick(); si = 0; CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", onSearchChange: () => {} }); const roster = Array.from({ length: 101 }, (_, i) => ({ id: "employee-" + (i + 1), display_name: "Employee " + (i + 1), department_id: "d1", department_name: "Eng" })); let candReq = null; C.CollabService.listCollaboratorCandidates = async (opts) => { candReq = opts; return { data: roster }; }; const gotCands = await empQuery.queryFn(); equal(candReq?.path?.org_id === "o1" && gotCands.length === 101 && gotCands.some((e) => e.id === "employee-101"), true); st.draftErr = new AxiosError("404", undefined, undefined, undefined, { status: 404, statusText: "", headers: new AxiosHeaders(), config: { headers: new AxiosHeaders() }, data: {} }); states = []; si = 0; equal(txt(CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "x", onSearchChange: () => {} })).includes(i18n.t("collab.draftNotFound")), true); const bp = { goal_id: "g1", kind: "propose", status: "pending", base_revision: 1, created_at: "2026-12-01T00:00:00Z", proposed_by_user_id: "u2", my_pending_roles: ["manager_of_person"] }; const cmBase = { person_id: "p1", person_name: "Bob", allocation_percent: 40, start_date: "2026-12-01", end_date: "2026-12-05", role_in_work: "execution" }; st.patches = [{ ...bp, id: "p-el", allow_elastic: true, ops: [{ op: "upsert_commitment", commitment: { ...cmBase, work_id: "w1" } }, { op: "upsert_commitment", commitment: { ...cmBase, work_id: "w2", role_in_work: "co_design", start_date: "2026-12-08", end_date: "2026-12-12" } }] }, { ...bp, id: "p-reg", allow_elastic: false, ops: [{ op: "upsert_commitment", commitment: { person_id: "redacted", work_id: "w1", person_redacted: true } }] }, { ...bp, id: "combined", ops: [{ op: "add_work", work: { work_id: "new-a", title: "New API" } }, { op: "add_work", work: { work_id: "new-b", title: "New UI" } }, { op: "upsert_commitment", commitment: { ...cmBase, work_id: "new-a" } }, { op: "upsert_commitment", commitment: { ...cmBase, work_id: "new-b" } }] }, { ...bp, id: "mg", ops: [{ op: "merge_works", source_work_ids: ["w1", "w2"], merged_work: { work_id: "m1", title: "M" }, new_commitments: [{ ...cmBase, work_id: "m1", allocation_percent: 35, start_date: "2026-12-15", end_date: "2026-12-19" }], new_relations: [{ relation_type: "work_dependency", source_id: "m1", target_id: "w2" }] }] }]; st.focused = { ...bp, id: "pf", goal_id: "g2", allow_elastic: false, ops: [] }; st.cmts = [{ id: "cm", work_id: "w1", employee_name: "Sub", status: "active", can_complete: true, can_submit_feedback: false, has_feedback: false }, { id: "cs", work_id: "w2", employee_name: "Self", status: "active", can_complete: false, can_submit_feedback: false, has_feedback: false }]; const panelProps = { orgId: "o1", goalId: "g1", highlightPatchId: "pf", goalDetail: { works: [{ id: "w1", title: "API" }, { id: "w2", title: "UI" }], commitments: st.cmts }, formatError: () => null, onRefresh: async () => { ref++; } }; const renderPanel = () => { si = 0; effects.length = 0; const n = CollabApprovalPanel(panelProps); for (const fn of effects) fn(); return n; }; states = []; const pnl = renderPanel(); const rows = all(all(pnl, (e) => e.props?.["data-patch-id"] === "combined")[0], (e) => e.type === "li").map(txt).filter((s) => s.startsWith("邀请 Bob")); equal(rows.length === 2 && rows[0].includes("New API") && rows[1].includes("New UI") && !txt(pnl).includes("未命名工作项"), true); equal(Boolean(all(pnl, (e) => e.props?.["data-testid"] === "approval-structured-card-p-el")[0]) && txt(all(pnl, (e) => e.props?.["data-testid"] === "approval-structured-card-p-el")[0]).includes("参与人：Bob") && txt(all(pnl, (e) => e.props?.["data-testid"] === "approval-structured-card-p-el")[0]).includes("每周 2 天"), true); equal(["邀请 Bob 参与「API」（独立负责 · 投入 40% · 2026-12-01 至 2026-12-05）", "邀请 Bob 参与「UI」（联合共创 · 投入 40% · 2026-12-08 至 2026-12-12）", "邀请 Bob 参与「M」（独立负责 · 投入 35% · 2026-12-15 至 2026-12-19）", "API + UI", "M → UI", "跨部门成员已脱敏", i18n.t("collab.elasticBadge"), i18n.t("collab.elasticNotice")].every((s) => txt(pnl).includes(s)), true); const ap = all(pnl, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.approveBtn")); const cb = all(pnl, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.markCompleteBtn")); deepEqual([ap.length, cb.length, all(pnl, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.feedbackBtn")).length], [5, 1, 0]); await ap[1].props.onClick(); await ap[2].props.onClick(); await cb[0].props.onClick(); st.cmts[0] = { id: "cm", work_id: "w1", employee_name: "Sub", status: "done", can_complete: false, can_submit_feedback: true, has_feedback: false }; const pnlDone = renderPanel(); deepEqual([all(pnlDone, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.markCompleteBtn")).length, all(pnlDone, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.feedbackBtn")).length], [0, 1]); all(all(pnlDone, (e) => e.props?.["data-patch-id"] === "pf")[0], (e) => e.type === Button && txt(e).trim() === i18n.t("collab.rejectBtn"))[0].props.onClick(); renderPanel(); equal(all(renderPanel(), (e) => e.type === Button && txt(e).trim() === i18n.t("collab.confirmRejectBtn")).length, 1); st.focused = { ...st.focused, my_pending_roles: [] }; renderPanel(); equal(all(renderPanel(), (e) => e.type === Button && txt(e).trim() === i18n.t("collab.confirmRejectBtn")).length, 0); deepEqual([dec.map((c) => [c.path.patch_id, c.body.allow_elastic]), cmp.map((c) => c.path.commitment_id), ref], [[["p-el", true], ["p-reg", false]], ["cm"], 3]);
// Phase 4 D3: new_goal & linked patch_group draft cards and approval badges.
st.draftErr = null;
st.draft = { card_id: "c-ng", goal_id: null, goal_title: "Launch V2", new_goal: { title: "Launch V2", description: "Dynamic plan", target_start: "2026-12-01", target_end: "2026-12-20", priority: 2 }, title: "Draft NG", ops: [{ op: "add_work", work: { work_id: "nw1", title: "Core Build", window_start: "2026-12-01", window_end: "2026-12-10" } }], submittable: true, is_group: false, members: [] };
states = []; si = 0; const ngWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c-ng", onSearchChange: () => {} });
const ngTxt = txt(ngWb);
equal([i18n.t("collab.newGoalDraftBadge"), "2026-12-01", "2026-12-20", "Core Build"].every((s) => ngTxt.includes(s)), true);
st.draft = { card_id: "c-grp", goal_id: null, goal_title: "Goal A、Goal B", title: "Linked Group", ops: [], submittable: true, is_group: true, summary_lines: ["STALE_GRP"], members: [{ goal_id: "g1", goal_title: "Goal A", ops: [{ op: "add_work", work: { work_id: "w-a", title: "Urgent Task", window_start: "2026-12-02", window_end: "2026-12-08" } }], note: "" }, { goal_id: null, goal_title: "Goal B", new_goal: { title: "Goal B", target_start: "2026-12-10", target_end: "2026-12-30", priority: 0 }, ops: [{ op: "add_work", work: { work_id: "w-b", title: "Deferred Task", window_start: "2026-12-10", window_end: "2026-12-20" } }], note: "" }] };
si = 0; const grpWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c-grp", onSearchChange: (n) => nav.push(n) });
const grpTxt = txt(grpWb);
equal([i18n.t("collab.groupBadge", { count: 2 }), i18n.t("collab.groupAtomicNotice"), "Urgent Task", "Deferred Task"].every((s) => grpTxt.includes(s)) && !grpTxt.includes("STALE_GRP"), true);
C.CollabService.submitCollabDraftCard = async () => ({ data: { patch_group_id: "pg1", status: "pending", patches: [{ id: "gp1", goal_id: null }, { id: "gp2", goal_id: "g1" }] } });
await subBtn(grpWb).props.onClick();
deepEqual(nav.at(-1), { goal: "g1", tab: "approvals", patch: "gp1" });
st.patches = [{ ...bp, id: "p-grp", goal_id: "g1", patch_group_id: "pg1", group_members: [{ patch_id: "p-grp", goal_id: "g1", goal_title: "Goal A", status: "pending" }, { patch_id: "p-grp2", goal_id: "g2", goal_title: "Goal B", status: "committed" }], new_goal: { title: "Goal A", target_start: "2026-12-01", target_end: "2026-12-14" }, ops: [] }];
const grpPnlTxt = txt(renderPanel());
equal([i18n.t("collab.newGoalDraftBadge"), i18n.t("collab.groupBadge", { count: 2 }), "Goal A", "Goal B · 已生效"].every((s) => grpPnlTxt.includes(s)), true);
st.newGoalPatches = [{ ...bp, id: "ng-draft-1", goal_id: null, proposed_by_user_id: "u1", my_pending_roles: [], new_goal: { title: "Draft Only", target_start: "2026-12-01", target_end: "2026-12-14" }, ops: [] }];
st.focused = { ...bp, id: "ng-draft-1", goal_id: null, ops: [] };
si = 0; effects.length = 0; const ngPnl = CollabApprovalPanel({ ...panelProps, highlightPatchId: "ng-draft-1" });
equal(focusQuery.enabled, false);
equal(txt(ngPnl).includes(i18n.t("collab.focusedSection")), false);
equal(all(ngPnl, (e) => e.props?.["data-patch-id"] === "ng-draft-1").length, 1);
st.focused = { ...bp, id: "missing-p", goal_id: "g2", ops: [] };
si = 0; effects.length = 0; const missPnl = CollabApprovalPanel({ ...panelProps, highlightPatchId: "missing-p" });
equal(focusQuery.enabled, true);
equal(txt(missPnl).includes(i18n.t("collab.focusedSection")), true);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })

  test("NERE-2419: /collab permanent redirects, /plan/schedule params, SpacePanel plan groups, and assistant landing matrix", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `
      import { mock } from "bun:test"
      import { deepEqual, equal } from "node:assert/strict"
      import { renderToStaticMarkup as r } from "react-dom/server"
      const [R, router] = await Promise.all([import("react"), import("@tanstack/react-router")])
      const [{ Route: legacy }, { Route: project }, { validatePlanSearch, validateCollabSearch }, { resolveTab }] = await Promise.all([
        import("./src/routes/_layout/collab.tsx"),
        import("./src/routes/_layout/collab.project.$projectId.tsx"),
        import("./src/components/CommandCenter/contextRouting.ts"),
        import("./src/components/Collab/CollabWorkbench.tsx"),
      ])
      // 1-3 & 6: Real TanStack Router merge + beforeLoad + resolveRedirect (no pre-sanitization)
      const root = router.createRootRoute()
      const layout = router.createRoute({ getParentRoute: () => root, id: "_layout" })
      const c = legacy.update({ id: "/collab", path: "/collab", getParentRoute: () => layout })
      const p = project.update({ id: "/project/$projectId", path: "/project/$projectId", getParentRoute: () => c })
      const plan = router.createRoute({ getParentRoute: () => layout, path: "/plan", validateSearch: validatePlanSearch })
      const s = router.createRoute({ getParentRoute: () => plan, path: "/schedule", validateSearch: validateCollabSearch })
      const routeTree = root.addChildren([layout.addChildren([c.addChildren([p]), plan.addChildren([s])])])
      for (const [entry, expectedHref] of [
        ["/collab?tab=approvals&patch=p1&goal=g1", "/plan/schedule?goal=g1&tab=approvals&patch=p1"],
        ["/collab?draft=d1", "/plan/schedule?draft=d1"],
        ["/collab?audit=a1&quarter=2026+Q4", "/plan/schedule?audit=a1&quarter=2026+Q4"],
        ["/collab?tab=invalid&goal=&patch=", "/plan/schedule"],
        ["/collab/project/proj-1?tab=schedule&quarter=2026+Q4&q=foo&work=w1", "/plan/schedule?tab=schedule&work=w1&quarter=2026+Q4&q=foo&project=proj-1"],
        ["/collab/project/proj-1?tab=invalid&goal=&patch=", "/plan/schedule?project=proj-1"],
      ]) {
        const tr = router.createRouter({ routeTree, history: router.createMemoryHistory({ initialEntries: [entry] }) })
        const location = tr.state.location
        const m = tr.matchRoutes(location).at(-1)
        let href = null
        if (entry.startsWith("/collab/project/")) {
          equal(c.options.beforeLoad({ search: m.search, params: m.params, location }), undefined)
          try { p.options.beforeLoad({ search: m.search, params: m.params, location }) } catch (e) { href = tr.resolveRedirect(e).options.href }
        } else {
          try { c.options.beforeLoad({ search: m.search, params: m.params, location }) } catch (e) { href = tr.resolveRedirect(e).options.href }
        }
        equal(href, expectedHref)
      }
      equal(resolveTab("invalid"), "schedule")
      equal(resolveTab("invalid", "p1"), "approvals")

      let loc = { pathname: "/plan/schedule", search: {} }
      let orgState = { org: { id: "o1", name: "Org" }, roles: ["org_admin"], employeeId: "e1" }
      let setupState = { isPending: false, isError: false, data: { completed: true, all_milestones_completed: true } }
      let capState = { enabled: true }
      let assistantMode = "admin"
      mock.module("@tanstack/react-router", () => ({
        ...router,
        createFileRoute: () => (opts) => ({ options: opts, useSearch: () => loc.search, useParams: () => ({}) }),
        redirect: (opts) => ({ __redirect: opts }),
        Navigate: ({ to, search }) => R.createElement("div", { "data-redirect": to, "data-search": JSON.stringify(search ?? null) }),
        Link: ({ children, to, ...p }) => R.createElement("a", { href: to, ...p }, children),
        useLocation: (sel) => (sel?.select ? sel.select(loc) : loc),
        useNavigate: () => async () => {},
      }))
      mock.module("@/components/Capacity/shared", () => ({ useCapacityDisabled: () => false, useCapacitySettings: () => ({ isPending: false, isError: false, data: { enabled: true }, refetch: async () => ({}) }) }))
      mock.module("@/hooks/useOrg", () => ({ useOrg: () => orgState }))
      mock.module("@/hooks/useSetup", () => ({ useSetup: () => setupState }))
      mock.module("@/hooks/useInbox", () => ({ useInbox: () => ({ data: { unread_count: 1 } }) }))
      mock.module("@/hooks/usePendingApprovals", () => ({ usePendingApprovals: () => ({ capacity: { data: capState }, totalCount: 2 }) }))
      mock.module("@/hooks/useAssistantWorkspace", () => ({ useAssistantWorkspace: () => ({ searchMode: assistantMode, org: orgState.org, mode: assistantMode, storageKey: "k" }) }))
      mock.module("@/hooks/useCurrentConversation", () => ({ rememberConversation: () => {}, useCurrentConversation: () => undefined }))
      const i18n = (await import("./src/i18n/index.ts")).default
      await i18n.changeLanguage("zh-CN")
      mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }))
      const [planSchedR, indexR, { useWorkspaceNavigation }] = await Promise.all([
        import("./src/routes/_layout/plan.schedule.tsx?recheck=1"),
        import("./src/routes/_layout/index.tsx"),
        import("./src/components/Sidebar/SpacePanel.tsx"),
      ])
      loc = { pathname: "/plan/schedule", search: { tab: "invalid", goal: "", patch: "" } }
      const dirtyNode = planSchedR.Route.options.component()
      deepEqual([dirtyNode.props.activeTab, dirtyNode.props.selectedGoalId, dirtyNode.props.selectedPatchId], [undefined, undefined, undefined])
      deepEqual(planSchedR.Route.options.validateSearch({ project: "p1", goal: "g1", tab: "schedule", patch: "p", draft: "d", audit: "a", quarter: "2026 Q4", q: "x", work: "w1" }), {
        project: "p1", goal: "g1", tab: "schedule", patch: "p", draft: "d", audit: "a", quarter: "2026 Q4", q: "x", work: "w1",
      })
      // 4: Landing matrix on /
      loc = { pathname: "/", search: {} }
      const Home = indexR.Route.options.component
      orgState = { org: { id: "o1", name: "Org" }, roles: ["org_admin"], employeeId: "e1" }
      equal(r(Home()).includes('data-redirect="/assistant"') && r(Home()).includes('&quot;mode&quot;:&quot;admin&quot;'), true)
      orgState = { org: { id: "o1", name: "Org" }, roles: ["employee"], employeeId: "e1" }
      equal(r(Home()).includes('data-redirect="/assistant"'), true)
      orgState = { org: { id: "o1", name: "Org" }, roles: ["dept_manager"], employeeId: null }
      equal(r(Home()).includes('data-redirect="/employees"'), true)
      orgState = { org: { id: "o1", name: "Org" }, roles: [], employeeId: null }
      equal(r(Home()).includes(i18n.t("common.nav.noEmployeeOrAdmin")), true)
      // 4b & 5: SpacePanel groups, destinations, active highlight, and breadcrumb titles
      orgState = { org: { id: "o1", name: "Org" }, roles: ["org_admin"], employeeId: "e1" }
      loc = { pathname: "/plan/schedule", search: { project: "p1" } }
      let nav = useWorkspaceNavigation()
      equal(nav.space, "plan")
      equal(nav.active?.to, "/plan/schedule")
      equal(nav.pageTitle, "排期")
      deepEqual(nav.destinations.plan, { to: "/plan/schedule" })
      deepEqual(nav.groups.map((g) => [g.title, g.items.map((i) => i.to)]), [
        ["目标与排期", ["/plan/schedule", "/plan"]],
        ["负荷", ["/capacity", "/capacity"]],
      ])
      loc = { pathname: "/plan/goal/g1", search: {} }
      nav = useWorkspaceNavigation()
      deepEqual([nav.space, nav.active?.to, nav.pageTitle], ["plan", "/plan", "目标"])
      loc = { pathname: "/capacity", search: { tab: "team" } }
      nav = useWorkspaceNavigation()
      deepEqual([nav.space, nav.active?.search?.tab, nav.pageTitle], ["plan", "team", "团队负荷"])
      loc = { pathname: "/assistant", search: {} }
      nav = useWorkspaceNavigation()
      deepEqual([nav.space, nav.groups[0].items.map((i) => i.to)], ["collab", ["/assistant", "/inbox", "/reviews"]])
      equal(nav.destinations.collab.to, "/assistant")
      orgState = { org: { id: "o1", name: "Org" }, roles: ["dept_manager"], employeeId: null }
      equal(useWorkspaceNavigation().destinations.collab.to, "/inbox")
      orgState = { org: null, roles: ["dept_manager"], employeeId: null }
      equal(useWorkspaceNavigation().destinations.collab.to, "/reviews")
      await i18n.changeLanguage("en")
      loc = { pathname: "/plan/schedule", search: {} }
      equal(useWorkspaceNavigation().pageTitle, "Schedule")
    `
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
