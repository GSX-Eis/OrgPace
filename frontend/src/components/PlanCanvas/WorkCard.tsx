import { GraduationCap, TriangleAlert } from "lucide-react"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import type {
  GoalCommitmentOut,
  GoalWorkOut,
  WorkDraftAssessmentOut,
} from "@/client"
import { collabLabel } from "@/components/Collab/plainLabels"
import { Badge } from "@/components/ui/badge"
import { cn } from "@/lib/utils"
import * as H from "./planCanvasHelpers"

const PILL = "inline-flex items-center gap-1 rounded-full border text-[11px]"
const BDG = "text-[10px]"

export function WorkCard({
  work,
  commitments,
  assessment,
  editable,
  selected,
  onSelect,
  onDropPerson,
  onToggleMentor,
}: {
  work: GoalWorkOut
  commitments: GoalCommitmentOut[]
  assessment?: WorkDraftAssessmentOut
  editable: boolean
  selected: boolean
  onSelect: () => void
  onDropPerson: (personId: string, personName: string) => void
  onToggleMentor: (checked: boolean) => void
}) {
  const { t } = useTranslation()
  const [dragOver, setDragOver] = useState(false)
  const sp = (work.draft_spec ?? {}) as Record<string, unknown>
  const candId = typeof sp.candidate_id === "string" ? sp.candidate_id : null
  const candName =
    assessment?.candidate_name ??
    (typeof sp.candidate_name === "string" ? sp.candidate_name : null)
  const isOver = Boolean(assessment?.blocked_over_100)
  const isSp = Boolean(assessment?.needs_sprint_quota)
  const days = H.formatDaysPerWeek(work.allocation_percent)
  const alert = editable && (isOver || (!candId && commitments.length === 0))
  const mId =
    typeof sp.mentor_employee_id === "string" ? sp.mentor_employee_id : null
  const mName =
    (typeof sp.mentor_name === "string" ? sp.mentor_name : null) ??
    assessment?.default_mentor?.mentor_name ??
    null
  const mOn = Boolean(mId) && sp.mentor_checked !== false
  const effort =
    work.allocation_percent === 10
      ? t("collab.planCanvas.halfDayPerWeek")
      : t("collab.planCanvas.daysPerWeek", { days })

  const handleDrop = (e: React.DragEvent) => {
    if (!editable) return
    e.preventDefault()
    setDragOver(false)
    try {
      const raw =
        e.dataTransfer.getData("application/x-orgpace-person") ||
        e.dataTransfer.getData("text/plain")
      const p = JSON.parse(raw || "{}") as {
        employee_id?: string
        display_name?: string
      }
      if (p.employee_id && p.display_name)
        onDropPerson(p.employee_id, p.display_name)
    } catch {
      /* ignore external drop */
    }
  }

  const renderPersonRow = () => {
    if (!editable) {
      if (!commitments.length)
        return (
          <span className="rounded-full border border-dashed border-border px-2 py-0.5 text-[11px] text-muted-foreground">
            {t("collab.planCanvas.workUnassigned")}
          </span>
        )
      return commitments.map((c, i) => {
        const d = H.formatDaysPerWeek(c.allocation_percent)
        const who = c.person_redacted
          ? t("collab.redactedPerson")
          : c.employee_name || t("collab.planCanvas.workUnassigned")
        return (
          <span
            key={c.id ?? `${work.id}-${i}`}
            className={cn(PILL, "border-border bg-background px-2 py-0.5")}
          >
            <span>{who}</span>
            {d && (
              <span className="text-muted-foreground">
                {t("collab.planCanvas.daysPerWeek", { days: d })}
              </span>
            )}
          </span>
        )
      })
    }
    if (candId && candName)
      return (
        <>
          <span
            className={cn(
              PILL,
              "bg-background py-0.5 pr-2 pl-0.5",
              isOver || isSp
                ? "border-amber-400 bg-amber-50/80"
                : "border-border",
            )}
          >
            <span className="flex size-4 items-center justify-center rounded-full bg-indigo-100 text-[10px] font-medium text-indigo-800">
              {candName.slice(0, 1)}
            </span>
            <span>{candName}</span>
          </span>
          {days && (
            <span className="text-[11px] text-muted-foreground">{effort}</span>
          )}
        </>
      )
    if (sp.person_redacted === true)
      return (
        <span className={cn(PILL, "border-border bg-background px-2 py-0.5")}>
          {t("collab.redactedPerson")}
        </span>
      )
    return (
      <span className="rounded-full border border-dashed border-red-300 px-2 py-0.5 text-[11px] text-red-700">
        {t("collab.planCanvas.workMissingPerson")}
      </span>
    )
  }

  const body = (
    <>
      <div className="flex items-start justify-between gap-2">
        <span className="font-medium">{work.title}</span>
        {!editable && (
          <Badge variant="secondary" className="shrink-0 text-[11px]">
            {collabLabel(work.status)}
          </Badge>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        {renderPersonRow()}
      </div>
      {editable && (
        <div className="flex flex-wrap items-center gap-1">
          {assessment?.availability_unknown && (
            <Badge
              variant="outline"
              data-testid={`plan-work-unknown-badge-${work.id}`}
              className={cn(
                BDG,
                "border-border bg-muted text-muted-foreground",
              )}
            >
              {t("collab.planCanvas.availabilityUnknown")}
            </Badge>
          )}
          {isSp && !isOver && (
            <Badge
              variant="outline"
              className={cn(
                BDG,
                "border-amber-200 bg-amber-100/80 text-amber-900",
              )}
            >
              {t("collab.planCanvas.sprintQuotaBadge")}
            </Badge>
          )}
          {isOver && (
            <Badge
              variant="outline"
              data-testid={`plan-work-overload-badge-${work.id}`}
              className={cn(BDG, "border-red-200 bg-red-100/80 text-red-900")}
            >
              <TriangleAlert aria-hidden="true" className="mr-0.5 size-2.5" />
              {t("collab.planCanvas.overloadCardAlert", {
                pct: assessment?.projected_load_percent ?? 100,
              })}
            </Badge>
          )}
        </div>
      )}
    </>
  )

  return (
    <section
      aria-label={work.title}
      data-testid={`plan-canvas-work-${work.id}`}
      onDragOver={
        editable
          ? (e) => {
              e.preventDefault()
              setDragOver(true)
            }
          : undefined
      }
      onDragLeave={editable ? () => setDragOver(false) : undefined}
      onDrop={editable ? handleDrop : undefined}
      className={cn(
        "space-y-1.5 rounded-md border border-surface-border bg-surface p-2.5 text-xs",
        editable && "hover:border-blue-400",
        alert && "border-l-4 border-l-red-500",
        selected && "ring-2 ring-blue-600",
        dragOver && "bg-blue-50/80 ring-2 ring-blue-400",
      )}
    >
      {editable ? (
        <button
          type="button"
          data-testid={`plan-work-select-${work.id}`}
          aria-pressed={selected}
          onClick={onSelect}
          className="w-full space-y-1.5 text-left"
        >
          {body}
        </button>
      ) : (
        body
      )}
      {editable && Boolean(mId || assessment?.default_mentor) && mName && (
        <label className="flex cursor-pointer items-center gap-1 text-[11px] text-muted-foreground">
          <input
            type="checkbox"
            data-testid={`plan-work-mentor-toggle-${work.id}`}
            checked={mOn}
            onChange={(e) => onToggleMentor(e.target.checked)}
          />
          <GraduationCap
            aria-hidden="true"
            className="size-3 text-indigo-600"
          />
          <span>
            {t("collab.planCanvas.mentorLabel", { name: mName })} ·{" "}
            {t("collab.planCanvas.halfDayPerWeek")}
          </span>
        </label>
      )}
    </section>
  )
}
