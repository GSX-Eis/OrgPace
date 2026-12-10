import { deepEqual, equal } from "node:assert/strict"
import { afterEach, describe, test } from "node:test"
import type { GoalDetail } from "@/client"
import i18n, { setLocale } from "@/i18n"
import enCollab from "@/i18n/locales/en/collab.json"
import zhCollab from "@/i18n/locales/zh-CN/collab.json"
import * as bd from "./blockerDetail"
import { buildWeeklyGanttModel } from "./weeklyGantt"

afterEach(() => setLocale("zh-CN", { invalidate: false }))

const W0 = "2026-12-07"
const mkW = (id: string, title: string, s: string, e: string, st = "open") => ({
  id,
  title,
  window_start: s,
  window_end: e,
  work_kind: "execution" as const,
  status: st,
})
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
const mkDep = (id: string, s: string, t: string) => ({
  relation_id: id,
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

function makeBase() {
  const goalDetails = new Map<string, GoalDetail>([
    [
      "p1",
      {
        id: "p1",
        title: "华东仓配系统升级",
        description: "",
        target_start: W0,
        target_end: "2026-12-25",
        priority: 1,
        status: "active",
        owner_name: "周岚",
        origin: "web",
        revision: 1,
        created_at: "2026-12-01T00:00:00Z",
        plan_goal_id: "pg1",
        plan_goal_title: "仓配履约提速",
        can_manage: true,
        visibility_mode: "open",
        works: [
          mkW("w1", "仓储接口改造", W0, "2026-12-11", "in_progress"),
          mkW("w2", "分拣规则引擎联调", W0, "2026-12-18"),
          mkW("w3", "压测与灰度", "2026-12-21", "2026-12-29"),
          mkW("w4", "已完成准备", W0, "2026-12-09", "done"),
          mkW("w5", "已取消项", W0, "2026-12-09", "cancelled"),
          mkW("w6", "常规绿色任务", "2026-12-14", "2026-12-18"),
        ],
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
        works: [
          {
            work_id: "w1",
            goal_id: "p1",
            milestone_start: W0,
            milestone_end: "2026-12-11",
            people: [],
          },
          {
            work_id: "w2",
            goal_id: "p1",
            milestone_start: W0,
            milestone_end: "2026-12-18",
            people: [
              { person_id: "e1", role_in_work: "execution", segments: [] },
            ],
          },
        ],
      },
    ],
  }
  const dep = {
    visibility_mode: "open" as const,
    project_critical_paths: { p1: ["w1", "w2", "w3"] },
    work_dependencies: [mkDep("r1", "w1", "w2"), mkDep("r2", "w2", "w3")],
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
  const model = buildWeeklyGanttModel({
    windowStartIso: W0,
    goalDetailsById: goalDetails,
    scheduleOutput: sched,
    dependencyOutput: dep,
    projectLoads: loads,
  })
  const drv = (
    selectedRowId: string,
    ex?: Partial<Parameters<typeof bd.deriveBlockerDetail>[0]>,
  ) =>
    bd.deriveBlockerDetail({
      selectedRowId,
      model,
      goalDetailsById: goalDetails,
      scheduleOutput: sched,
      dependencyOutput: dep,
      projectLoads: loads,
      suggestions: sugs,
      ...ex,
    })!
  return { goalDetails, sched, dep, loads, sugs, model, drv }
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
        mkDep("rx", "redacted", "w2"),
        mkDep("ry", "w2", "redacted:hidden-uuid-99"),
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
    const m = buildWeeklyGanttModel({
      windowStartIso: W0,
      goalDetailsById: base.goalDetails,
      scheduleOutput: redSched,
      dependencyOutput: redDep,
      projectLoads: redLoads,
      redactedPersonLabel: "跨部门成员（已脱敏）",
      redactedWorkLabel: "跨部门平行工作（已脱敏）",
    })
    const d = base.drv("work:w2", {
      model: m,
      scheduleOutput: redSched,
      dependencyOutput: redDep,
      projectLoads: redLoads,
    })
    equal(d.assigneeName, null)
    equal(
      d.dependencyChain.hasCycle &&
        d.dependencyChain.hasRedactedCrossDepartment &&
        d.hasRedactedMembers,
      true,
    )
    deepEqual(
      [d.dependencyChain.upstream.length, d.dependencyChain.downstream.length],
      [0, 0],
    )
    deepEqual(
      d.memberLoads.map((x) => x.displayName),
      ["周岚"],
    )
    const raw = JSON.stringify({
      chain: d.dependencyChain,
      members: d.memberLoads,
    })
    equal(
      raw.includes("hidden-uuid-99") ||
        raw.includes("hidden-secret-name") ||
        raw.includes("secret-uuid-1"),
      false,
    )
    for (const tok of [null, undefined, "", "redacted", "redacted:abc"])
      equal(bd.isRedactedToken(tok), true)
    equal(bd.isRedactedToken("e1"), false)
  })

  test("C2 & C3: permissions, planGoalId binding, and terminal done/cancelled guards", () => {
    const base = makeBase()
    const dOpen = base.drv("work:w2")
    equal(
      dOpen.isBlocker &&
        dOpen.canMarkComplete &&
        dOpen.canGoToPlanGoal &&
        dOpen.canArchiveDecision,
      true,
    )
    deepEqual(
      dOpen.dependencyChain.upstream.map((n) => n.workId),
      ["w1"],
    )
    deepEqual(
      dOpen.dependencyChain.downstream.map((n) => n.workId),
      ["w3"],
    )
    const noPlanMap = new Map([
      [
        "p1",
        {
          ...base.goalDetails.get("p1")!,
          plan_goal_id: null,
          plan_goal_title: null,
          can_manage: false,
        },
      ],
    ])
    const dRes = base.drv("work:w2", {
      goalDetailsById: noPlanMap,
      projectLoads: undefined,
      canManageOverride: false,
    })
    equal(
      dRes.canMarkComplete || dRes.canGoToPlanGoal || dRes.canArchiveDecision,
      false,
    )
    for (const [kind, status, canManage, planGoalId, exp] of [
      ["work", "open", true, "pg1", "true:true:true"],
      ["work", "in_progress", false, "pg1", "false:true:true"],
      ["work", "done", true, "pg1", "false:true:true"],
      ["work", "cancelled", true, null, "false:false:false"],
      ["project", "open", true, "pg1", "false:true:true"],
    ] as const) {
      const a = bd.deriveDrawerActionAvailability({
        kind,
        workId: "w1",
        status,
        canManage,
        planGoalId,
      })
      equal(
        `${a.canMarkComplete}:${a.canGoToPlanGoal}:${a.canArchiveDecision}`,
        exp,
      )
    }
    for (const tid of ["work:w4", "work:w5"]) {
      const dt = base.drv(tid)
      equal(dt.isBlocker || dt.canMarkComplete, false)
      equal(dt.blockerReasons.length, 0)
    }
    const listIds = bd
      .deriveBlockerList(base.model.rows, base.sugs)
      .map((b) => b.workId)
    equal(listIds.includes("w2") && listIds.includes("w3"), true)
    equal(listIds.includes("w4") || listIds.includes("w5"), false)
  })

  test("C4, C5 & C6: non-blocker item, suggestion filtering, delay_days validation & bilingual i18n", async () => {
    const base = makeBase()
    const dProj = base.drv("proj:p1")
    equal(
      dProj.kind === "project" &&
        dProj.ownerName === "周岚" &&
        !dProj.canMarkComplete &&
        dProj.relatedSuggestions.length === 2,
      true,
    )
    const dGreen = base.drv("work:w6")
    equal(dGreen.isBlocker, false)
    equal(
      dGreen.canMarkComplete &&
        dGreen.projectImpact.lateDays === 4 &&
        dGreen.projectImpact.statusKind === "late",
      true,
    )
    const filtered = base.drv("work:w2").relatedSuggestions
    deepEqual(
      filtered.map((s) => s.id),
      ["s2", "s1"],
    )
    equal(
      filtered.some((s) => s.project_id === "p2"),
      false,
    )
    for (const bad of [
      0,
      -1,
      1.5,
      181,
      NaN,
      "0",
      "-3",
      "1.5",
      "181",
      "abc",
      "",
    ])
      equal(bd.validateDelayDays(bad), null)
    for (const [raw, exp] of [
      [1, 1],
      [180, 180],
      ["3", 3],
      [" 45 ", 45],
    ] as const)
      equal(bd.validateDelayDays(raw), exp)
    deepEqual(
      Object.keys(zhCollab.blockerDrawer).sort(),
      Object.keys(enCollab.blockerDrawer).sort(),
    )
    for (const loc of ["zh-CN", "en"] as const) {
      await setLocale(loc, { invalidate: false })
      for (const k of Object.keys(zhCollab.blockerDrawer)) {
        const val = i18n.t(`collab.blockerDrawer.${k}`, {
          count: 2,
          name: "A",
          title: "G",
          project: "P",
          projected: "12-29",
          target: "12-25",
          days: 4,
        })
        equal(Boolean(val) && !val.includes("collab."), true)
      }
    }
  })
})
