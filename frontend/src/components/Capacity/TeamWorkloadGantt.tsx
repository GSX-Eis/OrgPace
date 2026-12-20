import { ChevronDown, ChevronRight, Lock } from "lucide-react"
import type { ReactNode } from "react"
import { useTranslation } from "react-i18next"
import type {
  CarryOverPlanItem,
  RedactedDepartmentSummary,
  WorkloadPublic,
} from "@/client"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { useIsMobile } from "@/hooks/useMobile"
import { cn } from "@/lib/utils"
import {
  forecastSurface,
  loadBandLabel,
  loadColors,
  UtilizationBadge,
  weekLabel,
} from "./shared"
import {
  baseline,
  segmentKinds,
  timelineWidth,
  type WorkloadSelection,
} from "./WorkloadGanttShared"
import { CurrentWeekLine, Timeline, WeekHeader } from "./WorkloadTimeline"
import {
  type DepartmentGroup,
  formatDepartmentPath,
  getCarryOverEligibility,
} from "./workloadMatrixHelpers"

export { WorkloadDetails } from "./WorkloadDetails"
export type { WorkloadSelection } from "./WorkloadGanttShared"

export function WorkloadLegend() {
  const { t } = useTranslation()
  const entries = [
    ...Object.entries(loadColors).map(([band, color]) => ({
      key: band,
      label:
        band === "overloaded"
          ? t("capacity.gantt.overloadLegend")
          : loadBandLabel(band as WorkloadPublic["band"]),
      color: color.bar,
    })),
    ...Object.entries(segmentKinds).map(([kind, { labelKey, color }]) => ({
      key: kind,
      label: t(labelKey),
      color,
    })),
    {
      key: "other",
      label: t("capacity.gantt.otherWork"),
      color: `border-transparent ${baseline}`,
    },
    {
      key: "forecast",
      label: t("capacity.gantt.forecastBaseline"),
      color: forecastSurface,
    },
  ]
  return (
    <ul
      aria-label={t("capacity.gantt.legendAria")}
      className="flex flex-wrap gap-x-3 gap-y-1.5 text-xs"
    >
      {entries.map(({ key, label, color }) => (
        <li key={key} className="flex items-center gap-1.5">
          <span
            aria-hidden="true"
            className={cn("h-2.5 w-3.5 rounded-xs border", color)}
          />
          {label}
        </li>
      ))}
    </ul>
  )
}

export function TeamWorkloadRingLegend() {
  const { t } = useTranslation()
  const items = [
    {
      key: "regular",
      dot: "border-teal-600 bg-teal-600",
      label: t("capacity.team.legendRegular"),
    },
    {
      key: "elastic",
      dot: "border-amber-500 bg-amber-500",
      label: t("capacity.team.legendElastic"),
    },
    {
      key: "over",
      dot: "border-red-600 bg-red-600",
      label: t("capacity.team.legendOverLimit"),
    },
    {
      key: "hold",
      dot: "border-dashed border-sky-600 bg-sky-500/15",
      label: t("capacity.team.legendHold"),
    },
  ]
  return (
    <ul
      aria-label={t("capacity.team.ringLegendAria")}
      className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground"
    >
      {items.map((item) => (
        <li key={item.key} className="inline-flex items-center gap-1.5">
          <span
            aria-hidden="true"
            className={cn("size-2.5 rounded-full border-2", item.dot)}
          />
          {item.label}
        </li>
      ))}
    </ul>
  )
}

export function TeamWorkloadGantt({
  groups,
  redactedDepartments = [],
  collapsedGroups,
  onToggleGroup,
  canEdit,
  planByEmployee,
  selectedEmployeeIds,
  onToggleEmployee,
  appliedCarryOver,
  focusWeek,
  overloadCounts,
  overloadWeek,
  onToggleOverloadWeek,
  current,
  actions,
  activeEmployee,
  activeWeek,
  defaultAllocationCapPercent = 70,
  onSelect,
  onOpenRedactedNotice,
  onOpenCrossDeptBorrow,
}: {
  groups: DepartmentGroup[]
  redactedDepartments?: RedactedDepartmentSummary[]
  collapsedGroups: Set<string>
  onToggleGroup: (key: string) => void
  canEdit: (row: WorkloadPublic) => boolean
  planByEmployee: Map<string, CarryOverPlanItem>
  selectedEmployeeIds: Set<string>
  onToggleEmployee: (employeeId: string, checked: boolean) => void
  appliedCarryOver: Map<string, { week: string; percent: number }>
  focusWeek?: string
  overloadCounts?: Map<string, number>
  overloadWeek?: string | null
  onToggleOverloadWeek?: (week: string) => void
  current: string
  actions: (row: WorkloadPublic) => ReactNode
  activeEmployee?: string
  activeWeek?: string
  defaultAllocationCapPercent?: number
  onSelect: (selection: WorkloadSelection, opener: HTMLButtonElement) => void
  onOpenRedactedNotice: (dept: RedactedDepartmentSummary) => void
  onOpenCrossDeptBorrow: (dept: RedactedDepartmentSummary) => void
}) {
  const { t } = useTranslation()
  const mobile = useIsMobile()
  const firstWeeks = groups[0]?.rows[0]?.weeks ?? []

  if (!groups.length && !redactedDepartments.length)
    return (
      <p className="rounded-xl border p-4 text-sm text-muted-foreground">
        {t("capacity.gantt.empty")}
      </p>
    )

  const identity = (row: WorkloadPublic) => (
    <div className="space-y-1">
      <div className="flex items-center justify-between gap-1.5">
        <p className="min-w-0 break-words text-sm font-semibold">
          {row.employee_name}
        </p>
        <UtilizationBadge band={row.band} percent={row.confirmed_percent} />
      </div>
      {mobile && (
        <p className="text-xs text-muted-foreground">
          {formatDepartmentPath(
            row.department_path,
            row.department_name,
            t("capacity.gantt.unassignedDept"),
          )}
        </p>
      )}
      {actions(row)}
    </div>
  )

  const renderGroupPills = (group: DepartmentGroup) => (
    <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-medium">
      <Badge variant="outline" className="tabular-nums">
        {group.avgLoad === null
          ? t("capacity.team.groupAvgLoadNone")
          : t("capacity.team.groupAvgLoad", { percent: group.avgLoad })}
      </Badge>
      <Badge
        variant="outline"
        className={cn(
          "tabular-nums",
          group.overloadCount > 0 &&
            "border-red-500/40 bg-red-500/10 text-red-700 dark:text-red-300",
        )}
      >
        {overloadWeek
          ? t("capacity.team.groupOverloadCountWeek", {
              week: weekLabel(overloadWeek),
              count: group.overloadCount,
            })
          : t("capacity.team.groupOverloadCount", {
              count: group.overloadCount,
            })}
      </Badge>
      <Badge
        variant="outline"
        className="border-amber-500/40 bg-amber-500/10 tabular-nums text-amber-800 dark:text-amber-300"
      >
        {t("capacity.team.groupElasticCount", { count: group.elasticCount })}
      </Badge>
      <Badge
        variant="outline"
        className="border-sky-500/40 bg-sky-500/10 tabular-nums text-sky-800 dark:text-sky-300"
      >
        {t("capacity.team.groupHoldCount", { count: group.holdCount })}
      </Badge>
    </div>
  )

  const renderRedactedRange = (dept: RedactedDepartmentSummary) =>
    dept.load_min_percent != null && dept.load_max_percent != null
      ? t("capacity.team.redactedLoadRange", {
          min: Math.round(dept.load_min_percent),
          max: Math.round(dept.load_max_percent),
        })
      : t("capacity.team.redactedLoadUnknown")

  const rowSelection = (row: WorkloadPublic) => {
    const eligibility = getCarryOverEligibility(row, {
      canManage: canEdit(row),
      planByEmployee,
    })
    const checked = selectedEmployeeIds.has(row.employee_id)
    return {
      eligibility,
      checked,
      preview:
        checked && eligibility.planItem
          ? {
              week: eligibility.planItem.target_week_start,
              percent: eligibility.planItem.other_percent,
            }
          : undefined,
      checkbox: (
        <Checkbox
          aria-label={t("capacity.team.selectEmployeeAria", {
            name: row.employee_name,
          })}
          checked={checked}
          disabled={!eligibility.eligible}
          title={
            eligibility.reasonKey
              ? t(eligibility.reasonKey)
              : t("capacity.team.selectEmployeeHint")
          }
          onCheckedChange={(val) =>
            onToggleEmployee(row.employee_id, val === true)
          }
        />
      ),
    }
  }

  return !mobile ? (
    <div className="overflow-x-auto border-surface-border border-b bg-surface">
      <table className="w-full text-left">
        <caption className="sr-only">
          {t("capacity.gantt.tableCaption")}
        </caption>
        <thead>
          <tr>
            <th
              scope="col"
              className="sticky left-0 z-20 w-9 min-w-9 border-r border-b bg-muted px-2 text-center text-xs"
              aria-label={t("capacity.team.selectColAria")}
            />
            <th
              scope="col"
              className="sticky left-9 z-20 w-[196px] min-w-[196px] border-r border-b bg-muted px-3 text-sm"
            >
              {t("capacity.gantt.memberCol")}
            </th>
            <th scope="col" className={cn(timelineWidth, "relative p-0")}>
              {firstWeeks.length > 0 && (
                <>
                  <CurrentWeekLine weeks={firstWeeks} current={current} />
                  <WeekHeader
                    weeks={firstWeeks}
                    current={current}
                    targetWeek={focusWeek}
                    overloadCounts={overloadCounts}
                    overloadWeek={overloadWeek}
                    onToggleOverloadWeek={onToggleOverloadWeek}
                  />
                </>
              )}
            </th>
          </tr>
        </thead>
        {groups.map((group) => {
          const collapsed = collapsedGroups.has(group.key)
          return (
            <tbody key={group.key}>
              <tr
                data-testid="dept-group-header"
                className="border-t bg-muted/70"
              >
                <th
                  scope="rowgroup"
                  colSpan={3}
                  className="p-0 text-xs font-semibold"
                >
                  <button
                    type="button"
                    aria-expanded={!collapsed}
                    onClick={() => onToggleGroup(group.key)}
                    className="flex w-full cursor-pointer items-center justify-between gap-3 px-3 py-2 text-left hover:bg-muted"
                  >
                    <span className="sticky left-0 inline-flex items-center gap-1.5">
                      {collapsed ? (
                        <ChevronRight className="size-4 shrink-0" />
                      ) : (
                        <ChevronDown className="size-4 shrink-0" />
                      )}
                      <span>
                        {t("capacity.team.groupHeaderTitle", {
                          name: group.label,
                          count: group.rows.length,
                        })}
                      </span>
                    </span>
                    {renderGroupPills(group)}
                  </button>
                </th>
              </tr>
              {!collapsed &&
                group.rows.map((row) => {
                  const { checked, preview, checkbox } = rowSelection(row)
                  return (
                    <tr
                      key={row.employee_id}
                      className={cn(
                        "border-t align-top",
                        checked && "bg-teal-50/50 dark:bg-teal-950/20",
                      )}
                    >
                      <td className="sticky left-0 z-20 w-9 min-w-9 border-r bg-surface px-2 pt-3 text-center align-top">
                        {checkbox}
                      </td>
                      <th
                        scope="row"
                        className="sticky left-9 z-20 w-[196px] min-w-[196px] border-r bg-surface p-2.5 font-normal"
                      >
                        {identity(row)}
                      </th>
                      <td className="relative p-0">
                        <CurrentWeekLine weeks={row.weeks} current={current} />
                        <Timeline
                          row={row}
                          defaultAllocationCapPercent={
                            defaultAllocationCapPercent
                          }
                          carryOverPreview={preview}
                          carryOverApplied={appliedCarryOver.get(
                            row.employee_id,
                          )}
                          activeWeek={
                            row.employee_id === activeEmployee
                              ? activeWeek
                              : undefined
                          }
                          onSelect={onSelect}
                        />
                      </td>
                    </tr>
                  )
                })}
            </tbody>
          )
        })}
        {redactedDepartments.map((dept) => {
          const deptLabel = formatDepartmentPath(
            dept.department_path,
            dept.department_name,
            t("capacity.gantt.unassignedDept"),
          )
          return (
            <tbody key={`redacted-${dept.department_id}`}>
              <tr
                data-testid="redacted-dept-row"
                className="border-t bg-slate-50/90 dark:bg-slate-900/50"
              >
                <td className="sticky left-0 z-20 w-9 min-w-9 border-r bg-slate-50/90 px-2 py-2.5 text-center dark:bg-slate-900/50">
                  <Lock
                    className="mx-auto size-4 text-muted-foreground"
                    aria-hidden="true"
                  />
                </td>
                <td colSpan={2} className="px-3 py-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <button
                      type="button"
                      onClick={() => onOpenRedactedNotice(dept)}
                      className="flex min-w-0 flex-1 cursor-pointer flex-wrap items-center gap-2 text-left text-xs hover:underline"
                    >
                      <span className="font-semibold text-foreground">
                        {t("capacity.team.redactedDeptTitle", {
                          name: deptLabel,
                          count: dept.employee_count,
                        })}
                      </span>
                      <Badge variant="outline" className="tabular-nums">
                        {renderRedactedRange(dept)}
                      </Badge>
                      <Badge
                        variant="outline"
                        className="border-sky-500/40 bg-sky-500/10 tabular-nums text-sky-800 dark:text-sky-300"
                      >
                        {t("capacity.team.redactedBorrowable", {
                          count: dept.available_borrow_count ?? 0,
                        })}
                      </Badge>
                    </button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => onOpenCrossDeptBorrow(dept)}
                    >
                      {t("capacity.team.startBorrowBtn")}
                    </Button>
                  </div>
                </td>
              </tr>
            </tbody>
          )
        })}
      </table>
    </div>
  ) : (
    <div className="space-y-4 p-3">
      {groups.map((group) => {
        const collapsed = collapsedGroups.has(group.key)
        return (
          <section
            key={group.key}
            aria-label={group.label}
            className="space-y-2"
          >
            <button
              type="button"
              aria-expanded={!collapsed}
              onClick={() => onToggleGroup(group.key)}
              className="flex w-full flex-wrap items-center justify-between gap-2 rounded-md bg-muted/70 px-2.5 py-2 text-left text-sm font-semibold"
            >
              <span className="inline-flex items-center gap-1">
                {collapsed ? (
                  <ChevronRight className="size-4" />
                ) : (
                  <ChevronDown className="size-4" />
                )}
                {t("capacity.team.groupHeaderTitle", {
                  name: group.label,
                  count: group.rows.length,
                })}
              </span>
              {renderGroupPills(group)}
            </button>
            {!collapsed &&
              group.rows.map((row) => {
                const { eligibility, checked, preview, checkbox } =
                  rowSelection(row)
                return (
                  <article
                    key={row.employee_id}
                    aria-label={row.employee_name}
                    className={cn(
                      "overflow-hidden rounded-lg border bg-surface",
                      checked && "border-teal-500/60 bg-teal-50/50",
                    )}
                  >
                    <div className="space-y-2 p-3">
                      {identity(row)}
                      {canEdit(row) && (
                        <div className="flex items-start gap-2 text-xs text-muted-foreground">
                          {checkbox}
                          <span>
                            {eligibility.reasonKey
                              ? t(eligibility.reasonKey)
                              : t("capacity.team.selectEmployeeHint")}
                          </span>
                        </div>
                      )}
                      <p className="text-xs text-muted-foreground">
                        {t("capacity.gantt.mobileSwipeHint")}
                      </p>
                    </div>
                    <div className="relative border-t">
                      <section
                        aria-label={t("capacity.gantt.mobileScheduleAria", {
                          name: row.employee_name,
                        })}
                        className="overflow-x-auto"
                      >
                        <div className={cn(timelineWidth, "relative")}>
                          <CurrentWeekLine
                            weeks={row.weeks}
                            current={current}
                          />
                          <WeekHeader
                            weeks={row.weeks}
                            current={current}
                            targetWeek={focusWeek}
                          />
                          <Timeline
                            row={row}
                            defaultAllocationCapPercent={
                              defaultAllocationCapPercent
                            }
                            carryOverPreview={preview}
                            carryOverApplied={appliedCarryOver.get(
                              row.employee_id,
                            )}
                            activeWeek={
                              row.employee_id === activeEmployee
                                ? activeWeek
                                : undefined
                            }
                            onSelect={onSelect}
                          />
                        </div>
                      </section>
                      <span
                        aria-hidden="true"
                        className="pointer-events-none absolute inset-y-0 right-0 z-10 w-5 bg-linear-to-l from-background/85 to-transparent"
                      />
                    </div>
                  </article>
                )
              })}
          </section>
        )
      })}
      {redactedDepartments.map((dept) => {
        const deptLabel = formatDepartmentPath(
          dept.department_path,
          dept.department_name,
          t("capacity.gantt.unassignedDept"),
        )
        return (
          <div
            key={`redacted-mobile-${dept.department_id}`}
            data-testid="redacted-dept-row"
            className="space-y-2 rounded-lg border bg-slate-50/90 p-3 text-xs dark:bg-slate-900/50"
          >
            <button
              type="button"
              onClick={() => onOpenRedactedNotice(dept)}
              className="flex w-full items-center gap-1.5 text-left font-semibold"
            >
              <Lock className="size-3.5 shrink-0 text-muted-foreground" />
              <span>
                {t("capacity.team.redactedDeptTitle", {
                  name: deptLabel,
                  count: dept.employee_count,
                })}
              </span>
            </button>
            <div className="flex flex-wrap items-center gap-1.5">
              <Badge variant="outline" className="tabular-nums">
                {renderRedactedRange(dept)}
              </Badge>
              <Badge variant="outline" className="tabular-nums">
                {t("capacity.team.redactedBorrowable", {
                  count: dept.available_borrow_count ?? 0,
                })}
              </Badge>
            </div>
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => onOpenCrossDeptBorrow(dept)}
            >
              {t("capacity.team.startBorrowBtn")}
            </Button>
          </div>
        )
      })}
    </div>
  )
}
