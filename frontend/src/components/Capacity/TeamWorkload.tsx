import {
  useIsMutating,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query"
import { Link } from "@tanstack/react-router"
import {
  ChevronLeft,
  ChevronRight,
  ChevronsDownUp,
  ChevronsUpDown,
  Lock,
  RefreshCw,
  SlidersHorizontal,
} from "lucide-react"
import { useCallback, useMemo, useRef, useState } from "react"
import { useTranslation } from "react-i18next"
import {
  CapacityService,
  type RedactedDepartmentSummary,
  type WorkloadPublic,
} from "@/client"
import { HelpTip, SideDrawer } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { SetupError } from "@/components/Setup/SetupError"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { useOrg } from "@/hooks/useOrg"
import { cn } from "@/lib/utils"
import { addDaysIso, isWeekInWindow, toWindowMondayIso } from "./dateUtils"
import { ForecastPolicyPanel } from "./ForecastPolicyPanel"
import { capacityKeys, invalidateWorkloadMutation } from "./queries"
import {
  effectiveWeekCap,
  hasForecast,
  isWeekOverLimit,
  useCapacitySettings,
  weekLabel,
  workloadNotice,
} from "./shared"
import { Adjustment, ForecastAdjustment } from "./TeamWorkloadAdjustment"
import {
  carryOverMutationKey,
  TeamWorkloadCarryOverControls,
} from "./TeamWorkloadCarryOver"
import {
  TeamWorkloadGantt,
  TeamWorkloadRingLegend,
  WorkloadDetails,
  WorkloadLegend,
  type WorkloadSelection,
} from "./TeamWorkloadGantt"
import { TeamWorkloadWeekPicker } from "./TeamWorkloadWeekPicker"
import { Unavailability } from "./UnavailabilityPanel"
import {
  buildDepartmentGroups,
  CARRY_OVER_MAX_ROWS,
  countOverloadedByWeek,
  filterDepartmentGroups,
  formatDepartmentPath,
  getCarryOverEligibility,
  resolveFocusWeek,
  type TeamQuickFilter,
} from "./workloadMatrixHelpers"

type WorkloadDialog =
  | { mode: "details"; selection: WorkloadSelection }
  | {
      mode: "edit"
      row: WorkloadPublic
      week: string
      initialPercent?: number
    }
  | { mode: "forecast_edit"; row: WorkloadPublic; week: string }

/** Shareable view state: window start (Monday) and the week locked by the overload filter. */
export type TeamWorkloadView = { week?: string; overloadWeek?: string }

export function TeamWorkload({
  orgId,
  view: controlledView,
  onViewChange,
}: {
  orgId: string
  /** URL-backed view state; local state is used when omitted. */
  view?: TeamWorkloadView
  onViewChange?: (view: TeamWorkloadView) => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const { employeeId, managedDepartmentIds, roles } = useOrg()
  const isAdmin = roles.includes("org_admin")
  const settings = useCapacitySettings(orgId)
  const defaultAllocationCapPercent =
    settings.data?.default_allocation_cap_percent ?? 70
  const [department, setDepartment] = useState("all")
  const [localView, setLocalView] = useState<TeamWorkloadView>({})
  const view = controlledView ?? localView
  const setView = onViewChange ?? setLocalView
  const [localFilter, setLocalFilter] = useState<TeamQuickFilter>("all")
  const [collapsedGroups, setCollapsedGroups] = useState<Set<string>>(
    () => new Set(),
  )
  // employee_id -> target week the selection was made for
  const [selectedCarry, setSelectedCarry] = useState<Map<string, string>>(
    () => new Map(),
  )
  const [appliedCarryOver, setAppliedCarryOver] = useState<
    Map<string, { week: string; percent: number }>
  >(() => new Map())
  const [redactedNoticeDept, setRedactedNoticeDept] =
    useState<RedactedDepartmentSummary | null>(null)
  const [borrowDept, setBorrowDept] =
    useState<RedactedDepartmentSummary | null>(null)
  const [dialog, setDialog] = useState<WorkloadDialog | null>(null)
  const [carryMessage, setCarryMessage] = useState<string | null>(null)
  const [policyDrawerOpen, setPolicyDrawerOpen] = useState(false)
  const dialogOpener = useRef<HTMLElement | null>(null)

  const list = async (from_week?: string) =>
    (
      await CapacityService.listWorkloads({
        path: { org_id: orgId },
        query: { from_week, weeks: 8 },
      })
    ).data
  const current = useQuery({
    queryKey: capacityKeys.workloadTeam(orgId),
    queryFn: () => list(),
  })
  const isSelectedDepartmentManaged =
    department === "all" || managedDepartmentIds.includes(department)
  const canCarryOver = !isAdmin && !!managedDepartmentIds.length
  const canRefreshForecasts = isAdmin || !!managedDepartmentIds.length
  const isCarryOverMutating =
    useIsMutating({ mutationKey: carryOverMutationKey(orgId) }) > 0
  const currentRows = current.data?.data ?? []
  const currentWeek = currentRows[0]?.weeks[0]?.week_start
  const fromWeek =
    view.week && view.week !== currentWeek ? view.week : undefined
  const startWeek = fromWeek ?? currentWeek
  // A locked week outside the visible window cannot be counted, so it is ignored.
  const overloadWeek =
    startWeek &&
    view.overloadWeek &&
    isWeekInWindow(startWeek, view.overloadWeek)
      ? view.overloadWeek
      : undefined
  // Derive single-week filter from the effective locked week so URL updates never split from UI state.
  const quickFilter: TeamQuickFilter = overloadWeek ? "overload" : localFilter
  const shifted = useQuery({
    queryKey: capacityKeys.workloadTeam(orgId, fromWeek),
    queryFn: () => list(fromWeek),
    enabled: !!fromWeek,
  })
  const carryOverPreview = useQuery({
    queryKey: capacityKeys.carryOverPreview(orgId, department),
    enabled: canCarryOver && isSelectedDepartmentManaged,
    queryFn: async () =>
      (
        await CapacityService.previewCapacityCarryOver({
          path: { org_id: orgId },
          query: {
            department_id: department === "all" ? undefined : department,
          },
        })
      ).data,
  })

  const refreshForecast = useMutation({
    mutationFn: () =>
      CapacityService.refreshCapacityForecasts({
        path: { org_id: orgId },
        query: department === "all" ? undefined : { department_id: department },
      }),
    onSuccess: (response) => {
      setCarryMessage(
        t("capacity.team.refreshSuccess", {
          count: response.data.updated_rows,
        }),
      )
      void invalidateWorkloadMutation(client, orgId)
    },
  })
  const resetForecast = useMutation({
    mutationFn: ({
      targetEmployeeId,
      week,
    }: {
      targetEmployeeId: string
      week: string
    }) =>
      CapacityService.resetCapacityForecasts({
        path: { org_id: orgId },
        query: {
          employee_id: targetEmployeeId,
          start_week: week,
          end_week: week,
        },
      }),
    onSuccess: () => {
      setCarryMessage(t("capacity.team.resetSuccess"))
      void invalidateWorkloadMutation(client, orgId)
    },
  })

  const chart = fromWeek ? shifted : current
  const chartRows = chart.data?.data ?? []
  const canEdit = useCallback(
    (row: WorkloadPublic) =>
      !isAdmin &&
      row.employee_id !== employeeId &&
      !!row.department_id &&
      managedDepartmentIds.includes(row.department_id),
    [isAdmin, employeeId, managedDepartmentIds],
  )
  const planItems = carryOverPreview.data?.items ?? []
  const hasReversibleBatch = (carryOverPreview.data?.reversible_count ?? 0) > 0
  const planByEmployee = useMemo(
    () => new Map(planItems.map((item) => [item.employee_id, item])),
    [planItems],
  )
  const departments = useMemo(
    () =>
      new Map(
        currentRows.flatMap((row) =>
          row.department_id && row.department_name
            ? [[row.department_id, row.department_name] as const]
            : [],
        ),
      ),
    [currentRows],
  )
  const visibleRows = useMemo(
    () =>
      chartRows.filter(
        (row) => department === "all" || row.department_id === department,
      ),
    [chartRows, department],
  )
  const focusWeek = useMemo(
    () => resolveFocusWeek(visibleRows, planItems),
    [visibleRows, planItems],
  )
  // The backend summarises one week per request: the locked rows must describe
  // the focus week, the same week the borrow banner will query.
  const chartFirstWeek = chartRows[0]?.weeks[0]?.week_start
  const focusIsFirstWeek = !focusWeek || focusWeek === chartFirstWeek
  const focusSummary = useQuery({
    queryKey: capacityKeys.workloadTeam(orgId, focusWeek),
    queryFn: () => list(focusWeek),
    enabled: !focusIsFirstWeek,
  })
  const redactedDepartments =
    (focusIsFirstWeek ? chart.data : focusSummary.data)
      ?.redacted_department_summaries ?? []
  const allGroups = useMemo(
    () =>
      buildDepartmentGroups(visibleRows, {
        focusWeek,
        overloadWeek,
        planByEmployee,
        canManage: canEdit,
        unassignedLabel: t("capacity.gantt.unassignedDept"),
      }),
    [visibleRows, focusWeek, overloadWeek, planByEmployee, canEdit, t],
  )
  const filteredGroups = useMemo(
    () =>
      filterDepartmentGroups(allGroups, quickFilter, {
        overloadWeek,
        planByEmployee,
        canManage: canEdit,
      }),
    [allGroups, quickFilter, overloadWeek, planByEmployee, canEdit],
  )
  const overloadByWeek = useMemo(
    () => countOverloadedByWeek(visibleRows),
    [visibleRows],
  )
  const overloadTotal = useMemo(
    () => allGroups.reduce((sum, g) => sum + g.overloadCount, 0),
    [allGroups],
  )
  const eligibleItems = useMemo(
    () =>
      visibleRows.flatMap((row) => {
        const { eligible, planItem } = getCarryOverEligibility(row, {
          canManage: canEdit,
          planByEmployee,
        })
        return eligible && planItem ? [planItem] : []
      }),
    [visibleRows, canEdit, planByEmployee],
  )
  const platformByEmployee = useMemo(
    () =>
      new Map(
        visibleRows.flatMap((row) => {
          const target = planByEmployee.get(row.employee_id)?.target_week_start
          const week = row.weeks.find((w) => w.week_start === target)
          return week ? [[row.employee_id, week.platform_percent] as const] : []
        }),
      ),
    [visibleRows, planByEmployee],
  )
  const capByEmployee = useMemo(
    () =>
      new Map(
        visibleRows.flatMap((row) => {
          const target = planByEmployee.get(row.employee_id)?.target_week_start
          const week = row.weeks.find((w) => w.week_start === target)
          return week
            ? [
                [
                  row.employee_id,
                  effectiveWeekCap(week.capacity_percent),
                ] as const,
              ]
            : []
        }),
      ),
    [visibleRows, planByEmployee],
  )
  const selectedPlanItems = useMemo(
    () =>
      eligibleItems.filter(
        (item) =>
          selectedCarry.get(item.employee_id) === item.target_week_start,
      ),
    [eligibleItems, selectedCarry],
  )
  const selectedEmployeeIds = useMemo(
    () => new Set(selectedPlanItems.map((item) => item.employee_id)),
    [selectedPlanItems],
  )
  const allCollapsed =
    filteredGroups.length > 0 &&
    filteredGroups.every((g) => collapsedGroups.has(g.key))
  const selected = dialog?.mode === "details" ? dialog.selection : dialog
  const selectedEmployeeId = selected?.row.employee_id
  const selectedRow = useMemo(
    () => visibleRows.find((row) => row.employee_id === selectedEmployeeId),
    [visibleRows, selectedEmployeeId],
  )

  if (current.isPending) return <ProfileLoading />
  if (current.isError) return <ProfileError retry={() => current.refetch()} />

  const goToWeek = (date: string) => {
    const week = toWindowMondayIso(date, 8)
    if (!week) return
    setDialog(null)
    const nextOverloadWeek =
      overloadWeek && isWeekInWindow(week, overloadWeek)
        ? overloadWeek
        : undefined
    setView({
      week: nextOverloadWeek || week !== currentWeek ? week : undefined,
      overloadWeek: nextOverloadWeek,
    })
  }
  const prevWeekStart = startWeek ? addDaysIso(startWeek, -7) : null
  const nextWeekStart = startWeek ? addDaysIso(startWeek, 7) : null
  const canGoPrev = !!(prevWeekStart && toWindowMondayIso(prevWeekStart, 8))
  const canGoNext = !!(nextWeekStart && toWindowMondayIso(nextWeekStart, 8))
  const clearOverload = () => {
    setLocalFilter("all")
    setView({ ...view, overloadWeek: undefined })
  }
  const selectQuickFilter = (key: TeamQuickFilter) => {
    if (key === "overload" && overloadWeek) return clearOverload()
    setLocalFilter(key)
    if (key !== "all") setCollapsedGroups(new Set())
    if (view.overloadWeek) setView({ ...view, overloadWeek: undefined })
  }
  const toggleOverloadWeek = (week: string) => {
    if (week === overloadWeek) return clearOverload()
    setLocalFilter("all")
    setCollapsedGroups(new Set())
    setView({ week: startWeek, overloadWeek: week })
  }
  const overloadFiltering = quickFilter === "overload"
  const externalHidden =
    overloadFiltering && department === "all" && redactedDepartments.length > 0
  const openDialog = (next: WorkloadDialog, opener?: HTMLElement) => {
    if (opener) dialogOpener.current = opener
    setDialog(next)
  }
  const actions = (
    row: WorkloadPublic,
    week = row.weeks[0].week_start,
    inDetails = false,
  ) => (
    <div className="flex flex-wrap gap-1.5 pt-1">
      {canEdit(row) && (
        <Button
          size="sm"
          variant="outline"
          className="px-2"
          onClick={(event) =>
            openDialog(
              { mode: "edit", row, week },
              inDetails ? undefined : event.currentTarget,
            )
          }
        >
          {inDetails
            ? t("capacity.team.setWeekBtn")
            : t("capacity.team.setBtn")}
        </Button>
      )}
    </div>
  )

  return (
    <div className="min-w-0">
      <div
        data-testid="team-workload-toolbar"
        className={cn(
          "flex min-h-11 flex-wrap items-center gap-x-2 gap-y-1 border-surface-border border-b bg-surface px-3 py-1.5",
          hasReversibleBatch && "sticky top-12 z-20",
        )}
      >
        <div className="flex items-center gap-2">
          <Label htmlFor="capacity-department" className="sr-only">
            {t("capacity.team.deptFilterAria")}
          </Label>
          <Select
            value={department}
            onValueChange={(value) => {
              setDepartment(value)
              setDialog(null)
            }}
          >
            <SelectTrigger
              id="capacity-department"
              className="max-w-52 sm:max-w-60"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{t("capacity.team.allDepts")}</SelectItem>
              {Array.from(departments, ([id, name]) => (
                <SelectItem key={id} value={id}>
                  {name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        {currentWeek && startWeek && (
          <fieldset
            className="flex min-w-0 flex-wrap items-center gap-1"
            aria-label={t("capacity.team.timeWindowAria")}
          >
            <Button
              size="sm"
              variant="outline"
              disabled={!canGoPrev}
              onClick={() => prevWeekStart && goToWeek(prevWeekStart)}
              aria-label={t("capacity.team.prevPeriod")}
            >
              <ChevronLeft aria-hidden="true" />
              <span className="hidden xl:inline">
                {t("capacity.team.prevPeriod")}
              </span>
            </Button>
            <TeamWorkloadWeekPicker start={startWeek} onPick={goToWeek} />
            <Button
              size="sm"
              variant="ghost"
              disabled={!fromWeek}
              onClick={() => goToWeek(currentWeek)}
            >
              {t("capacity.team.backToThisWeek")}
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={!canGoNext}
              onClick={() => nextWeekStart && goToWeek(nextWeekStart)}
              aria-label={t("capacity.team.nextPeriod")}
            >
              <span className="hidden xl:inline">
                {t("capacity.team.nextPeriod")}
              </span>
              <ChevronRight aria-hidden="true" />
            </Button>
          </fieldset>
        )}
        <HelpTip
          label={t("capacity.team.helpLabel")}
          content={
            <div className="space-y-2">
              <p>{workloadNotice()}</p>
              <p>{t("capacity.team.helpRef")}</p>
              {isAdmin && <p>{t("capacity.team.helpManagerOnly")}</p>}
              <p>{t("capacity.team.helpCellNote")}</p>
              <WorkloadLegend />
            </div>
          }
        />
        {(canCarryOver || canRefreshForecasts) && (
          <div className="ml-auto flex flex-wrap items-center gap-2">
            {canRefreshForecasts && (
              <>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    setDialog(null)
                    setPolicyDrawerOpen(true)
                  }}
                >
                  <SlidersHorizontal aria-hidden="true" />
                  <span>{t("capacity.team.policyBtn")}</span>
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={
                    refreshForecast.isPending ||
                    isCarryOverMutating ||
                    (!isAdmin && !isSelectedDepartmentManaged)
                  }
                  onClick={() => {
                    if (isAdmin || isSelectedDepartmentManaged)
                      refreshForecast.mutate()
                  }}
                >
                  <RefreshCw aria-hidden="true" />
                  <span>
                    {refreshForecast.isPending
                      ? t("capacity.team.refreshing")
                      : t("capacity.team.refreshBtn")}
                  </span>
                </Button>
              </>
            )}
            {canCarryOver && (
              <TeamWorkloadCarryOverControls
                orgId={orgId}
                selectedPlanItems={selectedPlanItems}
                platformByEmployee={platformByEmployee}
                capByEmployee={capByEmployee}
                regularCapPercent={defaultAllocationCapPercent}
                reversibleCount={carryOverPreview.data?.reversible_count ?? 0}
                latestBatch={carryOverPreview.data?.latest_batch ?? null}
                isFetching={carryOverPreview.isFetching || chart.isFetching}
                onClearSelection={() => setSelectedCarry(new Map())}
                onCommitted={(items) => {
                  setSelectedCarry(new Map())
                  setAppliedCarryOver((prev) => {
                    const next = new Map(prev)
                    for (const item of items) {
                      next.set(item.employee_id, {
                        week: item.target_week_start,
                        percent: item.other_percent,
                      })
                    }
                    return next
                  })
                }}
                onReverted={() => setAppliedCarryOver(new Map())}
                onBeforeOpen={() => setDialog(null)}
                onMessage={setCarryMessage}
              />
            )}
          </div>
        )}
      </div>
      <div
        data-testid="team-workload-filter-bar"
        className="flex flex-wrap items-center justify-between gap-2 border-surface-border border-b bg-muted/20 px-3 py-2"
      >
        <fieldset
          aria-label={t("capacity.team.quickFilterAria")}
          className="flex flex-wrap items-center gap-1.5"
        >
          {(
            [
              ["all", t("capacity.team.filterAllGroups")],
              [
                "overload",
                overloadWeek
                  ? t("capacity.team.filterOverloadWeek", {
                      week: weekLabel(overloadWeek),
                      count: overloadTotal,
                    })
                  : t("capacity.team.filterOverload", { count: overloadTotal }),
              ],
              [
                "carryover",
                t("capacity.team.filterCarryOver", {
                  count: eligibleItems.length,
                }),
              ],
            ] as const
          ).map(([key, label]) => (
            <Button
              key={key}
              type="button"
              size="sm"
              variant={quickFilter === key ? "default" : "outline"}
              aria-pressed={quickFilter === key}
              onClick={() => selectQuickFilter(key)}
            >
              {label}
            </Button>
          ))}
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={() =>
              setCollapsedGroups(
                allCollapsed
                  ? new Set()
                  : new Set(filteredGroups.map((g) => g.key)),
              )
            }
          >
            {allCollapsed ? (
              <ChevronsUpDown className="size-3.5" aria-hidden="true" />
            ) : (
              <ChevronsDownUp className="size-3.5" aria-hidden="true" />
            )}
            <span>
              {allCollapsed
                ? t("capacity.team.expandAllGroups")
                : t("capacity.team.collapseAllGroups")}
            </span>
          </Button>
          {canCarryOver && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={eligibleItems.length === 0}
              title={
                eligibleItems.length > CARRY_OVER_MAX_ROWS
                  ? t("capacity.team.carryOverLimit")
                  : undefined
              }
              onClick={() =>
                setSelectedCarry(
                  new Map(
                    eligibleItems
                      .slice(0, CARRY_OVER_MAX_ROWS)
                      .map((i) => [i.employee_id, i.target_week_start]),
                  ),
                )
              }
            >
              {t("capacity.team.selectAllEligible")}
            </Button>
          )}
        </fieldset>
        <TeamWorkloadRingLegend />
      </div>
      {carryMessage && (
        <div className="border-surface-border border-b bg-muted/40 px-3 py-2 text-xs">
          <p role="status">{carryMessage}</p>
        </div>
      )}
      <div className={cn("min-w-0", selectedRow && "md:pr-[min(380px,38vw)]")}>
        {externalHidden && (
          <p
            data-testid="external-departments-hidden"
            role="status"
            className="border-surface-border border-b px-3 py-1.5 text-xs text-muted-foreground"
          >
            {t("capacity.team.externalHidden")}
          </p>
        )}
        {chart.isPending ? (
          <ProfileLoading />
        ) : chart.isError ? (
          <ProfileError retry={() => chart.refetch()} />
        ) : overloadFiltering && filteredGroups.length === 0 ? (
          <div
            data-testid="overload-empty-state"
            className="m-3 flex flex-wrap items-center gap-3 rounded-xl border p-4 text-sm text-muted-foreground"
          >
            <p>
              {t(
                overloadWeek
                  ? "capacity.team.overloadEmptyWeek"
                  : "capacity.team.overloadEmptyWindow",
                {
                  week: overloadWeek ? weekLabel(overloadWeek) : "",
                  scope:
                    department === "all"
                      ? t("capacity.team.allDepts")
                      : (departments.get(department) ?? ""),
                },
              )}
            </p>
            <Button size="sm" variant="outline" onClick={clearOverload}>
              {t("capacity.team.clearFilter")}
            </Button>
          </div>
        ) : (
          <TeamWorkloadGantt
            groups={filteredGroups}
            redactedDepartments={
              department === "all" && !overloadFiltering
                ? redactedDepartments
                : []
            }
            collapsedGroups={collapsedGroups}
            onToggleGroup={(key) =>
              setCollapsedGroups((prev) => {
                const next = new Set(prev)
                if (next.has(key)) next.delete(key)
                else next.add(key)
                return next
              })
            }
            canEdit={canEdit}
            planByEmployee={planByEmployee}
            selectedEmployeeIds={selectedEmployeeIds}
            onToggleEmployee={(id, checked) =>
              setSelectedCarry((prev) => {
                const next = new Map(prev)
                const item = eligibleItems.find((i) => i.employee_id === id)
                if (checked && item) next.set(id, item.target_week_start)
                else next.delete(id)
                return next
              })
            }
            appliedCarryOver={appliedCarryOver}
            focusWeek={focusWeek}
            overloadCounts={overloadByWeek}
            overloadWeek={overloadWeek}
            onToggleOverloadWeek={toggleOverloadWeek}
            current={currentWeek ?? ""}
            actions={actions}
            activeEmployee={selectedRow?.employee_id}
            activeWeek={selected?.week}
            defaultAllocationCapPercent={defaultAllocationCapPercent}
            onSelect={(selection, opener) =>
              openDialog({ mode: "details", selection }, opener)
            }
            onOpenRedactedNotice={setRedactedNoticeDept}
            onOpenCrossDeptBorrow={setBorrowDept}
          />
        )}
      </div>
      <SideDrawer
        open={!!selectedRow}
        onOpenChange={(open) => {
          if (!open) {
            setDialog(null)
            dialogOpener.current?.focus({ preventScroll: true })
          }
        }}
        modal={false}
        showOverlay={false}
        className="max-md:inset-x-0 max-md:top-auto max-md:bottom-0 max-md:h-[55dvh] max-md:w-full max-md:max-w-none md:w-[min(380px,38vw)] md:max-w-none"
        title={
          selectedRow &&
          t(
            dialog?.mode === "edit"
              ? "capacity.team.drawerEdit"
              : dialog?.mode === "forecast_edit"
                ? "capacity.team.drawerForecastEdit"
                : "capacity.team.drawerDetails",
            { name: selectedRow.employee_name },
          )
        }
      >
        {selectedRow && dialog && (
          <div
            key={`${selectedRow.employee_id}:${selected?.week}:${dialog.mode}`}
            className="space-y-3"
          >
            {dialog.mode === "details" && (
              <>
                {(() => {
                  const selectedWeekLoad = selectedRow.weeks.find(
                    (w) => w.week_start === dialog.selection.week,
                  )
                  return (
                    selectedWeekLoad &&
                    isWeekOverLimit(selectedWeekLoad) && (
                      <div
                        role="alert"
                        className="rounded-md border border-red-500/40 bg-red-500/10 p-2.5 text-xs text-red-700 dark:text-red-300"
                      >
                        <p className="font-semibold">
                          {t("capacity.team.cellOverLimitAlertTitle")}
                        </p>
                        <p className="mt-1">
                          {t("capacity.team.overLimitHardLockHint")}
                        </p>
                      </div>
                    )
                  )
                })()}
                <WorkloadDetails
                  selection={{ ...dialog.selection, row: selectedRow }}
                  defaultAllocationCapPercent={defaultAllocationCapPercent}
                />
                <section
                  aria-label={t("capacity.workload.weekLeaveAria")}
                  className="space-y-2 border-t pt-3"
                >
                  <h3 className="text-sm font-medium">
                    {t("capacity.workload.weekLeaveTitle")}
                  </h3>
                  <Unavailability
                    orgId={orgId}
                    employeeId={selectedRow.employee_id}
                    startWeek={dialog.selection.week}
                    weekRange={dialog.selection.range}
                    knownItems={selectedRow.unavailabilities}
                    canWrite={canEdit(selectedRow)}
                    idPrefix="week-unavailable"
                    submitLabel={t("capacity.team.addLeaveDateBtn")}
                  />
                </section>
                {(() => {
                  const weekLoad = selectedRow.weeks.find(
                    (w) => w.week_start === dialog.selection.week,
                  )
                  const unconfirmed =
                    !!weekLoad && weekLoad.status !== "confirmed"
                  const forecast = !!weekLoad && hasForecast(weekLoad)
                  return (
                    <>
                      {canEdit(selectedRow) && unconfirmed && (
                        <div className="flex flex-wrap gap-1.5 border-t pt-3">
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() =>
                              openDialog({
                                mode: "forecast_edit",
                                row: selectedRow,
                                week: dialog.selection.week,
                              })
                            }
                          >
                            {t("capacity.team.adjustForecastBtn")}
                          </Button>
                          {weekLoad.forecast_source === "manager_override" && (
                            <Button
                              size="sm"
                              variant="outline"
                              disabled={resetForecast.isPending}
                              onClick={() =>
                                resetForecast.mutate({
                                  targetEmployeeId: selectedRow.employee_id,
                                  week: dialog.selection.week,
                                })
                              }
                            >
                              {resetForecast.isPending
                                ? t("capacity.team.resetting")
                                : t("capacity.team.resetForecastBtn")}
                            </Button>
                          )}
                          {forecast && (
                            <Button
                              size="sm"
                              onClick={() =>
                                openDialog({
                                  mode: "edit",
                                  row: selectedRow,
                                  week: dialog.selection.week,
                                  initialPercent:
                                    weekLoad.forecast_other_percent ??
                                    undefined,
                                })
                              }
                            >
                              {t("capacity.team.confirmFormalBtn")}
                            </Button>
                          )}
                        </div>
                      )}
                      <SetupError error={resetForecast.error} />
                      {actions(selectedRow, dialog.selection.week, true)}
                    </>
                  )
                })()}
              </>
            )}
            {dialog.mode === "edit" && canEdit(selectedRow) && (
              <>
                <p className="text-sm text-muted-foreground">
                  {t("capacity.team.editHint")}
                </p>
                <Adjustment
                  orgId={orgId}
                  workload={selectedRow}
                  week={dialog.week}
                  initialPercent={dialog.initialPercent}
                  close={() =>
                    setDialog((current) =>
                      current === dialog ? null : current,
                    )
                  }
                />
              </>
            )}
            {dialog.mode === "forecast_edit" && canEdit(selectedRow) && (
              <>
                <p className="text-sm text-muted-foreground">
                  {t("capacity.team.forecastEditHint")}
                </p>
                <ForecastAdjustment
                  orgId={orgId}
                  workload={selectedRow}
                  week={dialog.week}
                  close={() =>
                    setDialog((current) =>
                      current === dialog ? null : current,
                    )
                  }
                />
              </>
            )}
          </div>
        )}
      </SideDrawer>
      <Dialog
        open={!!redactedNoticeDept}
        onOpenChange={(open) => {
          if (!open) setRedactedNoticeDept(null)
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Lock className="size-4" aria-hidden="true" />
              {redactedNoticeDept &&
                formatDepartmentPath(
                  redactedNoticeDept.department_path,
                  redactedNoticeDept.department_name,
                  t("capacity.gantt.unassignedDept"),
                )}
            </DialogTitle>
            <DialogDescription>
              {t("capacity.team.redactedNoticeDesc")}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <DialogClose asChild>
              <Button variant="outline">{t("capacity.common.cancel")}</Button>
            </DialogClose>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog
        open={!!borrowDept}
        onOpenChange={(open) => {
          if (!open) setBorrowDept(null)
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {t("capacity.team.borrowDialogTitle", {
                dept: borrowDept
                  ? formatDepartmentPath(
                      borrowDept.department_path,
                      borrowDept.department_name,
                      t("capacity.gantt.unassignedDept"),
                    )
                  : "",
              })}
            </DialogTitle>
            <DialogDescription>
              {t("capacity.team.borrowDialogDesc")}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-2 rounded-md border bg-muted/30 p-3 text-xs">
            <p className="font-semibold">
              {t("capacity.team.borrowDualSignTitle")}
            </p>
            <ul className="list-disc space-y-1 pl-4 text-muted-foreground">
              <li>{t("capacity.team.borrowDualSignManager")}</li>
              <li>{t("capacity.team.borrowDualSignSelf")}</li>
            </ul>
            <p className="font-medium text-amber-800 dark:text-amber-300">
              {t("capacity.team.borrowSingleSignBlocked")}
            </p>
          </div>
          <DialogFooter>
            <DialogClose asChild>
              <Button variant="outline">{t("capacity.common.cancel")}</Button>
            </DialogClose>
            {borrowDept && (
              <Button asChild onClick={() => setBorrowDept(null)}>
                <Link
                  to="/plan/schedule"
                  search={{
                    tab: "workload",
                    borrowFrom: borrowDept.department_id,
                    ...(focusWeek ? { borrowWeek: focusWeek } : {}),
                  }}
                >
                  {t("capacity.team.goToBorrowFlow")}
                </Link>
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <SideDrawer
        open={policyDrawerOpen}
        onOpenChange={setPolicyDrawerOpen}
        title={t("capacity.team.policyBtn")}
        className="sm:max-w-xl"
      >
        {policyDrawerOpen && (
          <ForecastPolicyPanel
            orgId={orgId}
            mode={isAdmin ? "admin" : "manager"}
          />
        )}
      </SideDrawer>
    </div>
  )
}
