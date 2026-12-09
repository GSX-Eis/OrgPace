import { deepEqual, equal } from "node:assert/strict"
import { describe, test } from "node:test"
import type { PlanGoalNodeOut } from "@/client"
import {
  consumeCollabReturnFlag,
  filterPlanTree,
  mergeQuarterOptions,
  partitionPlanTree,
  resolveSelectedPlanGoal,
  summarizeObjectiveProgress,
  validateDeriveProjectForm,
  workloadDotClass,
} from "./planUtils"

const kr = (
  id: string,
  title: string,
  achieved = false,
  quarter = "2026 Q4",
): PlanGoalNodeOut => ({
  id,
  kind: "key_result",
  quarter,
  title,
  achieved,
  progress_percent: achieved ? 100 : 0,
  created_at: "2026-12-01T00:00:00Z",
})
const obj = (
  id: string,
  title: string,
  quarter: string,
  children: PlanGoalNodeOut[] = [],
): PlanGoalNodeOut => ({
  id,
  kind: "objective",
  quarter,
  title,
  progress_percent: 0,
  linked_project_count: 1,
  doc_count: 2,
  created_at: "2026-12-01T00:00:00Z",
  children,
})
const ns = (
  id: string,
  title: string,
  children: PlanGoalNodeOut[],
): PlanGoalNodeOut => ({
  id,
  kind: "north_star",
  quarter: null,
  title,
  progress_percent: 50,
  created_at: "2026-12-01T00:00:00Z",
  children,
})

describe("CommandCenter planUtils", () => {
  test("empty tree, objective-only tree without north star, and invalid goalId fallback", () => {
    deepEqual(partitionPlanTree([]), { northStars: [], objectives: [] })
    deepEqual(resolveSelectedPlanGoal([]), {
      selectedId: undefined,
      requestedMissing: false,
    })
    deepEqual(resolveSelectedPlanGoal([], "missing"), {
      selectedId: undefined,
      requestedMissing: true,
    })

    const onlyObjs = [
      obj("o1", "Q4 IA", "2026 Q4", [kr("k1", "Routes", true)]),
      obj("o2", "Q1 Scale", "2027 Q1"),
    ]
    const part = partitionPlanTree(onlyObjs)
    deepEqual(
      [part.northStars.length, part.objectives.map((o) => o.id)],
      [0, ["o1", "o2"]],
    )
    deepEqual(resolveSelectedPlanGoal(onlyObjs), {
      selectedId: "o1",
      requestedMissing: false,
    })
    deepEqual(resolveSelectedPlanGoal(onlyObjs, "bad-id"), {
      selectedId: "o1",
      requestedMissing: true,
    })
    deepEqual(resolveSelectedPlanGoal(onlyObjs, "k1"), {
      selectedId: "o1",
      requestedMissing: false,
    })
  })

  test("quarter and search filtering across north star, objectives, and KRs", () => {
    const tree = [
      ns("ns1", "Unified", [
        obj("o1", "Planning View", "2026 Q4", [kr("k1", "Deep link", true)]),
        obj("o2", "Agent", "2027 Q1", [
          kr("k2", "Auto wake", false, "2027 Q1"),
        ]),
      ]),
    ]
    const q4 = filterPlanTree(tree, { quarter: "2026 Q4" })
    deepEqual([q4.length, q4[0].children?.map((c) => c.id)], [1, ["o1"]])
    deepEqual(
      filterPlanTree(tree, { q: "wake" })[0].children?.map((c) => c.id),
      ["o2"],
    )
    deepEqual(filterPlanTree(tree, { quarter: "2026 Q1", q: "wake" }), [])
  })

  test("KR progress rollup and derive-project date validation", () => {
    const krs = [
      kr("k1", "A", true),
      kr("k2", "B", false),
      kr("k3", "C", false),
    ]
    deepEqual(summarizeObjectiveProgress({ progress_percent: 0 }, krs), {
      achievedCount: 1,
      totalCount: 3,
      progressPercent: 33,
    })
    deepEqual(
      summarizeObjectiveProgress({ progress_percent: 33 }, [
        krs[0],
        { ...krs[1], achieved: true },
        krs[2],
      ]),
      { achievedCount: 2, totalCount: 3, progressPercent: 67 },
    )
    equal(
      validateDeriveProjectForm({
        title: "P",
        targetStart: "2026-12-10",
        targetEnd: "2026-12-05",
      }),
      "collab.errDateOrder",
    )
    equal(
      validateDeriveProjectForm({
        title: " ",
        targetStart: "2026-12-01",
        targetEnd: "2026-12-10",
      }),
      "collab.plan.errTitleRequired",
    )
    equal(
      validateDeriveProjectForm({
        title: "P",
        targetStart: "2026-12-01",
        targetEnd: "2026-12-10",
      }),
      null,
    )
    equal(mergeQuarterOptions(["2025 Q4", "2026 Q4"]).includes("2025 Q4"), true)
    equal(workloadDotClass("blocked"), "bg-amber-500")

    const bag = new Map<string, string>([["orgpace:cc:lastView", "collab"]])
    const storage = {
      getItem: (k: string) => bag.get(k) ?? null,
      setItem: (k: string, v: string) => {
        bag.set(k, v)
      },
    }
    equal(consumeCollabReturnFlag(storage, "g1"), true)
    equal(consumeCollabReturnFlag(storage, "g2"), false)
    bag.set("orgpace:cc:lastView", "collab")
    equal(consumeCollabReturnFlag(storage, undefined), false)
    equal(consumeCollabReturnFlag(storage, "g1"), false)
  })
})
