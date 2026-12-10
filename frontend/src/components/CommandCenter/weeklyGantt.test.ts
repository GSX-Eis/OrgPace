import { deepEqual, equal } from "node:assert/strict"
import { describe, test } from "node:test"
import enCollab from "@/i18n/locales/en/collab.json"
import zhCollab from "@/i18n/locales/zh-CN/collab.json"
import * as wg from "./weeklyGantt.ts"

type WS = [string, string, string, string?]
const W0 = "2026-12-07"
const mk = (id: string, ws: WS[], pd = "2026-12-25", ow?: string) => {
  const base = { target_start: W0, target_end: "2026-12-25" }
  const works = ws.map(([wid, window_start, window_end, status = "open"]) => ({
    id: wid,
    title: wid,
    window_start,
    window_end,
    status,
  }))
  return {
    det: { ...base, id, title: id, owner_name: ow, works } as never,
    sg: {
      ...base,
      goal_id: id,
      milestone_start: W0,
      milestone_end: pd,
      projected_delivery_date: pd,
      works: [],
    },
  }
}
const bld = (o: wg.BuildWeeklyGanttInput) =>
  wg.buildWeeklyGanttModel({ windowStartIso: W0, ...o })
const run = (
  ps: ReturnType<typeof mk>[],
  ex?: Partial<wg.BuildWeeklyGanttInput>,
) =>
  bld({
    goalDetailsById: new Map(ps.map((x) => [x.sg.goal_id, x.det])),
    scheduleOutput: { visibility_mode: "open", goals: ps.map((x) => x.sg) },
    ...ex,
  })
const asg = (o: Parameters<typeof wg.extractUnredactedAssignee>[0]) => {
  const r = wg.extractUnredactedAssignee(o)
  return `${r.name}|${r.initial}`
}

describe("CommandCenter weeklyGantt", () => {
  test("C1: cross-year 8-week grid & pagination", () => {
    for (const weekSpan of [4, 8, 12] as wg.WeeklySpan[]) {
      const m = bld({ weekSpan })
      const cols = m.months.reduce((a, x) => a + x.spanCols, 0)
      equal(
        `${m.weeks.length},${m.totalDays},${cols}`,
        `${weekSpan},${weekSpan * 7},${weekSpan}`,
      )
    }
    const m8 = bld({ weekSpan: 8, todayIso: "2026-12-10" })
    const mHdr = m8.months.map((m) => `${m.key}:${m.spanCols}`).join(",")
    equal(mHdr, "2026-12:4,2027-01:4")
    equal(wg.formatWeekColLabel(m8.weeks[0]!.startIso, "zh-CN"), "12-07 周")
    equal(wg.formatWeekColLabel(m8.weeks[0]!.startIso, "en"), "Dec 7")
    equal(
      m8.weeks.some((w) => w.startIso.includes("W50")),
      false,
    )
    equal(wg.alignMondayIso("2026-12-10"), W0)
    equal(wg.shiftWindowMonday(W0, -1), "2026-11-30")
    equal(wg.shiftWindowMonday(W0, 1), "2026-12-14")
    equal(m8.todayPct, (3.5 / 56) * 100)
  })

  test("C2: day positioning, clipping, and completedBeforeWindow", () => {
    const ws: WS[] = [
      ["in", "2026-12-09", "2026-12-11"],
      ["clipL", "2026-12-01", "2026-12-09"],
      ["clipR", "2027-01-25", "2027-02-05"],
      ["old", "2026-11-23", "2026-11-27", "done"],
    ]
    const m = run([mk("p1", ws, "2027-01-31")])
    const sig = (id: string) => {
      const r = m.rows.find((x) => x.id === `work:${id}`)!
      return `${r.leftPct.toFixed(2)}:${r.widthPct.toFixed(2)}:${r.endEdgePct.toFixed(2)}:${r.clippedLeft}:${r.clippedRight}:${r.isVisible}:${r.completedBeforeWindow}`
    }
    equal(sig("in"), "3.57:5.36:8.93:false:false:true:false")
    equal(sig("clipL"), "0.00:5.36:5.36:true:false:true:false")
    equal(sig("clipR"), "87.50:12.50:100.00:false:true:true:false")
    equal(sig("old"), "0.00:0.00:0.00:true:false:false:true")
  })

  test("C3: summaries, default expansion, focus & blocker filters", () => {
    const pA = mk("pA", [["a1", W0, "2026-12-29"]], "2026-12-29", "周岚")
    const pB = mk("pB", [["b1", W0, "2026-12-14"]], "2026-12-14", "苏芮")
    const pC = mk("pC", [
      ["c1", W0, "2026-12-10", "done"],
      ["c2", "2026-12-11", "2026-12-15"],
      ["c3", "2026-12-11", "2026-12-15", "cancelled"],
    ])
    const rc = {
      work_a: "b1",
      work_b: "c2",
      person_id: "e1",
      week_start: W0,
      overloaded: true,
    } as never
    const depOut = {
      visibility_mode: "open" as const,
      project_critical_paths: { pA: ["a1"], pB: ["b1"] },
      resource_conflicts: [rc],
    }
    const m = run([pA, pB, pC], {
      dependencyOutput: depOut,
      projectLoads: [
        { project_id: "pA", title: "pA", visible_member_count: 6 },
      ],
    })
    const sum = (id: string) => {
      const r = m.rows.find((x) => x.id === `proj:${id}`)!
      return `${r.statusKind}:${r.lateDays}:${r.blockerCount}:${r.progressPct}:${r.defaultExpanded}:${r.memberCount}:${(r.overdueWidthPct ?? 0) > 0}`
    }
    equal(sum("pA"), "late:4:1:0:true:6:true")
    equal(sum("pB"), "atRisk:0:1:0:false:null:false")
    equal(sum("pC"), "normal:0:0:50:false:null:false")
    const vis = (o?: wg.WeeklyVisibilityOptions) =>
      wg
        .getVisibleWeeklyRows(m.rows, o)
        .map((x) => x.id)
        .join(",")
    equal(vis(), "proj:pA,work:a1,proj:pB,proj:pC")
    equal(
      vis({ focusedProjectId: "pB" }),
      "proj:pA,work:a1,proj:pB,work:b1,proj:pC",
    )
    equal(vis({ onlyBlockers: true }), "proj:pA,work:a1,proj:pB,work:b1")
  })

  test("C4: redaction on assignee, tooltips, and dependency lines", () => {
    const pe = (person_id: string, role_in_work = "execution") => ({
      person_id,
      role_in_work,
    })
    const cm = {
      employee_id: "e1",
      employee_name: "X",
      role_in_work: "execution",
      person_redacted: true,
    }
    const leak = { redacted: "Leak" }
    const names = { e1: "周岚", e2: "陆衡" }
    equal(asg({ people: [pe("redacted")], personNames: leak }), "null|null")
    equal(asg({ commitments: [cm] }), "null|null")
    equal(asg({ people: [pe("u1")], personNames: {} }), "null|null")
    equal(
      asg({ people: [pe("e2", "co_design"), pe("e1")], personNames: names }),
      "周岚|周",
    )
    equal(wg.formatDateWithWeekday(W0, "zh-CN"), "12-07 周一")
    equal(wg.formatDateWithWeekday("2026-12-18", "en"), "Dec 18 (Fri)")
    const fmtD = (s: string, e: string, d: number) => `${s} 至 ${e}（${d} 天）`
    const tip = wg.formatWeeklyWorkTooltip({
      title: "T",
      startIso: W0,
      endIso: "2026-12-18",
      durationDays: 12,
      locale: "zh-CN",
      assigneeName: null,
      formatDateRange: fmtD,
      formatAssignee: (n) => `负责人：${n}`,
    })
    equal(
      tip.includes("12-07 周一 至 12-18 周五") && !tip.includes("负责人"),
      true,
    )
    const w12: WS[] = [
      ["w1", W0, "2026-12-10"],
      ["w2", "2026-12-14", "2026-12-18"],
    ]
    const dpRows = run([
      mk("p1", w12, "2026-12-18"),
      mk("p2", [["w3", "2026-12-14", "2026-12-18"]]),
    ]).rows
    const vis = wg.getVisibleWeeklyRows(dpRows, {
      expandedProjects: { p1: true },
    })
    const dep = (s: string, t: string) =>
      ({
        relation_id: s,
        relation_type: "work_dependency",
        source_id: s,
        target_id: t,
        kind: "finish_to_start",
      }) as const
    const edges = wg.buildWeeklyDependencyLines(vis, [
      dep("w1", "w2"),
      dep("redacted", "w2"),
      dep("w1", "w3"),
    ])
    equal(edges.map((e) => e.sourceWorkId).join(","), "w1")
    const path = wg.buildDependencyElbowPath(edges[0]!, [22, 62, 98])
    equal(path.startsWith("M "), true)
  })

  test("C5: computeDrawerScrollLeft & i18n parity", () => {
    const scr = (
      o: Partial<Parameters<typeof wg.computeDrawerScrollLeft>[0]>,
    ) =>
      wg.computeDrawerScrollLeft({
        containerWidth: 806,
        drawerWidth: 400,
        barLeft: 620,
        barRight: 760,
        ...o,
      })
    const s0 = scr({})
    equal(s0 >= 0 && 620 - s0 >= 0 && 760 - s0 <= 406, true)
    equal(scr({ barLeft: 40, barRight: 180 }), 0)
    equal(scr({ barLeft: 20, barRight: 100, currentScrollLeft: 200 }), 4)
    equal(scr({ scrollWidth: 1000 }), 194)
    const keys = (o: object) => Object.keys(o).sort()
    deepEqual(keys(zhCollab.ganttWeekly), keys(enCollab.ganttWeekly))
    const enVals = Object.values(enCollab.ganttWeekly)
    equal(
      enVals.some((v) => /[\u4e00-\u9fff]/.test(v)),
      false,
    )
  })
})
