import { deepEqual, equal } from "node:assert/strict"
import { describe, test } from "node:test"
import {
  buildDailyGanttModel,
  fromScheduleAndDependency,
} from "./dailyGantt.ts"

describe("CommandCenter dailyGantt", () => {
  test("C1: 1-day tasks, leap year Feb 29, and cross-month spans keep exact day width", () => {
    const m = buildDailyGanttModel({
      projects: [
        {
          id: "p1",
          title: "Leap",
          target_start: "2024-02-28",
          target_end: "2024-03-02",
          works: [
            {
              id: "w1",
              title: "Leap Day",
              window_start: "2024-02-29",
              window_end: "2024-02-29",
              status: "in_progress",
            },
            {
              id: "w2",
              title: "Cross Month",
              window_start: "2024-02-28",
              window_end: "2024-03-02",
              status: "open",
            },
          ],
        },
      ],
      todayIso: "2024-02-29",
    })
    deepEqual([m.isEmpty, m.totalDays, m.todayIndex], [false, 4, 1])
    deepEqual(
      m.months.map((x) => [x.key, x.spanCols]),
      [
        ["2024-02", 2],
        ["2024-03", 2],
      ],
    )
    const r = m.rows.find((x) => x.id === "work:w1")!
    deepEqual(
      [r.durationDays, r.leftPct, r.widthPct, Number.isNaN(r.widthPct)],
      [1, 25, 25, false],
    )
  })

  test("C2: degrades safely on empty projects, empty works, and inverted dates", () => {
    const empty = buildDailyGanttModel({ projects: [] })
    deepEqual([empty.isEmpty, empty.rows.length], [true, 0])
    const inv = buildDailyGanttModel({
      projects: [
        {
          id: "p0",
          title: "Empty",
          target_start: "2026-12-01",
          target_end: "2026-12-05",
          works: [],
        },
        {
          id: "p1",
          title: "Inv",
          target_start: "2026-12-01",
          target_end: "2026-12-05",
          works: [
            {
              id: "w1",
              title: "Bad",
              window_start: "2026-12-04",
              window_end: "2026-12-01",
            },
          ],
        },
      ],
    })
    const r = inv.rows.find((x) => x.id === "work:w1")!
    deepEqual(
      [r.durationDays, r.endIso, r.widthPct > 0, Number.isFinite(r.widthPct)],
      [1, "2026-12-04", true, true],
    )
  })

  test("C3: highlights critical path and marks red diamond only on blocked/overdue critical works", () => {
    const m = buildDailyGanttModel({
      projects: [
        {
          id: "p1",
          title: "Core",
          target_start: "2026-12-01",
          target_end: "2026-12-05",
          works: [
            {
              id: "w-up",
              title: "Up",
              window_start: "2026-12-01",
              window_end: "2026-12-02",
              status: "open",
            },
            {
              id: "w-cb",
              title: "Crit Blocked",
              window_start: "2026-12-03",
              window_end: "2026-12-07",
              status: "open",
            },
            {
              id: "w-nc",
              title: "Side",
              parent_work_id: "w-cb",
              window_start: "2026-12-03",
              window_end: "2026-12-08",
              status: "open",
            },
            {
              id: "w-cd",
              title: "Crit Done",
              window_start: "2026-12-01",
              window_end: "2026-12-06",
              status: "done",
            },
          ],
        },
      ],
      dependency: {
        criticalPathWorkIds: ["w-up", "w-cb", "w-cd"],
        workDependencies: [
          { source_id: "w-up", target_id: "w-cb", kind: "finish_to_start" },
          { source_id: "w-up", target_id: "w-nc", kind: "finish_to_start" },
        ],
        resourceConflicts: [
          {
            work_a: "w-nc",
            work_b: "w-up",
            person_id: "redacted",
            week_start: "2026-11-30",
            overloaded: true,
          },
        ],
      },
    })
    const [cb, nc, cd] = ["work:w-cb", "work:w-nc", "work:w-cd"].map(
      (id) => m.rows.find((r) => r.id === id)!,
    )
    deepEqual(
      [cb.isCritical, cb.isBlocker, cb.blockerReasons.map((b) => b.kind)],
      [true, true, ["overdue", "dependency"]],
    )
    deepEqual(
      [nc.level, nc.isCritical, nc.isBlocker, cd.isCritical, cd.isBlocker],
      [2, false, false, true, false],
    )
    equal(
      fromScheduleAndDependency({
        scheduleOutput: { visibility_mode: "open", goals: [] },
        dependencyOutput: null,
      }).projects.length,
      0,
    )
  })
})
