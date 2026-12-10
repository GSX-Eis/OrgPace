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
  switchViewTarget,
  validateCollabSearch,
  validatePlanSearch,
} from "./contextRouting"
import { resolveSelectedPlanGoal } from "./planUtils"

const projects = [
  { id: "p1", title: "Alpha", plan_goal_id: "g1" },
  { id: "p2", title: "Beta", plan_goal_id: "g2" },
  { id: "p3", title: "Legacy", plan_goal_id: null },
]
const planGoals = [{ id: "g1", title: "Q4 Growth" }]

describe("CommandCenter contextRouting", () => {
  test("enforces all 4 plan <-> collab rules and clear/fallback", () => {
    equal(
      switchViewTarget("collab", { view: "plan", selectedPlanGoalId: "g1" })
        .href,
      "/collab?goal=g1",
    )
    equal(
      planGoalToCollabTarget("g1", { quarter: "2026 Q4" }).href,
      "/collab?goal=g1&quarter=2026+Q4",
    )
    equal(projectChipToCollabTarget("p1").href, "/collab/project/p1")
    equal(
      collabBackToPlanTarget({ focusedProjectId: "p1", projects }).href,
      "/plan/goal/g1",
    )
    equal(
      switchViewTarget(
        "plan",
        { view: "collab", focusedProjectId: "p1" },
        projects,
      ).href,
      "/plan/goal/g1",
    )
    equal(
      switchViewTarget(
        "plan",
        { view: "collab", filterPlanGoalId: "g2" },
        projects,
      ).href,
      "/plan/goal/g2",
    )
    equal(switchViewTarget("collab", { view: "plan" }).href, "/collab")
    equal(switchViewTarget("plan", { view: "collab" }, projects).href, "/plan")
    equal(
      collabBackToPlanTarget({ focusedProjectId: "p3", projects }).href,
      "/plan",
    )
    equal(clearContextTarget().href, "/collab")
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
      validateCollabSearch({ goal: "p3", tab: "bad", patch: "", draft: "" }),
      { goal: "p3" },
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
      label: "Q4 Growth",
    })
    deepEqual(
      filterProjectsByContext(projects, resolveCollabContext({ projects })).map(
        (p) => p.id,
      ),
      ["p1", "p2", "p3"],
    )
  })

  test("keeps existing approval and draft on collab navigation", () => {
    const ctx = resolveCollabContext({ goalParam: "p1", projects })
    const dest = switchViewTarget(
      "collab",
      {
        view: "collab",
        focusedProjectId: ctx.focusedProjectId,
        tab: "approvals",
        patch: "patch-9",
        draft: "draft-2",
      },
      projects,
    )
    const s = dest.search && "patch" in dest.search ? dest.search : undefined
    equal(s?.patch, "patch-9")
    equal(s?.draft, "draft-2")
  })

  test("overview /collab to plan does not inherit project and project route keeps query context", () => {
    equal(switchViewTarget("plan", { view: "collab" }, projects).to, "/plan")
    const r = resolveCollabContext({ routeProjectId: "p1", projects })
    deepEqual([r.focusedProjectId, r.source], ["p1", "project-route"])
    const q = {
      view: "collab" as const,
      focusedProjectId: "p1",
      source: r.source,
      q: "Beta",
    }
    equal(
      switchViewTarget("collab", q, projects).href,
      "/collab/project/p1?q=Beta",
    )
    equal(
      switchViewTarget("collab", {
        view: "plan",
        selectedPlanGoalId: "g1",
        quarter: "2026 Q4",
        q: "doc-only",
      }).href,
      "/collab?goal=g1&quarter=2026+Q4",
    )
    equal(
      switchViewTarget("collab", { view: "plan", q: "doc-only" }).href,
      "/collab",
    )
    const chipDest = projectChipToCollabTarget("p1", { quarter: "2026 Q4" })
    const chipCtx = resolveCollabContext({
      routeProjectId:
        chipDest.to === "/collab/project/$projectId"
          ? chipDest.params.projectId
          : undefined,
    })
    equal(chipCtx.focusedProjectId, "p1")
    equal(
      filterProjectsByContext(projects, chipCtx, chipDest.search?.q).some(
        (p) => p.id === "p1",
      ),
      true,
    )
  })

  test("overview survives the router's actual href parsing", () => {
    const href = buildHref("/plan", { overview: "1" })
    const search = defaultParseSearch(
      new URL(href, "https://example.invalid").search,
    )
    const validated = validatePlanSearch(search)
    equal(validated.overview, "1")
    const sel = resolveSelectedPlanGoal(
      [
        {
          id: "o1",
          kind: "objective",
          quarter: "2026 Q4",
          title: "Q4",
          progress_percent: 0,
          created_at: "2026-12-01T00:00:00Z",
        },
      ],
      undefined,
      { overview: validated.overview === "1" },
    )
    equal(sel.selectedId, undefined)
    equal(switchViewTarget("collab", { view: "plan" }).href, "/collab")
  })

  test("validates audit search param and filters projects across quarters (CB2-FE/CB3-FE)", () => {
    deepEqual(
      validateCollabSearch({ audit: "aud-123", quarter: "2027 Q1", q: "a" }),
      { audit: "aud-123", quarter: "2027 Q1", q: "a" },
    )
    deepEqual(validateCollabSearch({ audit: "" }), {})
    const qp = (
      id: string,
      plan_goal_quarter: string | null,
      target_start: string,
      target_end: string,
    ) => ({ id, title: id, plan_goal_quarter, target_start, target_end })
    const qProjects = [
      qp("q4-bound", "2026 Q4", "2026-10-05", "2026-12-10"),
      qp("cross-span", null, "2026-12-20", "2027-01-15"),
      qp("q1-only", "2027 Q1", "2027-01-20", "2027-02-28"),
      qp("q2-only", null, "2027-04-01", "2027-05-01"),
    ]
    const ovCtx = resolveCollabContext({ projects: qProjects })
    const ids = (q?: string, qtr?: string) =>
      filterProjectsByContext(qProjects, ovCtx, q, qtr).map((p) => p.id)
    deepEqual(ids(undefined, "2026 Q4"), ["q4-bound", "cross-span"])
    deepEqual(ids(undefined, "2027 Q1"), ["cross-span", "q1-only"])
    deepEqual(ids("cross", "2027 Q1"), ["cross-span"])
    deepEqual(ids(), ["q4-bound", "cross-span", "q1-only", "q2-only"])
  })
})
