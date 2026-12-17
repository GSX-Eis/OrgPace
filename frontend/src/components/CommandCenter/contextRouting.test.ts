import { deepEqual, equal } from "node:assert/strict"
import { describe, test } from "node:test"
import { defaultParseSearch } from "@tanstack/react-router"
import {
  buildHref,
  clearContextTarget,
  collabBackToPlanTarget,
  describeActiveContext,
  filterProjectsByContext,
  planGoalToCollabTarget,
  projectChipToCollabTarget,
  resolveCollabContext,
  validateCollabSearch,
  validatePlanSearch,
} from "./contextRouting"

const projects = [
  { id: "p1", title: "Alpha", plan_goal_id: "g1" },
  { id: "p2", title: "Beta", plan_goal_id: "g2" },
  { id: "p3", title: "Legacy", plan_goal_id: null },
]
const planGoals = [{ id: "g1", title: "Growth Initiative" }]

describe("CommandCenter contextRouting", () => {
  test("enforces all plan <-> schedule routing rules and clear/fallback", () => {
    equal(planGoalToCollabTarget("g1").href, "/plan/schedule?goal=g1")
    equal(projectChipToCollabTarget("p1").href, "/plan/schedule?project=p1")
    equal(
      collabBackToPlanTarget({ focusedProjectId: "p1", projects }).href,
      "/plan/goal/g1",
    )
    equal(
      collabBackToPlanTarget({ filterPlanGoalId: "g2", projects }).href,
      "/plan/goal/g2",
    )
    equal(collabBackToPlanTarget({ projects }).href, "/plan")
    equal(
      collabBackToPlanTarget({ focusedProjectId: "p3", projects }).href,
      "/plan",
    )
    equal(clearContextTarget().href, "/plan/schedule")
  })

  test("preserves backward-compatible /collab?goal=<CollabGoal.id>&tab=&patch=&draft=", () => {
    const s = {
      goal: "p3",
      tab: "approvals",
      patch: "patch-9",
      draft: "draft-2",
    }
    deepEqual(validateCollabSearch(s), s)
    deepEqual(
      validateCollabSearch({
        goal: "p3",
        tab: "bad",
        patch: "",
        draft: "",
        project: "",
        work: "",
      }),
      { goal: "p3" },
    )
    deepEqual(validateCollabSearch({ tab: "invalid", goal: "", patch: "" }), {})
    deepEqual(
      validateCollabSearch({
        project: "proj-1",
        work: "w-1",
        tab: "schedule",
      }),
      { project: "proj-1", work: "w-1", tab: "schedule" },
    )

    const leg = resolveCollabContext({ goalParam: "p3", projects })
    deepEqual(leg, { focusedProjectId: "p3", source: "legacy-goal-query" })
    deepEqual(describeActiveContext(leg, projects, planGoals), {
      kind: "project",
      id: "p3",
      label: "Legacy",
    })

    const planCtx = resolveCollabContext({ goalParam: "g1", projects })
    deepEqual(planCtx, { filterPlanGoalId: "g1", source: "plan-goal-query" })
    deepEqual(
      filterProjectsByContext(projects, planCtx).map((p) => p.id),
      ["p1"],
    )
    deepEqual(describeActiveContext(planCtx, projects, planGoals), {
      kind: "goal",
      id: "g1",
      label: "Growth Initiative",
    })
    deepEqual(
      filterProjectsByContext(projects, resolveCollabContext({ projects })).map(
        (p) => p.id,
      ),
      ["p1", "p2", "p3"],
    )
  })

  test("keeps existing project and tab on schedule navigation and strips legacy quarter params", () => {
    const ctx = resolveCollabContext({ goalParam: "p1", projects })
    const dest = projectChipToCollabTarget(ctx.focusedProjectId!, {
      tab: "approvals",
      patch: "patch-9",
      draft: "draft-2",
    })
    const s = dest.search && "project" in dest.search ? dest.search : undefined
    equal(s?.project, "p1")
    equal(s?.tab, "approvals")
    deepEqual(
      validateCollabSearch({ audit: "aud-123", quarter: "2027 Q1", q: "a" }),
      {
        audit: "aud-123",
        q: "a",
      },
    )
    deepEqual(
      validatePlanSearch({ quarter: "2026 Q4", q: "Beta", overview: "1" }),
      {
        q: "Beta",
        overview: "1",
      },
    )
  })

  test("overview survives the router's actual href parsing", () => {
    const href = buildHref("/plan", { overview: "1" })
    const search = defaultParseSearch(
      new URL(href, "https://example.invalid").search,
    )
    const validated = validatePlanSearch(search)
    equal(validated.overview, "1")
    equal(clearContextTarget().href, "/plan/schedule")
  })
})
