import { useQuery } from "@tanstack/react-query"
import { AxiosError } from "axios"
import { ArrowLeft, CalendarRange } from "lucide-react"
import { useTranslation } from "react-i18next"
import { CollabService, type GoalSummary } from "@/client"
import { collabKeys } from "@/components/Collab/CollabWorkbench"
import { collabLabel } from "@/components/Collab/plainLabels"
import {
  buildHref,
  type CommandCenterDestination,
} from "@/components/CommandCenter/contextRouting"
import { WorkspacePage } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import * as H from "./planCanvasHelpers"

const TONE_CLS: Record<H.PlanStatusBadge["tone"], string> = {
  neutral: "border-border bg-muted text-muted-foreground",
  amber: "border-amber-200 bg-amber-100/80 text-amber-900",
  green: "border-emerald-200 bg-emerald-100/80 text-emerald-900",
  red: "border-red-200 bg-red-100/80 text-red-900",
}

export function PlanStatusBadgeView({ goal }: { goal: GoalSummary }) {
  const { t } = useTranslation()
  const b = H.deriveGoalStatusBadge(goal)
  return (
    <Badge
      variant="outline"
      className={TONE_CLS[b.tone]}
      data-testid={`plan-status-badge-${goal.id}`}
    >
      {b.count != null ? t(b.key, { count: b.count }) : t(b.key)}
    </Badge>
  )
}

export function PlanCanvasShell({
  orgId,
  goalId,
  onNavigate,
}: {
  orgId: string
  goalId: string
  onNavigate: (dest: CommandCenterDestination) => void
}) {
  const { t } = useTranslation()
  const detailQ = useQuery({
    queryKey: [...collabKeys.goal(orgId, goalId), "plan-scope"] as const,
    enabled: Boolean(goalId),
    queryFn: () =>
      CollabService.getCollabGoalDetail({
        path: { org_id: orgId, goal_id: goalId },
        query: { plan_scope: true },
      }).then((r) => r.data),
  })
  const goBack = () => onNavigate({ to: "/plan", href: "/plan" })
  const goSched = () =>
    onNavigate({
      to: "/plan/schedule",
      search: { project: goalId },
      href: buildHref("/plan/schedule", { project: goalId }),
    })

  const backBtn = (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      data-testid="plan-canvas-back-btn"
      onClick={goBack}
    >
      <ArrowLeft aria-hidden="true" className="mr-1 size-3.5" />
      {t("collab.planCanvas.backToList")}
    </Button>
  )

  if (detailQ.isPending) return <ProfileLoading />
  if (detailQ.isError || !detailQ.data) {
    const forbidden =
      detailQ.error instanceof AxiosError &&
      detailQ.error.response?.status === 403
    return (
      <WorkspacePage className="space-y-4">
        {backBtn}
        {forbidden ? (
          <p
            data-testid="plan-canvas-forbidden"
            className="rounded-lg border border-surface-border bg-surface p-6 text-center text-xs text-muted-foreground"
          >
            {t("collab.planCanvas.errProjectForbidden")}
          </p>
        ) : (
          <>
            <p className="text-xs text-destructive">
              {t("collab.planCanvas.errProjectNotFound")}
            </p>
            <ProfileError retry={() => detailQ.refetch()} />
          </>
        )}
      </WorkspacePage>
    )
  }

  const detail = detailQ.data
  const { stages, commitmentsByWorkId } = H.resolveCanvasStages(detail)

  return (
    <WorkspacePage className="space-y-4" data-testid="plan-canvas-shell">
      <div className="flex flex-wrap items-center justify-between gap-2">
        {backBtn}
        <Button
          type="button"
          variant="outline"
          size="sm"
          data-testid="plan-canvas-schedule-btn"
          onClick={goSched}
        >
          <CalendarRange aria-hidden="true" className="mr-1.5 size-3.5" />
          {t("collab.planCanvas.openSchedule")}
        </Button>
      </div>
      <header className="space-y-1.5 rounded-lg border border-surface-border bg-surface p-4">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-lg font-semibold">{detail.title}</h1>
          <PlanStatusBadgeView goal={detail} />
          <span className="text-xs text-muted-foreground">
            {H.formatPlanDateRange(detail.target_start, detail.target_end)}
            {" · "}
            {detail.owner_name || t("collab.planCanvas.ownerUnassigned")}
          </span>
        </div>
        {detail.description && (
          <p className="text-xs text-muted-foreground">{detail.description}</p>
        )}
      </header>
      {stages.length === 0 ? (
        <div
          data-testid="plan-canvas-empty-stages"
          className="rounded-lg border border-dashed border-surface-border bg-surface p-6 text-center text-xs text-muted-foreground"
        >
          {t("collab.planCanvas.emptyStages")}
        </div>
      ) : (
        <div
          data-testid="plan-canvas-board"
          className="grid grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-3"
        >
          {stages.map(({ stage, works }, idx) => {
            const sk = stage.id ?? `implicit-${idx}`
            return (
              <section
                key={sk}
                data-testid={`plan-canvas-stage-${sk}`}
                className="flex min-w-0 flex-col gap-2 rounded-lg border border-surface-border bg-muted/30 p-3"
              >
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center justify-between gap-1">
                    <h2 className="text-sm font-semibold">
                      {idx + 1} {stage.title}
                    </h2>
                    {stage.is_implicit && (
                      <Badge variant="outline" className="text-[11px]">
                        {t("collab.planCanvas.singleStageBadge")}
                      </Badge>
                    )}
                  </div>
                  <p className="text-[11px] text-muted-foreground">
                    {H.formatPlanDateRange(
                      stage.window_start,
                      stage.window_end,
                    )}
                  </p>
                  {stage.stage_goal && (
                    <p className="rounded border border-surface-border bg-surface px-2 py-1 text-xs">
                      {stage.stage_goal}
                    </p>
                  )}
                </div>
                <div className="space-y-2">
                  {works.length === 0 ? (
                    <p className="py-2 text-center text-xs text-muted-foreground">
                      {t("collab.planCanvas.stageEmptyWorks")}
                    </p>
                  ) : (
                    works.map((work) => {
                      const cmts = commitmentsByWorkId.get(work.id) ?? []
                      return (
                        <div
                          key={work.id}
                          data-testid={`plan-canvas-work-${work.id}`}
                          className="space-y-1.5 rounded-md border border-surface-border bg-surface p-2.5 text-xs"
                        >
                          <div className="flex items-start justify-between gap-2">
                            <span className="font-medium">{work.title}</span>
                            <Badge
                              variant="secondary"
                              className="shrink-0 text-[11px]"
                            >
                              {collabLabel(work.status)}
                            </Badge>
                          </div>
                          <p className="text-[11px] text-muted-foreground">
                            {H.formatPlanDateRange(
                              work.window_start,
                              work.window_end,
                            )}
                          </p>
                          <div className="flex flex-wrap items-center gap-1.5">
                            {cmts.length === 0 ? (
                              <span className="rounded-full border border-dashed border-border px-2 py-0.5 text-[11px] text-muted-foreground">
                                {t("collab.planCanvas.workUnassigned")}
                              </span>
                            ) : (
                              cmts.map((c, ci) => {
                                const days = H.formatDaysPerWeek(
                                  c.allocation_percent,
                                )
                                const who = c.person_redacted
                                  ? t("collab.redactedPerson")
                                  : c.employee_name ||
                                    t("collab.planCanvas.workUnassigned")
                                return (
                                  <span
                                    key={c.id ?? `${work.id}-c-${ci}`}
                                    className="inline-flex items-center gap-1 rounded-full border border-border bg-background px-2 py-0.5 text-[11px]"
                                  >
                                    <span>{who}</span>
                                    {days && (
                                      <span className="text-muted-foreground">
                                        {t("collab.planCanvas.daysPerWeek", {
                                          days,
                                        })}
                                      </span>
                                    )}
                                  </span>
                                )
                              })
                            )}
                          </div>
                        </div>
                      )
                    })
                  )}
                </div>
              </section>
            )
          })}
        </div>
      )}
    </WorkspacePage>
  )
}
