import type {
  PlanGoalNodeOut as N,
  PlanGoalDetailOut,
  PlanLinkedProjectWorkloadOut,
} from "@/client"

const ISO_DATE_RE = /^(\d{4})-(\d{2})-\d{2}$/

export const currentQuarter = (now = new Date()): string =>
  `${now.getFullYear()} Q${Math.floor(now.getMonth() / 3) + 1}`

export function quartersFromRange(
  rawS?: string | null,
  rawE?: string | null,
): string[] {
  const sm = rawS?.trim().match(ISO_DATE_RE)
  const em = rawE?.trim().match(ISO_DATE_RE)
  if (!sm && !em) return []
  const qIdx = (m: RegExpMatchArray) =>
    Number(m[1]) * 4 + Math.floor((Number(m[2]) - 1) / 3)
  const s = qIdx(sm ?? em!)
  const e = Math.max(s, qIdx(em ?? sm!))
  return Array.from({ length: Math.min(e - s + 1, 4000) }, (_, i) => {
    const qi = s + i
    return `${Math.floor(qi / 4)} Q${(qi % 4) + 1}`
  })
}

export function deriveQuarterOptions({
  availableQuarters = [],
  projects = [],
  now = new Date(),
}: {
  availableQuarters?: readonly string[]
  projects?: readonly {
    plan_goal_quarter?: string | null
    target_start?: string | null
    target_end?: string | null
  }[]
  now?: Date
} = {}): string[] {
  const fromProj = projects.flatMap((p) => [
    ...(p.plan_goal_quarter ? [p.plan_goal_quarter] : []),
    ...quartersFromRange(p.target_start, p.target_end),
  ])
  return mergeQuarterOptions(
    [...availableQuarters, ...fromProj],
    [currentQuarter(now)],
  )
}

const DOT: Record<string, string> = {
  full: "bg-red-500",
  blocked: "bg-amber-500",
  free: "bg-emerald-500",
}

export const planKeys = {
  tree: (o: string, quarter?: string, q?: string) =>
    ["collab", o, "plan-goals", quarter ?? "", q ?? ""] as const,
  detail: (o: string, g: string) => ["collab", o, "plan-goal", g] as const,
}

export function partitionPlanTree(items: readonly N[]) {
  const northStars: N[] = []
  const objectives: N[] = []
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
  items: readonly N[],
  id: string,
  parentObjectiveId?: string,
): { node: N; parentObjectiveId?: string } | null {
  for (const n of items) {
    if (n.id === id) return { node: n, parentObjectiveId }
    const hit = findPlanGoalById(
      n.children ?? [],
      id,
      n.kind === "objective" ? n.id : parentObjectiveId,
    )
    if (hit) return hit
  }
  return null
}

export function resolveSelectedPlanGoal(
  items: readonly N[],
  requestedId?: string,
  opts?: { overview?: boolean; fallbackItems?: readonly N[] },
) {
  const { northStars, objectives } = partitionPlanTree(
    opts?.fallbackItems ?? items,
  )
  const fallbackId = objectives[0]?.id ?? northStars[0]?.id
  if (!requestedId)
    return {
      selectedId: opts?.overview ? undefined : fallbackId,
      requestedMissing: false,
    }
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
  items: readonly N[],
  opts: { quarter?: string; q?: string },
): N[] {
  const qtr = opts.quarter?.trim() ?? ""
  const q = opts.q?.trim().toLowerCase() ?? ""
  const match = (n: N) =>
    !q ||
    n.title.toLowerCase().includes(q) ||
    (n.description ?? "").toLowerCase().includes(q)
  const walk = (n: N, inherited: boolean): N | null => {
    const isNs = n.kind === "north_star"
    if (qtr && !isNs && (n.quarter ?? "") !== qtr) return null
    const hit = inherited || match(n)
    const kids = (n.children ?? [])
      .map((c) => walk(c, hit))
      .filter((c): c is N => c !== null)
    if (
      (qtr && isNs && !kids.length) ||
      (q && !hit && !kids.length && (!qtr || !isNs))
    )
      return null
    const progress_percent =
      isNs && qtr && kids.length
        ? Math.round(
            kids.reduce((s, k) => s + (k.progress_percent ?? 0), 0) /
              kids.length,
          )
        : (n.progress_percent ?? 0)
    return { ...n, progress_percent, children: kids }
  }
  return items.map((n) => walk(n, false)).filter((n): n is N => n !== null)
}

export function summarizeObjectiveProgress(
  goal: Pick<N | PlanGoalDetailOut, "progress_percent">,
  children: readonly N[] = [],
) {
  const realKrs = children.filter((k) => k.kind === "key_result")
  const achievedCount = realKrs.filter((k) => Boolean(k.achieved)).length
  const progressPercent =
    typeof goal.progress_percent === "number"
      ? goal.progress_percent
      : realKrs.length
        ? Math.round((100 * achievedCount) / realKrs.length)
        : 0
  return { achievedCount, totalCount: realKrs.length, progressPercent }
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
  defs: readonly string[] = [currentQuarter()],
) => [...new Set([...defs, ...avail].filter(Boolean))].sort()

export const workloadDotClass = (s?: PlanLinkedProjectWorkloadOut["status"]) =>
  (s && DOT[s]) || "bg-muted-foreground/50"

export function consumeCollabReturnFlag(
  storage: Pick<Storage, "getItem" | "setItem"> | undefined,
  goalId?: string,
): boolean {
  if (!storage) return false
  const prev = storage.getItem("orgpace:cc:lastView")
  storage.setItem("orgpace:cc:lastView", "plan")
  return prev === "collab" && Boolean(goalId)
}
