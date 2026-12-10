import type {
  DependencyOutput,
  GoalDetail,
  ScheduleOutput,
  WorkStatus,
} from "@/client"
import {
  addDaysIso,
  DAY_MS,
  mondayUtcMs,
  parseIsoDateUtc,
} from "@/components/Capacity/dateUtils"

export type DailyGanttWorkInput = {
  id: string
  parent_work_id?: string | null
  title: string
  window_start: string
  window_end: string
  status?: WorkStatus | string
}
export type DailyGanttProjectInput = {
  id: string
  title: string
  target_start: string
  target_end: string
  milestone_start?: string
  milestone_end?: string
  plan_goal_id?: string | null
  can_manage?: boolean
  works: readonly DailyGanttWorkInput[]
}
export type DailyGanttDependencyInput = {
  criticalPathWorkIds?: readonly string[]
  workDependencies?: readonly {
    source_id: string
    target_id: string
    kind?: string
  }[]
  resourceConflicts?: readonly {
    work_a: string
    work_b: string
    person_id?: string
    week_start?: string
    overloaded?: boolean
  }[]
  personNames?: Readonly<Record<string, string>>
  workTitles?: Readonly<Record<string, string>>
}
export type BlockerReason =
  | { kind: "overdue"; targetEnd: string }
  | { kind: "dependency"; sourceTitle: string }
  | { kind: "conflict"; personName: string; weekStart: string }

export type DailyGanttRow = {
  id: string
  workId?: string
  projectId: string
  parentRowId?: string
  ancestorIds: string[]
  level: number
  kind: "project" | "work" | "subwork"
  title: string
  startIso: string
  endIso: string
  durationDays: number
  leftPct: number
  widthPct: number
  endEdgePct: number
  status?: string
  planGoalId?: string | null
  canManage?: boolean
  hasChildren: boolean
  isCritical: boolean
  isBlocker: boolean
  blockerReasons: BlockerReason[]
}

export type DailyGanttModel = {
  isEmpty: boolean
  totalDays: number
  todayIndex: number | null
  days: {
    iso: string
    dayOfMonth: number
    isWeekend: boolean
    isToday: boolean
  }[]
  months: { key: string; startCol: number; spanCols: number }[]
  weeks: { key: string; weekNum: number; startCol: number; spanCols: number }[]
  rows: DailyGanttRow[]
}

const diffDaysUtc = (aIso: string, bIso: string) => {
  const [a, b] = [parseIsoDateUtc(aIso), parseIsoDateUtc(bIso)]
  return a && b ? Math.round((b.getTime() - a.getTime()) / DAY_MS) : null
}

function normalizeSpan(
  rawS?: string | null,
  rawE?: string | null,
): { start: string; end: string } | null {
  const [s, e] = [
    rawS ? parseIsoDateUtc(rawS) : null,
    rawE ? parseIsoDateUtc(rawE) : null,
  ]
  if (!s && !e) return null
  if (s && !e) return { start: rawS!, end: rawS! }
  if (!s && e) return { start: rawE!, end: rawE! }
  return e!.getTime() < s!.getTime()
    ? { start: rawS!, end: rawS! }
    : { start: rawS!, end: rawE! }
}

function isoWeekNum(dt: Date): number {
  const d = new Date(
    Date.UTC(dt.getUTCFullYear(), dt.getUTCMonth(), dt.getUTCDate()),
  )
  d.setUTCDate(d.getUTCDate() + 4 - (d.getUTCDay() || 7))
  return Math.ceil(
    ((d.getTime() - Date.UTC(d.getUTCFullYear(), 0, 1)) / DAY_MS + 1) / 7,
  )
}

function barGeom(
  start: string,
  end: string,
  tlStart: string,
  totalDays: number,
) {
  const sp = normalizeSpan(start, end)
  if (!sp || totalDays <= 0)
    return {
      startIso: start,
      endIso: start,
      durationDays: 1,
      leftPct: 0,
      widthPct: 0,
      endEdgePct: 0,
    }
  const sIdx = diffDaysUtc(tlStart, sp.start) ?? 0
  const eIdx = diffDaysUtc(tlStart, sp.end) ?? sIdx
  const durationDays = Math.max(1, eIdx - sIdx + 1)
  return {
    startIso: sp.start,
    endIso: sp.end,
    durationDays,
    leftPct: (sIdx / totalDays) * 100,
    widthPct: (durationDays / totalDays) * 100,
    endEdgePct: ((sIdx + durationDays) / totalDays) * 100,
  }
}

export function fromScheduleAndDependency({
  goalDetail,
  goalDetailsById,
  scheduleOutput,
  dependencyOutput,
  fallbackTitle,
  planGoalId,
  planGoalByProjectId,
  canManageProject,
}: {
  goalDetail?: GoalDetail
  goalDetailsById?: ReadonlyMap<string, GoalDetail>
  scheduleOutput?: ScheduleOutput | null
  dependencyOutput?: DependencyOutput | null
  fallbackTitle?: string
  planGoalId?: string | null
  planGoalByProjectId?: ReadonlyMap<string, string | null | undefined>
  canManageProject?: (projectId: string, detail?: GoalDetail) => boolean
}): {
  projects: DailyGanttProjectInput[]
  dependency?: DailyGanttDependencyInput
} {
  const schedGoals = scheduleOutput?.goals ?? []
  const workTitles = {
    ...Object.fromEntries(
      Array.from(goalDetailsById?.values() ?? (goalDetail ? [goalDetail] : []))
        .flatMap((g) => g.works ?? [])
        .map((w) => [w.id, w.title]),
    ),
    ...(scheduleOutput?.work_titles ?? {}),
  }
  const pgOf = (gid: string) =>
    planGoalByProjectId?.has(gid)
      ? (planGoalByProjectId.get(gid) ?? null)
      : gid === goalDetail?.id
        ? (planGoalId ?? null)
        : null
  const laneFromDetail = (
    det: GoalDetail,
    sg?: (typeof schedGoals)[number],
  ): DailyGanttProjectInput => {
    const swMap = new Map((sg?.works ?? []).map((w) => [w.work_id, w]))
    return {
      id: det.id,
      title: det.title,
      target_start: det.target_start,
      target_end: det.target_end,
      milestone_start: sg?.milestone_start,
      milestone_end: sg?.milestone_end,
      plan_goal_id: pgOf(det.id),
      can_manage: canManageProject?.(det.id, det) ?? false,
      works: (det.works ?? []).map((w) => ({
        id: w.id,
        parent_work_id: w.parent_work_id ?? null,
        title: w.title,
        window_start: swMap.get(w.id)?.milestone_start ?? w.window_start,
        window_end: swMap.get(w.id)?.milestone_end ?? w.window_end,
        status: w.status,
      })),
    }
  }
  const projects: DailyGanttProjectInput[] = schedGoals.map((sg) => {
    const det =
      goalDetailsById?.get(sg.goal_id) ??
      (goalDetail && sg.goal_id === goalDetail.id ? goalDetail : undefined)
    if (det) return laneFromDetail(det, sg)
    return {
      id: sg.goal_id,
      title:
        scheduleOutput?.goal_titles?.[sg.goal_id] ??
        fallbackTitle ??
        sg.goal_id,
      target_start: sg.target_start,
      target_end: sg.target_end,
      milestone_start: sg.milestone_start,
      milestone_end: sg.milestone_end,
      plan_goal_id: pgOf(sg.goal_id),
      can_manage: canManageProject?.(sg.goal_id) ?? false,
      works: sg.works.map((w) => ({
        id: w.work_id,
        title: workTitles[w.work_id] ?? w.work_id,
        window_start: w.milestone_start,
        window_end: w.milestone_end,
      })),
    }
  })
  if (goalDetail && !schedGoals.some((sg) => sg.goal_id === goalDetail.id)) {
    projects.unshift(laneFromDetail(goalDetail))
  }
  const dep =
    dependencyOutput && !Array.isArray(dependencyOutput)
      ? dependencyOutput
      : undefined
  const perProjectCriticalIds = dep?.project_critical_paths
    ? Object.values(dep.project_critical_paths).flatMap((ids) =>
        Array.isArray(ids) ? ids : [],
      )
    : []
  const criticalPathWorkIds = Array.from(
    new Set(
      perProjectCriticalIds.length > 0
        ? perProjectCriticalIds
        : Array.isArray(dep?.logic_critical_path)
          ? dep.logic_critical_path
          : [],
    ),
  )
  return {
    projects,
    dependency: dep
      ? {
          criticalPathWorkIds,
          workDependencies: Array.isArray(dep.work_dependencies)
            ? dep.work_dependencies
            : [],
          resourceConflicts: Array.isArray(dep.resource_conflicts)
            ? dep.resource_conflicts
            : [],
          personNames: dep.person_names ?? scheduleOutput?.person_names,
          workTitles: { ...workTitles, ...(dep.work_titles ?? {}) },
        }
      : undefined,
  }
}

export function buildDailyGanttModel({
  projects,
  dependency,
  todayIso,
  redactedPersonLabel = "",
}: {
  projects: readonly DailyGanttProjectInput[]
  dependency?: DailyGanttDependencyInput
  todayIso?: string
  redactedPersonLabel?: string
}): DailyGanttModel {
  const allDates: string[] = []
  for (const p of projects) {
    for (const sp of [
      normalizeSpan(
        p.milestone_start ?? p.target_start,
        p.milestone_end ?? p.target_end,
      ),
      normalizeSpan(p.target_start, p.target_end),
      ...p.works.map((w) => normalizeSpan(w.window_start, w.window_end)),
    ]) {
      if (sp) allDates.push(sp.start, sp.end)
    }
  }
  if (!projects.length || !allDates.length) {
    return {
      isEmpty: true,
      totalDays: 0,
      todayIndex: null,
      days: [],
      months: [],
      weeks: [],
      rows: [],
    }
  }
  allDates.sort()
  const [tlStart, tlEnd] = [allDates[0]!, allDates[allDates.length - 1]!]
  const totalDays = Math.max(1, (diffDaysUtc(tlStart, tlEnd) ?? 0) + 1)

  const days: DailyGanttModel["days"] = []
  const months: DailyGanttModel["months"] = []
  const weeks: DailyGanttModel["weeks"] = []
  let todayIndex: number | null = null

  for (let i = 0; i < totalDays; i += 1) {
    const iso = addDaysIso(tlStart, i)!
    const dt = parseIsoDateUtc(iso)!
    const dow = dt.getUTCDay()
    const isToday = Boolean(todayIso && iso === todayIso)
    if (isToday) todayIndex = i
    days.push({
      iso,
      dayOfMonth: dt.getUTCDate(),
      isWeekend: dow === 0 || dow === 6,
      isToday,
    })
    const mKey = iso.slice(0, 7)
    const lastM = months[months.length - 1]
    if (lastM?.key === mKey) lastM.spanCols += 1
    else months.push({ key: mKey, startCol: i, spanCols: 1 })
    const wKey = new Date(mondayUtcMs(dt)).toISOString().slice(0, 10)
    const lastW = weeks[weeks.length - 1]
    if (lastW?.key === wKey) lastW.spanCols += 1
    else
      weeks.push({
        key: wKey,
        weekNum: isoWeekNum(dt),
        startCol: i,
        spanCols: 1,
      })
  }

  const criticalIds = new Set(dependency?.criticalPathWorkIds ?? [])
  const deps = dependency?.workDependencies ?? []
  const conflicts = dependency?.resourceConflicts ?? []
  const workTitles = dependency?.workTitles ?? {}
  const personNames = dependency?.personNames ?? {}
  const rows: DailyGanttRow[] = []

  for (const p of projects) {
    const pSpan = normalizeSpan(
      p.milestone_start ?? p.target_start,
      p.milestone_end ?? p.target_end,
    ) ?? { start: tlStart, end: tlStart }
    const pGeom = barGeom(pSpan.start, pSpan.end, tlStart, totalDays)
    const byId = new Map(p.works.map((w) => [w.id, w]))
    const childrenMap = new Map<string, DailyGanttWorkInput[]>()
    const topWorks: DailyGanttWorkInput[] = []
    for (const w of p.works) {
      if (
        w.parent_work_id &&
        w.parent_work_id !== w.id &&
        byId.has(w.parent_work_id)
      ) {
        childrenMap.set(w.parent_work_id, [
          ...(childrenMap.get(w.parent_work_id) ?? []),
          w,
        ])
      } else topWorks.push(w)
    }

    rows.push({
      id: `proj:${p.id}`,
      projectId: p.id,
      ancestorIds: [],
      level: 0,
      kind: "project",
      title: p.title,
      ...pGeom,
      planGoalId: p.plan_goal_id,
      hasChildren: topWorks.length > 0,
      isCritical: false,
      isBlocker: false,
      blockerReasons: [],
    })

    const targetEndIso = normalizeSpan(p.target_start, p.target_end)?.end
    const visited = new Set<string>()
    const pushWork = (
      w: DailyGanttWorkInput,
      level: number,
      parentRowId: string,
      ancestorIds: string[],
    ) => {
      if (visited.has(w.id)) return
      visited.add(w.id)
      const wSpan = normalizeSpan(w.window_start, w.window_end) ?? {
        start: pGeom.startIso,
        end: pGeom.startIso,
      }
      const wGeom = barGeom(wSpan.start, wSpan.end, tlStart, totalDays)
      const children = childrenMap.get(w.id) ?? []
      const isCritical = criticalIds.has(w.id)
      const blockerReasons: BlockerReason[] = []
      if (isCritical && w.status !== "done" && w.status !== "cancelled") {
        if (targetEndIso && wGeom.endIso > targetEndIso)
          blockerReasons.push({ kind: "overdue", targetEnd: targetEndIso })
        for (const d of deps) {
          if (d.target_id !== w.id) continue
          const src = byId.get(d.source_id)
          const satisfied =
            d.kind === "start_to_start"
              ? src?.status === "in_progress" || src?.status === "done"
              : src?.status === "done"
          if (!satisfied) {
            blockerReasons.push({
              kind: "dependency",
              sourceTitle: src?.title ?? workTitles[d.source_id] ?? d.source_id,
            })
          }
        }
        for (const rc of conflicts) {
          if (
            (rc.work_a === w.id || rc.work_b === w.id) &&
            rc.overloaded !== false
          ) {
            const personName =
              rc.person_id && rc.person_id !== "redacted"
                ? (personNames[rc.person_id] ?? redactedPersonLabel)
                : redactedPersonLabel
            blockerReasons.push({
              kind: "conflict",
              personName,
              weekStart: rc.week_start ?? "",
            })
          }
        }
      }
      const rowId = `work:${w.id}`
      rows.push({
        id: rowId,
        workId: w.id,
        projectId: p.id,
        parentRowId,
        ancestorIds,
        level,
        kind: level === 1 ? "work" : "subwork",
        title: w.title,
        ...wGeom,
        status: w.status,
        canManage: Boolean(p.can_manage),
        hasChildren: children.length > 0,
        isCritical,
        isBlocker: isCritical && blockerReasons.length > 0,
        blockerReasons,
      })
      for (const c of children)
        pushWork(c, level + 1, rowId, [...ancestorIds, rowId])
    }
    for (const w of topWorks) pushWork(w, 1, `proj:${p.id}`, [`proj:${p.id}`])
  }

  return { isEmpty: false, totalDays, todayIndex, days, months, weeks, rows }
}
