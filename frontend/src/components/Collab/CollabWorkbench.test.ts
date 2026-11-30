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
    const s = { goal: "g", tab: "workload", patch: "p" }
    deepEqual([v(s), v({ goal: "g", tab: "x", patch: "" })], [s, { goal: "g" }])
    const gs = [{ id: "1" }, { id: "2" }]
    const [rt, rg] = [W.resolveTab, W.resolveGoalId]
    equal(rt("dependency", "p"), "dependency")
    equal(rt(undefined, "p"), "approvals")
    equal(rt(), "schedule")
    deepEqual([rg(gs, "2"), rg(gs, "x"), rg([], "1")], ["2", "1", undefined])
    deepEqual(W.collabKeys.goals("o"), ["collab", "o", "goals"])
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

  test("Schedule, Workload, and Dependency tabs render redacted and diff_impact contracts safely", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test"; import { equal } from "node:assert/strict";
const realReact = await import("react"); const realRq = await import("@tanstack/react-query");
let states = [], si = 0;
mock.module("react", () => ({ ...realReact, useState: (init) => { const i = si++; if (!(i in states)) states[i] = typeof init === "function" ? init() : init; return [states[i], (v) => { states[i] = typeof v === "function" ? v(states[i]) : v }]; }, useId: () => "id" }));
const store = { schedule: null, workload: null, dep: null, sim: null };
mock.module("@tanstack/react-query", () => ({ ...realRq, useQuery: (o) => { const k = o.queryKey; if (k[4] === "schedule") return { isPending: false, isError: false, data: store.schedule }; if (k[4] === "workload") return { isPending: false, isError: false, data: store.workload }; if (k[4] === "dependency") return { isPending: false, isError: false, data: store.dep }; if (k[4] === "dependency-sim") return { isPending: false, isError: false, data: o.enabled ? store.sim : undefined }; return { isPending: false, isError: false, data: [{ key: "py", name: "Python" }] }; } }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
const { ScheduleTab } = await import("./src/components/Collab/ScheduleTab.tsx");
const { WorkloadTab } = await import("./src/components/Collab/WorkloadTab.tsx");
const { DependencyTab } = await import("./src/components/Collab/DependencyTab.tsx");
const txt = (n) => (n == null || typeof n === "boolean" ? "" : typeof n === "string" || typeof n === "number" ? String(n) : Array.isArray(n) ? n.map(txt).join(" ") : txt(n.props?.children));
store.schedule = { visibility_mode: "department_scoped", has_redacted_cross_department: true, person_names: { "p-vis": "Alice" }, work_titles: { w1: "Core API" }, goals: [{ goal_id: "g1", target_start: "2026-12-01", target_end: "2026-12-14", milestone_start: "2026-12-01", milestone_end: "2026-12-10", projected_delivery_date: "2026-12-10", works: [{ work_id: "w1", goal_id: "g1", milestone_start: "2026-12-01", milestone_end: "2026-12-10", people: [{ person_id: "p-vis", role_in_work: "execution", segments: [{ commitment_id: "c1", start_date: "2026-12-01", end_date: "2026-12-05", allocation_percent: 50, weeks: ["2026-11-30"] }] }, { person_id: "redacted", role_in_work: "mentor_review", segments: [] }] }] }] };
const st = txt(ScheduleTab({ orgId: "o1", goalId: "g1" }));
equal(["2026-12-10", "Core API", "Alice", "独立负责", "指导 Review", "跨部门成员（已脱敏）"].every((x) => st.includes(x)) && !st.includes("p-vis") && !st.includes("w1"), true);
store.workload = { visibility_mode: "department_scoped", has_redacted_cross_department: true, person_names: { "p-vis": "Alice" }, person_summaries: [{ person_id: "p-vis", active: true, free_windows: [["2026-12-07", 20]], weeks: [{ person_id: "p-vis", week_start: "2026-11-30", regular_used_percent: 70, elastic_used_percent: 15, total_load_percent: 85, regular_cap_percent: 70, elastic_cap_percent: 100, free_regular_percent: 0, is_overloaded: true, is_insufficient_data: true, used_forecast: true, committed_work_percent: 50, work_loads: [["w1", 50]] }] }], capability_bottlenecks: [{ capability_key: "py", nominal_demand_percent_weeks: 100, withheld: true }], idle_capabilities: [{ capability_key: "py", withheld: true }], visible_idle_people: [{ person_id: "p-vis", capability_keys: ["py"], free_windows: [["2026-12-07", 20]], total_free_regular_percent_weeks: 20 }] };
si = 0; const wt = txt(WorkloadTab({ orgId: "o1", goalId: "g1" }));
equal(["常规 70% / 70%", "弹性 15% / 30%", "超载", "待确认", "预测基线", "已按范围隐藏", "Python", "Alice"].every((x) => wt.includes(x)), true);
store.dep = { visibility_mode: "department_scoped", has_redacted_cross_department: true, person_names: {}, work_titles: { w1: "Core API", w2: "Web UI" }, work_dependencies: [{ relation_id: "r1", relation_type: "work_dependency", source_id: "w1", target_id: "w2", kind: "finish_to_start" }], person_collaborations: [{ relation_id: "r2", relation_type: "person_collaboration", source_id: "redacted", target_id: "redacted", kind: "co_create", work_id: "w1" }], resource_conflicts: [{ work_a: "w1", work_b: "w2", person_id: "redacted", week_start: "2026-11-30", combined_load_percent: null, cap_percent: null, overloaded: true }], logic_critical_path: ["w1", "w2"], logic_critical_path_days: 10, resource_constrained_critical_path: ["w1", "w2"], resource_constrained_critical_path_days: 12 };
store.sim = { ...store.dep, diff_impact: { work_impacts: [{ work_id: "w2", goal_id: "g1", direct_delay_days: 0, cascade_delay_days: 4, after_effective_end: "2026-12-18", blocked_by_work_ids: ["w1"] }], goal_impacts: [{ goal_id: "g1", before_delivery_date: "2026-12-14", after_effective_delivery_date: "2026-12-18", delay_days: 4 }], max_cascade_delay_days: 4, new_logic_blocking_chains: [["w1", "w2"]], new_resource_conflict_chains: [{ person_id: "redacted", week_start: "2026-12-07", work_ids: ["w1", "w2"], combined_load_percent: null, cap_percent: null, overloaded: true }], new_overloaded_weeks: [["redacted", "2026-12-07"]], inactive_assigned_works: [], inverted_dependencies: [], new_dependency_cycles: [], new_insufficient_data_weeks: [] } };
si = 0; states = ["w1", "4", { workId: "w1", days: 4 }];
const dt = txt(DependencyTab({ orgId: "o1", goalId: "g1" }));
equal(["Core API → Web UI", "跨部门负荷已脱敏", "最大级联延期：4 天", "级联 +4 天", "跨部门成员（已脱敏）"].every((x) => dt.includes(x)), true);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
