import type {
  PlanGoalDetailOut,
  PlanGoalNodeOut,
  PlanLinkedProjectWorkloadOut,
} from "@/client"

export const DEFAULT_QUARTERS = [
  "2026 Q1",
  "2026 Q2",
  "2026 Q3",
  "2026 Q4",
  "2027 Q1",
] as const

export const planKeys = {
  tree: (orgId: string, quarter?: string, q?: string) =>
    ["collab", orgId, "plan-goals", quarter ?? "", q ?? ""] as const,
  detail: (orgId: string, goalId: string) =>
    ["collab", orgId, "plan-goal", goalId] as const,
}

export function partitionPlanTree(items: readonly PlanGoalNodeOut[]) {
  const northStars: PlanGoalNodeOut[] = []
  const objectives: PlanGoalNodeOut[] = []
  for (const n of items) {
    if (n.kind === "north_star") {
      northStars.push(n)
      for (const c of n.children ?? [])
        if (c.kind === "objective") objectives.push(c)
    } else if (n.kind === "objective") objectives.push(n)
  }
  return { northStars, objectives }
}

export function findPlanGoalById(
  items: readonly PlanGoalNodeOut[],
  id: string,
  parentObjId?: string,
): { node: PlanGoalNodeOut; parentObjectiveId?: string } | null {
  for (const n of items) {
    if (n.id === id) return { node: n, parentObjectiveId: parentObjId }
    const hit = findPlanGoalById(
      n.children ?? [],
      id,
      n.kind === "objective" ? n.id : parentObjId,
    )
    if (hit) return hit
  }
  return null
}

export function resolveSelectedPlanGoal(
  items: readonly PlanGoalNodeOut[],
  requestedId?: string,
) {
  const { northStars, objectives } = partitionPlanTree(items)
  const fallbackId = objectives[0]?.id ?? northStars[0]?.id
  if (!requestedId) return { selectedId: fallbackId, requestedMissing: false }
  const hit = findPlanGoalById(items, requestedId)
  if (!hit) return { selectedId: fallbackId, requestedMissing: true }
  return {
    selectedId:
      hit.node.kind === "key_result"
        ? (hit.parentObjectiveId ?? fallbackId)
        : hit.node.id,
    requestedMissing: false,
  }
}

export function filterPlanTree(
  items: readonly PlanGoalNodeOut[],
  opts: { quarter?: string; q?: string },
): PlanGoalNodeOut[] {
  const qtr = opts.quarter?.trim() ?? ""
  const q = opts.q?.trim().toLowerCase() ?? ""
  const match = (n: PlanGoalNodeOut) =>
    !q ||
    n.title.toLowerCase().includes(q) ||
    (n.description ?? "").toLowerCase().includes(q)
  const walk = (
    n: PlanGoalNodeOut,
    inherited: boolean,
  ): PlanGoalNodeOut | null => {
    const isNs = n.kind === "north_star"
    if (qtr && !isNs && (n.quarter ?? "") !== qtr) return null
    const hit = inherited || match(n)
    const kids = (n.children ?? [])
      .map((c) => walk(c, hit))
      .filter((c): c is PlanGoalNodeOut => c !== null)
    if (
      (qtr && isNs && !kids.length) ||
      (q && !hit && !kids.length && (!qtr || !isNs))
    )
      return null
    const pct =
      isNs && qtr && kids.length
        ? Math.round(
            kids.reduce((s, k) => s + (k.progress_percent ?? 0), 0) /
              kids.length,
          )
        : (n.progress_percent ?? 0)
    return { ...n, progress_percent: pct, children: kids }
  }
  return items
    .map((n) => walk(n, false))
    .filter((n): n is PlanGoalNodeOut => n !== null)
}

export function summarizeObjectiveProgress(
  goal: Pick<PlanGoalNodeOut | PlanGoalDetailOut, "progress_percent">,
  krs: readonly PlanGoalNodeOut[] = [],
) {
  if (!krs.length)
    return {
      achievedCount: 0,
      totalCount: 0,
      progressPercent: goal.progress_percent ?? 0,
    }
  const achievedCount = krs.filter((k) => Boolean(k.achieved)).length
  return {
    achievedCount,
    totalCount: krs.length,
    progressPercent: Math.round((100 * achievedCount) / krs.length),
  }
}

export const validateDeriveProjectForm = (i: {
  title: string
  targetStart: string
  targetEnd: string
}) =>
  !i.title.trim()
    ? "collab.plan.errTitleRequired"
    : !i.targetStart || !i.targetEnd
      ? "collab.errInvalid"
      : i.targetEnd < i.targetStart
        ? "collab.errDateOrder"
        : null

export const mergeQuarterOptions = (
  avail: readonly string[] = [],
  defs: readonly string[] = DEFAULT_QUARTERS,
) => [...new Set([...defs, ...avail])].sort()

export const workloadDotClass = (s?: PlanLinkedProjectWorkloadOut["status"]) =>
  s === "full"
    ? "bg-red-500"
    : s === "blocked"
      ? "bg-amber-500"
      : s === "free"
        ? "bg-emerald-500"
        : "bg-muted-foreground/50"

export function consumeCollabReturnFlag(
  storage: Pick<Storage, "getItem" | "setItem"> | undefined,
  goalId?: string,
): boolean {
  if (!storage) return false
  const prev = storage.getItem("orgpace:cc:lastView")
  storage.setItem("orgpace:cc:lastView", "plan")
  return prev === "collab" && Boolean(goalId)
}
