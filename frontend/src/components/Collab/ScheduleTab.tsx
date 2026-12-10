import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import { CollabService, type GoalDetail, type GoalSummary } from "@/client"
import {
  formatCapacityPercent,
  formatIsoDateRange,
} from "@/components/Capacity/shared"
import {
  baseline,
  segmentKinds,
  timelineWidth,
} from "@/components/Capacity/WorkloadGanttShared"
import { DailyGantt } from "@/components/CommandCenter/DailyGantt.tsx"
import { fromScheduleAndDependency } from "@/components/CommandCenter/dailyGantt.ts"
import { SectionCard } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { cn } from "@/lib/utils"
import { collabErrorMessage, collabKeys } from "./CollabWorkbench"
import {
  roleInWorkLabel,
  safePersonName,
  safeTitle,
  scheduleSpan,
  spanOffsets,
} from "./plainLabels"

const M = "text-xs text-muted-foreground"
const track = "relative h-5 w-full overflow-hidden rounded bg-muted/40"
const bar =
  "absolute inset-y-0 min-w-1 flex items-center truncate rounded border px-1.5 text-[11px] tabular-nums"
const box = "space-y-2 rounded-md border border-surface-border p-3 text-sm"

export function ScheduleTab({
  orgId,
  goalId,
  goalDetail,
  goalSummaries,
  planGoalId,
  ganttGoalIds,
  planGoalByProjectId,
  focusedProjectId,
  onBackToPlan,
}: {
  orgId: string
  goalId: string
  goalDetail?: GoalDetail
  goalSummaries?: readonly GoalSummary[]
  planGoalId?: string | null
  ganttGoalIds?: readonly string[]
  planGoalByProjectId?: ReadonlyMap<string, string | null | undefined>
  focusedProjectId?: string
  onBackToPlan?: (projectId: string, planGoalId?: string | null) => void
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const completeWorkMut = useMutation({
    mutationFn: (workId: string) =>
      CollabService.completeCollabWork({
        path: { org_id: orgId, work_id: workId },
      }),
    onSuccess: async () => {
      await Promise.all([
        qc.invalidateQueries({ queryKey: collabKeys.all(orgId) }),
        qc.invalidateQueries({ queryKey: ["inbox", orgId] }),
      ])
      toast.success(t("collab.gantt.workCompletedToast"))
    },
    onError: (err) => {
      toast.error(collabErrorMessage(err, t) ?? t("common.errors.fallback"))
    },
  })
  const laneIds = Array.from(
    new Set(ganttGoalIds?.length ? ganttGoalIds : [goalId]),
  )
  const otherLaneIds = laneIds.filter((id) => id !== goalId)
  const multiLane = laneIds.length > 1
  const readSched = (ids: readonly string[]) => async () =>
    (
      await CollabService.readScheduleOutput({
        path: { org_id: orgId },
        query: { goal_ids: [...ids] },
      })
    ).data
  const readDep = (ids: readonly string[]) => async () =>
    (
      await CollabService.readDependencyOutput({
        path: { org_id: orgId },
        query: { goal_ids: [...ids] },
      })
    ).data
  const q = useQuery({
    queryKey: ["collab", orgId, "goal", goalId, "schedule"] as const,
    queryFn: readSched([goalId]),
  })
  const depQ = useQuery({
    queryKey: ["collab", orgId, "goal", goalId, "dependency", "goal"] as const,
    queryFn: readDep([goalId]),
  })
  const ganttSchedQ = useQuery({
    queryKey: ["collab", orgId, "gantt", "schedule", ...laneIds] as const,
    queryFn: readSched(laneIds),
    enabled: multiLane,
  })
  const ganttDepQ = useQuery({
    queryKey: ["collab", orgId, "gantt", "dependency", ...laneIds] as const,
    queryFn: readDep(laneIds),
    enabled: multiLane,
  })
  const extraDetailsQ = useQuery({
    queryKey: ["collab", orgId, "gantt", "details", ...otherLaneIds] as const,
    queryFn: () =>
      Promise.all(
        otherLaneIds.map(
          async (gid) =>
            (
              await CollabService.getCollabGoalDetail({
                path: { org_id: orgId, goal_id: gid },
              })
            ).data,
        ),
      ),
    enabled: multiLane && otherLaneIds.length > 0,
  })
  if (q.isPending) return <ProfileLoading />
  if (q.isError) return <ProfileError retry={() => q.refetch()} />

  const d = q.data
  const gSched = multiLane ? ganttSchedQ.data : d
  const gDep = multiLane ? ganttDepQ.data : depQ.data
  const goalDetailsById = new Map<string, GoalDetail>()
  if (goalDetail) goalDetailsById.set(goalDetail.id, goalDetail)
  for (const gd of extraDetailsQ.data ?? []) {
    if (gd) goalDetailsById.set(gd.id, gd)
  }
  const summaryById = new Map(
    (goalSummaries ?? []).map((g) => [g.id, g] as const),
  )
  const ganttData = fromScheduleAndDependency({
    goalDetail,
    goalDetailsById,
    scheduleOutput: gSched,
    dependencyOutput: gDep,
    planGoalId,
    planGoalByProjectId,
    canManageProject: (pid, det) => {
      const g = det ?? summaryById.get(pid)
      return Boolean(
        g &&
          g.status !== "completed" &&
          g.status !== "cancelled" &&
          g.can_manage,
      )
    },
  })
  const goal = d.goals?.find((g) => g.goal_id === goalId) ?? d.goals?.[0]
  const works = goal?.works ?? []
  const red = t("collab.redactedPerson")
  const titles = {
    ...Object.fromEntries(
      (goalDetail?.works ?? []).map((w) => [w.id, w.title]),
    ),
    ...d.work_titles,
  }
  const { minMs, spanMs } = scheduleSpan(goal)
  const leg = [
    [baseline, "collab.s.legMilestone"],
    [segmentKinds.committed.color, "collab.s.legCommit"],
    [segmentKinds.hold.color, "collab.s.legRedacted"],
  ] as const
  const gantt = (
    l: number,
    w: number,
    cls: string,
    text: string,
    key?: string,
  ) =>
    w > 0 ? (
      <div key={key} className={track}>
        <div
          title={text}
          className={cn(bar, cls)}
          style={{ left: `${l}%`, width: `${w}%` }}
        >
          {text}
        </div>
      </div>
    ) : null
  const totals =
    d.total_person_weeks != null && d.total_allocated_percent_weeks != null
      ? t("collab.s.totals", {
          weeks: d.total_person_weeks,
          fteWeeks: Number((d.total_allocated_percent_weeks / 100).toFixed(2)),
          percentWeeks: d.total_allocated_percent_weeks,
        })
      : t("collab.s.redactedTotals")

  return (
    <SectionCard className="space-y-3">
      <p className={M}>{t("collab.scheduleHint")}</p>
      {d.has_redacted_cross_department && (
        <p className={cn("rounded bg-muted/60 px-2.5 py-1.5", M)}>
          {t("collab.redactedNotice")}
        </p>
      )}
      {goal && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-surface-border bg-muted/20 p-2.5 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="secondary">
              {t("collab.s.delivery", { date: goal.projected_delivery_date })}
            </Badge>
            <span className="text-muted-foreground">
              {t("collab.s.window", {
                start: goal.milestone_start,
                end: goal.milestone_end,
              })}
            </span>
          </div>
          <span className="tabular-nums text-muted-foreground">{totals}</span>
        </div>
      )}
      <div className={cn("flex flex-wrap gap-3", M)}>
        {leg.map(([cls, k]) => (
          <span key={k} className="inline-flex items-center gap-1.5">
            <span
              aria-hidden="true"
              className={cn("h-2.5 w-3.5 rounded-xs border", cls)}
            />
            {t(k)}
          </span>
        ))}
      </div>
      {(works.length > 0 ||
        ganttData.projects.length > 0 ||
        (multiLane && (ganttSchedQ.isPending || ganttDepQ.isPending))) &&
        ((
          multiLane
            ? ganttSchedQ.isError || ganttDepQ.isError || extraDetailsQ.isError
            : depQ.isError
        ) ? (
          <ProfileError
            retry={() =>
              void (multiLane
                ? Promise.all([
                    ganttSchedQ.refetch(),
                    ganttDepQ.refetch(),
                    extraDetailsQ.refetch(),
                  ])
                : depQ.refetch())
            }
          />
        ) : !goalDetail ||
          !gSched ||
          !gDep ||
          Array.isArray(gDep) ||
          (multiLane
            ? ganttSchedQ.isPending ||
              ganttDepQ.isPending ||
              (otherLaneIds.length > 0 && extraDetailsQ.isPending)
            : depQ.isPending) ? (
          <ProfileLoading />
        ) : (
          <DailyGantt
            projects={ganttData.projects}
            dependency={ganttData.dependency}
            focusedProjectId={focusedProjectId}
            onBackToPlan={onBackToPlan}
            onCompleteWork={(workId) => completeWorkMut.mutate(workId)}
            completingWorkId={
              completeWorkMut.isPending ? completeWorkMut.variables : null
            }
          />
        ))}
      {!works.length ? (
        <p className="text-sm text-muted-foreground">
          {t("collab.emptyWorks")}
        </p>
      ) : (
        <div className="overflow-x-auto">
          <div className={cn("space-y-3", timelineWidth)}>
            {works.map((w) => {
              const b = spanOffsets(
                w.milestone_start,
                w.milestone_end,
                minMs,
                spanMs,
              )
              return (
                <div
                  key={w.work_id}
                  data-testid={`schedule-work-card-${w.work_id}`}
                  className={box}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-medium">
                      {safeTitle(w.work_id, titles, t("collab.s.untitled"))}
                    </span>
                    <span className={M}>
                      {formatIsoDateRange(w.milestone_start, w.milestone_end)}
                    </span>
                  </div>
                  <div className="relative h-2 w-full overflow-hidden rounded-full bg-muted">
                    {b.widthPct > 0 && (
                      <div
                        className={cn(
                          "absolute inset-y-0 min-w-1 rounded-full",
                          baseline,
                        )}
                        style={{
                          left: `${b.leftPct}%`,
                          width: `${b.widthPct}%`,
                        }}
                      />
                    )}
                  </div>
                  {!w.people.length ? (
                    <p className={M}>{t("collab.s.noPeople")}</p>
                  ) : (
                    <ul className="space-y-1.5">
                      {w.people.map((wp, idx) => {
                        const isRed =
                          wp.person_id === "redacted" ||
                          !d.person_names?.[wp.person_id]
                        return (
                          <li
                            key={`${wp.person_id}-${wp.role_in_work}-${idx}`}
                            className="space-y-1"
                          >
                            <div className="flex flex-wrap items-center gap-2 text-xs">
                              <span className="font-medium">
                                {safePersonName(
                                  wp.person_id,
                                  d.person_names,
                                  red,
                                )}
                              </span>
                              <Badge variant="outline">
                                {roleInWorkLabel(wp.role_in_work)}
                              </Badge>
                            </div>
                            {isRed
                              ? gantt(
                                  b.leftPct,
                                  b.widthPct,
                                  segmentKinds.hold.color,
                                  t("collab.s.redactedPhase"),
                                )
                              : wp.segments.map((s) => {
                                  const sb = spanOffsets(
                                    s.start_date,
                                    s.end_date,
                                    minMs,
                                    spanMs,
                                  )
                                  return gantt(
                                    sb.leftPct,
                                    sb.widthPct,
                                    segmentKinds.committed.color,
                                    `${s.start_date} – ${s.end_date} · ${formatCapacityPercent(s.allocation_percent)}`,
                                    s.commitment_id,
                                  )
                                })}
                          </li>
                        )
                      })}
                    </ul>
                  )}
                </div>
              )
            })}
          </div>
        </div>
      )}
    </SectionCard>
  )
}
