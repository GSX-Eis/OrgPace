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
import { buildWeeklyGanttModel } from "./weeklyGantt.ts"

afterEach(() => setLocale("zh-CN", { invalidate: false }))

const SAFE_ROLES =
  "project_owner,assignee,moved_member,source_owner,target_owner,member,manager,affected_member,owner".split(
    ",",
  )

describe("CommandCenter dispatch panels & helpers", () => {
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

  test("buildWeeklyGanttModel preserves multi-project child hierarchy, done dep, empty lanes, and explicit null (B1)", () => {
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
    const model = buildWeeklyGanttModel({
      todayIso: "2026-12-01",
      windowStartIso: "2026-11-30",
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
      planGoalByProjectId: new Map<string, string | null>([
        ["p1", "g1"],
        ["p2", null],
      ]),
    })
    const child = model.rows.find((r) => r.id === "work:child")
    equal(child?.level, 2)
    equal(child?.isBlocker, false)
    equal(model.rows.find((r) => r.id === "proj:p2")?.planGoalId ?? null, null)

    const emptyModel = buildWeeklyGanttModel({
      todayIso: "2026-12-01",
      windowStartIso: "2026-11-30",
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
      emptyModel.rows.map((r) => r.id),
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

  test("CollabWorkbench resolves KR chip, work-item search, unbound archive guard (B3), quarter filter (CB3-FE), exact audit_id merge + 403 short-circuit (CB2-FE/B2/B4), and WeeklyGantt->BlockerDetailDrawer can_manage gating (CB7/B1)", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test"; import { deepEqual, equal } from "node:assert/strict"; import { AxiosError } from "axios";
const [R, RQ] = await Promise.all([import("react"), import("@tanstack/react-query")]);
let states = [], si = 0; const auditCalls = [];
mock.module("react", () => ({ ...R, useState: (i) => { const x = si++; if (!(x in states)) states[x] = typeof i === "function" ? i() : i; return [states[x], (v) => { states[x] = typeof v === "function" ? v(states[x]) : v }]; }, useEffect: () => {}, useId: () => "id", useRef: (v) => ({ current: v }) }));
const OLD_AUDIT_UUID = "00000000-0000-4000-8000-000000000099";
const FORBIDDEN_UUID = "00000000-0000-4000-8000-000000000403";
const det = (id, status, can_manage, works, plan_goal_id = null) => ({ id, title: id, status, can_manage, plan_goal_id, target_start: "2026-12-01", target_end: "2026-12-14", works, commitments: [], relations: [] });
const sg = (id, works) => ({ goal_id: id, target_start: "2026-12-01", target_end: "2026-12-14", milestone_start: "2026-12-01", milestone_end: "2026-12-14", works: works.map((w) => ({ work_id: w.id, milestone_start: w.window_start, milestone_end: w.window_end, people: [] })) });
const wk = (id, status, title = id) => ({ id, title, status, window_start: "2026-12-01", window_end: "2026-12-05" });
const p1Det = det("p1", "active", true, [wk("w-open", "open", "Open Gateway"), wk("w-done", "done", "Done Prep")], "g2");
const p2Det = det("p2", "active", false, [wk("w-ro", "in_progress", "Beta ReadOnly")], null);
const p3Det = det("p3", "completed", true, [wk("w-closed", "open", "Closed Work")], null);
const byId = { p1: p1Det, p2: p2Det, p3: p3Det };
mock.module("@tanstack/react-query", () => ({ ...RQ, useQueryClient: () => ({ invalidateQueries: async () => {}, getQueryData: () => undefined }), useQuery: (o) => {
  const k = o.queryKey;
  if (k[2] === "dispatch-audit") {
    if (o.enabled && k[3] === OLD_AUDIT_UUID) { auditCalls.push(k[3]); return { isPending: false, isError: false, data: { items: [{ id: OLD_AUDIT_UUID, event_action: "collab.dispatch_auto_executed", action: "collab.dispatch_auto_executed", trigger: "wake_downstream", actor: "agent-auto", timestamp: "2026-12-01T00:00:00Z", mode: "auto" }], count: 1 } }; }
    if (o.enabled && k[3] === FORBIDDEN_UUID) return { isPending: false, isError: true, error: new AxiosError("Forbidden", "403", undefined, undefined, { status: 403 }) };
    return { isPending: false, isError: false, data: { items: [], count: 0 } };
  }
  if (k[2] === "gantt" && k[3] === "schedule") {
    const ids = k.slice(4);
    return { isPending: false, isError: false, data: { visibility_mode: "open", goals: ids.map((id) => sg(id, (byId[id] || p1Det).works)) } };
  }
  if (k[2] === "gantt" && k[3] === "dependency") return { isPending: false, isError: false, data: { logic_critical_path: [] } };
  if (k[2] === "gantt" && k[3] === "details") return { isPending: false, isError: false, data: k.slice(4).map((id) => byId[id]).filter(Boolean) };
  if (k[2] === "patches") return { isPending: false, isError: false, isSuccess: true, data: [] };
  const map = {
    goals: [{ id: "p1", title: "Alpha", status: "active", can_manage: true, target_start: "2026-12-01", target_end: "2026-12-14", plan_goal_id: "g2", plan_goal_quarter: "2026 Q4" }, { id: "p2", title: "Beta", status: "active", can_manage: false, target_start: "2027-01-05", target_end: "2027-01-20", plan_goal_id: null, plan_goal_quarter: "2027 Q1" }],
    "plan-goals": { items: [{ id: "g1", kind: "north_star", title: "Unrelated NS", children: [] }, { id: "ns1", kind: "north_star", title: "NS", children: [{ id: "obj1", kind: "objective", title: "Obj", children: [{ id: "g2", kind: "key_result", title: "KR Deep Title", children: [] }] }] }], available_quarters: ["2026 Q4"] },
    "dispatch-overview": { project_loads: [{ project_id: "p1", title: "Alpha", visible_member_count: 2, full_percent: 50, blocked_percent: 0, free_percent: 50, auto_execute_enabled: true, member_dots: [{ employee_id: "e1", display_name: "Alice", status: "full", load_percent: 80 }] }], suggestions: [{ id: "s1", project_id: "p1", suggestion_kind: "wake_downstream", fingerprint: "fp1", status: "pending", action_summary: "Wake W2", created_at: "2026-12-09T00:00:00Z" }] },
    "dispatch-audits": { items: [{ id: "aud-1", event_action: "collab.dispatch_adopted", action: "collab.dispatch_adopted", trigger: "wake_downstream", actor: "Admin", timestamp: "2026-12-09T00:00:00Z", mode: "suggest" }], count: 1 },
    "collaborator-candidates": [],
  };
  return { isPending: false, isError: false, data: map[k[2]] ?? p1Det };
}, useMutation: () => ({ isPending: false, isSuccess: false, error: null, reset: () => {}, mutate: () => {} }) }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
const [{ CollabWorkbench }, { WeeklyGantt }, { BlockerDetailDrawer }, { AgentSuggestionsPanel }, { DispatchAuditDrawer }, { ArchiveDecisionModal }] = await Promise.all(["Collab/CollabWorkbench", "CommandCenter/WeeklyGantt", "CommandCenter/BlockerDetailDrawer", "CommandCenter/AgentSuggestionsPanel", "CommandCenter/DispatchAuditDrawer", "CommandCenter/ArchiveDecisionModal"].map((m) => import(\`./src/components/\${m}.tsx\`)));
const find = (n, p) => { if (!n || typeof n !== "object") return null; if (Array.isArray(n)) { for (const c of n) { const h = find(c, p); if (h) return h; } return null; } return p(n) ? n : find(n.props?.children, p); };
const findAll = (n, p, acc = []) => { if (!n || typeof n !== "object") return acc; if (Array.isArray(n)) { for (const c of n) findAll(c, p, acc); return acc; } if (p(n)) acc.push(n); findAll(n.props?.children, p, acc); return acc; };
const txt = (n) => (n == null || typeof n === "boolean" ? "" : typeof n === "string" || typeof n === "number" ? String(n) : Array.isArray(n) ? n.map(txt).join(" ") : txt(n.props?.children));
states = []; si = 0;
const wb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g2", onSearchChange: () => {} });
const wgEl = find(wb, (e) => e.type === WeeklyGantt);
equal(Boolean(wgEl), true);
const chipEl = find(wgEl.props.toolbarFilterSlot, (e) => e.props?.["data-testid"] === "command-center-context-chip");
equal(txt(chipEl).includes("KR Deep Title"), true);
equal(txt(find(wgEl.props.toolbarActionsSlot, (e) => e.props?.["data-testid"] === "collab-open-dispatch-btn")).includes("1"), true);
equal(Boolean(find(wgEl.props.toolbarFilterSlot, (e) => e.props?.value === "2027 Q1")), true);
for (const C of [WeeklyGantt, BlockerDetailDrawer, AgentSuggestionsPanel, DispatchAuditDrawer]) equal(Boolean(find(wb, (e) => e.type === C)), true);
equal(find(wb, (e) => e.type === ArchiveDecisionModal)?.props.planGoalId, "g2");
states = []; si = 0;
const workSearchWb = CollabWorkbench({ orgId: "o1", searchQuery: "Open Gateway", onSearchChange: () => {} });
deepEqual(Array.from(find(workSearchWb, (e) => e.type === WeeklyGantt).props.goalDetailsById.keys()), ["p1"]);
states = []; si = 0;
const focused = CollabWorkbench({ orgId: "o1", focusedProjectId: "p2", onSearchChange: () => {} });
equal(find(focused, (e) => e.type === WeeklyGantt)?.props.focusedProjectId, "p2");
equal(find(focused, (e) => e.type === ArchiveDecisionModal), null);
states = []; si = 0;
const qFiltered = CollabWorkbench({ orgId: "o1", quarter: "2027 Q1", onSearchChange: () => {} });
deepEqual(Array.from(find(qFiltered, (e) => e.type === WeeklyGantt).props.goalDetailsById.keys()), ["p2"]);
deepEqual(find(qFiltered, (e) => e.type === AgentSuggestionsPanel).props.visibleProjects.map((g) => g.id), ["p1", "p2"]);
states = []; si = 0; const auditNav = [];
const audWb = CollabWorkbench({ orgId: "o1", highlightedAuditId: OLD_AUDIT_UUID, quarter: "2026 Q4", onSearchChange: (s) => auditNav.push(s) });
const drawerEl = find(audWb, (e) => e.type === DispatchAuditDrawer);
equal(drawerEl.props.open, true);
equal(drawerEl.props.highlightedAuditId, OLD_AUDIT_UUID);
deepEqual(auditCalls, [OLD_AUDIT_UUID]);
deepEqual(drawerEl.props.items.map((a) => a.id), ["aud-1", OLD_AUDIT_UUID]);
drawerEl.props.onOpenChange(false);
deepEqual(auditNav[0], { quarter: "2026 Q4" });
states = []; si = 0;
const forbWb = CollabWorkbench({ orgId: "o1", highlightedAuditId: FORBIDDEN_UUID, onSearchChange: () => {} });
const forbDrawer = find(forbWb, (e) => e.type === DispatchAuditDrawer);
equal(forbDrawer.props.isForbidden, true);
deepEqual(forbDrawer.props.items, []);
const forbiddenTree = DispatchAuditDrawer({ open: true, onOpenChange: () => {}, items: [{ id: "aud-1", event_action: "collab.dispatch_adopted", action: "collab.dispatch_adopted", trigger: "wake_downstream", actor: "Admin", timestamp: "2026-12-09T00:00:00Z", mode: "suggest" }], isPending: false, isError: true, isForbidden: true, onRetry: () => {} });
equal(Boolean(find(forbiddenTree, (e) => e.props?.["data-testid"] === "dispatch-audit-not-found")), true);
equal(findAll(forbiddenTree, (e) => e.props?.["data-testid"] === "dispatch-audit-item").length, 0);
const { buildWeeklyGanttModel } = await import("./src/components/CommandCenter/weeklyGantt.ts");
const gdMap = new Map([["p1", p1Det], ["p2", p2Det], ["p3", p3Det]]);
const canManageProject = (pid, det) => { const g = det ?? gdMap.get(pid); return Boolean(g && g.status !== "completed" && g.status !== "cancelled" && g.can_manage); };
const model = buildWeeklyGanttModel({ goalDetailsById: gdMap, canManageProject });
for (const [wid, wantComplete] of [["work:w-open", true], ["work:w-done", false], ["work:w-ro", false], ["work:w-closed", false]]) {
  states = []; si = 0;
  const dt = BlockerDetailDrawer({ open: true, onOpenChange: () => {}, mode: "detail", onModeChange: () => {}, orgId: "o1", model, selectedRowId: wid, goalDetailsById: gdMap, onOpenAudit: () => {} });
  equal(Boolean(find(dt, (e) => e.props?.["data-testid"] === "blocker-mark-complete-btn")), wantComplete, wid);
}`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
