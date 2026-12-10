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

  test("started/done S2S unblocks while cancelled and mixed unmet predecessors block (CB1-FE)", () => {
    const m = buildDailyGanttModel({
      projects: mk([
        w("a", "2026-12-02", "2026-12-04", "in_progress"),
        w("b", "2026-12-02", "2026-12-04", "open"),
        w("c", "2026-12-02", "2026-12-04", "cancelled"),
        w("d", "2026-12-02", "2026-12-04", "open"),
        w("e", "2026-12-02", "2026-12-04", "done"),
        w("f", "2026-12-02", "2026-12-04", "open"),
      ]),
      dependency: {
        criticalPathWorkIds: ["a", "b", "c", "d", "e", "f"],
        workDependencies: [
          { source_id: "a", target_id: "b", kind: "start_to_start" },
          { source_id: "c", target_id: "d", kind: "finish_to_start" },
          { source_id: "c", target_id: "f", kind: "start_to_start" },
          { source_id: "e", target_id: "f", kind: "start_to_start" },
          { source_id: "e", target_id: "b", kind: "finish_to_start" },
        ],
      },
    })
    const row = (id: string) => m.rows.find((r) => r.id === `work:${id}`)!
    deepEqual(
      [row("b").isBlocker, row("d").isBlocker, row("f").isBlocker],
      [false, true, true],
    )
    const mixed = buildDailyGanttModel({
      projects: mk([
        w("u1", "2026-12-02", "2026-12-04", "done"),
        w("u2", "2026-12-02", "2026-12-04", "open"),
        w("dn", "2026-12-02", "2026-12-04", "open"),
      ]),
      dependency: {
        criticalPathWorkIds: ["u1", "u2", "dn"],
        workDependencies: [
          { source_id: "u1", target_id: "dn", kind: "finish_to_start" },
          { source_id: "u2", target_id: "dn", kind: "start_to_start" },
        ],
      },
    })
    deepEqual(mixed.rows.find((r) => r.id === "work:dn")?.blockerReasons, [
      { kind: "dependency", sourceTitle: "u2" },
    ])
  })

  test("multi-lane merges project_critical_paths so shorter projects keep critical path & blockers (CB6-FE)", () => {
    const sw = (id: string, s: string, e: string) => ({
      work_id: id,
      milestone_start: s,
      milestone_end: e,
      people: [],
    })
    const out = fromScheduleAndDependency({
      goalDetailsById: new Map([
        [
          "p-long",
          {
            id: "p-long",
            title: "Long",
            target_start: "2026-12-01",
            target_end: "2026-12-20",
            works: [w("lw1", "2026-12-01", "2026-12-20", "in_progress")],
          } as never,
        ],
        [
          "p-short",
          {
            id: "p-short",
            title: "Short",
            target_start: "2026-12-01",
            target_end: "2026-12-05",
            works: [
              w("sw1", "2026-12-01", "2026-12-02"),
              w("sw2", "2026-12-03", "2026-12-06"),
            ],
          } as never,
        ],
      ]),
      scheduleOutput: {
        visibility_mode: "open",
        goals: [
          {
            goal_id: "p-long",
            target_start: "2026-12-01",
            target_end: "2026-12-20",
            milestone_start: "2026-12-01",
            milestone_end: "2026-12-20",
            works: [sw("lw1", "2026-12-01", "2026-12-20")],
          },
          {
            goal_id: "p-short",
            target_start: "2026-12-01",
            target_end: "2026-12-05",
            milestone_start: "2026-12-01",
            milestone_end: "2026-12-06",
            works: [
              sw("sw1", "2026-12-01", "2026-12-02"),
              sw("sw2", "2026-12-03", "2026-12-06"),
            ],
          },
        ],
      } as never,
      dependencyOutput: {
        logic_critical_path: ["lw1"],
        project_critical_paths: {
          "p-long": ["lw1"],
          "p-short": ["sw1", "sw2"],
        },
        work_dependencies: [
          { source_id: "sw1", target_id: "sw2", kind: "finish_to_start" },
        ],
      } as never,
    })
    const sw2 = buildDailyGanttModel(out).rows.find((r) => r.id === "work:sw2")!
    deepEqual(
      [sw2.isCritical, sw2.isBlocker, sw2.blockerReasons.map((b) => b.kind)],
      [true, true, ["overdue", "dependency"]],
    )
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
