import { useTranslation } from "react-i18next"
import type {
  GoalCommitmentOut,
  GoalDetail,
  GoalStageOut,
  GoalWorkOut,
} from "@/client"
import { cn } from "@/lib/utils"

const dayMs = 86_400_000
const toMs = (iso: string) => new Date(`${iso}T00:00:00Z`).getTime()

const BAR_CLS: Record<NonNullable<GoalWorkOut["display_status"]>, string> = {
  completed: "bg-slate-400 text-white",
  in_progress: "bg-emerald-600 text-white",
  stuck: "bg-red-500 text-white",
  accepted: "bg-blue-600 text-white",
  waiting_confirm: "bg-amber-400 text-amber-950",
  missing_person: "border border-dashed border-red-400 bg-red-50 text-red-800",
}

export function PlanTimelineView({
  detail,
  stages,
  commitmentsByWorkId,
  onOpenFeedback,
}: {
  detail: GoalDetail
  stages: { stage: GoalStageOut; works: GoalWorkOut[] }[]
  commitmentsByWorkId: Map<string, GoalCommitmentOut[]>
  onOpenFeedback?: (work: GoalWorkOut, cmts: GoalCommitmentOut[]) => void
}) {
  const { t } = useTranslation()
  const allWorks = stages.flatMap((s) => s.works)
  const starts = [
    detail.target_start,
    ...stages.map((s) => s.stage.window_start),
    ...allWorks.map((w) => w.window_start),
  ]
  const ends = [
    detail.target_end,
    ...(detail.expected_end_date ? [detail.expected_end_date] : []),
    ...stages.map((s) => s.stage.window_end),
    ...allWorks.map((w) => w.window_end),
  ]
  const minMs = Math.min(...starts.map(toMs))
  const maxMs = Math.max(...ends.map(toMs))
  const spanDays = Math.max(1, Math.round((maxMs - minMs) / dayMs) + 1)
  const pos = (ws: string, we: string) => {
    const l = Math.max(0, Math.round((toMs(ws) - minMs) / dayMs))
    const d = Math.max(1, Math.round((toMs(we) - toMs(ws)) / dayMs) + 1)
    return {
      left: `${(l / spanDays) * 100}%`,
      width: `${Math.min(100 - (l / spanDays) * 100, (d / spanDays) * 100)}%`,
    }
  }
  const rawTicks = Array.from({ length: 5 }, (_, i) => {
    const d = new Date(minMs + Math.round((i * (spanDays - 1)) / 4) * dayMs)
    return d.toISOString().slice(5, 10)
  })
  const ticks = spanDays <= 4 ? Array.from(new Set(rawTicks)) : rawTicks

  if (!stages.length) {
    return (
      <div
        data-testid="plan-timeline-view"
        className="rounded-lg border border-surface-border bg-surface p-6 text-center text-xs text-muted-foreground"
      >
        {t("collab.planCanvas.timelineEmpty")}
      </div>
    )
  }

  return (
    <div
      data-testid="plan-timeline-view"
      className="space-y-2 rounded-lg border border-surface-border bg-surface p-3 text-xs"
    >
      <div className="flex items-center border-b pb-1.5 text-[11px] text-muted-foreground">
        <span className="w-40 shrink-0 font-medium">
          {t("collab.planCanvas.colStage")}
        </span>
        <div className="flex flex-1 justify-between">
          {ticks.map((tk, i) => (
            <span key={`${tk}-${i}`}>{tk}</span>
          ))}
        </div>
      </div>

      {stages.map(({ stage, works }, idx) => {
        const stCls =
          stage.status === "completed"
            ? "bg-slate-400 text-white"
            : stage.status === "in_progress"
              ? "bg-blue-600 text-white"
              : "bg-indigo-200 text-indigo-950"
        return (
          <div key={stage.id ?? `tl-${idx}`} className="space-y-1">
            <div className="flex items-center gap-2">
              <div className="w-40 shrink-0 truncate font-semibold">
                {idx + 1} {stage.title}
              </div>
              <div className="relative h-6 flex-1 rounded bg-muted/40">
                <div
                  style={pos(stage.window_start, stage.window_end)}
                  className={cn(
                    "absolute top-1 flex h-4 items-center truncate rounded px-1.5 text-[10px]",
                    stCls,
                  )}
                >
                  {stage.window_start.slice(5)} → {stage.window_end.slice(5)}
                </div>
              </div>
            </div>

            {works.map((w) => {
              const ds = w.display_status ?? "in_progress"
              const cmts = commitmentsByWorkId.get(w.id) ?? []
              const elig = cmts.filter(
                (c) =>
                  !c.person_redacted &&
                  (c.can_complete || c.can_submit_feedback) &&
                  c.id,
              )
              const who =
                cmts
                  .filter(
                    (c) =>
                      c.status !== "cancelled" && c.role_in_work !== "mentor",
                  )
                  .map((c) =>
                    c.person_redacted
                      ? t("collab.redactedPerson")
                      : c.employee_name,
                  )
                  .filter(Boolean)
                  .join(" + ") ||
                (w.pending_assignees ?? []).join(" + ") ||
                t("collab.planCanvas.workStateMissing")
              return (
                <div
                  key={w.id}
                  data-testid={`plan-timeline-work-${w.id}`}
                  className="flex items-center gap-2 pl-3"
                >
                  <div className="flex w-[148px] shrink-0 items-center justify-between gap-1 truncate">
                    <span className="truncate">{w.title}</span>
                    {elig.length > 0 && onOpenFeedback && (
                      <button
                        type="button"
                        onClick={() => onOpenFeedback(w, elig)}
                        className="shrink-0 text-[10px] text-blue-700 underline"
                      >
                        {t(
                          elig.some((c) => c.can_complete)
                            ? "collab.planCanvas.markCompleteFeedbackBtn"
                            : "collab.planCanvas.writeFeedbackBtn",
                        )}
                      </button>
                    )}
                  </div>
                  <div className="relative h-6 flex-1 rounded bg-muted/20">
                    <div
                      style={pos(w.window_start, w.window_end)}
                      className={cn(
                        "absolute top-1 flex h-4 items-center truncate rounded px-1.5 text-[10px]",
                        BAR_CLS[ds],
                      )}
                    >
                      {who}
                      {ds === "stuck" && (w.delay_days ?? 0) > 0
                        ? ` · ${t("collab.planCanvas.delayDaysBadge", { days: w.delay_days })}`
                        : ""}
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        )
      })}
    </div>
  )
}
