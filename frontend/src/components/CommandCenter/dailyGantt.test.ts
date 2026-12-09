import { deepEqual, equal } from "node:assert/strict"
import { describe, test } from "node:test"
import {
  buildDailyGanttModel,
  type DailyGanttWorkInput,
  fromScheduleAndDependency,
} from "./dailyGantt.ts"

const span = { window_start: "2026-12-02", window_end: "2026-12-04" }
const w = (
  id: string,
  window_start: string,
  window_end: string,
  status = "open",
  parent_work_id?: string,
): DailyGanttWorkInput => ({
  id,
  title: id,
  window_start,
  window_end,
  status,
  parent_work_id,
})
const mk = (
  works: DailyGanttWorkInput[],
  target_end = "2026-12-10",
  target_start = "2026-12-01",
) => [{ id: "p", title: "P", target_start, target_end, works }]

describe("CommandCenter dailyGantt", () => {
  test("C1: 1-day tasks, leap year Feb 29, and cross-month spans keep exact day width", () => {
    const m = buildDailyGanttModel({
      projects: mk(
        [
          w("w1", "2024-02-29", "2024-02-29", "in_progress"),
          w("w2", "2024-02-28", "2024-03-02"),
        ],
        "2024-03-02",
        "2024-02-28",
      ),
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
        ...mk([], "2026-12-05"),
        ...mk([w("w1", "2026-12-04", "2026-12-01")], "2026-12-05"),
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
      projects: mk(
        [
          w("w-up", "2026-12-01", "2026-12-02"),
          w("w-cb", "2026-12-03", "2026-12-07"),
          w("w-nc", "2026-12-03", "2026-12-08", "open", "w-cb"),
          w("w-cd", "2026-12-01", "2026-12-06", "done"),
        ],
        "2026-12-05",
      ),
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
      }).dependency,
      undefined,
    )
  })

  test("started start-to-start predecessor does not block", () => {
    const m = buildDailyGanttModel({
      projects: mk([
        { id: "a", title: "A", status: "in_progress", ...span },
        { id: "b", title: "B", status: "in_progress", ...span },
      ]),
      dependency: {
        criticalPathWorkIds: ["a", "b"],
        workDependencies: [
          { source_id: "a", target_id: "b", kind: "start_to_start" },
        ],
      },
    })
    const b = m.rows.find((r) => r.id === "work:b")!
    deepEqual([b.isCritical, b.isBlocker, b.blockerReasons], [true, false, []])
  })

  test("all legal nested critical work remains visible", () => {
    const m = buildDailyGanttModel({
      projects: mk([
        { id: "a", title: "A", ...span },
        { id: "b", title: "B", parent_work_id: "a", ...span },
        { id: "c", title: "C", parent_work_id: "b", ...span },
        { id: "d", title: "D", parent_work_id: "c", ...span },
      ]),
      dependency: { criticalPathWorkIds: ["c", "d"] },
    })
    deepEqual(
      m.rows.filter((r) => r.isCritical).map((r) => r.id),
      ["work:c", "work:d"],
    )
    equal(m.rows.length, 5)
    deepEqual(m.rows.find((r) => r.id === "work:d")?.ancestorIds, [
      "proj:p",
      "work:a",
      "work:b",
      "work:c",
    ])
  })
})
