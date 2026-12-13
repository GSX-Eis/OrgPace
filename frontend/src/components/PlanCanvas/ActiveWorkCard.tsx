import { GraduationCap } from "lucide-react"
import { useTranslation } from "react-i18next"
import type { GoalCommitmentOut, GoalWorkOut } from "@/client"
import { cn } from "@/lib/utils"
import * as H from "./planCanvasHelpers"

const STATE_META: Record<
  NonNullable<GoalWorkOut["display_status"]>,
  { cls: string; key: string }
> = {
  completed: {
    cls: "border-emerald-200 bg-emerald-100/80 text-emerald-900",
    key: "collab.planCanvas.workStateDone",
  },
  in_progress: {
    cls: "border-emerald-200 bg-emerald-100/80 text-emerald-900",
    key: "collab.planCanvas.workStateNormal",
  },
  stuck: {
    cls: "border-red-200 bg-red-100/80 text-red-900",
    key: "collab.planCanvas.workStateStuck",
  },
  accepted: {
    cls: "border-emerald-200 bg-emerald-100/80 text-emerald-900",
    key: "collab.planCanvas.workStateAccepted",
  },
  waiting_confirm: {
    cls: "border-amber-200 bg-amber-100/80 text-amber-900",
    key: "collab.planCanvas.workStateWaiting",
  },
  missing_person: {
    cls: "border-red-200 bg-red-100/80 text-red-900",
    key: "collab.planCanvas.workStateMissing",
  },
}

export function ActiveWorkCard({
  work,
  commitments,
  aiHighlighted = false,
  onOpenFeedback,
}: {
  work: GoalWorkOut
  commitments: GoalCommitmentOut[]
  aiHighlighted?: boolean
  onOpenFeedback?: (work: GoalWorkOut, cmts: GoalCommitmentOut[]) => void
}) {
  const { t } = useTranslation()
  const ds = work.display_status ?? "in_progress"
  const meta = STATE_META[ds]
  const execCmts = commitments.filter(
    (c) => c.status !== "cancelled" && c.role_in_work !== "mentor",
  )
  const mentors = commitments.filter(
    (c) =>
      c.status !== "cancelled" &&
      !c.person_redacted &&
      c.role_in_work === "mentor",
  )
  const elig = commitments.filter(
    (c) =>
      !c.person_redacted && (c.can_complete || c.can_submit_feedback) && c.id,
  )
  const hasFeedback = commitments.some((c) => c.has_feedback)
  const canCompleteAny = elig.some((c) => c.can_complete)

  return (
    <section
      aria-label={work.title}
      data-testid={`plan-canvas-work-${work.id}`}
      className={cn(
        "space-y-1.5 rounded-md border border-surface-border bg-surface p-2.5 text-xs",
        (ds === "stuck" || ds === "missing_person") &&
          "border-l-4 border-l-red-500",
        aiHighlighted && "outline-2 outline-dashed outline-emerald-600",
      )}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="font-medium">{work.title}</span>
          {aiHighlighted && (
            <span
              data-testid={`plan-work-ai-badge-${work.id}`}
              className="inline-flex items-center rounded-full border border-emerald-300 bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-800"
            >
              {t("collab.planCanvas.aiAddedBadge")}
            </span>
          )}
        </div>
        <span
          data-testid={`plan-work-state-${work.id}`}
          className={cn(
            "inline-flex shrink-0 items-center rounded-full border px-2 py-0.5 text-[10px] font-medium",
            meta.cls,
          )}
        >
          {ds === "completed" ? `✓ ${t(meta.key)}` : t(meta.key)}
        </span>
      </div>

      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
        {execCmts.map((c, i) => (
          <span
            key={c.id ?? `${work.id}-c-${i}`}
            className="inline-flex items-center gap-1 rounded-full border border-border bg-background px-2 py-0.5"
          >
            <span>
              {c.person_redacted
                ? t("collab.redactedPerson")
                : c.employee_name || t("collab.planCanvas.workUnassigned")}
            </span>
            {!c.person_redacted && c.allocation_percent && (
              <span className="text-muted-foreground">
                {t("collab.planCanvas.daysPerWeek", {
                  days: H.formatDaysPerWeek(c.allocation_percent),
                })}
              </span>
            )}
          </span>
        ))}
        {ds === "waiting_confirm" &&
          (work.pending_assignees ?? []).map((nm, i) => (
            <span
              key={`${work.id}-p-${i}`}
              className="inline-flex items-center rounded-full border border-amber-300 bg-amber-50 px-2 py-0.5 text-amber-900"
            >
              {nm}
            </span>
          ))}
        {ds === "missing_person" && (
          <span className="inline-flex items-center rounded-full border border-dashed border-red-300 px-2 py-0.5 text-red-700">
            {t("collab.planCanvas.workStateMissing")}
          </span>
        )}
        {ds === "stuck" && (work.delay_days ?? 0) > 0 && (
          <span className="text-red-700">
            {t("collab.planCanvas.delayDaysBadge", { days: work.delay_days })}
          </span>
        )}
        {ds === "stuck" && !work.delay_days && work.stuck_reason && (
          <span className="text-red-700">{work.stuck_reason}</span>
        )}
        {mentors.map((m, i) => (
          <span
            key={m.id ?? `${work.id}-m-${i}`}
            className="inline-flex items-center gap-1 rounded-full border border-indigo-200 bg-indigo-50/60 px-2 py-0.5 text-indigo-800"
          >
            <GraduationCap aria-hidden="true" className="size-3" />
            <span>
              {t("collab.planCanvas.mentorLabel", { name: m.employee_name })}
            </span>
          </span>
        ))}
      </div>

      {elig.length > 0 && onOpenFeedback && (
        <div>
          <button
            type="button"
            data-testid={`plan-work-feedback-btn-${work.id}`}
            onClick={() => onOpenFeedback(work, elig)}
            className="text-[11px] text-blue-700 underline hover:text-blue-900"
          >
            {t(
              canCompleteAny
                ? "collab.planCanvas.markCompleteFeedbackBtn"
                : "collab.planCanvas.writeFeedbackBtn",
            )}
          </button>
        </div>
      )}
      {elig.length === 0 && hasFeedback && (
        <p className="text-[11px] text-emerald-700">
          {t("collab.feedbackSubmitted")}
        </p>
      )}
    </section>
  )
}
