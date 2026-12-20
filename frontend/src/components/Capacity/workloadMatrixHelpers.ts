import type { CarryOverPlanItem, WeekLoad, WorkloadPublic } from "@/client"
import { addDaysIso, parseIsoDateUtc } from "./dateUtils"
import { effectiveWeekCap, isWeekOverLimit, occupiedPercent } from "./shared"
import {
  resolveWorkloadRingState,
  type WorkloadRingState,
} from "./WorkloadRingBadge"

export type TeamQuickFilter = "all" | "overload" | "carryover"

export type DepartmentGroup = {
  key: string
  label: string
  rows: WorkloadPublic[]
  /** Focus-week mean of confirmed rows only; null when nobody confirmed that week. */
  avgLoad: number | null
  overloadCount: number
  elasticCount: number
  holdCount: number
  carryOverCount: number
}

export const CARRY_OVER_MAX_ROWS = 200

/** Tier of a weekly total against the person's cap and the org regular quota. */
export function resolveCappedRingState(
  total: number,
  regularCap: number,
  cap: number,
): WorkloadRingState {
  if (total > cap) return "over_limit"
  return total > regularCap ? "elastic" : "regular"
}

export type CanManage = boolean | ((row: WorkloadPublic) => boolean)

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
  if (isWeekOverLimit(week)) return "over_limit"
  if (week.load_state) return week.load_state
  const total = week.status === "confirmed" ? occupiedPercent(week) : null
  return resolveWorkloadRingState(total, week.status !== "confirmed")
}

function focusWeeksOf(row: WorkloadPublic, focusWeek?: string): WeekLoad[] {
  if (!focusWeek) return row.weeks
  const target = row.weeks.find((w) => w.week_start === focusWeek)
  return target ? [target] : []
}

/** Over limit in `week`, or in any loaded week when `week` is omitted. */
export function isRowOverloaded(row: WorkloadPublic, week?: string): boolean {
  return focusWeeksOf(row, week).some(isWeekOverLimit)
}

/** Distinct overloaded employees per loaded week; the one source for column header counts. */
export function countOverloadedByWeek(
  rows: WorkloadPublic[],
): Map<string, number> {
  const counts = new Map<string, number>()
  for (const row of rows) {
    for (const week of row.weeks) {
      counts.set(
        week.week_start,
        (counts.get(week.week_start) ?? 0) + (isWeekOverLimit(week) ? 1 : 0),
      )
    }
  }
  return counts
}

export function resolveFocusWeek(
  rows: WorkloadPublic[],
  planItems: CarryOverPlanItem[],
): string | undefined {
  const loaded = rows[0]?.weeks.map((w) => w.week_start) ?? []
  const counts = new Map<string, number>()
  for (const item of planItems) {
    if (!loaded.includes(item.target_week_start)) continue
    counts.set(
      item.target_week_start,
      (counts.get(item.target_week_start) ?? 0) + 1,
    )
  }
  let bestWeek = loaded[0]
  let bestCount = 0
  for (const [week, count] of counts) {
    if (count > bestCount) {
      bestWeek = week
      bestCount = count
    }
  }
  return bestWeek
}

const canManageRow = (canManage: CanManage | undefined, row: WorkloadPublic) =>
  typeof canManage === "function" ? canManage(row) : !!canManage

export function getCarryOverEligibility(
  row: WorkloadPublic,
  opts: {
    canManage: CanManage
    planByEmployee: Map<string, CarryOverPlanItem>
  },
): CarryOverEligibility {
  if (!canManageRow(opts.canManage, row)) {
    return { eligible: false, reasonKey: "capacity.team.excludeNotManaged" }
  }
  const planItem = opts.planByEmployee.get(row.employee_id)
  if (!planItem) {
    return {
      eligible: false,
      reasonKey: row.last_confirmed
        ? "capacity.team.excludeAlreadyConfirmed"
        : "capacity.team.excludeNoBaseline",
    }
  }
  const target = row.weeks.find(
    (w) => w.week_start === planItem.target_week_start,
  )
  if (!target) {
    return {
      eligible: false,
      reasonKey: "capacity.team.excludeTargetNotLoaded",
    }
  }
  if (target.status === "confirmed") {
    return {
      eligible: false,
      reasonKey: "capacity.team.excludeAlreadyConfirmed",
    }
  }
  if ((target.hold_percent ?? 0) > 0 || (target.holds?.length ?? 0) > 0) {
    return { eligible: false, reasonKey: "capacity.team.excludeHoldConflict" }
  }
  if (
    planItem.other_percent + target.platform_percent >
    effectiveWeekCap(target.capacity_percent)
  ) {
    return { eligible: false, reasonKey: "capacity.team.excludeOverLimit" }
  }
  return { eligible: true, planItem }
}

export function buildDepartmentGroups(
  rows: WorkloadPublic[],
  opts: {
    focusWeek?: string
    /** Locks overload counting to one week; the whole loaded window when omitted. */
    overloadWeek?: string | null
    planByEmployee: Map<string, CarryOverPlanItem>
    unassignedLabel: string
    canManage?: CanManage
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
      if (
        getCarryOverEligibility(row, {
          canManage: opts.canManage ?? false,
          planByEmployee: opts.planByEmployee,
        }).eligible
      ) {
        carryOverCount += 1
      }
      if (isRowOverloaded(row, opts.overloadWeek ?? undefined))
        overloadCount += 1
      const focus = opts.focusWeek
        ? row.weeks.find((w) => w.week_start === opts.focusWeek)
        : row.weeks[0]
      if (focus && focus.status === "confirmed") {
        sumLoad += occupiedPercent(focus)
        confirmedCount += 1
      }
      const weeks = focusWeeksOf(row, opts.focusWeek)
      if (weeks.some((w) => resolveWeekRingState(w) === "elastic")) {
        elasticCount += 1
      }
      if (weeks.some((w) => (w.hold_percent ?? 0) > 0)) {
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
      avgLoad: confirmedCount > 0 ? Math.round(sumLoad / confirmedCount) : null,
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
    overloadWeek?: string | null
    planByEmployee: Map<string, CarryOverPlanItem>
    canManage?: CanManage
  },
): DepartmentGroup[] {
  if (filter === "all") return groups
  const filtered: DepartmentGroup[] = []
  for (const group of groups) {
    const rows =
      filter === "overload"
        ? group.rows.filter((r) =>
            isRowOverloaded(r, opts.overloadWeek ?? undefined),
          )
        : group.rows.filter(
            (r) =>
              getCarryOverEligibility(r, {
                canManage: opts.canManage ?? false,
                planByEmployee: opts.planByEmployee,
              }).eligible,
          )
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
  capOverride?: number,
): {
  overLimit: boolean
  maxTotal: number
  overWeeks: string[]
  unverifiedWeeks: string[]
} {
  if (!Number.isFinite(otherPercent) || otherPercent < 0) {
    return { overLimit: false, maxTotal: 0, overWeeks: [], unverifiedWeeks: [] }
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
      const next = addDaysIso(cursor, 7)
      if (!next) break
      cursor = next
    }
  } else if (startWeek) {
    weeksToCheck.push(startWeek)
  }
  let maxTotal = 0
  let maxOverTotal = 0
  const overWeeks: string[] = []
  const unverifiedWeeks: string[] = []
  for (const wk of weeksToCheck) {
    const loaded = byWeek.get(wk)
    if (!loaded) {
      unverifiedWeeks.push(wk)
      continue
    }
    const total = otherPercent + loaded.platform_percent
    if (total > maxTotal) maxTotal = total
    if (total > effectiveWeekCap(capOverride ?? loaded.capacity_percent)) {
      overWeeks.push(wk)
      if (total > maxOverTotal) maxOverTotal = total
    }
  }
  return {
    overLimit: overWeeks.length > 0,
    // the warning quotes the weeks that actually break their cap
    maxTotal: overWeeks.length > 0 ? maxOverTotal : maxTotal,
    overWeeks,
    unverifiedWeeks,
  }
}

export function carryOverPreviewSignature(
  items: CarryOverPlanItem[],
  platformByEmployee?: Map<string, number>,
  capByEmployee?: Map<string, number>,
): string {
  return [...items]
    .sort((a, b) => a.employee_id.localeCompare(b.employee_id))
    .map(
      (i) =>
        `${i.employee_id}:${i.target_week_start}:${i.baseline_week_start}:${i.other_percent}:${platformByEmployee?.get(i.employee_id) ?? 0}:${capByEmployee?.get(i.employee_id) ?? 100}`,
    )
    .join("|")
}

export const INVALIDATED_CARRY_OVER_SIGNATURE = "__invalidated__"

/** A frozen preview is stale once the live selection, target-week load or fetch state differs. */
export function deriveCarryOverPreviewState(opts: {
  previewItems: CarryOverPlanItem[] | null
  previewSignature: string | null
  selectedPlanItems: CarryOverPlanItem[]
  platformByEmployee?: Map<string, number>
  capByEmployee?: Map<string, number>
  isFetching: boolean
  confirmChecked: boolean
}): { isPreviewStale: boolean; effectiveConfirmed: boolean } {
  const { previewItems, platformByEmployee, capByEmployee } = opts
  if (!previewItems) return { isPreviewStale: false, effectiveConfirmed: false }
  const frozen = carryOverPreviewSignature(
    previewItems,
    platformByEmployee,
    capByEmployee,
  )
  const live = carryOverPreviewSignature(
    opts.selectedPlanItems,
    platformByEmployee,
    capByEmployee,
  )
  const hasOverLimit = previewItems.some(
    (i) =>
      i.other_percent + (platformByEmployee?.get(i.employee_id) ?? 0) >
      effectiveWeekCap(capByEmployee?.get(i.employee_id)),
  )
  const matchesSelection =
    previewItems.length > 0 &&
    previewItems.length === opts.selectedPlanItems.length &&
    frozen === live
  const matchesOpened =
    opts.previewSignature !== INVALIDATED_CARRY_OVER_SIGNATURE &&
    (opts.previewSignature == null || opts.previewSignature === frozen)
  const isPreviewStale = !matchesSelection || hasOverLimit || !matchesOpened
  return {
    isPreviewStale,
    effectiveConfirmed:
      opts.confirmChecked && !isPreviewStale && !opts.isFetching,
  }
}
