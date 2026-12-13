import type {
  DependencyOutput,
  DispatchSuggestionOut,
  GoalDetail,
  ProjectLoadSummaryOut,
  ScheduleOutput,
} from "@/client"
import { DAY_MS, parseIsoDateUtc } from "@/components/Capacity/dateUtils"
import type {
  WeeklyBlockerReason,
  WeeklyGanttModel,
  WeeklyGanttRow,
  WeeklyProjectStatusKind,
} from "./weeklyGantt.ts"

export type BlockerListItem = {
  rowId: string
  workId: string
  projectId: string
  projectTitle: string
  workTitle: string
  reasons: readonly WeeklyBlockerReason[]
  lateDays: number
  statusKind: WeeklyProjectStatusKind
  suggestionCount: number
}
export type DependencyChainNode = {
  workId: string
  title: string
  startIso: string
  endIso: string
  status?: string
  isCritical: boolean
  relationKind?: string
}
export type MemberLoadChip = {
  initial: string
  displayName: string
  status: "full" | "blocked" | "free"
  loadPercent: number
}
export type BlockerDetailContext = {
  rowId: string
  kind: WeeklyGanttRow["kind"]
  projectId: string
  workId?: string
  title: string
  projectTitle: string
  startIso: string
  endIso: string
  durationDays: number
  status?: string
  isBlocker: boolean
  isCritical: boolean
  canManage: boolean
  canMarkComplete: boolean
  planGoalId: string | null
  planGoalTitle: string | null
  canGoToPlanGoal: boolean
  canArchiveDecision: boolean
  assigneeName: string | null
  ownerName: string | null
  blockerReasons: readonly WeeklyBlockerReason[]
  dependencyChain: {
    upstream: DependencyChainNode[]
    current: DependencyChainNode | null
    downstream: DependencyChainNode[]
    hasCycle: boolean
    hasRedactedCrossDepartment: boolean
  }
  projectImpact: {
    projectTitle: string
    projectedDeliveryDate: string | null
    targetEnd: string | null
    lateDays: number
    statusKind: WeeklyProjectStatusKind
  }
  relatedSuggestions: DispatchSuggestionOut[]
  memberLoads: MemberLoadChip[]
  hasRedactedMembers: boolean
}

export const isRedactedToken = (v?: string | null) =>
  !v || v === "redacted" || v.startsWith("redacted:")
const isRed = isRedactedToken
const isRedTxt = (v?: string | null) =>
  Boolean(v && (v === "redacted" || v.startsWith("redacted:")))
const clean = (v?: string | null) =>
  !v?.trim() || isRed(v.trim()) ? null : v.trim()
const isEnd = (s?: string) =>
  s === "done" || s === "completed" || s === "cancelled"
const diffD = (a?: string | null, b?: string | null) => {
  const [x, y] = [a ? parseIsoDateUtc(a) : null, b ? parseIsoDateUtc(b) : null]
  return x && y ? Math.round((y.getTime() - x.getTime()) / DAY_MS) : 0
}

/** Pure drawer footer action availability derived from role, status, and plan binding. */
export function deriveDrawerActionAvailability(opts: {
  kind: WeeklyGanttRow["kind"]
  workId?: string
  status?: string
  canManage: boolean
  planGoalId?: string | null
  canViewPlanCanvas?: boolean
}) {
  const hasGoal = Boolean(opts.planGoalId?.trim())
  return {
    canMarkComplete:
      opts.kind !== "project" &&
      Boolean(opts.workId && opts.canManage) &&
      (opts.status === "open" || opts.status === "in_progress"),
    canGoToPlanGoal: opts.canViewPlanCanvas ?? true,
    canArchiveDecision: hasGoal,
  }
}

/** Validate read-only delay simulation days: integer in [1, 180]. */
export function validateDelayDays(raw: string | number): number | null {
  const n =
    typeof raw === "number"
      ? raw
      : /^\d+$/.test(raw.trim())
        ? Number(raw.trim())
        : NaN
  return Number.isInteger(n) && n >= 1 && n <= 180 ? n : null
}

/** Filter suggestions to the active work item or parent project only. */
export function filterRelatedSuggestions(
  suggestions: readonly DispatchSuggestionOut[] = [],
  projectId: string,
  workId?: string,
): DispatchSuggestionOut[] {
  return suggestions
    .filter(
      (s) =>
        s.project_id === projectId || Boolean(workId && s.work_id === workId),
    )
    .sort(
      (a, b) =>
        (workId && a.work_id === workId ? 0 : 1) -
        (workId && b.work_id === workId ? 0 : 1),
    )
}

/** Summarize all visible active blocker work rows for the blocker list mode. */
export function deriveBlockerList(
  rows: readonly WeeklyGanttRow[],
  suggestions: readonly DispatchSuggestionOut[] = [],
): BlockerListItem[] {
  const projById = new Map(
    rows.filter((r) => r.kind === "project").map((r) => [r.projectId, r]),
  )
  return rows.flatMap((r) => {
    if (
      r.kind === "project" ||
      !r.isBlocker ||
      !r.workId ||
      isEnd(r.status) ||
      r.isRedacted
    )
      return []
    const pr = projById.get(r.projectId)
    return [
      {
        rowId: r.id,
        workId: r.workId,
        projectId: r.projectId,
        projectTitle: clean(pr?.title) ?? r.projectId,
        workTitle: r.title,
        reasons: r.blockerReasons,
        lateDays: pr?.lateDays ?? 0,
        statusKind: pr?.statusKind ?? "normal",
        suggestionCount: filterRelatedSuggestions(
          suggestions,
          r.projectId,
          r.workId,
        ).filter((s) => s.status === "pending").length,
      },
    ]
  })
}

export function deriveBlockerDetail(opts: {
  selectedRowId?: string | null
  model?: WeeklyGanttModel | null
  goalDetailsById?: ReadonlyMap<string, GoalDetail>
  scheduleOutput?: ScheduleOutput | null
  dependencyOutput?: DependencyOutput | null
  projectLoads?:
    | ReadonlyMap<string, ProjectLoadSummaryOut>
    | readonly ProjectLoadSummaryOut[]
  suggestions?: readonly DispatchSuggestionOut[]
  canManageOverride?: boolean
  visibleCanvasProjectIds?: ReadonlySet<string>
  untitledWorkLabel?: string
  redactedWorkLabel?: string
}): BlockerDetailContext | null {
  const rows = opts.model?.rows ?? []
  const row = opts.selectedRowId
    ? rows.find((r) => r.id === opts.selectedRowId)
    : undefined
  if (!row) return null
  const pr =
    row.kind === "project"
      ? row
      : rows.find((r) => r.kind === "project" && r.projectId === row.projectId)
  const det = opts.goalDetailsById?.get(row.projectId)
  const load = (
    opts.projectLoads && "get" in opts.projectLoads
      ? opts.projectLoads
      : new Map((opts.projectLoads ?? []).map((l) => [l.project_id, l]))
  ).get(row.projectId)
  const sg = opts.scheduleOutput?.goals?.find(
    (g) => g.goal_id === row.projectId,
  )
  const dep =
    opts.dependencyOutput && !Array.isArray(opts.dependencyOutput)
      ? opts.dependencyOutput
      : undefined
  const canManage = opts.canManageOverride ?? row.canManage
  const status =
    row.kind === "project" ? (det?.status ?? row.status) : row.status
  const blockerReasons = isEnd(status)
    ? []
    : row.kind === "project"
      ? Array.from(
          new Map(
            rows
              .flatMap((r) =>
                r.kind !== "project" &&
                r.projectId === row.projectId &&
                !isEnd(r.status) &&
                r.isBlocker
                  ? r.blockerReasons
                  : [],
              )
              .map((r) => [JSON.stringify(r), r]),
          ).values(),
        )
      : row.blockerReasons
  const planGoalId =
    det?.plan_goal_id ?? pr?.planGoalId ?? load?.plan_goal_id ?? null
  const projectTitle =
    clean(pr?.title) ??
    clean(det?.title) ??
    clean(opts.scheduleOutput?.goal_titles?.[row.projectId]) ??
    row.projectId
  const workById = new Map((det?.works ?? []).map((w) => [w.id, w]))
  const workRowById = new Map(
    rows
      .filter((r) => r.kind !== "project" && r.workId)
      .map((r) => [r.workId!, r]),
  )
  const critSet = new Set([
    ...(dep?.project_critical_paths?.[row.projectId] ?? []),
    ...(dep?.logic_critical_path ?? []),
  ])
  const titles: Record<string, string> = {
    ...opts.scheduleOutput?.work_titles,
    ...dep?.work_titles,
  }
  const makeNode = (wid: string, kind?: string): DependencyChainNode | null => {
    if (isRed(wid)) return null
    const [wr, gw, sw] = [
      workRowById.get(wid),
      workById.get(wid),
      sg?.works?.find((w) => w.work_id === wid),
    ]
    const raw = gw?.title ?? wr?.title ?? titles[wid]
    if (isRedTxt(raw)) return null
    return {
      workId: wid,
      title: raw?.trim() || opts.untitledWorkLabel || wid,
      startIso: sw?.milestone_start ?? gw?.window_start ?? wr?.startIso ?? "",
      endIso: sw?.milestone_end ?? gw?.window_end ?? wr?.endIso ?? "",
      status: gw?.status ?? wr?.status,
      isCritical: Boolean(wr?.isCritical || critSet.has(wid)),
      relationKind: kind,
    }
  }
  const [upstream, downstream]: [DependencyChainNode[], DependencyChainNode[]] =
    [[], []]
  const [seenUp, seenDown] = [new Set<string>(), new Set<string>()]
  let hasRedEdge = false
  if (row.workId) {
    for (const e of dep?.work_dependencies ?? []) {
      if (e.source_id === e.target_id) continue
      const up = e.target_id === row.workId
      if (!up && e.source_id !== row.workId) continue
      const [peer, seen] = [
        up ? e.source_id : e.target_id,
        up ? seenUp : seenDown,
      ]
      if (isRed(peer)) hasRedEdge = true
      else if (!seen.has(peer)) {
        seen.add(peer)
        const n = makeNode(peer, e.kind)
        if (n) (up ? upstream : downstream).push(n)
        else hasRedEdge = true
      }
    }
  }
  const hasRed = Boolean(
    hasRedEdge ||
      dep?.has_redacted_cross_department ||
      opts.scheduleOutput?.has_redacted_cross_department ||
      det?.has_redacted_cross_department ||
      load?.has_redacted_cross_department,
  )
  const targetEnd =
    det?.target_end ?? sg?.target_end ?? pr?.targetEndIso ?? null
  const projDate = sg?.projected_delivery_date ?? sg?.milestone_end ?? null
  const lateDays =
    targetEnd && projDate && projDate > targetEnd
      ? Math.max(0, diffD(targetEnd, projDate))
      : 0
  const memberLoads: MemberLoadChip[] = []
  let hasRedDot = false
  for (const dot of load?.member_dots ?? []) {
    const name = clean(dot.display_name)
    if (isRed(dot.employee_id) || !name) hasRedDot = true
    else
      memberLoads.push({
        initial: Array.from(name)[0]?.toUpperCase() ?? "?",
        displayName: name,
        status: dot.status,
        loadPercent: dot.load_percent,
      })
  }
  const actions = deriveDrawerActionAvailability({
    kind: row.kind,
    workId: row.workId,
    status,
    canManage,
    planGoalId,
    canViewPlanCanvas: opts.visibleCanvasProjectIds
      ? opts.visibleCanvasProjectIds.has(row.projectId)
      : true,
  })
  return {
    rowId: row.id,
    kind: row.kind,
    projectId: row.projectId,
    workId: row.workId,
    title: row.isRedacted
      ? (opts.redactedWorkLabel ?? opts.untitledWorkLabel ?? "")
      : row.title,
    projectTitle,
    startIso: row.startIso,
    endIso: row.endIso,
    durationDays: row.durationDays,
    status,
    isBlocker:
      !isEnd(status) &&
      (row.kind === "project"
        ? Boolean(row.isBlocker || blockerReasons.length > 0)
        : row.isBlocker && blockerReasons.length > 0),
    isCritical: row.isCritical,
    canManage,
    ...actions,
    planGoalId: planGoalId ?? null,
    planGoalTitle: det?.plan_goal_title ?? null,
    assigneeName: clean(row.assigneeName),
    ownerName: clean(pr?.ownerName ?? load?.owner_name ?? det?.owner_name),
    blockerReasons,
    dependencyChain: {
      upstream,
      current: row.workId ? makeNode(row.workId) : null,
      downstream,
      hasCycle: Boolean(dep?.has_cycle),
      hasRedactedCrossDepartment: hasRed,
    },
    projectImpact: {
      projectTitle,
      projectedDeliveryDate: projDate,
      targetEnd,
      lateDays,
      statusKind:
        lateDays > 0
          ? "late"
          : (pr?.blockerCount ?? 0) > 0
            ? "atRisk"
            : "normal",
    },
    relatedSuggestions: filterRelatedSuggestions(
      opts.suggestions,
      row.projectId,
      row.workId,
    ),
    memberLoads,
    hasRedactedMembers: Boolean(
      hasRedDot ||
        load?.has_redacted_cross_department ||
        det?.has_redacted_cross_department,
    ),
  }
}
