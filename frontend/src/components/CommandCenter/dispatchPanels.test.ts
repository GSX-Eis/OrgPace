import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { afterEach, describe, test } from "node:test"
import i18n, { setLocale } from "@/i18n"
import { partitionSuggestions } from "./AgentSuggestionsPanel"
import {
  formatAuditAction,
  formatAuditTrigger,
  formatDispatchRole,
  formatSnapshot,
} from "./DispatchAuditDrawer"
import { normalizeLoadSegments } from "./ProjectLoadListPanel"

afterEach(() => setLocale("zh-CN", { invalidate: false }))

const SAFE_ROLES = [
  "project_owner",
  "assignee",
  "moved_member",
  "source_owner",
  "target_owner",
  "member",
  "manager",
  "affected_member",
  "owner",
] as const

describe("CommandCenter dispatch panels & helpers", () => {
  test("normalizeLoadSegments clamps bounds and handles empty/zero member projects", () => {
    deepEqual(normalizeLoadSegments(undefined), {
      full: 0,
      blocked: 0,
      free: 0,
      count: 0,
    })
    deepEqual(
      normalizeLoadSegments({
        project_id: "p1",
        title: "P1",
        visible_member_count: 0,
        full_percent: 50,
        blocked_percent: 25,
        free_percent: 25,
      }),
      { full: 0, blocked: 0, free: 0, count: 0 },
    )
    deepEqual(
      normalizeLoadSegments({
        project_id: "p1",
        title: "P1",
        visible_member_count: 3,
        full_percent: 120,
        blocked_percent: 30,
        free_percent: -10,
      }),
      { full: 100, blocked: 0, free: 0, count: 3 },
    )
    deepEqual(
      normalizeLoadSegments({
        project_id: "p1",
        title: "P1",
        visible_member_count: 4,
        full_percent: 50,
        blocked_percent: 25,
        free_percent: 25,
      }),
      { full: 50, blocked: 25, free: 25, count: 4 },
    )
  })

  test("partitionSuggestions filters by visible projects and counts all pending suggestions", () => {
    const base = {
      project_id: "p1",
      suggestion_kind: "wake_downstream" as const,
      fingerprint: "f1",
      action_summary: "Wake",
      created_at: "2026-12-09T00:00:00Z",
    }
    const sugs = [
      { ...base, id: "s1", project_id: "p1", status: "pending" as const },
      { ...base, id: "s2", project_id: "p2", status: "pending" as const },
      { ...base, id: "s3", project_id: "p1", status: "auto_executed" as const },
      { ...base, id: "s4", project_id: "p1", status: "ignored" as const },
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
      for (const trg of [
        "wake_downstream",
        "critical_path_blocker",
        "load_rebalance",
        "auto_execute_toggle",
      ]) {
        const lbl = formatAuditTrigger(trg, i18n.t)
        equal(Boolean(lbl) && !lbl.includes("collab.") && lbl !== trg, true)
      }
    }
    equal(formatSnapshot(null), "—")
    equal(formatSnapshot({}), "—")
    equal(
      formatSnapshot({ status: "in_progress", alloc: 50 }),
      "status: in_progress · alloc: 50",
    )
  })

  test("CollabWorkbench resolves 3-level KR context chip and mounts 3-column command center panels", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test"; import { equal } from "node:assert/strict";
const [R, RQ] = await Promise.all([import("react"), import("@tanstack/react-query")]);
let states = [], si = 0;
mock.module("react", () => ({ ...R, useState: (i) => { const x = si++; if (!(x in states)) states[x] = typeof i === "function" ? i() : i; return [states[x], (v) => { states[x] = typeof v === "function" ? v(states[x]) : v }]; }, useEffect: () => {}, useId: () => "id" }));
mock.module("@tanstack/react-query", () => ({ ...RQ, useQueryClient: () => ({ invalidateQueries: async () => {} }), useQuery: (o) => {
  const k = o.queryKey;
  if (k[2] === "goals") return { isPending: false, isError: false, data: [{ id: "p1", title: "Alpha", status: "active", target_start: "2026-12-01", target_end: "2026-12-14", plan_goal_id: "kr1" }] };
  if (k[2] === "plan-goals") return { isPending: false, isError: false, data: { items: [{ id: "ns1", kind: "north_star", title: "NS", children: [{ id: "obj1", kind: "objective", title: "Obj", children: [{ id: "kr1", kind: "key_result", title: "KR Deep Title", children: [] }] }] }] } };
  if (k[2] === "dispatch-overview") return { isPending: false, isError: false, data: { project_loads: [{ project_id: "p1", title: "Alpha", visible_member_count: 2, full_percent: 50, blocked_percent: 0, free_percent: 50, auto_execute_enabled: true, member_dots: [{ employee_id: "e1", display_name: "Alice", status: "full", load_percent: 80 }] }], suggestions: [{ id: "s1", project_id: "p1", suggestion_kind: "wake_downstream", fingerprint: "fp1", status: "pending", action_summary: "Wake W2", created_at: "2026-12-09T00:00:00Z" }] } };
  if (k[2] === "dispatch-audits") return { isPending: false, isError: false, data: { items: [], count: 0 } };
  if (k[2] === "collaborator-candidates") return { isPending: false, isError: false, data: [] };
  return { isPending: false, isError: false, data: { id: "p1", title: "Alpha", status: "active", target_start: "2026-12-01", target_end: "2026-12-14", works: [], commitments: [] } };
}, useMutation: () => ({ isPending: false, isSuccess: false, error: null, reset: () => {}, mutate: () => {} }) }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
const [{ CollabWorkbench }, { CommandCenterTopbar }, { ProjectLoadListPanel }, { AgentSuggestionsPanel }, { DispatchAuditDrawer }] = await Promise.all([
  import("./src/components/Collab/CollabWorkbench.tsx"),
  import("./src/components/CommandCenter/CommandCenterTopbar.tsx"),
  import("./src/components/CommandCenter/ProjectLoadListPanel.tsx"),
  import("./src/components/CommandCenter/AgentSuggestionsPanel.tsx"),
  import("./src/components/CommandCenter/DispatchAuditDrawer.tsx"),
]);
const find = (n, p) => { if (!n || typeof n !== "object") return null; if (Array.isArray(n)) { for (const c of n) { const h = find(c, p); if (h) return h; } return null; } if (p(n)) return n; return find(n.props?.children, p); };
const wb = CollabWorkbench({ orgId: "o1", selectedGoalId: "kr1", onSearchChange: () => {} });
const tb = find(wb, (e) => e.type === CommandCenterTopbar);
equal(tb.props.contextChip?.label, "KR Deep Title");
equal(tb.props.pendingSuggestionCount, 1);
equal(Boolean(find(wb, (e) => e.type === ProjectLoadListPanel)), true);
equal(Boolean(find(wb, (e) => e.type === AgentSuggestionsPanel)), true);
equal(Boolean(find(wb, (e) => e.type === DispatchAuditDrawer)), true);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
