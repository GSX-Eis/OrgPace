import { deepEqual, equal } from "node:assert/strict"
import { afterEach, describe, test } from "node:test"
import type { GoalDetail } from "@/client"
import i18n, { setLocale } from "@/i18n"
import enCollab from "@/i18n/locales/en/collab.json"
import zhCollab from "@/i18n/locales/zh-CN/collab.json"
import * as bd from "./blockerDetail"
import { buildWeeklyGanttModel } from "./weeklyGantt.ts"

afterEach(() => setLocale("zh-CN", { invalidate: false }))

const W0 = "2026-12-07"
const mkDep = (s: string, t: string) => ({
  relation_id: `${s}-${t}`,
  relation_type: "work_dependency" as const,
  source_id: s,
  target_id: t,
  kind: "finish_to_start" as const,
})
const mkDot = (
  employee_id: string,
  display_name: string,
  status: "free" | "blocked" | "full",
  load_percent: number,
) => ({ employee_id, display_name, status, load_percent })
const mkSug = (id: string, project_id: string, work_id: string) => ({
  id,
  project_id,
  work_id,
  suggestion_kind: "load_rebalance" as const,
  fingerprint: id,
  status: "pending" as const,
  action_summary: id,
  created_at: "2026-12-10T00:00:00Z",
})
const wRows = [
  "w1|仓储接口改造|2026-12-07|2026-12-11|in_progress",
  "w2|分拣规则引擎联调|2026-12-07|2026-12-18|open",
  "w3|压测与灰度|2026-12-21|2026-12-29|open",
  "w4|已完成准备|2026-12-07|2026-12-09|done",
  "w5|已取消项|2026-12-07|2026-12-09|cancelled",
  "w6|常规绿色任务|2026-12-14|2026-12-18|open",
].map((r) => {
  const [id, title, window_start, window_end, status] = r.split("|")
  return { id, title, window_start, window_end, status }
})

function makeBase() {
  const gd = new Map<string, GoalDetail>([
    [
      "p1",
      {
        id: "p1",
        title: "华东仓配系统升级",
        target_start: W0,
        target_end: "2026-12-25",
        status: "active",
        owner_name: "周岚",
        plan_goal_id: "pg1",
        plan_goal_title: "仓配履约提速",
        can_manage: true,
        visibility_mode: "open",
        works: wRows,
      } as unknown as GoalDetail,
    ],
  ])
  const sched = {
    visibility_mode: "open" as const,
    person_names: { e1: "周岚", e2: "陆衡" },
    goals: [
      {
        goal_id: "p1",
        target_start: W0,
        target_end: "2026-12-25",
        milestone_start: W0,
        milestone_end: "2026-12-29",
        projected_delivery_date: "2026-12-29",
        works: wRows.slice(0, 2).map((w, i) => ({
          work_id: w.id!,
          goal_id: "p1",
          milestone_start: W0,
          milestone_end: w.window_end!,
          people: i
            ? [{ person_id: "e1", role_in_work: "execution", segments: [] }]
            : [],
        })),
      },
    ],
  }
  const dep = {
    visibility_mode: "open" as const,
    project_critical_paths: { p1: ["w1", "w2", "w3", "w4", "w5"] },
    work_dependencies: "w1:w2,w2:w3,w1:w4,w1:w5,w4:w6".split(",").map((e) => {
      const [s, t] = e.split(":")
      return mkDep(s!, t!)
    }),
  }
  const loads = [
    {
      project_id: "p1",
      title: "华东仓配系统升级",
      plan_goal_id: "pg1",
      owner_name: "周岚",
      visible_member_count: 2,
      member_dots: [mkDot("e1", "周岚", "free", 80)],
    },
  ]
  const sugs = [
    mkSug("s1", "p1", "w1"),
    mkSug("s2", "p1", "w2"),
    mkSug("s3", "p2", "wx"),
  ]
  const ctx = {
    goalDetailsById: gd,
    scheduleOutput: sched,
    dependencyOutput: dep,
    projectLoads: loads,
  }
  const bld = (ex?: Partial<Parameters<typeof buildWeeklyGanttModel>[0]>) =>
    buildWeeklyGanttModel({ windowStartIso: W0, ...ctx, ...ex })
  const model = bld()
  const drv = (
    id: string,
    ex?: Partial<Parameters<typeof bd.deriveBlockerDetail>[0]>,
  ) =>
    bd.deriveBlockerDetail({
      selectedRowId: id,
      model,
      ...ctx,
      suggestions: sugs,
      ...ex,
    })!
  return { gd, sched, sugs, model, bld, drv }
}

describe("CommandCenter blockerDetail", () => {
  test("C1: redacted department_scoped mode leaks zero hidden names or UUIDs", () => {
    const base = makeBase()
    const redDep = {
      visibility_mode: "department_scoped" as const,
      has_redacted_cross_department: true,
      has_cycle: true,
      project_critical_paths: { p1: ["w2"] },
      work_dependencies: [
        mkDep("redacted", "w2"),
        mkDep("w2", "redacted:hidden-uuid-99"),
      ],
    }
    const redSched = {
      ...base.sched,
      visibility_mode: "department_scoped" as const,
      has_redacted_cross_department: true,
      person_names: {},
    }
    const redLoads = [
      {
        project_id: "p1",
        title: "华东仓配系统升级",
        has_redacted_cross_department: true,
        member_dots: [
          mkDot("e1", "周岚", "free", 80),
          mkDot("redacted", "hidden-secret-name", "blocked", 95),
          mkDot("secret-uuid-1", "redacted:hidden", "full", 110),
        ],
      },
    ]
    const red = {
      scheduleOutput: redSched,
      dependencyOutput: redDep,
      projectLoads: redLoads,
    }
    const d = base.drv("work:w2", { model: base.bld(red), ...red })
    const ch = d.dependencyChain
    equal(d.assigneeName, null)
    equal(
      ch.hasCycle && ch.hasRedactedCrossDepartment && d.hasRedactedMembers,
      true,
    )
    deepEqual([ch.upstream.length, ch.downstream.length], [0, 0])
    deepEqual(
      d.memberLoads.map((x) => x.displayName),
      ["周岚"],
    )
    const raw = JSON.stringify([d.dependencyChain, d.memberLoads])
    for (const s of ["hidden-uuid-99", "hidden-secret-name", "secret-uuid-1"]) {
      equal(raw.includes(s), false)
    }
    for (const t of [null, undefined, "", "redacted", "redacted:x"]) {
      equal(bd.isRedactedToken(t), true)
    }
    equal(bd.isRedactedToken("e1"), false)
  })

  test("C2 & C3: permissions, planGoalId, project blockers (B1), terminal guards (B3)", () => {
    const base = makeBase()
    const ok = (x: unknown) => equal(x, true)
    const no = (x: unknown) => equal(x, false)
    const o = base.drv("work:w2")
    ok(
      o.isBlocker &&
        o.canMarkComplete &&
        o.canGoToPlanGoal &&
        o.canArchiveDecision,
    )
    deepEqual(
      o.dependencyChain.upstream.map((n) => n.workId),
      ["w1"],
    )
    deepEqual(
      o.dependencyChain.downstream.map((n) => n.workId),
      ["w3"],
    )
    const p = base.drv("proj:p1")
    const pRow = base.model.rows.find((r) => r.id === "proj:p1")!
    ok(
      pRow.isBlocker &&
        p.isBlocker &&
        p.status === "active" &&
        !p.canMarkComplete,
    )
    equal(p.ownerName, "周岚")
    ok(p.blockerReasons.some((r) => r.kind === "dependency"))
    ok(p.blockerReasons.some((r) => r.kind === "overdue"))
    const p1 = {
      ...base.gd.get("p1")!,
      plan_goal_id: null,
      plan_goal_title: null,
      can_manage: false,
    }
    const dRes = base.drv("work:w2", {
      goalDetailsById: new Map([["p1", p1]]),
      projectLoads: undefined,
      canManageOverride: false,
    })
    no(dRes.canMarkComplete || dRes.canArchiveDecision)
    ok(dRes.canGoToPlanGoal)
    const unbound = bd.deriveDrawerActionAvailability({
      kind: "work",
      workId: "w1",
      status: "in_progress",
      canManage: true,
      planGoalId: null,
    })
    equal(unbound.canGoToPlanGoal, true)
    equal(unbound.canArchiveDecision, false)
    equal(
      base.drv("work:w2", { visibleCanvasProjectIds: new Set(["other"]) })
        .canGoToPlanGoal,
      false,
    )
    equal(
      base.drv("work:w2", { visibleCanvasProjectIds: new Set(["p1"]) })
        .canGoToPlanGoal,
      true,
    )
    const rows =
      "work,open,1,pg1,111|work,in_progress,0,pg1,011|work,done,1,pg1,011|work,cancelled,1,,010|project,open,1,pg1,011"
    for (const r of rows.split("|")) {
      const [kind, status, cm, pg, exp] = r.split(",")
      const a = bd.deriveDrawerActionAvailability({
        kind: kind as "work" | "project",
        workId: "w1",
        status,
        canManage: cm === "1",
        planGoalId: pg || null,
      })
      equal(
        `${+a.canMarkComplete}${+a.canGoToPlanGoal}${+a.canArchiveDecision}`,
        exp,
      )
    }
    for (const tid of ["work:w4", "work:w5"]) {
      const dt = base.drv(tid)
      no(dt.isBlocker || dt.canMarkComplete || dt.blockerReasons.length > 0)
    }
    const ids = bd
      .deriveBlockerList(base.model.rows, base.sugs)
      .map((b) => b.workId)
    ok(
      ids.includes("w2") &&
        ids.includes("w3") &&
        !ids.includes("w4") &&
        !ids.includes("w5"),
    )
  })

  test("C4-C6: healthy fields (B3), missing schedule (B2), suggestions, delay_days & i18n", async () => {
    const base = makeBase()
    const g = base.drv("work:w6")
    equal(
      !g.isBlocker && g.canMarkComplete && g.projectImpact.lateDays === 4,
      true,
    )
    equal(g.projectImpact.statusKind, "late")
    deepEqual([g.startIso, g.endIso], ["2026-12-14", "2026-12-18"])
    deepEqual(
      g.dependencyChain.upstream.map((n) => [n.workId, n.status]),
      [["w4", "done"]],
    )
    deepEqual(
      g.memberLoads.map((m) => [m.displayName, m.loadPercent]),
      [["周岚", 80]],
    )
    const dNo = base.drv("proj:p1", {
      model: base.bld({
        scheduleOutput: undefined,
        dependencyOutput: undefined,
        projectLoads: undefined,
      }),
      scheduleOutput: undefined,
      dependencyOutput: undefined,
    })
    const imp = dNo.projectImpact
    deepEqual(
      [imp.targetEnd, imp.projectedDeliveryDate, imp.lateDays],
      ["2026-12-25", null, 0],
    )
    const f = base.drv("work:w2").relatedSuggestions
    deepEqual(
      f.map((s) => s.id),
      ["s2", "s1"],
    )
    equal(
      f.some((s) => s.project_id === "p2"),
      false,
    )
    for (const v of [0, -1, 1.5, 181, NaN, "0", "-3", "1.5", "181", "abc", ""])
      equal(bd.validateDelayDays(v), null)
    for (const r of [1, 180, "3", " 45 "] as const)
      equal(bd.validateDelayDays(r), Number(String(r).trim()))
    deepEqual(
      Object.keys(zhCollab.blockerDrawer).sort(),
      Object.keys(enCollab.blockerDrawer).sort(),
    )
    const vars = {
      count: 2,
      name: "A",
      title: "G",
      project: "P",
      projected: "9",
      target: "5",
      days: 4,
    }
    for (const loc of ["zh-CN", "en"] as const) {
      await setLocale(loc, { invalidate: false })
      for (const k of Object.keys(zhCollab.blockerDrawer)) {
        const val = String(i18n.t(`collab.blockerDrawer.${k}`, vars))
        equal(Boolean(val) && !val.includes("collab."), true)
      }
    }
  })
})
