import { useQuery } from "@tanstack/react-query"
import { Sparkles, TriangleAlert, X } from "lucide-react"
import { useEffect, useState } from "react"
import { useTranslation } from "react-i18next"
import {
  CollabService,
  type GoalStageOut,
  type GoalWorkOut,
  type WorkCandidateOut,
  type WorkDraftAssessmentOut,
} from "@/client"
import { collabKeys } from "@/components/Collab/CollabWorkbench"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { cn } from "@/lib/utils"
import * as H from "./planCanvasHelpers"

const BDG =
  "inline-flex items-center rounded-full border px-1.5 py-0.5 text-[10px]"
const DT_IN = "h-7 w-full rounded border px-1.5 text-[11px]"
const C_CARD =
  "w-full shrink-0 space-y-3 rounded-lg border border-surface-border bg-surface p-3.5 shadow-sm lg:w-80"
const C_OV =
  "flex items-start gap-1.5 rounded-md border border-amber-300 bg-amber-50 p-2 text-xs text-amber-900"
const T_ON = "bg-primary text-primary-foreground disabled:opacity-50"

type SchedOpts = {
  allocationPercent: number
  windowStart: string
  windowEnd: string
  followStage: boolean
}
export function CandidateSwapDrawer({
  orgId,
  goalId,
  work,
  stage,
  assessment,
  onClose,
  onSelectCandidate,
  onUpdateWorkSchedule,
}: {
  orgId: string
  goalId: string
  work: GoalWorkOut
  stage?: GoalStageOut
  assessment?: WorkDraftAssessmentOut
  onClose: () => void
  onSelectCandidate: (
    c: WorkCandidateOut,
    opts: SchedOpts & { sprintConfirmed: boolean },
  ) => void
  onUpdateWorkSchedule: (opts: SchedOpts) => void
}) {
  const { t } = useTranslation()
  const [allocPct, setAllocPct] = useState(work.allocation_percent ?? 20)
  const [winStart, setWinStart] = useState(work.window_start)
  const [winEnd, setWinEnd] = useState(work.window_end)
  const [followStage, setFollowStage] = useState(
    stage ? H.workFollowsStage(work, stage) : false,
  )
  const [showAll, setShowAll] = useState(false)
  const [sprintMap, setSprintMap] = useState<Record<string, boolean>>({})

  useEffect(() => {
    setAllocPct(work.allocation_percent ?? 20)
    setWinStart(work.window_start)
    setWinEnd(work.window_end)
    setFollowStage(stage ? H.workFollowsStage(work, stage) : false)
    setShowAll(false)
    setSprintMap({})
  }, [work, stage])

  const valid = Boolean(winStart && winEnd && winEnd >= winStart)
  const sched = {
    allocationPercent: allocPct,
    windowStart: winStart,
    windowEnd: winEnd,
    followStage,
  }
  const candsQ = useQuery({
    queryKey: [
      ...collabKeys.goal(orgId, goalId),
      "work-candidates",
      work.id,
      allocPct,
      winStart,
      winEnd,
    ] as const,
    enabled: valid,
    queryFn: () =>
      CollabService.listWorkCandidates({
        path: { org_id: orgId, goal_id: goalId, work_id: work.id },
        query: {
          allocation_percent: allocPct,
          window_start: winStart,
          window_end: winEnd,
        },
      }).then((r) => r.data),
  })
  const rec = candsQ.data?.recommended ?? []
  const all = candsQ.data?.candidates ?? []
  const visible = showAll ? all : rec
  const initialFollow = stage ? H.workFollowsStage(work, stage) : false
  const dirty =
    allocPct !== (work.allocation_percent ?? 20) ||
    winStart !== work.window_start ||
    winEnd !== work.window_end ||
    followStage !== initialFollow

  return (
    <aside data-testid="plan-candidate-drawer" className={C_CARD}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="truncate text-sm font-semibold">{work.title}</h3>
          <p className="text-[11px] text-muted-foreground">
            {stage ? `${stage.title} · ` : ""}
            {H.formatPlanDateRange(winStart, winEnd)}
            {(candsQ.data?.required_capability_names?.length ?? 0) > 0 &&
              ` · ${t("collab.planCanvas.drawerNeedCap", { caps: candsQ.data?.required_capability_names?.join("、") })}`}
          </p>
        </div>
        <button
          type="button"
          data-testid="plan-candidate-drawer-close"
          onClick={onClose}
          className="rounded p-1 hover:bg-muted"
        >
          <X aria-hidden="true" className="size-3.5" />
        </button>
      </div>
      {assessment?.overload_reason && (
        <div data-testid="plan-drawer-overload-banner" className={C_OV}>
          <TriangleAlert
            aria-hidden="true"
            className="mt-0.5 size-3.5 shrink-0"
          />
          <span>{assessment.overload_reason}</span>
        </div>
      )}
      <div className="space-y-2">
        <div className="flex items-center gap-1 text-xs font-semibold text-violet-700">
          <Sparkles aria-hidden="true" className="size-3.5" />
          <span>{t("collab.planCanvas.drawerAiRecommend")}</span>
        </div>
        {candsQ.isPending ? (
          <ProfileLoading />
        ) : candsQ.isError ? (
          <ProfileError retry={() => candsQ.refetch()} />
        ) : (
          <div className="space-y-2">
            {visible.map((c, idx) => {
              const spOn = Boolean(sprintMap[c.employee_id])
              const blk = Boolean(c.blocked_over_100)
              const needSp = Boolean(c.needs_sprint_quota) && !blk
              const cls = blk
                ? "border-red-200 bg-red-100/80 text-red-900"
                : needSp
                  ? "border-amber-200 bg-amber-100/80 text-amber-900"
                  : c.availability_unknown
                    ? "border-border bg-muted text-muted-foreground"
                    : "border-emerald-200 bg-emerald-100/80 text-emerald-900"
              const bTxt = c.availability_unknown
                ? t("collab.planCanvas.availabilityUnknown")
                : needSp
                  ? t("collab.planCanvas.sprintQuotaBadge")
                  : t("collab.planCanvas.freeDaysBadge", {
                      days: c.free_days_per_week ?? 0,
                    })
              return (
                <div
                  key={c.employee_id}
                  data-testid={`plan-drawer-candidate-${c.employee_id}`}
                  className={cn(
                    "space-y-1.5 rounded-md border p-2 text-xs",
                    idx === 0 && !blk && !c.no_recent_record
                      ? "border-emerald-400 bg-emerald-50/50"
                      : "border-surface-border bg-background",
                  )}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-medium">{c.display_name}</span>
                    <span className={cn(BDG, cls)}>{bTxt}</span>
                  </div>
                  {c.reason_summary && (
                    <p className="text-[11px] text-muted-foreground">
                      {c.reason_summary}
                    </p>
                  )}
                  {c.overload_reason && (
                    <p className="text-[11px] text-amber-800">
                      {c.overload_reason}
                    </p>
                  )}
                  {needSp && (
                    <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-amber-900">
                      <input
                        type="checkbox"
                        data-testid={`plan-candidate-sprint-${c.employee_id}`}
                        checked={spOn}
                        onChange={(e) =>
                          setSprintMap((m) => ({
                            ...m,
                            [c.employee_id]: e.target.checked,
                          }))
                        }
                      />
                      <span>{t("collab.planCanvas.drawerSprintConfirm")}</span>
                    </label>
                  )}
                  <button
                    type="button"
                    disabled={blk || (needSp && !spOn)}
                    data-testid={`plan-candidate-select-${c.employee_id}`}
                    onClick={() =>
                      onSelectCandidate(c, { ...sched, sprintConfirmed: spOn })
                    }
                    className={cn(
                      "rounded border px-2 py-1 text-xs",
                      blk
                        ? "border-border text-muted-foreground opacity-60"
                        : T_ON,
                    )}
                  >
                    {t(
                      blk
                        ? "collab.planCanvas.drawerCannotSend"
                        : "collab.planCanvas.drawerSelectBtn",
                    )}
                  </button>
                </div>
              )
            })}
            {all.length > rec.length && (
              <button
                type="button"
                data-testid="plan-drawer-toggle-all"
                onClick={() => setShowAll((v) => !v)}
                className="text-[11px] text-blue-700 underline"
              >
                {showAll
                  ? t("collab.planCanvas.drawerShowLess")
                  : t("collab.planCanvas.drawerShowAll", { count: all.length })}
              </button>
            )}
          </div>
        )}
      </div>
      <div className="space-y-2 border-t border-surface-border pt-2 text-xs">
        <span className="text-[11px] text-muted-foreground">
          {t("collab.planCanvas.drawerWeeklyEffort")}
        </span>
        <div className="flex flex-wrap gap-1">
          {H.DAYS_PER_WEEK_OPTIONS.map((d) => {
            const pct = H.daysToPercent(d)
            const dCls =
              allocPct === pct
                ? "bg-primary text-primary-foreground"
                : "border-border bg-background"
            const dTxt =
              d === 0.5
                ? t("collab.planCanvas.halfDayPerWeek")
                : t("collab.planCanvas.daysPerWeek", { days: d })
            return (
              <button
                key={d}
                type="button"
                data-testid={`plan-drawer-days-${d}`}
                onClick={() => setAllocPct(pct)}
                className={cn("rounded border px-2 py-1 text-xs", dCls)}
              >
                {dTxt}
              </button>
            )
          })}
        </div>
        <div className="flex items-center justify-between">
          <span className="text-[11px] text-muted-foreground">
            {t("collab.planCanvas.drawerDates")}
          </span>
          {stage && (
            <button
              type="button"
              data-testid="plan-drawer-follow-stage"
              onClick={() => {
                setWinStart(stage.window_start)
                setWinEnd(stage.window_end)
                setFollowStage(true)
              }}
              className="text-[11px] text-blue-700 underline"
            >
              {t("collab.planCanvas.drawerFollowStage")}
            </button>
          )}
        </div>
        <div className="grid grid-cols-2 gap-1.5">
          {[
            { id: "start", val: winStart, set: setWinStart },
            { id: "end", val: winEnd, set: setWinEnd },
          ].map((x) => (
            <input
              key={x.id}
              type="date"
              value={x.val}
              data-testid={`plan-drawer-${x.id}`}
              className={DT_IN}
              onChange={(e) => {
                x.set(e.target.value)
                setFollowStage(false)
              }}
            />
          ))}
        </div>
        {dirty && valid && (
          <button
            type="button"
            data-testid="plan-drawer-apply-schedule"
            onClick={() => onUpdateWorkSchedule(sched)}
            className="rounded bg-secondary px-2.5 py-1 text-xs text-secondary-foreground"
          >
            {t("collab.planCanvas.drawerApplySchedule")}
          </button>
        )}
      </div>
    </aside>
  )
}
