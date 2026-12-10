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
equal(txt(find(tree, (e) => e.props?.role === "alert")).includes(i18n.t("collab.errExpired")) && states[0] === null && states[1] === "", true);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })

  test("ScheduleTab, WorkloadTab, and DependencyTab render redacted/open contracts, RT simulation, empty states, and per-tab workbench ownership", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test"; import { deepEqual, equal } from "node:assert/strict";
const [realReact, realRq] = await Promise.all([import("react"), import("@tanstack/react-query")]);
let states = [], si = 0;
mock.module("react", () => ({ ...realReact, useState: (init) => { const i = si++; if (!(i in states)) states[i] = typeof init === "function" ? init() : init; return [states[i], (v) => { states[i] = typeof v === "function" ? v(states[i]) : v }]; }, useId: () => "id" }));
const st = { sched: null, workload: null, globalWorkload: null, dep: null, sim: null, goals: [{ id: "g1", title: "Q4 Goal", status: "active", target_start: "2026-12-01", target_end: "2026-12-14" }] };
const detail = { id: "g1", title: "Q4 Goal", status: "active", target_start: "2026-12-01", target_end: "2026-12-14", works: [{ id: "w1", title: "Core API", work_kind: "execution", window_start: "2026-12-01", window_end: "2026-12-10", status: "open" }], commitments: [{ id: "cm1", work_id: "w1", person_redacted: true }], relations: [{ id: "r1", relation_kind: "work_dependency", dependency_kind: "finish_to_start" }] };
const wqCalls = [], gqCalls = [], dqCalls = [];
mock.module("@tanstack/react-query", () => ({ ...realRq, useQueryClient: () => ({ invalidateQueries: async () => {} }), useQuery: (o) => { const k = o.queryKey; if (k[4] === "schedule") return { isPending: false, isError: false, data: st.sched }; if (k[2] === "workload" && k[3] === "global") { gqCalls.push(o.queryFn); return { isPending: false, isError: false, data: st.globalWorkload ?? st.workload, elastic: k[4], ...st.globalQueryState }; } if (k[4] === "workload") { if (o.enabled !== false) wqCalls.push(o.queryFn); return { isPending: false, isError: false, data: st.workload, elastic: k[5], ...st.goalQueryState }; } if (k[4] === "dependency") { dqCalls.push(o.queryFn); return { isPending: Boolean(st.depPending), isError: Boolean(st.depErr), data: st.dep, refetch: () => {} }; } if (k[4] === "dependency-sim") { if (o.enabled) dqCalls.push(o.queryFn); return { isPending: false, isError: false, data: o.enabled ? st.sim : undefined }; } if (k[2] === "goals") return { isPending: false, isError: false, data: st.goals }; if (k[2] === "goal") return { isPending: false, isError: false, data: detail }; if (k[0] === "assignment-feedback-capabilities") return { isPending: false, isError: false, data: [{ key: "py", name: "Python" }, { key: "go", name: "Go" }] }; return { isPending: false, isError: false, data: [] }; }, useMutation: () => ({ isPending: false, error: null, reset: () => {}, mutate: () => {} }) }));
const clientMod = await import("./src/client/index.ts");
const getWorkloadParams = [], getDepParams = [];
clientMod.CollabService.readWorkloadOutput = async (opts) => { getWorkloadParams.push(opts.query); return { data: st.workload }; };
clientMod.CollabService.readDependencyOutput = async (opts) => { getDepParams.push(opts.query); return { data: opts.query?.delay_work_id ? st.sim : st.dep }; };
const i18n = (await import("./src/i18n/index.ts")).default;
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
const { ScheduleTab } = await import("./src/components/Collab/ScheduleTab.tsx");
const { WorkloadTab } = await import("./src/components/Collab/WorkloadTab.tsx");
const { DependencyTab } = await import("./src/components/Collab/DependencyTab.tsx");
const { CollabWorkbench } = await import("./src/components/Collab/CollabWorkbench.tsx");
const { CollabApprovalPanel } = await import("./src/components/Collab/CollabApprovalPanel.tsx");
const { Tabs, TabsContent } = await import("./src/components/ui/tabs.tsx");
const { Checkbox } = await import("./src/components/ui/checkbox.tsx");
const { Button } = await import("./src/components/ui/button.tsx");
const exp = (n) => (typeof n?.type === "function" && ["ScheduleTab", "WorkloadTab", "DependencyTab", "SectionCard"].includes(n.type.name) ? n.type(n.props) : null);
const walk = (n, fn) => { if (!n || typeof n !== "object") return; if (Array.isArray(n)) return n.forEach((c) => walk(c, fn)); fn(n); const x = exp(n); if (x) return walk(x, fn); walk(n.props?.children, fn); };
const find = (n, p) => { let h = null; walk(n, (e) => { if (!h && p(e)) h = e; }); return h; };
const txt = (n) => (n == null || typeof n === "boolean" ? "" : typeof n === "string" || typeof n === "number" ? String(n) : Array.isArray(n) ? n.map(txt).join(" ") : (exp(n) ? txt(exp(n)) : txt(n.props?.children)));
const panelTxt = (tree, val) => txt(find(tree, (e) => e.type === TabsContent && e.props?.value === val));

const redSched = { visibility_mode: "department_scoped", has_redacted_cross_department: true, total_person_weeks: null, total_allocated_percent_weeks: null, person_names: { "p-vis": "Alice", "p-co": "Bob" }, work_titles: { w1: "Core API" }, goals: [{ goal_id: "g1", target_start: "2026-12-01", target_end: "2026-12-14", milestone_start: "2026-12-01", milestone_end: "2026-12-10", projected_delivery_date: "2026-12-10", works: [{ work_id: "w1", goal_id: "g1", milestone_start: "2026-12-01", milestone_end: "2026-12-10", people: [{ person_id: "p-vis", role_in_work: "execution", segments: [{ commitment_id: "c1", start_date: "2026-12-01", end_date: "2026-12-05", allocation_percent: 50, weeks: ["2026-11-30"] }] }, { person_id: "p-co", role_in_work: "co_design", segments: [{ commitment_id: "c2", start_date: "2026-12-02", end_date: "2026-12-06", allocation_percent: 30, weeks: ["2026-11-30"] }] }, { person_id: "redacted", role_in_work: "mentor_review", segments: [] }] }] }] };
const openSched = { visibility_mode: "open", has_redacted_cross_department: false, total_person_weeks: 3, total_allocated_percent_weeks: 150, person_names: { "p-vis": "Alice" }, work_titles: { w1: "Core API" }, goals: [{ goal_id: "g1", target_start: "2026-12-01", target_end: "2026-12-14", milestone_start: "2026-12-01", milestone_end: "2026-12-14", projected_delivery_date: "2026-12-14", works: [{ work_id: "w1", goal_id: "g1", milestone_start: "2026-12-01", milestone_end: "2026-12-14", people: [{ person_id: "p-vis", role_in_work: "execution", segments: [{ commitment_id: "hold-p1", start_date: "2026-12-01", end_date: "2026-12-14", allocation_percent: 50, weeks: ["2026-11-30", "2026-12-07", "2026-12-14"] }] }] }] }] };

await i18n.changeLanguage("zh-CN");
st.sched = redSched;
const redTree = ScheduleTab({ orgId: "o1", goalId: "g1" });
const redStr = txt(redTree);
const redRaw = JSON.stringify(redTree);
equal(["2026-12-10", "Core API", "Alice", "Bob", "独立负责", "联合共创", "指导 Review", "总计：跨部门详情已脱敏", "跨部门成员（已脱敏）", "跨部门协作者阶段（明细已隐藏）"].every((x) => redStr.includes(x)), true);
equal(["p-vis", "p-co", "w1", "redacted", "null", "NaN"].some((x) => redStr.includes(x)) || ["p-hidden", "HiddenPerson", "NaN"].some((x) => redRaw.includes(x)), false);

st.sched = openSched;
const openZh = txt(ScheduleTab({ orgId: "o1", goalId: "g1" }));
equal(["含待确认预占", "排期跨度：3 人周", "1.5 等效人周（150 百分点·周）"].every((x) => openZh.includes(x)) && !openZh.includes("已确认投入"), true);
await i18n.changeLanguage("en");
const openEn = txt(ScheduleTab({ orgId: "o1", goalId: "g1" }));
equal(["pending holds", "Scheduled span: 3 person-week(s)", "1.5 FTE-week(s) (150 %-weeks)"].every((x) => openEn.includes(x)) && !openEn.includes("Committed"), true);

for (const loc of ["zh-CN", "en"]) {
  await i18n.changeLanguage(loc);
  st.sched = { visibility_mode: "open", has_redacted_cross_department: false, total_person_weeks: 0, total_allocated_percent_weeks: 0, goals: [{ goal_id: "g1", target_start: "2026-12-01", target_end: "2026-12-07", milestone_start: "2026-12-01", milestone_end: "2026-12-07", projected_delivery_date: "2026-12-07", works: [] }] };
  equal(txt(ScheduleTab({ orgId: "o1", goalId: "g1" })).includes(i18n.t("collab.emptyWorks")), true);
  st.sched = { visibility_mode: "department_scoped", has_redacted_cross_department: true, total_person_weeks: null, total_allocated_percent_weeks: null, work_titles: { w1: "W" }, goals: [{ goal_id: "g1", target_start: "2026-12-01", target_end: "2026-12-07", milestone_start: "2026-12-01", milestone_end: "2026-12-07", projected_delivery_date: "2026-12-07", works: [{ work_id: "w1", goal_id: "g1", milestone_start: "2026-12-01", milestone_end: "2026-12-07", people: [] }] }] };
  const et = txt(ScheduleTab({ orgId: "o1", goalId: "g1" }));
  equal([i18n.t("collab.s.noPeople"), i18n.t("collab.s.redactedTotals")].every((x) => et.includes(x)), true);
}

const redWork = { visibility_mode: "department_scoped", has_redacted_cross_department: true, total_committed_work_percent_weeks: null, total_platform_load_percent_weeks: null, person_names: { "p-vis": "Alice" }, person_summaries: [{ person_id: "p-vis", active: true, free_windows: [], weeks: [{ person_id: "p-vis", week_start: "2026-11-30", regular_used_percent: 70, elastic_used_percent: 15, total_load_percent: 85, regular_cap_percent: 70, elastic_cap_percent: 100, free_regular_percent: 0, is_overloaded: true, is_insufficient_data: true, used_forecast: true, committed_work_percent: 50, work_loads: [["w1", 50]] }] }, { person_id: "p-unmapped", active: true, free_windows: [], weeks: [{ person_id: "p-unmapped", week_start: "2026-11-30", regular_used_percent: 70, elastic_used_percent: 0, total_load_percent: 80, regular_cap_percent: 70, elastic_cap_percent: 100, free_regular_percent: 0, is_overloaded: true, is_insufficient_data: false, used_forecast: false, committed_work_percent: 40, work_loads: [] }] }], capability_bottlenecks: [{ capability_key: "py", nominal_demand_percent_weeks: 100, demand_percent_weeks: null, available_regular_percent_weeks: null, shortage_percent_weeks: null, is_bottleneck: null, withheld: true }], idle_capabilities: [{ capability_key: "py", withheld: true, has_idle_capacity: null, total_free_regular_percent_weeks: null }], visible_idle_people: [] };
const openWork = { visibility_mode: "open", has_redacted_cross_department: false, total_committed_work_percent_weeks: 120, total_platform_load_percent_weeks: 200, person_names: { "p-vis": "Alice", "p-idle": "Bob" }, person_summaries: [{ person_id: "p-vis", active: true, free_windows: [["2026-12-07", 20]], weeks: [{ person_id: "p-vis", week_start: "2026-11-30", regular_used_percent: 50, elastic_used_percent: 0, total_load_percent: 50, regular_cap_percent: 70, elastic_cap_percent: 100, free_regular_percent: 20, is_overloaded: false, is_insufficient_data: false, used_forecast: false, committed_work_percent: 50, work_loads: [] }] }], capability_bottlenecks: [{ capability_key: "py", nominal_demand_percent_weeks: 100, demand_percent_weeks: 100, available_regular_percent_weeks: 70, shortage_percent_weeks: 30, is_bottleneck: true, withheld: false }, { capability_key: "go", nominal_demand_percent_weeks: 40, demand_percent_weeks: 40, available_regular_percent_weeks: 70, shortage_percent_weeks: 0, is_bottleneck: false, withheld: false }], idle_capabilities: [{ capability_key: "go", withheld: false, has_idle_capacity: true, total_free_regular_percent_weeks: 50 }], visible_idle_people: [{ person_id: "p-idle", capability_keys: ["go", "py"], capability_statuses: [["py", "confirmed"], ["go", "tentative"]], free_windows: [["2026-12-07", 50]], total_free_regular_percent_weeks: 50 }] };

await i18n.changeLanguage("zh-CN");
st.workload = redWork; st.globalWorkload = null; states = []; si = 0; wqCalls.length = 0; gqCalls.length = 0;
const redWTree = WorkloadTab({ orgId: "o1", goalId: "g1" });
await wqCalls.at(-1)();
await gqCalls.at(-1)();
const redWStr = txt(redWTree);
const redWRaw = JSON.stringify(redWTree);
equal(["常规 70% / 70%", "弹性 15% / 30%", "弹性 0% / 30%", "总计 85%", "超载", "待确认", "预测基线", "部分跨部门汇总已按策略隐藏", "已按范围隐藏", "详情已按可见范围/匿名策略隐藏", "名义需求 100 百分点·周", "Python：已按范围隐藏", "Alice", "跨部门成员（已脱敏）", i18n.t("collab.w.noIdle"), i18n.t("collab.w.globalScopeTag")].every((x) => redWStr.includes(x)), true);
equal(["供给不足", "缺口 0 百分点·周", "p-vis", "p-unmapped", "w1", "null", "NaN"].some((x) => redWStr.includes(x)) || ["HiddenPerson", "NaN"].some((x) => redWRaw.includes(x)), false);
find(redWTree, (e) => e.type === Checkbox).props.onCheckedChange(true);
equal(states[0], true);
await i18n.changeLanguage("en");
si = 0;
const redWEn = txt(WorkloadTab({ orgId: "o1", goalId: "g1" }));
await wqCalls.at(-1)();
await gqCalls.at(-1)();
deepEqual(getWorkloadParams.map((p) => [p.goal_ids ?? null, p.allow_elastic]), [[["g1"], false], [null, false], [["g1"], true], [null, true]]);
equal(["Regular 70% / 70%", "Elastic 15% / 30%", "Overloaded", "Unconfirmed", "Forecast baseline", "Withheld", "Details withheld by visibility or anonymity policy", "nominal demand 100 %-weeks", "Python: withheld", i18n.t("collab.w.globalScopeTag")].every((x) => redWEn.includes(x)) && !redWEn.includes("Shortage 0 %-weeks") && !redWEn.includes("supply is below"), true);

st.workload = openWork; states = []; si = 0;
const openWEn = txt(WorkloadTab({ orgId: "o1", goalId: "g1" }));
equal(["Goal commitment: 120 %-weeks", "Platform load: 200 %-weeks", "Bottleneck", "Sufficient", "Demand 100 %-weeks · Available 70 %-weeks · Shortage 30 %-weeks", "Go: 50 %-weeks free", "Bob", "2026-12-07: 50%", "Python · Confirmed", "Go · Tentative"].every((x) => openWEn.includes(x)), true);
await i18n.changeLanguage("zh-CN");
const openWZh = txt(WorkloadTab({ orgId: "o1", goalId: "g1" }));
equal(["当前目标投入：120 百分点·周", "平台总负荷：200 百分点·周", "存在缺口", "产能充足", "需求 100 百分点·周 · 可用 70 百分点·周 · 缺口 30 百分点·周", "Go：可用 50 百分点·周", "Bob", "Python · 已确认", "Go · 暂定"].every((x) => openWZh.includes(x)), true);

// CB6 C1: goal-scoped shows 40% demand / 0% shortage, while global bottleneck query omits goal_ids and exposes 80% vs 70% = 10% shortage.
getWorkloadParams.length = 0; wqCalls.length = 0; gqCalls.length = 0;
st.workload = { ...openWork, total_committed_work_percent_weeks: 40, total_platform_load_percent_weeks: 80, capability_bottlenecks: [{ capability_key: "py", nominal_demand_percent_weeks: 40, demand_percent_weeks: 40, available_regular_percent_weeks: 70, shortage_percent_weeks: 0, is_bottleneck: false, withheld: false }] };
st.globalWorkload = { ...openWork, total_committed_work_percent_weeks: 80, total_platform_load_percent_weeks: 80, capability_bottlenecks: [{ capability_key: "py", nominal_demand_percent_weeks: 80, demand_percent_weeks: 80, available_regular_percent_weeks: 70, shortage_percent_weeks: 10, is_bottleneck: true, withheld: false }] };
states = [false, "goal"]; si = 0;
const cb6GoalTree = WorkloadTab({ orgId: "o1", goalId: "g1" });
await wqCalls.at(-1)();
await gqCalls.at(-1)();
const cb6GoalTxt = txt(cb6GoalTree);
equal(["当前目标投入：40 百分点·周", "存在缺口", "需求 80 百分点·周 · 可用 70 百分点·周 · 缺口 10 百分点·周"].every((x) => cb6GoalTxt.includes(x)) && !cb6GoalTxt.includes("缺口 0 百分点·周"), true);
deepEqual(getWorkloadParams, [{ goal_ids: ["g1"], allow_elastic: false }, { allow_elastic: false }]);
find(cb6GoalTree, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.w.scopeGlobal")).props.onClick();
equal(states[1], "global");
si = 0; wqCalls.length = 0; gqCalls.length = 0; getWorkloadParams.length = 0;
const cb6GlobalTree = WorkloadTab({ orgId: "o1", goalId: "g1" });
await gqCalls.at(-1)();
equal(wqCalls.length, 0);
deepEqual(getWorkloadParams, [{ allow_elastic: false }]);
equal(txt(cb6GlobalTree).includes("全局协作投入：80 百分点·周"), true);
const success = { isPending: false, isError: false };
const failed = { isPending: false, isError: true, data: undefined };
const pending = { isPending: true, isError: false, data: undefined };
let goalRefetch = 0, globalRefetch = 0;
for (const [goalState, globalState] of [[failed, success], [success, failed], [pending, success]]) {
  st.goalQueryState = { ...goalState, refetch: async () => { goalRefetch++; } };
  st.globalQueryState = { ...globalState, refetch: async () => { globalRefetch++; } };
  states = [false, "goal"]; si = 0;
  const tree = WorkloadTab({ orgId: "o1", goalId: "g1" });
  const btn = find(tree, (e) => e.type === Button &&
    txt(e).trim() === i18n.t("collab.w.scopeGlobal"));
  equal(Boolean(btn), true);
  const errEl = find(tree, (e) => typeof e.type === "function" && e.type.name === "ProfileError");
  if (errEl) errEl.props.retry();
  if (globalState === success) {
    equal(txt(tree).includes("需求 80 百分点·周 · 可用 70 百分点·周 · 缺口 10 百分点·周"), true);
    btn.props.onClick(); si = 0;
    equal(txt(WorkloadTab({ orgId: "o1", goalId: "g1" }))
      .includes("全局协作投入：80 百分点·周"), true);
  } else {
    equal(txt(tree).includes("当前目标投入：40 百分点·周"), true);
  }
}
deepEqual([goalRefetch, globalRefetch], [1, 1]);
delete st.goalQueryState;
delete st.globalQueryState;
st.globalWorkload = null;

await i18n.changeLanguage("en");
states = []; si = 0;
st.workload = {
  ...openWork,
  total_platform_load_percent_weeks: 100,
  total_committed_work_percent_weeks: 100,
  visible_idle_people: [{
    ...openWork.visible_idle_people[0],
    free_windows: ["2026-12-07","2026-12-14","2026-12-21","2026-12-28"].map((w) => [w, 20]),
    total_free_regular_percent_weeks: 80,
  }],
};
const multi = txt(WorkloadTab({ orgId: "o1", goalId: "g1" }));
equal(multi.includes("Platform load: 100 %-weeks"), true);
equal(multi.includes("Goal commitment: 100 %-weeks"), true);
equal(multi.includes("80 %-weeks total free"), true);
equal(multi.includes("2026-12-28: 20%"), true);
await i18n.changeLanguage("zh-CN");
const multiZh = txt(WorkloadTab({ orgId: "o1", goalId: "g1" }));
equal(["平台总负荷：100 百分点·周", "当前目标投入：100 百分点·周", "合计可用 80 百分点·周", "2026-12-28: 20%"].every((x) => multiZh.includes(x)), true);

for (const loc of ["zh-CN", "en"]) {
  await i18n.changeLanguage(loc);
  st.workload = { visibility_mode: "open", has_redacted_cross_department: false, total_committed_work_percent_weeks: 0, total_platform_load_percent_weeks: 0, person_summaries: [], capability_bottlenecks: [], idle_capabilities: [], visible_idle_people: [] };
  si = 0; const emptyW = txt(WorkloadTab({ orgId: "o1", goalId: "g1" }));
  equal([i18n.t("collab.w.noPeople"), i18n.t("collab.w.noBottlenecks"), i18n.t("collab.w.noIdle")].every((x) => emptyW.includes(x)), true);
}

await i18n.changeLanguage("zh-CN");
const redDep = { visibility_mode: "department_scoped", has_redacted_cross_department: true, has_cycle: true, person_names: { "p-vis": "Alice" }, work_titles: { w1: "Core API", w2: "Web UI" }, work_dependencies: [{ relation_id: "r1", relation_type: "work_dependency", source_id: "w1", target_id: "w2", kind: "finish_to_start" }], person_collaborations: [{ relation_id: "r2", relation_type: "person_collaboration", source_id: "p-vis", target_id: "redacted", kind: "co_create", work_id: "w1" }], resource_conflicts: [{ work_a: "w1", work_b: "w2", person_id: "redacted", week_start: "2026-11-30", combined_load_percent: null, cap_percent: null, overloaded: true }], logic_critical_path: ["w1", "w2"], logic_critical_path_days: 10, resource_constrained_critical_path: ["w1", "w2"], resource_constrained_critical_path_days: 12 };
const simDiff = { ...redDep, diff_impact: { work_impacts: [{ work_id: "w2", goal_id: "g1", direct_delay_days: 0, cascade_delay_days: 4, after_effective_end: "2026-12-18", blocked_by_work_ids: ["w1"] }], goal_impacts: [{ goal_id: "g1", before_delivery_date: "2026-12-14", after_effective_delivery_date: "2026-12-18", delay_days: 4 }], max_cascade_delay_days: 4, new_logic_blocking_chains: [["w1", "w2"]], new_resource_conflict_chains: [{ person_id: "redacted", week_start: "2026-12-07", work_ids: ["w1", "w2"], combined_load_percent: null, cap_percent: null, overloaded: true }], new_overloaded_weeks: [["redacted", "2026-12-07"]], inactive_assigned_works: [], inverted_dependencies: [], new_dependency_cycles: [["w1", "w2"]], new_insufficient_data_weeks: [["redacted", "2026-12-14"]] } };
st.dep = redDep; st.sim = simDiff; states = ["w1", "4", null]; si = 0; dqCalls.length = 0;
let depTree = DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail });
await dqCalls.at(-1)();
const depStr = txt(depTree);
const depRaw = JSON.stringify(depTree);
equal(["Core API → Web UI", "Alice → 跨部门成员（已脱敏）", "跨部门负荷已脱敏", "共 10 天", "共 12 天", i18n.t("collab.d.cycle"), "部分跨部门协作者详情已按企业可见范围规则自动隐藏"].every((x) => depStr.includes(x)), true);
equal(["p-vis", "w1", "w2", "redacted", "null", "NaN"].some((x) => depStr.includes(x)) || ["HiddenPerson", "NaN"].some((x) => depRaw.includes(x)), false);
find(depTree, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
deepEqual(states[2], { workId: "w1", days: 4 });
si = 0; depTree = DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail });
await dqCalls.at(-1)();
const simStr = txt(depTree);
equal(["最大级联延期：4 天", "2026-12-14 → 2026-12-18（延期 4 天）", "Web UI：总顺延 4 天", "受阻于：Core API", "新增资源冲突（跨部门成员（已脱敏） · 2026-12-07）：Core API × Web UI", "新增超载风险：跨部门成员（已脱敏） · 2026-12-07", "新增依赖循环：Core API → Web UI", "新增逻辑阻塞链：Core API → Web UI", "待确认数据周次：跨部门成员（已脱敏） · 2026-12-14"].every((x) => simStr.includes(x)), true);
equal(["p-vis", "w1", "w2", "redacted", "null%", "NaN"].some((x) => simStr.includes(x)), false);
find(depTree, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.d.simClear")).props.onClick();
equal(states[2], null);
si = 0;
const clearedStr = txt(DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail }));
equal(clearedStr.includes("最大级联延期") || clearedStr.includes("总顺延"), false);

st.dep = redDep;
st.sim = { ...simDiff, diff_impact: { ...simDiff.diff_impact, max_cascade_delay_days: 7, work_impacts: [{ work_id: "w1", goal_id: "g1", direct_delay_days: 4, cascade_delay_days: 4, after_effective_end: "2026-12-18", blocked_by_work_ids: [] }, { work_id: "w2", goal_id: "g1", direct_delay_days: 0, cascade_delay_days: 7, after_effective_end: "2026-12-21", blocked_by_work_ids: ["w1"] }] } };
await i18n.changeLanguage("zh-CN");
states = ["w1", "4", { workId: "w1", days: 4 }]; si = 0;
const impactText = txt(DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail }));
equal(impactText.includes("Web UI：总顺延 7 天"), true);
equal(impactText.includes("Core API：总顺延 4 天（其中直接延期 4 天）"), true);
equal(impactText.indexOf("Web UI：总顺延") < impactText.indexOf("Core API：总顺延"), true);
await i18n.changeLanguage("en");
si = 0;
const impactEn = txt(DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail }));
equal(impactEn.includes("Web UI: total delay +7d") && impactEn.includes("Core API: total delay +4d (incl. +4d direct)"), true);
equal(impactEn.indexOf("Web UI: total delay") < impactEn.indexOf("Core API: total delay"), true);

await i18n.changeLanguage("zh-CN");
st.dep = redDep;
states = ["w1", "", null]; si = 0;
const emptyInputTree = DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail });
equal(find(emptyInputTree, (e) => e.props?.type === "number").props.required, true);
find(emptyInputTree, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
equal(states[2], null);
for (const bad of ["0", "-2", "181", "1.5"]) {
  states = ["w1", bad, null]; si = 0;
  find(DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail }), (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
  equal(states[2], null);
}
states = ["w1", "180", null]; si = 0;
find(DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail }), (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
deepEqual(states[2], { workId: "w1", days: 180 });
deepEqual(getDepParams, [{ goal_ids: ["g1"] }, { goal_ids: ["g1"], delay_work_id: "w1", delay_days: 4 }]);

// NERE-2017: DependencyTab scope toggle (goal <-> global) and redacted cross-goal conflict rendering
getDepParams.length = 0; dqCalls.length = 0;
st.dep = {
  ...redDep,
  resource_conflicts: [
    { work_a: "w1", work_b: "redacted", person_id: "p-vis", week_start: "2026-11-30", combined_load_percent: 120, cap_percent: 70, overloaded: true },
  ],
};
states = ["w1", "3", null, "goal"]; si = 0;
const depGoalTree = DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail });
await dqCalls.at(-1)();
const depGoalStr = txt(depGoalTree);
equal([i18n.t("collab.d.scopeGoalTag"), i18n.t("collab.redactedWork"), i18n.t("collab.d.crossGoalTag")].every((x) => depGoalStr.includes(x)), true);
find(depGoalTree, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.d.scopeGlobal")).props.onClick();
equal(states[3], "global");
si = 0; dqCalls.length = 0;
const depGlobalTree = DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail });
await dqCalls.at(-1)();
equal(txt(depGlobalTree).includes(i18n.t("collab.d.scopeGlobalTag")), true);
deepEqual(getDepParams, [{ goal_ids: ["g1"] }, {}]);
await i18n.changeLanguage("en");
si = 0;
const depGlobalEn = txt(DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail }));
equal([i18n.t("collab.d.scopeGlobalTag"), i18n.t("collab.redactedWork"), i18n.t("collab.d.crossGoalTag")].every((x) => depGlobalEn.includes(x)), true);

// NERE-2017 B2+B3: scope switch clears active simulation & crossGoalTag distinguishes internal parallel-goal vs cross-goal/redacted conflicts
states = ["w2", "3", { workId: "w2", days: 3 }, "global"];
si = 0;
const b2Tree = DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail });
find(b2Tree, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.d.scopeGoal")).props.onClick();
deepEqual([states[0], states[2], states[3]], ["", null, "goal"]);
si = 0; dqCalls.length = 0; getDepParams.length = 0;
DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail });
for (const query of dqCalls) await query();
deepEqual(getDepParams, [{ goal_ids: ["g1"] }]);

for (const [wa, wb, wantCross] of [["w2", "w3", false], ["w2", "w4", true], ["w1", "redacted", true], ["redacted", "redacted", false]]) {
  st.dep = { ...redDep, work_titles: { w1: "Core", w2: "G2-A", w3: "G2-B", w4: "G3-A" }, work_goal_ids: { w1: "g1", w2: "g2", w3: "g2", w4: "g3" }, resource_conflicts: [{ work_a: wa, work_b: wb, person_id: "p-vis", week_start: "2026-11-30", combined_load_percent: 120, cap_percent: 100, overloaded: true }] };
  states = ["w1", "3", null, "global"]; si = 0;
  equal(txt(DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail })).includes(i18n.t("collab.d.crossGoalTag")), wantCross);
}

st.dep = { visibility_mode: "open", has_redacted_cross_department: false, has_cycle: false, person_names: { "p-vis": "Alice", "p-bob": "Bob" }, work_titles: { w1: "Core API", w2: "Web UI" }, work_dependencies: [], person_collaborations: [], resource_conflicts: [{ work_a: "w1", work_b: "w2", person_id: "p-bob", week_start: "2026-11-30", combined_load_percent: 120, cap_percent: 100, overloaded: true }], logic_critical_path: ["w1", "w2"], logic_critical_path_days: 10, resource_constrained_critical_path: ["w1", "w2"], resource_constrained_critical_path_days: 12 };
st.sim = { ...st.dep, diff_impact: { work_impacts: [], goal_impacts: [], max_cascade_delay_days: 0, new_logic_blocking_chains: [], new_resource_conflict_chains: [], new_overloaded_weeks: [], inactive_assigned_works: [], inverted_dependencies: [], new_dependency_cycles: [], new_insufficient_data_weeks: [] } };
for (const [loc, loadTxt] of [["zh-CN", "120% / 上限 100%"], ["en", "120% / cap 100%"]]) {
  await i18n.changeLanguage(loc);
  states = ["w1", "2", { workId: "w1", days: 2 }]; si = 0;
  const openDep = txt(DependencyTab({ orgId: "o1", goalId: "g1", goalDetail: detail }));
  equal([loadTxt, "Bob", i18n.t("collab.d.simOk")].every((x) => openDep.includes(x)), true);
}
for (const loc of ["zh-CN", "en"]) {
  await i18n.changeLanguage(loc);
  st.dep = { visibility_mode: "open", has_redacted_cross_department: false, has_cycle: true, work_titles: {}, work_dependencies: [], person_collaborations: [], resource_conflicts: [], logic_critical_path: [], logic_critical_path_days: 0, resource_constrained_critical_path: [], resource_constrained_critical_path_days: 0 };
  states = ["", "3", null]; si = 0;
  const emptyDep = txt(DependencyTab({ orgId: "o1", goalId: "g1" }));
  equal([i18n.t("collab.d.cycle"), i18n.t("collab.d.noPath"), i18n.t("collab.emptyRelations"), i18n.t("collab.d.noConflicts"), i18n.t("collab.d.simEmpty")].every((x) => emptyDep.includes(x)), true);
  equal(emptyDep.includes("collab."), false);
}

await i18n.changeLanguage("zh-CN");
st.sched = redSched;
st.workload = redWork;
st.dep = redDep;
const calls = [];
for (const active of ["schedule", "workload", "dependency", "approvals"]) {
  si = 0;
  const wb = CollabWorkbench({ orgId: "o1", activeTab: active, selectedPatchId: "p1", onSearchChange: (n) => calls.push(n) });
  const tabsEl = find(wb, (e) => e.type === Tabs);
  equal(tabsEl?.props?.value, active);
  tabsEl.props.onValueChange(active);
  equal(Boolean(find(find(wb, (e) => e.type === TabsContent && e.props?.value === "schedule"), (e) => e.type === ScheduleTab)), true);
  equal(Boolean(find(find(wb, (e) => e.type === TabsContent && e.props?.value === "workload"), (e) => e.type === WorkloadTab)), true);
  equal(Boolean(find(find(wb, (e) => e.type === TabsContent && e.props?.value === "dependency"), (e) => e.type === DependencyTab)), true);
  equal(panelTxt(wb, "schedule").includes("Core API") && !panelTxt(wb, "schedule").includes(i18n.t("collab.workloadHint")), true);
  equal(panelTxt(wb, "workload").includes(i18n.t("collab.workloadHint")) && panelTxt(wb, "workload").includes("Alice") && !panelTxt(wb, "workload").includes(i18n.t("collab.dependencyHint")), true);
  equal(panelTxt(wb, "dependency").includes(i18n.t("collab.dependencyHint")) && panelTxt(wb, "dependency").includes("Core API → Web UI") && !panelTxt(wb, "dependency").includes(i18n.t("collab.workloadHint")), true);
  equal(Boolean(find(find(wb, (e) => e.type === TabsContent && e.props?.value === "approvals"), (e) => e.type === CollabApprovalPanel)), true);
}
deepEqual(calls, [{ goal: undefined, tab: "schedule", patch: undefined }, { goal: undefined, tab: "workload", patch: undefined }, { goal: undefined, tab: "dependency", patch: undefined }, { goal: undefined, tab: "approvals", patch: "p1" }]);
st.goals = []; si = 0; states = [];
const emptyWb = CollabWorkbench({ orgId: "o1", onSearchChange: () => {} });
equal(panelTxt(emptyWb, "schedule").includes(i18n.t("collab.selectGoalPrompt")), true);
equal(panelTxt(emptyWb, "workload").includes(i18n.t("collab.selectGoalPrompt")), false);
equal(panelTxt(emptyWb, "workload").includes(i18n.t("collab.w.globalScopeTag")), true);
equal(panelTxt(emptyWb, "dependency").includes(i18n.t("collab.selectGoalPrompt")), true);
equal(find(find(emptyWb, (e) => e.type === TabsContent && e.props?.value === "schedule"), (e) => e.type === ScheduleTab), null);
const emptyWComp = find(find(emptyWb, (e) => e.type === TabsContent && e.props?.value === "workload"), (e) => e.type === WorkloadTab);
equal(Boolean(emptyWComp) && emptyWComp.props.goalId === undefined, true);
equal(find(find(emptyWb, (e) => e.type === TabsContent && e.props?.value === "dependency"), (e) => e.type === DependencyTab), null);
st.depPending = true; si = 0; states = [];
const pendTree = ScheduleTab({ orgId: "o1", goalId: "g1", goalDetail: detail });
equal(Boolean(find(pendTree, (e) => e.type?.name === "ProfileLoading")) && !find(pendTree, (e) => e.type?.name === "DailyGantt"), true);
st.depPending = false; st.depErr = true; si = 0; states = [];
const errTree = ScheduleTab({ orgId: "o1", goalId: "g1", goalDetail: detail });
equal(Boolean(find(errTree, (e) => e.type?.name === "ProfileError")) && !find(errTree, (e) => e.type?.name === "DailyGantt"), true);
st.depErr = false; st.dep = { ...redDep, logic_critical_path: ["w1"] }; si = 0; states = [];
const okTree = ScheduleTab({ orgId: "o1", goalId: "g1", goalDetail: detail });
const dg = find(okTree, (e) => e.type?.name === "DailyGantt");
si = 0; states = []; const dgNode = dg.type(dg.props);
equal(Boolean(find(dgNode, (e) => e.props?.["data-testid"] === "gantt-critline-work:w1" && String(e.props?.className).includes("bottom-[3px]"))), true);
st.goals = [{ id: "p1", title: "Alpha", status: "active", target_start: "2026-12-01", target_end: "2026-12-14", plan_goal_id: "g1" }, { id: "p2", title: "Beta", status: "active", target_start: "2026-12-01", target_end: "2026-12-14" }];
const navLog = []; si = 0; states = [];
const nfWb = CollabWorkbench({ orgId: "o1", focusedProjectId: "p1", searchQuery: "Beta", onSearchChange: () => {}, onNavigateCommandCenter: (t) => navLog.push(t) });
equal(txt(nfWb).includes(i18n.t("collab.commandCenter.projectNotFoundOrFiltered")) && !panelTxt(nfWb, "schedule").includes("Beta"), true);
si = 0; states = [];
const legWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "p1", selectedPatchId: "patch-9", draftCardId: "draft-2", onSearchChange: () => {}, onNavigateCommandCenter: (t) => navLog.push(t) });
find(legWb, (e) => e.type?.name === "CommandCenterTopbar").props.onClearContext();
si = 0; states = [];
const clrWb = CollabWorkbench({ orgId: "o1", focusedProjectId: "p1", onSearchChange: () => {}, onNavigateCommandCenter: (t) => navLog.push(t) });
find(clrWb, (e) => e.type === Button && txt(e).includes(i18n.t("collab.commandCenter.backToPlan"))).props.onClick();
deepEqual([navLog[0]?.to, navLog[0]?.search, navLog[1]?.to], ["/plan/schedule", undefined, "/plan/goal/$goalId"]);
si = 0; states = [];
const projWb = CollabWorkbench({ orgId: "o1", focusedProjectId: "p1", quarter: "2026 Q4", activeTab: "approvals", onSearchChange: (n) => navLog.push(n) });
find(projWb, (e) => e.type === Tabs).props.onValueChange("schedule");
deepEqual([navLog[2]?.project, navLog[2]?.tab, navLog[2]?.quarter], ["p1", "schedule", "2026 Q4"]);
const tabNav = [];
si = 0; states = [];
const filteredLegacy = CollabWorkbench({
  orgId: "o1",
  selectedGoalId: "p1",
  activeTab: "schedule",
  searchQuery: "Beta",
  onSearchChange: (next) => tabNav.push(next),
});
find(filteredLegacy, (e) => e.type === Tabs).props.onValueChange("workload");
deepEqual([tabNav[0]?.goal, tabNav[0]?.tab, tabNav[0]?.q], ["p1", "workload", "Beta"]);
const overviewNav = [];
si = 0; states = [];
const overviewWb = CollabWorkbench({ orgId: "o1", activeTab: "schedule", onSearchChange: (next) => overviewNav.push(next) });
find(overviewWb, (e) => e.type === Tabs).props.onValueChange("workload");
deepEqual([overviewNav[0]?.goal, overviewNav[0]?.tab], [undefined, "workload"]);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })

  test("CB1/CB4/CB7/CB8 + R2-B1: draft card server preview/submit gating, redacted non-withheld submit, withheld/unsubmittable block, paginated invite, cross-goal reject, same-patch work titles, redaction, and completion lifecycle", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test"; import { deepEqual, equal } from "node:assert/strict"; import { AxiosError, AxiosHeaders } from "axios"; const [R, RQ] = await Promise.all([import("react"), import("@tanstack/react-query")]); let states = [], si = 0, ref = 0, empQuery = null, dqQuery = null, pqQuery = null, focusQuery = null; const effects = [], dec = [], cmp = [], prop = [], nav = [], pvCalls = []; mock.module("react", () => ({ ...R, useState: (i) => { const x = si++; if (!(x in states)) states[x] = typeof i === "function" ? i() : i; return [states[x], (v) => { states[x] = typeof v === "function" ? v(states[x]) : v }]; }, useEffect: (fn) => effects.push(fn), useId: () => "id" })); const st = { draft: { card_id: "c1", goal_id: "g1", goal_title: "Q4", title: "Draft", ops: [{ op: "upsert_commitment", commitment: { commitment_id: "cm9", person_id: "p1", person_name: "Bob", work_id: "w1", allocation_percent: 80, start_date: "2026-12-01", end_date: "2026-12-05", role_in_work: "execution" } }], note: "Hi", allow_elastic: true, submittable: true, summary_lines: ["STALE_SECRET"] }, draftErr: null, pvState: { isPending: false, isError: false, error: null }, patches: [], newGoalPatches: [], focused: null, cmts: [], preview: { goal_id: "g1", verdict: "feasible", is_feasible: true, committable: true, can_direct_commit: false, graph_fingerprint: "fp", feasibility: { withheld: false, conclusion: null }, hard_findings: [], soft_risks: [] } };
mock.module("@tanstack/react-query", () => ({ ...RQ, useQueryClient: () => ({ invalidateQueries: async () => {} }), useQuery: (o) => { const k = o.queryKey; if (k[2] === "draft-card") { dqQuery = o; return st.draftErr ? { isPending: false, isError: true, error: st.draftErr } : { isPending: false, isError: false, data: st.draft }; } if (k[2] === "draft-preview") { pqQuery = o; return { ...st.pvState, data: st.pvState.isPending || st.pvState.isError ? undefined : st.preview }; } if (k[2] === "goals") return { isPending: false, isError: false, data: [{ id: "g1", title: "Q4", status: "active", target_start: "2026-12-01", target_end: "2026-12-14" }] }; if (k[2] === "goal") return { isPending: false, isError: false, data: { id: "g1", title: "Q4", status: "active", target_start: "2026-12-01", target_end: "2026-12-14", works: [{ id: "w1", title: "API", window_start: "2026-12-01", window_end: "2026-12-05", work_kind: "execution", status: "open" }, { id: "w2", title: "UI", window_start: "2026-12-06", window_end: "2026-12-10", work_kind: "co_design", status: "open" }], commitments: [] } }; if (k[2] === "patches") return { isPending: false, isError: false, isSuccess: true, data: st.patches }; if (k[2] === "new-goal-patches") return { isPending: false, isError: false, isSuccess: true, data: st.newGoalPatches }; if (k[2] === "patch") { focusQuery = o; return { isPending: false, isError: false, isSuccess: true, data: o.enabled ? st.focused : undefined }; } if (k[2] === "collaborator-candidates") { if (o.enabled) empQuery = o; return { isPending: false, isError: false, data: [{ id: "p1", display_name: "Bob", department_id: "d1", department_name: "Eng" }] }; } return { isPending: false, isError: false, data: [] }; }, useMutation: (o) => ({ isPending: false, isSuccess: false, error: null, reset: () => {}, mutate: async (v) => { const r = await o.mutationFn(v); await o.onSuccess?.(r, v); } }) })); const C = await import("./src/client/index.ts"); C.CollabService.getCollabDraftCard = async () => ({ data: st.draft }); C.CollabService.previewCollabDraftCard = async (o) => { pvCalls.push(o); return { data: st.preview }; }; C.CollabService.submitCollabDraftCard = async (o) => { prop.push(o); return { data: { id: "np9" } }; }; C.CollabService.decideCollabPatch = async (o) => { dec.push(o); return { data: {} }; }; C.CollabService.completeCollabCommitment = async (o) => { cmp.push(o); return { data: {} }; }; mock.module("@/hooks/useAuth", () => ({ default: () => ({ user: { id: "u1" } }) })); mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ roles: ["dept_manager"] }) })); const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN"); mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) })); const [{ CollabWorkbench }, { CollabApprovalPanel }, { Button }] = await Promise.all([import("./src/components/Collab/CollabWorkbench.tsx"), import("./src/components/Collab/CollabApprovalPanel.tsx"), import("./src/components/ui/button.tsx")]); const exp = (n) => (typeof n?.type === "function" && ["FeedbackCard", "SectionCard", "DraftCardBanner"].includes(n.type.name) ? n.type(n.props) : null); const walk = (n, fn) => { if (!n || typeof n !== "object") return; if (Array.isArray(n)) return n.forEach((c) => walk(c, fn)); fn(n); const x = exp(n); if (x) return walk(x, fn); walk(n.props?.children, fn); }; const all = (n, p) => { const h = []; walk(n, (e) => { if (p(e)) h.push(e); }); return h; }; const txt = (n) => (n == null || typeof n === "boolean" ? "" : typeof n === "string" || typeof n === "number" ? String(n) : Array.isArray(n) ? n.map(txt).join(" ") : (exp(n) ? txt(exp(n)) : txt(n.props?.children))); const subBtn = (n) => all(n, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.draftSubmitBtn"))[0];
states = []; si = 0; const wb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c1", onSearchChange: (n) => nav.push(n) }); const wbBtn = subBtn(wb); equal((await dqQuery.queryFn()).card_id, "c1"); equal((await pqQuery.queryFn()).graph_fingerprint, "fp"); equal(pvCalls.length === 1 && pvCalls[0].path.card_id === "c1" && pqQuery.enabled === true && prop.length === 0, true); equal(["Draft", "使用 30% 弹性配额", "邀请 Bob 参与「API」", i18n.t("collab.draftPreviewFeasible")].every((s) => txt(wb).includes(s)) && !txt(wb).includes("STALE_SECRET"), true); equal(Boolean(wbBtn.props.disabled), false); for (const patch of [{ pvState: { isPending: true, isError: false, error: null } }, { pvState: { isPending: false, isError: true, error: new Error("e") } }, { pvState: { isPending: false, isError: false, error: null }, preview: { ...st.preview, committable: false, is_feasible: false } }, { pvState: { isPending: false, isError: false, error: null }, preview: { ...st.preview, verdict: "withheld", feasibility: { withheld: true, conclusion: null } } }]) { Object.assign(st, patch); si = 0; equal(Boolean(subBtn(CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c1", onSearchChange: () => {} })).props.disabled), true); } st.pvState = { isPending: false, isError: false, error: null }; st.preview = { ...st.preview, verdict: "feasible", committable: true, is_feasible: true, feasibility: { withheld: false, conclusion: null } }; await wbBtn.props.onClick(); equal(prop.length === 1 && prop[0].path.card_id === "c1", true); deepEqual(nav, [{ goal: "g1", tab: "approvals", patch: "np9" }]); st.draft = { ...st.draft, ops: [{ op: "upsert_commitment", commitment: { person_id: "redacted", work_id: "w1", person_redacted: true } }], submittable: true, summary_lines: ["SECRET_LEAK"] }; si = 0; const redWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c1", onSearchChange: (n) => nav.push(n) }); const redTxt = txt(redWb); const redBtn = subBtn(redWb); equal(pqQuery.enabled === true && Boolean(redBtn.props.disabled) === false && redTxt.includes("跨部门成员已脱敏") && !redTxt.includes("SECRET_LEAK"), true); await redBtn.props.onClick(); equal(prop.length === 2 && prop[1].path.card_id === "c1", true); st.preview = { ...st.preview, verdict: "withheld", feasibility: { withheld: true, conclusion: null } }; si = 0; const whWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c1", onSearchChange: () => {} }); equal(Boolean(subBtn(whWb).props.disabled) && txt(whWb).includes(i18n.t("collab.draftPreviewWithheld")), true); st.preview = { ...st.preview, verdict: "feasible", feasibility: { withheld: false, conclusion: null } }; st.draft = { ...st.draft, submittable: false }; si = 0; const unsubWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c1", onSearchChange: () => {} }); const unsubBtn = subBtn(unsubWb); const unsubTxt = txt(unsubWb); equal(pqQuery.enabled === false && Boolean(unsubBtn.props.disabled) && unsubTxt.includes(i18n.t("collab.draftPreviewWithheld")), true); st.draft = { ...st.draft, submittable: true, ops: [{ op: "split_work", source_work_id: "w1", new_works: [{ work_id: "new-a", goal_id: "g1", title: "Alpha", window_start: "2026-12-07", window_end: "2026-12-09" }], new_commitments: [{ commitment_id: "cm-a", person_id: "p1", person_name: "Bob", work_id: "new-a", allocation_percent: 25, start_date: "2026-12-07", end_date: "2026-12-09", role_in_work: "execution" }], new_relations: [{ relation_type: "work_dependency", source_id: "w1", target_id: "new-a" }] }], summary_lines: ["STALE_SPLIT"] }; si = 0; const spWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c1", onSearchChange: () => {} }); const spTxt = txt(all(spWb, (e) => e.props?.["data-draft-card-id"] === "c1")[0]); equal(["Bob", "Alpha", "25%", "2026-12-07", "2026-12-09", "API → Alpha"].every((x) => spTxt.includes(x)) && !spTxt.includes("STALE_SPLIT") && !subBtn(spWb).props.disabled, true); st.draft = { ...st.draft, submittable: false, ops: [{ op: "split_work", source_work_id: "w1", new_works: [{ work_id: "new-a", title: "Alpha" }], new_commitments: [{ person_id: "redacted", work_id: "new-a", person_redacted: true }], new_relations: [] }] }; si = 0; const nrWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c1", onSearchChange: () => {} }); const nrTxt = txt(nrWb); const nrDis = Boolean(subBtn(nrWb).props.disabled); equal(pqQuery.enabled === false && nrDis && nrTxt.includes("Alpha"), true); all(wb, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.inviteBtn"))[0].props.onClick(); si = 0; CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", onSearchChange: () => {} }); const roster = Array.from({ length: 101 }, (_, i) => ({ id: "employee-" + (i + 1), display_name: "Employee " + (i + 1), department_id: "d1", department_name: "Eng" })); let candReq = null; C.CollabService.listCollaboratorCandidates = async (opts) => { candReq = opts; return { data: roster }; }; const gotCands = await empQuery.queryFn(); equal(candReq?.path?.org_id === "o1" && gotCands.length === 101 && gotCands.some((e) => e.id === "employee-101"), true); st.draftErr = new AxiosError("404", undefined, undefined, undefined, { status: 404, statusText: "", headers: new AxiosHeaders(), config: { headers: new AxiosHeaders() }, data: {} }); states = []; si = 0; equal(txt(CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "x", onSearchChange: () => {} })).includes(i18n.t("collab.draftNotFound")), true); const bp = { goal_id: "g1", kind: "propose", status: "pending", base_revision: 1, created_at: "2026-12-01T00:00:00Z", proposed_by_user_id: "u2", my_pending_roles: ["manager_of_person"] }; const cmBase = { person_id: "p1", person_name: "Bob", allocation_percent: 40, start_date: "2026-12-01", end_date: "2026-12-05", role_in_work: "execution" }; st.patches = [{ ...bp, id: "p-el", allow_elastic: true, ops: [{ op: "upsert_commitment", commitment: { ...cmBase, work_id: "w1" } }, { op: "upsert_commitment", commitment: { ...cmBase, work_id: "w2", role_in_work: "co_design", start_date: "2026-12-08", end_date: "2026-12-12" } }] }, { ...bp, id: "p-reg", allow_elastic: false, ops: [{ op: "upsert_commitment", commitment: { person_id: "redacted", work_id: "w1", person_redacted: true } }] }, { ...bp, id: "combined", ops: [{ op: "add_work", work: { work_id: "new-a", title: "New API" } }, { op: "add_work", work: { work_id: "new-b", title: "New UI" } }, { op: "upsert_commitment", commitment: { ...cmBase, work_id: "new-a" } }, { op: "upsert_commitment", commitment: { ...cmBase, work_id: "new-b" } }] }, { ...bp, id: "mg", ops: [{ op: "merge_works", source_work_ids: ["w1", "w2"], merged_work: { work_id: "m1", title: "M" }, new_commitments: [{ ...cmBase, work_id: "m1", allocation_percent: 35, start_date: "2026-12-15", end_date: "2026-12-19" }], new_relations: [{ relation_type: "work_dependency", source_id: "m1", target_id: "w2" }] }] }]; st.focused = { ...bp, id: "pf", goal_id: "g2", allow_elastic: false, ops: [] }; st.cmts = [{ id: "cm", work_id: "w1", employee_name: "Sub", status: "active", can_complete: true, can_submit_feedback: false, has_feedback: false }, { id: "cs", work_id: "w2", employee_name: "Self", status: "active", can_complete: false, can_submit_feedback: false, has_feedback: false }]; const panelProps = { orgId: "o1", goalId: "g1", highlightPatchId: "pf", goalDetail: { works: [{ id: "w1", title: "API" }, { id: "w2", title: "UI" }], commitments: st.cmts }, formatError: () => null, onRefresh: async () => { ref++; } }; const renderPanel = () => { si = 0; effects.length = 0; const n = CollabApprovalPanel(panelProps); for (const fn of effects) fn(); return n; }; states = []; const pnl = renderPanel(); const rows = all(all(pnl, (e) => e.props?.["data-patch-id"] === "combined")[0], (e) => e.type === "li").map(txt).filter((s) => s.startsWith("邀请 Bob")); equal(rows.length === 2 && rows[0].includes("New API") && rows[1].includes("New UI") && !txt(pnl).includes("未命名工作项"), true); equal(["邀请 Bob 参与「API」（独立负责 · 投入 40% · 2026-12-01 至 2026-12-05）", "邀请 Bob 参与「UI」（联合共创 · 投入 40% · 2026-12-08 至 2026-12-12）", "邀请 Bob 参与「M」（独立负责 · 投入 35% · 2026-12-15 至 2026-12-19）", "API + UI", "M → UI", "跨部门成员已脱敏", i18n.t("collab.elasticBadge"), i18n.t("collab.elasticNotice")].every((s) => txt(pnl).includes(s)), true); const ap = all(pnl, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.approveBtn")); const cb = all(pnl, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.markCompleteBtn")); deepEqual([ap.length, cb.length, all(pnl, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.feedbackBtn")).length], [5, 1, 0]); await ap[1].props.onClick(); await ap[2].props.onClick(); await cb[0].props.onClick(); st.cmts[0] = { id: "cm", work_id: "w1", employee_name: "Sub", status: "done", can_complete: false, can_submit_feedback: true, has_feedback: false }; const pnlDone = renderPanel(); deepEqual([all(pnlDone, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.markCompleteBtn")).length, all(pnlDone, (e) => e.type === Button && txt(e).trim() === i18n.t("collab.feedbackBtn")).length], [0, 1]); all(all(pnlDone, (e) => e.props?.["data-patch-id"] === "pf")[0], (e) => e.type === Button && txt(e).trim() === i18n.t("collab.rejectBtn"))[0].props.onClick(); renderPanel(); equal(all(renderPanel(), (e) => e.type === Button && txt(e).trim() === i18n.t("collab.confirmRejectBtn")).length, 1); st.focused = { ...st.focused, my_pending_roles: [] }; renderPanel(); equal(all(renderPanel(), (e) => e.type === Button && txt(e).trim() === i18n.t("collab.confirmRejectBtn")).length, 0); deepEqual([dec.map((c) => [c.path.patch_id, c.body.allow_elastic]), cmp.map((c) => c.path.commitment_id), ref], [[["p-el", true], ["p-reg", false]], ["cm"], 3]);
// Phase 4 D3: new_goal & linked patch_group draft cards and approval badges.
st.draftErr = null;
st.draft = { card_id: "c-ng", goal_id: null, goal_title: "Launch V2", new_goal: { title: "Launch V2", description: "Dynamic plan", target_start: "2026-12-01", target_end: "2026-12-20", priority: 2 }, title: "Draft NG", ops: [{ op: "add_work", work: { work_id: "nw1", title: "Core Build", window_start: "2026-12-01", window_end: "2026-12-10" } }], submittable: true, is_group: false, members: [] };
si = 0; const ngWb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g1", draftCardId: "c-ng", onSearchChange: () => {} });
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
