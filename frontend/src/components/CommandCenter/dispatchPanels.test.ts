import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { afterEach, describe, test } from "node:test"
import { QueryClient, QueryObserver } from "@tanstack/react-query"
import i18n, { setLocale } from "@/i18n"
import { reconcileDispatchOverviewCache } from "../Collab/CollabWorkbench"
import { partitionSuggestions } from "./AgentSuggestionsPanel"
import {
  formatAuditAction,
  formatAuditTrigger,
  formatDispatchRole,
  formatSnapshot,
} from "./DispatchAuditDrawer"
import {
  buildDailyGanttModel,
  fromScheduleAndDependency,
} from "./dailyGantt.ts"
import { normalizeLoadSegments } from "./ProjectLoadListPanel"

afterEach(() => setLocale("zh-CN", { invalidate: false }))

const SAFE_ROLES =
  "project_owner,assignee,moved_member,source_owner,target_owner,member,manager,affected_member,owner".split(
    ",",
  )

const ld = (c: number, f: number, b: number, r: number) => ({
  project_id: "p1",
  title: "P1",
  visible_member_count: c,
  full_percent: f,
  blocked_percent: b,
  free_percent: r,
})

describe("CommandCenter dispatch panels & helpers", () => {
  test("normalizeLoadSegments clamps bounds and handles empty/zero member projects", () => {
    deepEqual(normalizeLoadSegments(undefined), {
      full: 0,
      blocked: 0,
      free: 0,
      count: 0,
    })
    deepEqual(normalizeLoadSegments(ld(0, 50, 25, 25)), {
      full: 0,
      blocked: 0,
      free: 0,
      count: 0,
    })
    deepEqual(normalizeLoadSegments(ld(3, 120, 30, -10)), {
      full: 100,
      blocked: 0,
      free: 0,
      count: 3,
    })
    deepEqual(normalizeLoadSegments(ld(4, 50, 25, 25)), {
      full: 50,
      blocked: 25,
      free: 25,
      count: 4,
    })
  })

  test("partitionSuggestions filters by visible projects and counts all pending suggestions", () => {
    const mk = (
      id: string,
      project_id: string,
      status: "pending" | "auto_executed" | "ignored",
    ) => ({
      id,
      project_id,
      suggestion_kind: "wake_downstream" as const,
      fingerprint: id,
      status,
      action_summary: "Wake",
      created_at: "2026-12-09T00:00:00Z",
    })
    const sugs = [
      mk("s1", "p1", "pending"),
      mk("s2", "p2", "pending"),
      mk("s3", "p1", "auto_executed"),
      mk("s4", "p1", "ignored"),
    ]
    const out = partitionSuggestions(sugs, new Set(["p1"]))
    deepEqual(
      out.visible.map((s) => s.id),
      ["s1", "s3", "s4"],
    )
    equal(out.pendingCount, 2)
    equal(partitionSuggestions(sugs, new Set()).visible.length, 0)
  })

  test("bilingual dispatch roles, audit actions/triggers, and snapshots have zero raw keys", async () => {
    for (const loc of ["zh-CN", "en"] as const) {
      await setLocale(loc, { invalidate: false })
      const t = (k: string) => i18n.t(k)
      for (const r of SAFE_ROLES) {
        const label = formatDispatchRole(r, t)
        equal(Boolean(label) && !label.includes("collab.") && label !== r, true)
        if (loc === "en") equal(/[\u4e00-\u9fff]/.test(label), false)
        else equal(/[A-Za-z]/.test(label), false)
      }
      equal(formatDispatchRole("custom_role", t), "custom_role")
      equal(formatDispatchRole(null, t), "")
      for (const act of [
        "collab.dispatch_adopted",
        "collab.dispatch_auto_executed",
        "collab.dispatch_auto_toggled",
      ] as const) {
        const lbl = formatAuditAction(
          {
            id: "a1",
            event_action: act,
            action: act,
            trigger: "",
            actor: "agent-auto",
            timestamp: "2026-12-09T00:00:00Z",
            mode: "auto",
          },
          i18n.t,
        )
        equal(Boolean(lbl) && !lbl.includes("collab."), true)
      }
      for (const trg of "wake_downstream,critical_path_blocker,load_rebalance,auto_execute_toggle".split(
        ",",
      )) {
        const lbl = formatAuditTrigger(trg, i18n.t)
        equal(Boolean(lbl) && !lbl.includes("collab.") && lbl !== trg, true)
      }
    }
    await setLocale("zh-CN", { invalidate: false })
    equal(formatSnapshot(null), "—")
    equal(formatSnapshot({}), "—")
    const zhComm = formatSnapshot({
      project_id: "p1",
      work_id: "w2",
      status: "open",
      commitments: [
        {
          employee_id: "e1",
          allocation_percent: 30,
          start_date: "2026-12-01",
          end_date: "2026-12-07",
        },
      ],
    })
    equal(
      zhComm.includes("project_id") || zhComm.includes("status: open"),
      false,
    )
    equal(zhComm.includes("待开始") && zhComm.includes("30%"), true)
    await setLocale("en", { invalidate: false })
    const enSnap = formatSnapshot({
      status: "in_progress",
      auto_execute_enabled: true,
    })
    equal(enSnap.includes("In Progress") && enSnap.includes("Enabled"), true)
  })

  test("audit snapshot uses human-readable Chinese status and toggle", async () => {
    await setLocale("zh-CN", { invalidate: false })
    const s = formatSnapshot({
      status: "in_progress",
      auto_execute_enabled: false,
    })
    equal(s.includes("in_progress"), false)
    equal(s.includes("auto_execute_enabled"), false)
    equal(s.includes("进行中"), true)
  })

  test("fromScheduleAndDependency preserves multi-project child hierarchy, done dep, empty lanes, and explicit null (B1)", () => {
    const d = {
      target_start: "2026-12-01",
      target_end: "2026-12-05",
      milestone_start: "2026-12-01",
      milestone_end: "2026-12-05",
    }
    const w = (id: string, status: string, parent_work_id?: string) => ({
      id,
      title: id,
      status,
      parent_work_id,
      window_start: d.target_start,
      window_end: d.target_end,
    })
    const sg = (id: string, ids: string[]) => ({
      goal_id: id,
      ...d,
      works: ids.map((work_id) => ({ work_id, ...d, people: [] })),
    })
    const p1 = { id: "p1", title: "P1", ...d, works: [w("a", "open")] }
    const p2 = {
      id: "p2",
      title: "P2",
      ...d,
      works: [w("parent", "done"), w("child", "open", "parent")],
    }
    const out = fromScheduleAndDependency({
      goalDetail: p1 as never,
      goalDetailsById: new Map([
        ["p1", p1 as never],
        ["p2", p2 as never],
      ]),
      scheduleOutput: {
        goals: [sg("p1", ["a"]), sg("p2", ["parent", "child"])],
      } as never,
      dependencyOutput: {
        logic_critical_path: ["child"],
        work_dependencies: [
          { source_id: "parent", target_id: "child", kind: "finish_to_start" },
        ],
      } as never,
      planGoalId: "g1",
      planGoalByProjectId: new Map<string, string | null>([
        ["p1", "g1"],
        ["p2", null],
      ]),
    })
    const child = buildDailyGanttModel(out).rows.find(
      (r) => r.id === "work:child",
    )
    equal(child?.level, 2)
    equal(child?.isBlocker, false)
    equal(out.projects.find((p) => p.id === "p2")?.plan_goal_id ?? null, null)

    const emptyOut = fromScheduleAndDependency({
      goalDetail: { id: "p1", title: "Empty P1", ...d, works: [] } as never,
      goalDetailsById: new Map([
        ["p1", { id: "p1", title: "Empty P1", ...d, works: [] } as never],
        ["p2", { id: "p2", title: "Empty P2", ...d, works: [] } as never],
      ]),
      scheduleOutput: { goals: [sg("p1", []), sg("p2", [])] } as never,
      planGoalByProjectId: new Map([
        ["p1", null],
        ["p2", null],
      ]),
    })
    deepEqual(
      buildDailyGanttModel(emptyOut).rows.map((r) => r.id),
      ["proj:p1", "proj:p2"],
    )
  })

  test("reconcileDispatchOverviewCache cancels stale in-flight query and refreshes without looping overview (B4)", async () => {
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    const key = ["collab", "o1", "dispatch-audits"]
    const ovKey = ["collab", "o1", "dispatch-overview"]
    let calls = 0
    let ovCalls = 0
    let release!: (v: { count: number }) => void
    const old = new Promise<{ count: number }>((r) => {
      release = r
    })
    const obs = new QueryObserver(qc, {
      queryKey: key,
      queryFn: () => (++calls === 1 ? old : Promise.resolve({ count: 1 })),
    })
    const ovObs = new QueryObserver(qc, {
      queryKey: ovKey,
      queryFn: async () => ({ seq: ++ovCalls }),
    })
    const unsub = obs.subscribe(() => {})
    const ovUnsub = ovObs.subscribe(() => {})
    try {
      await Promise.resolve()
      const next = {
        suggestions: [
          { id: "s1", status: "auto_executed", audit_event_id: "aud-1" },
        ],
      } as never
      const done = reconcileDispatchOverviewCache(
        qc,
        "o1",
        { suggestions: [] },
        next,
      )
      release({ count: 0 })
      await done
      equal(calls, 2)
      deepEqual(qc.getQueryData(key), { count: 1 })
      equal(ovCalls, 1)
      equal(await reconcileDispatchOverviewCache(qc, "o1", next, next), false)
      equal(ovCalls, 1)
    } finally {
      unsub()
      ovUnsub()
      qc.clear()
    }
  })

  test("CollabWorkbench resolves KR chip, search+click focus (B2), unbound archive guard (B3), quarter filter (CB3-FE), exact audit_id merge + 403 short-circuit (CB2-FE/B2/B4), and ScheduleTab->DailyGantt project can_manage gating (CB7/B1)", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test"; import { deepEqual, equal } from "node:assert/strict"; import { AxiosError } from "axios";
const [R, RQ] = await Promise.all([import("react"), import("@tanstack/react-query")]);
let states = [], si = 0; const auditCalls = [];
mock.module("react", () => ({ ...R, useState: (i) => { const x = si++; if (!(x in states)) states[x] = typeof i === "function" ? i() : i; return [states[x], (v) => { states[x] = typeof v === "function" ? v(states[x]) : v }]; }, useEffect: () => {}, useId: () => "id", useRef: (v) => ({ current: v }) }));
const OLD_AUDIT_UUID = "00000000-0000-4000-8000-000000000099";
const FORBIDDEN_UUID = "00000000-0000-4000-8000-000000000403";
const det = (id, status, can_manage, works) => ({ id, title: id, status, can_manage, target_start: "2026-12-01", target_end: "2026-12-14", works, commitments: [], relations: [] });
const sg = (id, works) => ({ goal_id: id, target_start: "2026-12-01", target_end: "2026-12-14", milestone_start: "2026-12-01", milestone_end: "2026-12-14", works: works.map((w) => ({ work_id: w.id, milestone_start: w.window_start, milestone_end: w.window_end, people: [] })) });
const wk = (id, status) => ({ id, title: id, status, window_start: "2026-12-01", window_end: "2026-12-05" });
const p1Det = det("p1", "active", true, [wk("w-open", "open"), wk("w-done", "done")]);
const p2Det = det("p2", "active", false, [wk("w-ro", "in_progress")]);
const p3Det = det("p3", "completed", true, [wk("w-closed", "open")]);
mock.module("@tanstack/react-query", () => ({ ...RQ, useQueryClient: () => ({ invalidateQueries: async () => {}, getQueryData: () => undefined }), useQuery: (o) => {
  const k = o.queryKey, gid = k[3] || "p1";
  if (k[2] === "dispatch-audit") {
    if (o.enabled && k[3] === OLD_AUDIT_UUID) { auditCalls.push(k[3]); return { isPending: false, isError: false, data: { items: [{ id: OLD_AUDIT_UUID, event_action: "collab.dispatch_auto_executed", action: "collab.dispatch_auto_executed", trigger: "wake_downstream", actor: "agent-auto", timestamp: "2026-12-01T00:00:00Z", mode: "auto" }], count: 1 } }; }
    if (o.enabled && k[3] === FORBIDDEN_UUID) return { isPending: false, isError: true, error: new AxiosError("Forbidden", "403", undefined, undefined, { status: 403 }) };
    return { isPending: false, isError: false, data: { items: [], count: 0 } };
  }
  if (k[2] === "gantt" && k[3] === "schedule") return { isPending: false, isError: false, data: { visibility_mode: "open", goals: [sg("p1", p1Det.works), sg("p2", p2Det.works), sg("p3", p3Det.works)] } };
  if (k[2] === "gantt" && k[3] === "dependency") return { isPending: false, isError: false, data: { logic_critical_path: [] } };
  if (k[2] === "gantt" && k[3] === "details") return { isPending: false, isError: false, data: [p2Det, p3Det] };
  if (k[2] === "goal" && k[4] === "schedule") return { isPending: false, isError: false, data: { visibility_mode: "open", goals: [sg("p1", p1Det.works)] } };
  if (k[2] === "goal" && k[4] === "dependency") return { isPending: false, isError: false, data: { logic_critical_path: [] } };
  const map = {
    goals: [{ id: "p1", title: "Alpha", status: "active", can_manage: true, target_start: "2026-12-01", target_end: "2026-12-14", plan_goal_id: "g2", plan_goal_quarter: "2026 Q4" }, { id: "p2", title: "Beta", status: "active", can_manage: false, target_start: "2027-01-05", target_end: "2027-01-20", plan_goal_id: null, plan_goal_quarter: "2027 Q1" }],
    "plan-goals": { items: [{ id: "g1", kind: "north_star", title: "Unrelated NS", children: [] }, { id: "ns1", kind: "north_star", title: "NS", children: [{ id: "obj1", kind: "objective", title: "Obj", children: [{ id: "g2", kind: "key_result", title: "KR Deep Title", children: [] }] }] }], available_quarters: ["2026 Q4"] },
    "dispatch-overview": { project_loads: [{ project_id: "p1", title: "Alpha", visible_member_count: 2, full_percent: 50, blocked_percent: 0, free_percent: 50, auto_execute_enabled: true, member_dots: [{ employee_id: "e1", display_name: "Alice", status: "full", load_percent: 80 }] }], suggestions: [{ id: "s1", project_id: "p1", suggestion_kind: "wake_downstream", fingerprint: "fp1", status: "pending", action_summary: "Wake W2", created_at: "2026-12-09T00:00:00Z" }] },
    "dispatch-audits": { items: [{ id: "aud-1", event_action: "collab.dispatch_adopted", action: "collab.dispatch_adopted", trigger: "wake_downstream", actor: "Admin", timestamp: "2026-12-09T00:00:00Z", mode: "suggest" }], count: 1 },
    "collaborator-candidates": [],
  };
  return { isPending: false, isError: false, data: map[k[2]] ?? (gid === "p2" ? p2Det : p1Det) };
}, useMutation: () => ({ isPending: false, isSuccess: false, error: null, reset: () => {}, mutate: () => {} }) }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
const [{ CollabWorkbench }, { CommandCenterTopbar }, { ProjectLoadListPanel }, { AgentSuggestionsPanel }, { DispatchAuditDrawer }, { ScheduleTab }, { ArchiveDecisionModal }] = await Promise.all(["Collab/CollabWorkbench", "CommandCenter/CommandCenterTopbar", "CommandCenter/ProjectLoadListPanel", "CommandCenter/AgentSuggestionsPanel", "CommandCenter/DispatchAuditDrawer", "Collab/ScheduleTab", "CommandCenter/ArchiveDecisionModal"].map((m) => import(\`./src/components/\${m}.tsx\`)));
const find = (n, p) => { if (!n || typeof n !== "object") return null; if (Array.isArray(n)) { for (const c of n) { const h = find(c, p); if (h) return h; } return null; } return p(n) ? n : find(n.props?.children, p); };
const findAll = (n, p, acc = []) => { if (!n || typeof n !== "object") return acc; if (Array.isArray(n)) { for (const c of n) findAll(c, p, acc); return acc; } if (p(n)) acc.push(n); findAll(n.props?.children, p, acc); return acc; };
states = []; si = 0;
const wb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g2", onSearchChange: () => {} });
const tb = find(wb, (e) => e.type === CommandCenterTopbar);
equal(tb.props.contextChip?.label, "KR Deep Title"); equal(tb.props.pendingSuggestionCount, 1);
equal(tb.props.quarters.includes("2027 Q1"), true);
for (const C of [ProjectLoadListPanel, AgentSuggestionsPanel, DispatchAuditDrawer]) equal(Boolean(find(wb, (e) => e.type === C)), true);
equal(find(wb, (e) => e.type === ProjectLoadListPanel).props.canArchiveDecision, true);
equal(find(wb, (e) => e.type === ArchiveDecisionModal)?.props.planGoalId, "g2");
states = []; si = 0; let next;
const first = CollabWorkbench({ orgId: "o1", searchQuery: "Alpha", onSearchChange: () => {}, onNavigateCommandCenter: (n) => { next = n; } });
find(first, (e) => e.type === ProjectLoadListPanel).props.onSelectProject("p2");
equal(next.params.projectId, "p2");
states = []; si = 0;
const focused = CollabWorkbench({ orgId: "o1", focusedProjectId: "p2", searchQuery: next.search?.q, onSearchChange: () => {} });
equal(find(focused, (e) => e.type === ScheduleTab)?.props.goalId, "p2");
equal(find(focused, (e) => e.type === ProjectLoadListPanel).props.canArchiveDecision, false);
equal(find(focused, (e) => e.type === ArchiveDecisionModal), null);
states = []; si = 0;
const qFiltered = CollabWorkbench({ orgId: "o1", quarter: "2027 Q1", onSearchChange: () => {} });
deepEqual(find(qFiltered, (e) => e.type === ProjectLoadListPanel).props.goals.map((g) => g.id), ["p2"]);
deepEqual(find(qFiltered, (e) => e.type === ScheduleTab).props.ganttGoalIds, ["p2"]);
deepEqual(find(qFiltered, (e) => e.type === AgentSuggestionsPanel).props.visibleProjects.map((g) => g.id), ["p2"]);
states = []; si = 0; const auditNav = [];
const audWb = CollabWorkbench({ orgId: "o1", highlightedAuditId: OLD_AUDIT_UUID, quarter: "2026 Q4", onSearchChange: (s) => auditNav.push(s) });
const drawerEl = find(audWb, (e) => e.type === DispatchAuditDrawer);
equal(drawerEl.props.open, true);
equal(drawerEl.props.highlightedAuditId, OLD_AUDIT_UUID);
deepEqual(auditCalls, [OLD_AUDIT_UUID]);
deepEqual(drawerEl.props.items.map((a) => a.id), ["aud-1", OLD_AUDIT_UUID]);
drawerEl.props.onOpenChange(false);
deepEqual(auditNav[0], { goal: undefined, tab: undefined, patch: undefined, draft: undefined, quarter: "2026 Q4" });
states = []; si = 0;
const forbWb = CollabWorkbench({ orgId: "o1", highlightedAuditId: FORBIDDEN_UUID, onSearchChange: () => {} });
const forbDrawer = find(forbWb, (e) => e.type === DispatchAuditDrawer);
equal(forbDrawer.props.isForbidden, true);
deepEqual(forbDrawer.props.items, []);
const forbiddenTree = DispatchAuditDrawer({ open: true, onOpenChange: () => {}, items: [{ id: "aud-1", event_action: "collab.dispatch_adopted", action: "collab.dispatch_adopted", trigger: "wake_downstream", actor: "Admin", timestamp: "2026-12-09T00:00:00Z", mode: "suggest" }], isPending: false, isError: true, isForbidden: true, onRetry: () => {} });
equal(Boolean(find(forbiddenTree, (e) => e.props?.["data-testid"] === "dispatch-audit-not-found")), true);
equal(findAll(forbiddenTree, (e) => e.props?.["data-testid"] === "dispatch-audit-item").length, 0);
states = []; si = 0;
const schedTree = ScheduleTab({ orgId: "o1", goalId: "p1", goalDetail: p1Det, ganttGoalIds: ["p1", "p2", "p3"] });
const dgEl = find(schedTree, (e) => e.type?.name === "DailyGantt");
states = []; si = 0;
const dgTree = dgEl.type(dgEl.props);
deepEqual(findAll(dgTree, (e) => String(e.props?.["data-testid"] ?? "").startsWith("gantt-complete-work-")).map((e) => e.props["data-testid"]), ["gantt-complete-work-w-open"]);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
