import { useQuery, useQueryClient } from "@tanstack/react-query"
import { Link } from "@tanstack/react-router"
import { useMemo, useState } from "react"
import { useTranslation } from "react-i18next"
import {
  CollabService,
  type PersonWeekLoad,
  type ScheduleStageOut,
} from "@/client"
import { CollabApprovalPanel } from "@/components/Collab/CollabApprovalPanel"
import {
  collabErrorMessage,
  collabKeys,
  localIsoDate,
} from "@/components/Collab/collabShared"
import {
  buildHref,
  type CollabSearchParams,
  type CommandCenterDestination,
} from "@/components/CommandCenter/contextRouting"
import {
  SideDrawer,
  WorkspacePage,
} from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { PlanSideChat } from "./PlanSideChat"
import { DispatchRecordDrawer, DraftGroupDrawer } from "./ScheduleRouteDrawers"

type OverviewView = "all" | "projects" | "people"

const DAY_MS = 86_400_000
const toMs = (iso: string) => new Date(`${iso}T00:00:00Z`).getTime()

const STAGE_CLS: Record<ScheduleStageOut["status"], string> = {
  completed: "bg-slate-200 text-slate-700",
  in_progress: "bg-blue-600 text-white font-medium",
  stuck: "bg-red-600 text-white font-medium",
  not_started: "border border-blue-200 bg-blue-100 text-blue-800",
}

function assignStageLanes(stages: readonly ScheduleStageOut[]) {
  const sorted = [...stages].sort(
    (a, b) =>
      a.window_start.localeCompare(b.window_start) ||
      a.window_end.localeCompare(b.window_end),
  )
  const laneEnds: string[] = []
  const placed = sorted.map((st) => {
    let lane = laneEnds.findIndex((end) => end < st.window_start)
    if (lane === -1) {
      lane = laneEnds.length
      laneEnds.push(st.window_end)
    } else {
      laneEnds[lane] = st.window_end
    }
    return { st, lane }
  })
  return { placed, laneCount: Math.max(1, laneEnds.length) }
}

function cellAppearance(cell: PersonWeekLoad, unknownLabel: string) {
  if (cell.is_insufficient_data) {
    return {
      cls: "border border-dashed border-border bg-muted/60 text-muted-foreground",
      state: "unknown",
      text: unknownLabel,
    }
  }
  const pct = cell.total_load_percent
  if (pct >= (cell.elastic_cap_percent || 100)) {
    return {
      cls: "border border-red-300 bg-red-100 font-semibold text-red-700",
      state: "full",
      text: `${pct}%`,
    }
  }
  if (pct > (cell.regular_cap_percent || 70)) {
    return {
      cls: "border border-amber-200 bg-amber-100 font-medium text-amber-800",
      state: "elastic",
      text: `${pct}%`,
    }
  }
  return {
    cls: "border border-emerald-200 bg-emerald-100 text-emerald-800",
    state: "normal",
    text: `${pct}%`,
  }
}

export function ScheduleOverview({
  orgId,
  selectedGoalId = "",
  activeTab = "",
  selectedPatchId = "",
  draftCardId = "",
  highlightedAuditId = "",
  onSearchChange,
  onNavigateCommandCenter,
}: {
  orgId: string
  selectedGoalId?: string
  activeTab?: string
  selectedPatchId?: string
  draftCardId?: string
  highlightedAuditId?: string
  onSearchChange: (next: CollabSearchParams) => void
  onNavigateCommandCenter: (dest: CommandCenterDestination) => void
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [view, setView] = useState<OverviewView>(
    activeTab === "workload" ? "people" : "all",
  )

  const goalsQ = useQuery({
    queryKey: collabKeys.goals(orgId),
    queryFn: () =>
      CollabService.listCollabGoals({
        path: { org_id: orgId },
        query: { plan_scope: true },
      }).then((r) => r.data),
  })

  const { windowStart, windowEnd } = useMemo(() => {
    const defaultStart = localIsoDate(-7)
    const defaultEnd = localIsoDate(49)
    const activeGoals = (goalsQ.data ?? []).filter(
      (g) => g.status !== "cancelled",
    )
    if (!activeGoals.length)
      return { windowStart: defaultStart, windowEnd: defaultEnd }
    const sortedStarts = [
      defaultStart,
      ...activeGoals.map((g) => g.target_start),
    ].sort()
    const sortedEnds = [
      defaultEnd,
      ...activeGoals.map((g) => g.target_end),
    ].sort()
    return {
      windowStart: sortedStarts[0],
      windowEnd: sortedEnds[sortedEnds.length - 1],
    }
  }, [goalsQ.data])

  const scheduleQ = useQuery({
    queryKey: ["collab", orgId, "schedule-overview", windowStart, windowEnd],
    enabled: !goalsQ.isPending,
    queryFn: () =>
      CollabService.readScheduleOutput({
        path: { org_id: orgId },
        query: { window_start: windowStart, window_end: windowEnd },
      }).then((r) => r.data),
  })

  const workloadStart = useMemo(() => localIsoDate(-7), [])
  const workloadEnd = useMemo(() => localIsoDate(56), [])
  const workloadQ = useQuery({
    queryKey: [
      "collab",
      orgId,
      "workload-overview",
      workloadStart,
      workloadEnd,
    ],
    queryFn: () =>
      CollabService.readWorkloadOutput({
        path: { org_id: orgId },
        query: { window_start: workloadStart, window_end: workloadEnd },
      }).then((r) => r.data),
  })

  const approvalsOpen = activeTab === "approvals" || Boolean(selectedPatchId)
  const detailQ = useQuery({
    queryKey: collabKeys.goal(orgId, selectedGoalId),
    enabled: approvalsOpen && Boolean(selectedGoalId),
    queryFn: () =>
      CollabService.getCollabGoalDetail({
        path: { org_id: orgId, goal_id: selectedGoalId },
      }).then((r) => r.data),
  })

  const invalidateOverview = async () => {
    await Promise.all([
      qc.invalidateQueries({ queryKey: collabKeys.goals(orgId) }),
      qc.invalidateQueries({
        queryKey: ["collab", orgId, "schedule-overview"],
      }),
      qc.invalidateQueries({
        queryKey: ["collab", orgId, "workload-overview"],
      }),
    ])
  }

  const projects = useMemo(() => {
    const stageMap = scheduleQ.data?.goal_stages ?? {}
    return (goalsQ.data ?? [])
      .filter((g) => g.status !== "cancelled")
      .map((g) => ({
        goalId: g.id,
        title: g.title,
        start: g.target_start,
        end: g.target_end,
        status: g.status,
        stages: stageMap[g.id] ?? [],
      }))
  }, [goalsQ.data, scheduleQ.data])

  const axis = useMemo(() => {
    if (!projects.length) return null
    const minMs = Math.min(
      ...projects
        .flatMap((p) => [p.start, ...p.stages.map((s) => s.window_start)])
        .map(toMs),
    )
    const maxMs = Math.max(
      ...projects
        .flatMap((p) => [p.end, ...p.stages.map((s) => s.window_end)])
        .map(toMs),
    )
    const spanDays = Math.max(1, Math.round((maxMs - minMs) / DAY_MS) + 1)
    const ticks = Array.from({ length: 5 }, (_, i) =>
      new Date(minMs + Math.round((i * (spanDays - 1)) / 4) * DAY_MS)
        .toISOString()
        .slice(5, 10),
    )
    return { minMs, spanDays, ticks }
  }, [projects])

  const heatmap = useMemo(() => {
    const weeks = workloadQ.data?.person_weeks ?? []
    const names = workloadQ.data?.person_names ?? {}
    const weekCols = Array.from(new Set(weeks.map((w) => w.week_start)))
      .sort()
      .slice(0, 8)
    const peopleIds = Array.from(new Set(weeks.map((w) => w.person_id))).sort(
      (a, b) => (names[a] ?? a).localeCompare(names[b] ?? b),
    )
    const cellMap = new Map<string, PersonWeekLoad>()
    for (const w of weeks) cellMap.set(`${w.person_id}:${w.week_start}`, w)
    return { weekCols, peopleIds, names, cellMap }
  }, [workloadQ.data])

  const posStyle = (start: string, end: string) => {
    if (!axis) return { left: "0%", width: "100%" }
    const l = Math.max(0, Math.round((toMs(start) - axis.minMs) / DAY_MS))
    const d = Math.max(1, Math.round((toMs(end) - toMs(start)) / DAY_MS) + 1)
    const leftPct = (l / axis.spanDays) * 100
    const widthPct = Math.min(100 - leftPct, (d / axis.spanDays) * 100)
    return { left: `${leftPct}%`, width: `${Math.max(widthPct, 4)}%` }
  }

  return (
    <WorkspacePage
      className="p-3 md:p-4"
      data-collab-goal={selectedGoalId || undefined}
      data-collab-tab={activeTab || undefined}
      data-collab-patch={selectedPatchId || undefined}
    >
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0 space-y-4">
          <header className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h1 className="font-semibold text-base text-foreground">
                {t("collab.planCanvas.scheduleTitle")}
              </h1>
              <p className="text-muted-foreground text-xs">
                {t("collab.planCanvas.scheduleSubtitle")}
              </p>
            </div>
            <div className="flex items-center gap-1 rounded-md border border-surface-border bg-surface p-0.5">
              {(
                [
                  ["all", "collab.planCanvas.scheduleTabAll"],
                  ["projects", "collab.planCanvas.scheduleTabByProject"],
                  ["people", "collab.planCanvas.scheduleTabByPerson"],
                ] as const
              ).map(([key, labelKey]) => (
                <Button
                  key={key}
                  type="button"
                  size="sm"
                  variant={view === key ? "default" : "ghost"}
                  className="h-7 px-2.5 text-xs"
                  onClick={() => setView(key)}
                >
                  {t(labelKey)}
                </Button>
              ))}
            </div>
          </header>

          {(goalsQ.isPending || scheduleQ.isPending || workloadQ.isPending) && (
            <ProfileLoading />
          )}
          {(goalsQ.isError || scheduleQ.isError || workloadQ.isError) && (
            <ProfileError
              retry={() => {
                void goalsQ.refetch()
                void scheduleQ.refetch()
                void workloadQ.refetch()
              }}
            />
          )}

          {view !== "people" && !goalsQ.isPending && !scheduleQ.isPending && (
            <section
              data-testid="schedule-project-timeline"
              className="space-y-2 rounded-lg border border-surface-border bg-surface p-3 text-xs"
            >
              {projects.length === 0 || !axis ? (
                <p className="py-4 text-center text-muted-foreground">
                  {t("collab.planCanvas.scheduleEmptyProjects")}
                </p>
              ) : (
                <>
                  <div className="flex items-center border-b pb-1.5 text-[11px] text-muted-foreground">
                    <span className="w-36 shrink-0 font-medium">
                      {t("collab.planCanvas.colProject")}
                    </span>
                    <div className="flex flex-1 justify-between">
                      {axis.ticks.map((tk, i) => (
                        <span key={`${tk}-${i}`}>{tk}</span>
                      ))}
                    </div>
                  </div>
                  {projects.map((p) => {
                    const fallback: ScheduleStageOut = {
                      id: null,
                      title: p.title,
                      window_start: p.start,
                      window_end: p.end,
                      status:
                        p.status === "completed" ? "completed" : "not_started",
                    }
                    const { placed, laneCount } = assignStageLanes(
                      p.stages.length ? p.stages : [fallback],
                    )
                    return (
                      <div
                        key={p.goalId}
                        className="flex items-center gap-2 py-1"
                      >
                        <Link
                          to="/plan/goal/$goalId"
                          params={{ goalId: p.goalId }}
                          className="w-36 shrink-0 truncate font-medium text-foreground hover:underline"
                        >
                          {p.title}
                        </Link>
                        <div
                          style={{
                            height: `${Math.max(28, laneCount * 24 + 4)}px`,
                          }}
                          className="relative flex-1 rounded bg-muted/40"
                        >
                          {placed.map(({ st, lane }, idx) => (
                            <button
                              key={st.id ?? `${p.goalId}-${idx}`}
                              type="button"
                              data-stage-status={st.status}
                              title={`${st.title} (${st.window_start} ~ ${st.window_end})`}
                              onClick={() =>
                                onNavigateCommandCenter({
                                  to: "/plan/goal/$goalId",
                                  params: { goalId: p.goalId },
                                  href: buildHref(
                                    `/plan/goal/${encodeURIComponent(p.goalId)}`,
                                  ),
                                })
                              }
                              style={{
                                ...posStyle(st.window_start, st.window_end),
                                top: `${lane * 24 + 4}px`,
                              }}
                              className={cn(
                                "absolute h-5 truncate rounded px-1.5 text-left text-[11px] leading-5",
                                STAGE_CLS[st.status],
                              )}
                            >
                              {st.title}
                            </button>
                          ))}
                        </div>
                      </div>
                    )
                  })}
                </>
              )}
            </section>
          )}

          {view !== "projects" && !workloadQ.isPending && (
            <section
              data-testid="schedule-person-heatmap"
              className="space-y-2.5 rounded-lg border border-surface-border bg-surface p-3 text-xs"
            >
              <h2 className="font-semibold text-foreground text-xs">
                {t("collab.planCanvas.scheduleByPersonHeading")}
              </h2>
              {heatmap.peopleIds.length === 0 ? (
                <p className="py-4 text-center text-muted-foreground">
                  {t("collab.planCanvas.scheduleEmptyPeople")}
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-xs">
                    <thead>
                      <tr className="border-b text-muted-foreground">
                        <th className="py-1.5 pr-3 text-left font-medium">
                          {t("collab.planCanvas.scheduleTabByPerson")}
                        </th>
                        {heatmap.weekCols.map((wk) => (
                          <th
                            key={wk}
                            className="px-1.5 py-1.5 text-center font-medium"
                          >
                            {wk.slice(5)}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {heatmap.peopleIds.map((pid) => (
                        <tr key={pid} className="border-b last:border-b-0">
                          <td className="whitespace-nowrap py-1.5 pr-3 font-medium text-foreground">
                            {heatmap.names[pid] ?? pid}
                          </td>
                          {heatmap.weekCols.map((wk) => {
                            const cell = heatmap.cellMap.get(`${pid}:${wk}`)
                            const info = cell
                              ? cellAppearance(
                                  cell,
                                  t("collab.planCanvas.scheduleUnknownCell"),
                                )
                              : null
                            return (
                              <td key={wk} className="p-1 text-center">
                                {info ? (
                                  <span
                                    data-load-state={info.state}
                                    className={cn(
                                      "inline-block min-w-14 rounded px-1.5 py-0.5 text-[11px]",
                                      info.cls,
                                    )}
                                  >
                                    {info.text}
                                  </span>
                                ) : (
                                  <span className="text-muted-foreground">
                                    —
                                  </span>
                                )}
                              </td>
                            )
                          })}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              <p className="text-[11px] text-muted-foreground">
                {t("collab.planCanvas.scheduleHeatmapLegend")}
              </p>
              {workloadQ.data?.has_redacted_cross_department && (
                <p className="text-[11px] text-muted-foreground">
                  {t("collab.redactedPerson")}
                </p>
              )}
            </section>
          )}
        </div>

        <PlanSideChat
          orgId={orgId}
          conflictAlerts={scheduleQ.data?.conflict_alerts ?? []}
          onScheduleMutated={invalidateOverview}
        />
      </div>

      {draftCardId ? (
        <DraftGroupDrawer
          orgId={orgId}
          draftCardId={draftCardId}
          onClose={() => onSearchChange({})}
          onSubmitted={async (goal, patch) => {
            await invalidateOverview()
            onSearchChange(
              goal || patch
                ? {
                    ...(goal ? { goal } : {}),
                    tab: "approvals",
                    ...(patch ? { patch } : {}),
                  }
                : {},
            )
          }}
        />
      ) : highlightedAuditId ? (
        <DispatchRecordDrawer
          orgId={orgId}
          highlightedAuditId={highlightedAuditId}
          onClose={() => onSearchChange({})}
        />
      ) : approvalsOpen ? (
        <SideDrawer
          open
          modal={false}
          showOverlay={false}
          onOpenChange={(o) => !o && onSearchChange({})}
          title={t("inbox.heading")}
        >
          <CollabApprovalPanel
            orgId={orgId}
            goalId={selectedGoalId || undefined}
            highlightPatchId={selectedPatchId}
            goalDetail={detailQ.data}
            formatError={(err) =>
              collabErrorMessage(err, t) ?? t("common.errors.fallback")
            }
            onRefresh={invalidateOverview}
          />
        </SideDrawer>
      ) : null}
    </WorkspacePage>
  )
}
