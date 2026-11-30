import { deepEqual, equal } from "node:assert/strict"
import { describe, test } from "node:test"
import { Route } from "@/routes/_layout/collab"
import {
  buildAddWorkInput,
  buildGoalInput,
  collabKeys,
  resolveGoalId,
  resolveTab,
} from "./CollabWorkbench"

const fdOf = (entries: Record<string, string>) => {
  const fd = new FormData()
  for (const [k, v] of Object.entries(entries)) fd.set(k, v)
  return fd
}

describe("CollabWorkbench helpers", () => {
  test("URL search params, tab fallback, goal selection, and query keys", () => {
    const validate = Route.options.validateSearch as (
      s: Record<string, unknown>,
    ) => Record<string, unknown>
    deepEqual(validate({ goal: "g-1", tab: "workload", patch: "p-1" }), {
      goal: "g-1",
      tab: "workload",
      patch: "p-1",
    })
    deepEqual(validate({ goal: "g-2", tab: "invalid", patch: "" }), {
      goal: "g-2",
    })
    equal(resolveTab("dependency", "p-1"), "dependency")
    equal(resolveTab(undefined, "p-1"), "approvals")
    equal(resolveTab(undefined, undefined), "schedule")
    equal(resolveGoalId([{ id: "g-1" }, { id: "g-2" }], "g-2"), "g-2")
    equal(resolveGoalId([{ id: "g-1" }], "missing"), "g-1")
    equal(resolveGoalId([], "g-1"), undefined)
    deepEqual(collabKeys.goals("org-1"), ["collab", "org-1", "goals"])
  })

  test("manual goal and add_work payloads require neither department nor AI", () => {
    const goal = fdOf({
      title: " Q1 ",
      description: " Cross ",
      target_start: "2026-12-01",
      target_end: "2026-12-15",
      priority: "2",
    })
    const gOut = buildGoalInput(goal)
    equal(gOut.title, "Q1")
    equal(gOut.context_department_id, null)
    equal(gOut.priority, 2)
    goal.set("priority", "")
    equal(buildGoalInput(goal).priority, 0)

    const work = fdOf({
      title: " API ",
      deliverable: " OpenAPI ",
      window_start: "2026-12-01",
      window_end: "2026-12-08",
      note: " manual ",
    })
    const patch = buildAddWorkInput("g-1", work, "co_design", "w-1")
    equal(patch.goal_id, "g-1")
    equal(patch.kind, "propose")
    const op = patch.ops[0] as { op: string; work: Record<string, unknown> }
    equal(op.op, "add_work")
    equal(op.work.title, "API")
    equal(op.work.work_kind, "co_design")
    equal(op.work.allocation_percent, 50)
  })
})
