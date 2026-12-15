import type { CarryOverPlanItem, WeekLoad, WorkloadPublic } from "@/client"
import { addWeeks, parseIsoDateUtc } from "./dateUtils"
import { occupiedPercent } from "./shared"
import {
  resolveWorkloadRingState,
  type WorkloadRingState,
} from "./WorkloadRingBadge"

export type TeamQuickFilter = "all" | "overload" | "carryover"

export type DepartmentGroup = {
  key: string
  label: string
  rows: WorkloadPublic[]
  avgLoad: number
  overloadCount: number
  elasticCount: number
  holdCount: number
  carryOverCount: number
}

export type CarryOverEligibility = {
  eligible: boolean
  planItem?: CarryOverPlanItem
  reasonKey?: string
}

export function formatDepartmentPath(
  path: string[] | undefined,
  fallbackName: string | null | undefined,
  unassignedLabel: string,
): string {
  if (path && path.length > 0) return path.join(" › ")
  return fallbackName || unassignedLabel
}

export function resolveWeekRingState(week: WeekLoad): WorkloadRingState {
  if (week.load_state) return week.load_state
  const total = week.status === "confirmed" ? occupiedPercent(week) : null
  if (
    week.status === "confirmed" &&
    total !== null &&
    total > week.capacity_percent
  ) {
    return "over_limit"
  }
  return resolveWorkloadRingState(total, week.status !== "confirmed")
}

export function isWeekOverLimit(week: WeekLoad): boolean {
  if (week.load_state === "over_limit") return true
  if (week.status !== "confirmed") return false
  const total = occupiedPercent(week)
  return total > 100 || total > week.capacity_percent
}

export function isRowOverloaded(
  row: WorkloadPublic,
  focusWeek?: string,
): boolean {
  if (focusWeek) {
    const target = row.weeks.find((w) => w.week_start === focusWeek)
    if (target && isWeekOverLimit(target)) return true
  }
  return row.weeks.some(isWeekOverLimit)
}

export function resolveFocusWeek(
  rows: WorkloadPublic[],
  planItems: CarryOverPlanItem[],
): string | undefined {
  if (planItems.length > 0) {
    const counts = new Map<string, number>()
    for (const item of planItems) {
      counts.set(
        item.target_week_start,
        (counts.get(item.target_week_start) ?? 0) + 1,
      )
    }
    let bestWeek = planItems[0].target_week_start
    let bestCount = 0
    for (const [week, count] of counts) {
      if (count > bestCount) {
        bestWeek = week
        bestCount = count
      }
    }
    return bestWeek
  }
  return rows[0]?.weeks[0]?.week_start
}

export function getCarryOverEligibility(
  row: WorkloadPublic,
  opts: {
    canManage: boolean
    planByEmployee: Map<string, CarryOverPlanItem>
  },
): CarryOverEligibility {
  if (!opts.canManage) {
    return { eligible: false, reasonKey: "capacity.team.excludeNotManaged" }
  }
  const planItem = opts.planByEmployee.get(row.employee_id)
  if (planItem) {
    const targetWeek = row.weeks.find(
      (w) => w.week_start === planItem.target_week_start,
    )
    if (
      targetWeek &&
      ((targetWeek.hold_percent ?? 0) > 0 ||
        (targetWeek.holds?.length ?? 0) > 0)
    ) {
      return { eligible: false, reasonKey: "capacity.team.excludeHoldConflict" }
    }
    return { eligible: true, planItem }
  }
  if (!row.last_confirmed) {
    return { eligible: false, reasonKey: "capacity.team.excludeNoBaseline" }
  }
  return { eligible: false, reasonKey: "capacity.team.excludeAlreadyConfirmed" }
}

export function buildDepartmentGroups(
  rows: WorkloadPublic[],
  opts: {
    focusWeek?: string
    planByEmployee: Map<string, CarryOverPlanItem>
    unassignedLabel: string
  },
): DepartmentGroup[] {
  const byKey = new Map<string, WorkloadPublic[]>()
  for (const row of rows) {
    const key = row.department_id ?? "__unassigned__"
    const list = byKey.get(key)
    if (list) list.push(row)
    else byKey.set(key, [row])
  }
  const groups: DepartmentGroup[] = []
  for (const [key, groupRows] of byKey) {
    const first = groupRows[0]
    let sumLoad = 0
    let confirmedCount = 0
    let overloadCount = 0
    let elasticCount = 0
    let holdCount = 0
    let carryOverCount = 0
    for (const row of groupRows) {
      if (opts.planByEmployee.has(row.employee_id)) carryOverCount += 1
      if (isRowOverloaded(row, opts.focusWeek)) overloadCount += 1
      const focus =
        (opts.focusWeek
          ? row.weeks.find((w) => w.week_start === opts.focusWeek)
          : undefined) ?? row.weeks[0]
      if (focus && focus.status === "confirmed") {
        sumLoad += occupiedPercent(focus)
        confirmedCount += 1
      } else if (row.confirmed_percent != null) {
        sumLoad += row.confirmed_percent
        confirmedCount += 1
      }
      if (row.weeks.some((w) => resolveWeekRingState(w) === "elastic")) {
        elasticCount += 1
      }
      if (row.weeks.some((w) => (w.hold_percent ?? 0) > 0)) {
        holdCount += 1
      }
    }
    groups.push({
      key,
      label: formatDepartmentPath(
        first.department_path,
        first.department_name,
        opts.unassignedLabel,
      ),
      rows: groupRows,
      avgLoad: confirmedCount > 0 ? Math.round(sumLoad / confirmedCount) : 0,
      overloadCount,
      elasticCount,
      holdCount,
      carryOverCount,
    })
  }
  return groups
}

export function filterDepartmentGroups(
  groups: DepartmentGroup[],
  filter: TeamQuickFilter,
  opts: {
    focusWeek?: string
    planByEmployee: Map<string, CarryOverPlanItem>
  },
): DepartmentGroup[] {
  if (filter === "all") return groups
  const filtered: DepartmentGroup[] = []
  for (const group of groups) {
    const rows =
      filter === "overload"
        ? group.rows.filter((r) => isRowOverloaded(r, opts.focusWeek))
        : group.rows.filter((r) => opts.planByEmployee.has(r.employee_id))
    if (rows.length > 0) {
      filtered.push({ ...group, rows })
    }
  }
  return filtered
}

export function computeAdjustmentOverLimit(
  workload: WorkloadPublic,
  startWeek: string,
  endWeek: string,
  otherPercent: number,
): { overLimit: boolean; maxTotal: number; overWeeks: string[] } {
  if (!Number.isFinite(otherPercent) || otherPercent < 0) {
    return { overLimit: false, maxTotal: 0, overWeeks: [] }
  }
  const byWeek = new Map(workload.weeks.map((w) => [w.week_start, w]))
  const weeksToCheck: string[] = []
  if (
    parseIsoDateUtc(startWeek) &&
    parseIsoDateUtc(endWeek) &&
    startWeek <= endWeek
  ) {
    let cursor = startWeek
    for (let i = 0; i < 52 && cursor <= endWeek; i += 1) {
      weeksToCheck.push(cursor)
      cursor = addWeeks(cursor, 1)
    }
  } else if (startWeek) {
    weeksToCheck.push(startWeek)
  }
  let maxTotal = 0
  const overWeeks: string[] = []
  for (const wk of weeksToCheck) {
    const total = otherPercent + (byWeek.get(wk)?.platform_percent ?? 0)
    if (total > maxTotal) maxTotal = total
    if (total > 100) overWeeks.push(wk)
  }
  return { overLimit: overWeeks.length > 0, maxTotal, overWeeks }
}
