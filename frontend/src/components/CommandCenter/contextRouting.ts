export type CommandCenterView = "plan" | "collab"
export type CollabTab = "schedule" | "workload" | "dependency" | "approvals"
export const COLLAB_TABS = new Set<CollabTab>([
  "schedule",
  "workload",
  "dependency",
  "approvals",
])

export type ProjectRouteRef = {
  id: string
  title?: string
  plan_goal_id?: string | null
  plan_goal_quarter?: string | null
  target_start?: string
  target_end?: string
}
export type PlanGoalRouteRef = { id: string; title?: string }
export type PlanSearchParams = { quarter?: string; q?: string; overview?: "1" }
export type CollabSearchParams = PlanSearchParams & {
  project?: string
  goal?: string
  tab?: CollabTab
  patch?: string
  draft?: string
  audit?: string
  work?: string
}
export type ResolvedCollabContext = {
  focusedProjectId?: string
  filterPlanGoalId?: string
  source: "project-route" | "legacy-goal-query" | "plan-goal-query" | "overview"
}
export type CommandCenterDestination =
  | { to: "/plan"; search?: PlanSearchParams; href: string }
  | {
      to: "/plan/goal/$goalId"
      params: { goalId: string }
      search?: PlanSearchParams
      href: string
    }
  | { to: "/plan/schedule"; search?: CollabSearchParams; href: string }

const hasStr = (v: unknown): v is string =>
  typeof v === "string" && v.length > 0
function clean<T extends Record<string, string | undefined>>(
  obj: T,
): Partial<T> | undefined {
  const e = Object.entries(obj).filter(
    ([, v]) => typeof v === "string" && v.length > 0,
  )
  return e.length ? (Object.fromEntries(e) as Partial<T>) : undefined
}
export function buildHref(
  path: string,
  search?: Record<string, string | undefined>,
): string {
  const c = search ? clean(search) : undefined
  if (!c) return path
  const qs = new URLSearchParams(
    Object.entries(c) as [string, string][],
  ).toString()
  return qs ? `${path}?${qs}` : path
}

export function validatePlanSearch(
  s: Record<string, unknown>,
): PlanSearchParams {
  return {
    ...(hasStr(s.quarter) ? { quarter: s.quarter } : {}),
    ...(hasStr(s.q) ? { q: s.q } : {}),
    ...(s.overview === "1" || s.overview === 1 ? { overview: "1" } : {}),
  }
}

export function validateCollabSearch(
  s: Record<string, unknown>,
): CollabSearchParams {
  return {
    ...(hasStr(s.project) ? { project: s.project } : {}),
    ...(hasStr(s.goal) ? { goal: s.goal } : {}),
    ...(typeof s.tab === "string" && COLLAB_TABS.has(s.tab as CollabTab)
      ? { tab: s.tab as CollabTab }
      : {}),
    ...(hasStr(s.patch) ? { patch: s.patch } : {}),
    ...(hasStr(s.draft) ? { draft: s.draft } : {}),
    ...(hasStr(s.audit) ? { audit: s.audit } : {}),
    ...(hasStr(s.work) ? { work: s.work } : {}),
    ...validatePlanSearch(s),
  }
}

export function resolveCollabContext({
  routeProjectId,
  goalParam,
  projects,
}: {
  routeProjectId?: string
  goalParam?: string
  projects?: readonly ProjectRouteRef[]
}): ResolvedCollabContext {
  if (routeProjectId)
    return { focusedProjectId: routeProjectId, source: "project-route" }
  if (!goalParam) return { source: "overview" }
  if (projects?.some((p) => p.id === goalParam)) {
    return { focusedProjectId: goalParam, source: "legacy-goal-query" }
  }
  return { filterPlanGoalId: goalParam, source: "plan-goal-query" }
}

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/
const QUARTER_RE = /^(\d{4})\s*Q([1-4])$/i

export function parseQuarterRange(
  quarter: string,
): { start: string; end: string } | null {
  const m = quarter.trim().match(QUARTER_RE)
  if (!m) return null
  const y = Number(m[1])
  const q = Number(m[2])
  const startMonth = String((q - 1) * 3 + 1).padStart(2, "0")
  const end = new Date(Date.UTC(y, q * 3, 0)).toISOString().slice(0, 10)
  return { start: `${y}-${startMonth}-01`, end }
}

export function projectMatchesQuarter(
  project: ProjectRouteRef,
  quarter?: string,
): boolean {
  const qtr = typeof quarter === "string" ? quarter.trim() : ""
  if (!qtr) return true
  if (project.plan_goal_quarter?.trim() === qtr) return true
  const range = parseQuarterRange(qtr)
  if (!range) return false
  const rawS = project.target_start?.trim()
  const rawE = project.target_end?.trim()
  const sOk = rawS && ISO_DATE_RE.test(rawS) ? rawS : null
  const eOk = rawE && ISO_DATE_RE.test(rawE) ? rawE : null
  if (!sOk && !eOk) return false
  const start = sOk ?? eOk!
  const end = eOk && eOk >= start ? eOk : start
  return start <= range.end && end >= range.start
}

export function filterProjectsByContext<T extends ProjectRouteRef>(
  projects: readonly T[],
  resolved: ResolvedCollabContext,
  query?: string,
  quarter?: string,
): T[] {
  const byGoal =
    resolved.source === "plan-goal-query" && resolved.filterPlanGoalId
      ? projects.filter((p) => p.plan_goal_id === resolved.filterPlanGoalId)
      : [...projects]
  const byQuarter = quarter?.trim()
    ? byGoal.filter((p) => projectMatchesQuarter(p, quarter))
    : byGoal
  const q = typeof query === "string" ? query.trim().toLowerCase() : ""
  return q
    ? byQuarter.filter((p) => (p.title ?? "").toLowerCase().includes(q))
    : byQuarter
}

export function planGoalToCollabTarget(
  goalId: string,
  search?: PlanSearchParams,
): CommandCenterDestination {
  const next = clean({ goal: goalId, quarter: search?.quarter, q: search?.q })
  return {
    to: "/plan/schedule",
    search: next,
    href: buildHref("/plan/schedule", next),
  }
}

export function projectChipToCollabTarget(
  projectId: string,
  search?: Omit<CollabSearchParams, "goal" | "project">,
): CommandCenterDestination {
  const next = clean({
    project: projectId,
    tab: search?.tab,
    quarter: search?.quarter,
    q: search?.q,
  })
  return {
    to: "/plan/schedule",
    search: next,
    href: buildHref("/plan/schedule", next),
  }
}

export function collabBackToPlanTarget({
  focusedProjectId,
  filterPlanGoalId,
  projects,
  search,
}: {
  focusedProjectId?: string
  filterPlanGoalId?: string
  projects?: readonly ProjectRouteRef[]
  search?: PlanSearchParams
}): CommandCenterDestination {
  const project = focusedProjectId
    ? projects?.find((p) => p.id === focusedProjectId)
    : undefined
  const goalId = project?.plan_goal_id || filterPlanGoalId
  const next = clean({ quarter: search?.quarter, q: search?.q })
  return goalId
    ? {
        to: "/plan/goal/$goalId",
        params: { goalId },
        search: next,
        href: buildHref(`/plan/goal/${encodeURIComponent(goalId)}`, next),
      }
    : { to: "/plan", search: next, href: buildHref("/plan", next) }
}

export function clearContextTarget(
  search?: PlanSearchParams,
): CommandCenterDestination {
  const next = clean({ quarter: search?.quarter, q: search?.q })
  return {
    to: "/plan/schedule",
    search: next,
    href: buildHref("/plan/schedule", next),
  }
}

export function describeActiveContext(
  resolved: ResolvedCollabContext,
  projects?: readonly ProjectRouteRef[],
  planGoals?: readonly PlanGoalRouteRef[],
): { kind: "goal" | "project"; id: string; label: string } | null {
  if (resolved.filterPlanGoalId) {
    const label =
      planGoals?.find((g) => g.id === resolved.filterPlanGoalId)?.title ??
      resolved.filterPlanGoalId
    return { kind: "goal", id: resolved.filterPlanGoalId, label }
  }
  if (resolved.focusedProjectId) {
    const label =
      projects?.find((p) => p.id === resolved.focusedProjectId)?.title ??
      resolved.focusedProjectId
    return { kind: "project", id: resolved.focusedProjectId, label }
  }
  return null
}
