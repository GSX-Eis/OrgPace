import { deepEqual, equal } from "node:assert/strict"
import { describe, test } from "node:test"
import enCollab from "@/i18n/locales/en/collab.json"
import zhCollab from "@/i18n/locales/zh-CN/collab.json"
import * as wg from "./weeklyGantt.ts"

type WS = [string, string, string, string?]
const W0 = "2026-12-07"
const mk = (id: string, ws: WS[], pd = "2026-12-25", ow?: string) => ({
  det: {
    target_start: W0,
    target_end: "2026-12-25",
    id,
    title: id,
    owner_name: ow,
    works: ws.map(([wid, window_start, window_end, status = "open"]) => ({
      id: wid,
      title: wid,
      window_start,
      window_end,
      status,
    })),
  } as never,
  sg: {
    target_start: W0,
    target_end: "2026-12-25",
    goal_id: id,
    milestone_start: W0,
    milestone_end: pd,
    projected_delivery_date: pd,
    works: [],
  },
})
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
    equal(
      m8.months.map((m) => `${m.key}:${m.spanCols}`).join(","),
      "2026-12:4,2027-01:4",
    )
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

  test("C2: day positioning, clipping, deadline and completedBeforeWindow", () => {
    const ws: WS[] = [
      ["in", "2026-12-09", "2026-12-11"],
      ["clipL", "2026-12-01", "2026-12-09"],
      ["clipR", "2027-01-25", "2027-02-05"],
      ["old", "2026-11-23", "2026-11-27", "done"],
    ]
    const m = run([mk("p1", ws, "2027-01-31")])
    for (const [id, exp] of [
      ["in", "3.57:5.36:8.93:false:false:true:false"],
      ["clipL", "0.00:5.36:5.36:true:false:true:false"],
      ["clipR", "87.50:12.50:100.00:false:true:true:false"],
      ["old", "0.00:0.00:0.00:true:false:false:true"],
    ] as const) {
      const r = m.rows.find((x) => x.id === `work:${id}`)!
      equal(
        `${r.leftPct.toFixed(2)}:${r.widthPct.toFixed(2)}:${r.endEdgePct.toFixed(2)}:${r.clippedLeft}:${r.clippedRight}:${r.isVisible}:${r.completedBeforeWindow}`,
        exp,
      )
    }
    equal("completedAt" in m.rows.find((x) => x.id === "work:old")!, false)
    for (const [start, target, end, exp] of [
      ["2026-12-07", "2026-12-25", "2026-12-18", "33.93:21.43:0.00:0.00"],
      ["2026-12-14", "2026-12-11", "2026-12-18", "8.93:0.00:12.50:8.93"],
    ] as const) {
      const sg = {
        ...mk("px", [], end).sg,
        target_end: target,
        milestone_start: start,
        works: [
          {
            work_id: "w",
            goal_id: "px",
            milestone_start: start,
            milestone_end: end,
            people: [],
          },
        ],
      }
      const p = bld({
        scheduleOutput: { visibility_mode: "open", goals: [sg] },
      }).rows[0]!
      equal(
        [p.targetEndPct, p.widthPct, p.overdueLeftPct, p.overdueWidthPct]
          .map((v) => v?.toFixed(2))
          .join(":"),
        exp,
      )
    }
  })

  test("C3: summaries, default expansion, focus override & blocker filters", () => {
    const pA = mk("pA", [["a1", W0, "2026-12-29"]], "2026-12-29", "周岚")
    const pB = mk("pB", [["b1", W0, "2026-12-14"]], "2026-12-14", "苏芮")
    const pC = mk("pC", [
      ["c1", W0, "2026-12-10", "done"],
      ["c2", "2026-12-11", "2026-12-15"],
      ["c3", "2026-12-11", "2026-12-15", "cancelled"],
    ])
    const m = run([pA, pB, pC], {
      dependencyOutput: {
        visibility_mode: "open" as const,
        project_critical_paths: { pA: ["a1"], pB: ["b1"] },
        resource_conflicts: [
          {
            work_a: "b1",
            work_b: "c2",
            person_id: "e1",
            week_start: W0,
            overloaded: true,
          } as never,
        ],
      },
      projectLoads: [
        { project_id: "pA", title: "pA", visible_member_count: 6 },
      ],
    })
    for (const [id, exp] of [
      ["pA", "late:4:1:0:true:6:true"],
      ["pB", "atRisk:0:1:0:false:null:false"],
      ["pC", "normal:0:0:50:false:null:false"],
    ] as const) {
      const r = m.rows.find((x) => x.id === `proj:${id}`)!
      equal(
        `${r.statusKind}:${r.lateDays}:${r.blockerCount}:${r.progressPct}:${r.defaultExpanded}:${r.memberCount}:${(r.overdueWidthPct ?? 0) > 0}`,
        exp,
      )
    }
    const vis = (o?: wg.WeeklyVisibilityOptions) =>
      wg
        .getVisibleWeeklyRows(m.rows, o)
        .map((x) => x.id)
        .join(",")
    equal(vis(), "proj:pA,work:a1,proj:pB,proj:pC")
    equal(
      vis({ expandedProjects: { pB: false } }),
      "proj:pA,work:a1,proj:pB,proj:pC",
    )
    equal(
      vis({ focusedProjectId: "pB" }),
      "proj:pA,work:a1,proj:pB,work:b1,proj:pC",
    )
    equal(
      vis({ expandedProjects: { pB: false }, focusedProjectId: "pB" }),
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
    const asg = (o: Parameters<typeof wg.extractUnredactedAssignee>[0]) => {
      const r = wg.extractUnredactedAssignee(o)
      return `${r.name}|${r.initial}`
    }
    equal(
      asg({ people: [pe("redacted")], personNames: { redacted: "Leak" } }),
      "null|null",
    )
    equal(asg({ commitments: [cm] }), "null|null")
    equal(asg({ people: [pe("u1")], personNames: {} }), "null|null")
    equal(
      asg({
        people: [pe("e2", "co_design"), pe("e1")],
        personNames: { e1: "周岚", e2: "陆衡" },
      }),
      "周岚|周",
    )
    equal(wg.formatDateWithWeekday(W0, "zh-CN"), "12-07 周一")
    equal(wg.formatDateWithWeekday("2026-12-18", "en"), "Dec 18 (Fri)")
    const tip = wg.formatWeeklyWorkTooltip({
      title: "T",
      startIso: W0,
      endIso: "2026-12-18",
      durationDays: 12,
      locale: "zh-CN",
      assigneeName: null,
      formatDateRange: (s, e, d) => `${s} 至 ${e}（${d} 天）`,
      formatAssignee: (n) => `负责人：${n}`,
    })
    equal(
      tip.includes("12-07 周一 至 12-18 周五") && !tip.includes("负责人"),
      true,
    )
    const dpRows = run([
      mk(
        "p1",
        [
          ["w1", W0, "2026-12-10"],
          ["w2", "2026-12-14", "2026-12-18"],
        ],
        "2026-12-18",
      ),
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
    equal(
      wg.buildDependencyElbowPath(edges[0]!, [22, 62, 98]).startsWith("M "),
      true,
    )
    const blkM = run([mk("pb", [["wb", W0, "2026-12-18"]], "2026-12-18")], {
      redactedWorkLabel: "隐藏任务",
      dependencyOutput: {
        visibility_mode: "open" as const,
        project_critical_paths: { pb: ["wb"] },
        work_dependencies: [
          dep("redacted", "wb"),
          dep("redacted:2", "wb"),
          dep("ext-no-title", "wb"),
          dep("ext-with-title", "wb"),
        ],
        work_titles: { redacted: "LeakTitle", "ext-with-title": "跨部门前置" },
      },
    })
    const wb = blkM.rows.find((r) => r.workId === "wb")!
    deepEqual(
      wb.blockerReasons.map((r) =>
        r.kind === "dependency" ? r.sourceTitle : "",
      ),
      ["隐藏任务", "隐藏任务", "隐藏任务", "跨部门前置"],
    )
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
    deepEqual(
      Object.keys(zhCollab.ganttWeekly).sort(),
      Object.keys(enCollab.ganttWeekly).sort(),
    )
    equal(
      Object.values(enCollab.ganttWeekly).some((v) =>
        /[\u4e00-\u9fff]/.test(v),
      ),
      false,
    )
    equal(zhCollab.ganttWeekly.completedBefore, "‹ 窗前已完成")
    equal(enCollab.ganttWeekly.completedBefore, "‹ Done earlier")
    equal(zhCollab.ganttWeekly.completedBefore.includes("{{"), false)
    equal(enCollab.ganttWeekly.completedBefore.includes("{{"), false)
  })

  test("CB1-FE: started/done S2S unblocks while cancelled and mixed unmet predecessors block", () => {
    const dep = (
      s: string,
      t: string,
      kind: "finish_to_start" | "start_to_start",
    ) => ({
      relation_id: `${s}-${t}`,
      relation_type: "work_dependency" as const,
      source_id: s,
      target_id: t,
      kind,
    })
    const m = run(
      [
        mk("pS2S", [
          ["a", W0, "2026-12-09", "in_progress"],
          ["b", W0, "2026-12-09", "open"],
          ["c", W0, "2026-12-09", "cancelled"],
          ["d", W0, "2026-12-09", "open"],
          ["e", W0, "2026-12-09", "done"],
          ["f", W0, "2026-12-09", "open"],
        ]),
      ],
      {
        dependencyOutput: {
          visibility_mode: "open",
          project_critical_paths: { pS2S: ["a", "b", "c", "d", "e", "f"] },
          work_dependencies: [
            dep("a", "b", "start_to_start"),
            dep("c", "d", "finish_to_start"),
            dep("c", "f", "start_to_start"),
            dep("e", "f", "start_to_start"),
            dep("e", "b", "finish_to_start"),
          ],
        },
      },
    )
    const row = (id: string) => m.rows.find((r) => r.id === `work:${id}`)!
    deepEqual(
      [row("b").isBlocker, row("d").isBlocker, row("f").isBlocker],
      [false, true, true],
    )
    const mixed = run(
      [
        mk("pMix", [
          ["u1", W0, "2026-12-09", "done"],
          ["u2", W0, "2026-12-09", "open"],
          ["dn", W0, "2026-12-09", "open"],
        ]),
      ],
      {
        dependencyOutput: {
          visibility_mode: "open",
          project_critical_paths: { pMix: ["u1", "u2", "dn"] },
          work_dependencies: [
            dep("u1", "dn", "finish_to_start"),
            dep("u2", "dn", "start_to_start"),
          ],
        },
      },
    )
    deepEqual(mixed.rows.find((r) => r.id === "work:dn")?.blockerReasons, [
      { kind: "dependency", sourceTitle: "u2" },
    ])
  })

  test("NERE-2481 CB1: overdue-only project bars keep clickable span and accurate leftPct", () => {
    const pPast = bld({
      scheduleOutput: {
        visibility_mode: "open",
        goals: [
          {
            goal_id: "pPast",
            target_start: "2026-11-23",
            target_end: "2026-12-04",
            milestone_start: "2026-11-23",
            milestone_end: "2026-12-20",
            projected_delivery_date: "2026-12-20",
            works: [],
          },
        ],
      },
    }).rows[0]!
    deepEqual(
      [
        pPast.isVisible,
        pPast.leftPct,
        pPast.widthPct,
        pPast.overdueWidthPct,
        pPast.endEdgePct,
      ],
      [true, 0, 0, 25, 25],
    )

    const pAfter = bld({
      scheduleOutput: {
        visibility_mode: "open",
        goals: [
          {
            goal_id: "pAfter",
            target_start: "2026-12-07",
            target_end: "2026-12-11",
            milestone_start: "2026-12-14",
            milestone_end: "2026-12-18",
            projected_delivery_date: "2026-12-18",
            works: [],
          },
        ],
      },
    }).rows[0]!
    equal(pAfter.isVisible, true)
    equal(pAfter.leftPct, 12.5)
    equal(pAfter.leftPct, pAfter.overdueLeftPct)
    equal(
      Math.abs(
        pAfter.endEdgePct -
          ((pAfter.overdueLeftPct ?? 0) + (pAfter.overdueWidthPct ?? 0)),
      ) < 1e-9,
      true,
    )
    const scrolled = wg.computeDrawerScrollLeft({
      containerWidth: 806,
      drawerWidth: 400,
      barLeft: (pAfter.leftPct / 100) * 806,
      barRight: (pAfter.endEdgePct / 100) * 806,
      currentScrollLeft: 200,
    })
    equal(Math.round(scrolled * 100) / 100, 84.75)
  })
})
