import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { afterEach, describe, test } from "node:test"
import { QueryClient } from "@tanstack/react-query"
import i18n, { setLocale } from "@/i18n"
import { reconcileDispatchOverviewCache } from "../Collab/CollabWorkbench"
import { partitionSuggestions } from "./AgentSuggestionsPanel"
import {
  formatAuditAction,
  formatAuditTrigger,
  formatDispatchRole,
  formatSnapshot,
} from "./DispatchAuditDrawer"
import { fromScheduleAndDependency } from "./dailyGantt.ts"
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

  test("fromScheduleAndDependency preserves multi-project lanes and distinct planGoalIds (B1)", () => {
    const sg = (gid: string, wid: string) => ({
      goal_id: gid,
      target_start: "2026-12-01",
      target_end: "2026-12-14",
      milestone_start: "2026-12-01",
      milestone_end: "2026-12-14",
      projected_delivery_date: "2026-12-14",
      works: [
        {
          work_id: wid,
          milestone_start: "2026-12-01",
          milestone_end: "2026-12-05",
        },
      ],
    })
    const out = fromScheduleAndDependency({
      goalDetail: {
        id: "p1",
        title: "P1",
        status: "active",
        target_start: "2026-12-01",
        target_end: "2026-12-14",
        works: [
          {
            id: "w1",
            title: "W1",
            status: "open",
            window_start: "2026-12-01",
            window_end: "2026-12-05",
          },
        ],
      } as never,
      scheduleOutput: {
        visibility_mode: "open",
        goal_titles: { p1: "P1", p2: "P2" },
        work_titles: { w1: "W1", w2: "W2" },
        goals: [sg("p1", "w1"), sg("p2", "w2")],
      } as never,
      planGoalByProjectId: new Map([
        ["p1", "g1"],
        ["p2", "g2"],
      ]),
    })
    deepEqual(
      out.projects.map((p) => [p.id, p.title, p.plan_goal_id]),
      [
        ["p1", "P1", "g1"],
        ["p2", "P2", "g2"],
      ],
    )
  })

  test("reconcileDispatchOverviewCache updates stale audit/schedule without looping overview (B4)", async () => {
    const qc = new QueryClient()
    let a = 0,
      s = 0,
      ovInv = 0
    const ak = ["collab", "o1", "dispatch-audits"] as const
    const sk = ["collab", "o1", "goal", "p1", "schedule"] as const
    qc.setQueryDefaults(ak, {
      queryFn: async () => ({
        items: ++a === 1 ? [] : [{ id: "aud-1" }],
        count: a === 1 ? 0 : 1,
      }),
    })
    qc.setQueryDefaults(sk, {
      queryFn: async () => ({ status: ++s === 1 ? "open" : "in_progress" }),
    })
    const orig = qc.invalidateQueries.bind(qc)
    qc.invalidateQueries = ((f?: Parameters<typeof orig>[0]) => {
      if (
        f &&
        "queryKey" in f &&
        Array.isArray(f.queryKey) &&
        f.queryKey[2] === "dispatch-overview"
      )
        ovInv++
      return orig(f)
    }) as typeof qc.invalidateQueries
    await Promise.all([
      qc.fetchQuery({ queryKey: ak }),
      qc.fetchQuery({ queryKey: sk }),
    ])
    const prev = { suggestions: [] } as never
    const next = {
      suggestions: [
        {
          id: "s1",
          project_id: "p1",
          suggestion_kind: "wake_downstream",
          status: "auto_executed",
          audit_event_id: "aud-1",
          fingerprint: "f",
          action_summary: "W",
          created_at: "2026-12-09T00:00:00Z",
        },
      ],
    } as never
    equal(await reconcileDispatchOverviewCache(qc, "o1", prev, next), true)
    await Promise.all([
      qc.fetchQuery({ queryKey: ak }),
      qc.fetchQuery({ queryKey: sk }),
    ])
    deepEqual(qc.getQueryData(ak), { items: [{ id: "aud-1" }], count: 1 })
    deepEqual(qc.getQueryData(sk), { status: "in_progress" })
    equal(ovInv, 0)
    equal(await reconcileDispatchOverviewCache(qc, "o1", next, next), false)
  })

  test("CollabWorkbench resolves KR chip, search+click focus (B2), and unbound archive guard (B3)", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test"; import { equal } from "node:assert/strict";
const [R, RQ] = await Promise.all([import("react"), import("@tanstack/react-query")]);
let states = [], si = 0;
mock.module("react", () => ({ ...R, useState: (i) => { const x = si++; if (!(x in states)) states[x] = typeof i === "function" ? i() : i; return [states[x], (v) => { states[x] = typeof v === "function" ? v(states[x]) : v }]; }, useEffect: () => {}, useId: () => "id" }));
mock.module("@tanstack/react-query", () => ({ ...RQ, useQueryClient: () => ({ invalidateQueries: async () => {}, getQueryData: () => undefined }), useQuery: (o) => {
  const k = o.queryKey, gid = k[3] || "p1";
  const map = {
    goals: [{ id: "p1", title: "Alpha", status: "active", target_start: "2026-12-01", target_end: "2026-12-14", plan_goal_id: "g2" }, { id: "p2", title: "Beta", status: "active", target_start: "2026-12-01", target_end: "2026-12-14", plan_goal_id: null }],
    "plan-goals": { items: [{ id: "g1", kind: "north_star", title: "Unrelated NS", children: [] }, { id: "ns1", kind: "north_star", title: "NS", children: [{ id: "obj1", kind: "objective", title: "Obj", children: [{ id: "g2", kind: "key_result", title: "KR Deep Title", children: [] }] }] }] },
    "dispatch-overview": { project_loads: [{ project_id: "p1", title: "Alpha", visible_member_count: 2, full_percent: 50, blocked_percent: 0, free_percent: 50, auto_execute_enabled: true, member_dots: [{ employee_id: "e1", display_name: "Alice", status: "full", load_percent: 80 }] }], suggestions: [{ id: "s1", project_id: "p1", suggestion_kind: "wake_downstream", fingerprint: "fp1", status: "pending", action_summary: "Wake W2", created_at: "2026-12-09T00:00:00Z" }] },
    "dispatch-audits": { items: [], count: 0 },
    "collaborator-candidates": [],
  };
  return { isPending: false, isError: false, data: map[k[2]] ?? { id: gid, title: gid === "p2" ? "Beta" : "Alpha", status: "active", target_start: "2026-12-01", target_end: "2026-12-14", works: [], commitments: [] } };
}, useMutation: () => ({ isPending: false, isSuccess: false, error: null, reset: () => {}, mutate: () => {} }) }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
const [{ CollabWorkbench }, { CommandCenterTopbar }, { ProjectLoadListPanel }, { AgentSuggestionsPanel }, { DispatchAuditDrawer }, { ScheduleTab }, { ArchiveDecisionModal }] = await Promise.all(["Collab/CollabWorkbench", "CommandCenter/CommandCenterTopbar", "CommandCenter/ProjectLoadListPanel", "CommandCenter/AgentSuggestionsPanel", "CommandCenter/DispatchAuditDrawer", "Collab/ScheduleTab", "CommandCenter/ArchiveDecisionModal"].map((m) => import(\`./src/components/\${m}.tsx\`)));
const find = (n, p) => { if (!n || typeof n !== "object") return null; if (Array.isArray(n)) { for (const c of n) { const h = find(c, p); if (h) return h; } return null; } return p(n) ? n : find(n.props?.children, p); };
states = []; si = 0;
const wb = CollabWorkbench({ orgId: "o1", selectedGoalId: "g2", onSearchChange: () => {} });
const tb = find(wb, (e) => e.type === CommandCenterTopbar);
equal(tb.props.contextChip?.label, "KR Deep Title"); equal(tb.props.pendingSuggestionCount, 1);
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
equal(find(focused, (e) => e.type === ArchiveDecisionModal), null);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
