import { Check, Plus, Target, TriangleAlert } from "lucide-react"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import type {
  GoalCommitmentOut,
  GoalStageOut,
  GoalWorkOut,
  StageUpsertInput,
  WorkDraftAssessmentOut,
} from "@/client"
import { Badge } from "@/components/ui/badge"
import { Input } from "@/components/ui/input"
import { cn } from "@/lib/utils"
import * as H from "./planCanvasHelpers"
import { WorkCard } from "./WorkCard"

function InlineTextRow({
  value,
  placeholder,
  testId,
  onChange,
  onSave,
}: {
  value: string
  placeholder?: string
  testId: string
  onChange: (v: string) => void
  onSave: () => void
}) {
  return (
    <div className="flex flex-1 items-center gap-1">
      <Input
        value={value}
        data-testid={testId}
        placeholder={placeholder}
        className="h-7 text-xs"
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => e.key === "Enter" && onSave()}
      />
      <button
        type="button"
        onClick={onSave}
        className="rounded p-1 hover:bg-muted"
      >
        <Check aria-hidden="true" className="size-3" />
      </button>
    </div>
  )
}

export function StageColumn(props: {
  stage: GoalStageOut
  stageIndex: number
  works: GoalWorkOut[]
  commitmentsByWorkId: Map<string, GoalCommitmentOut[]>
  assessments: Record<string, WorkDraftAssessmentOut>
  projectStart: string
  projectEnd: string
  editable: boolean
  selectedWorkId: string | null
  onSaveStage: (
    s: StageUpsertInput & { rawId?: string | null },
    extendProjectDates?: boolean,
  ) => void
  onAddWork: (stage: GoalStageOut, title: string) => void
  onSelectWork: (workId: string) => void
  onDropPerson: (w: GoalWorkOut, pid: string, pnm: string) => void
  onToggleMentor: (work: GoalWorkOut, checked: boolean) => void
}) {
  const { stage, stageIndex, works, editable, projectStart, projectEnd } = props
  const { t } = useTranslation()
  const sk = stage.id ?? `implicit-${stageIndex}`
  const [mode, setMode] = useState<"title" | "dates" | "goal" | null>(null)
  const [textVal, setTextVal] = useState("")
  const [startVal, setStartVal] = useState(stage.window_start)
  const [endVal, setEndVal] = useState(stage.window_end)
  const [pendingOut, setPendingOut] = useState<{
    start: string
    end: string
  } | null>(null)
  const [adding, setAdding] = useState(false)
  const [newWork, setNewWork] = useState("")

  const effStart = pendingOut?.start ?? stage.window_start
  const effEnd = pendingOut?.end ?? stage.window_end
  const outOfBounds =
    editable &&
    H.isStageOutOfBounds(
      { window_start: effStart, window_end: effEnd },
      projectStart,
      projectEnd,
    )

  const submitStage = (ov: Partial<StageUpsertInput>, extend = false) =>
    props.onSaveStage(
      {
        id: stage.id ?? null,
        rawId: stage.id ?? null,
        title: (ov.title ?? stage.title).trim() || stage.title,
        stage_goal: ov.stage_goal ?? stage.stage_goal ?? "",
        window_start: ov.window_start ?? stage.window_start,
        window_end: ov.window_end ?? stage.window_end,
        sort_order: stage.sort_order ?? stageIndex,
      },
      extend,
    )

  const saveDates = () => {
    setMode(null)
    if (!startVal || !endVal || endVal < startVal) return
    if (
      H.isStageOutOfBounds(
        { window_start: startVal, window_end: endVal },
        projectStart,
        projectEnd,
      )
    ) {
      setPendingOut({ start: startVal, end: endVal })
      return
    }
    setPendingOut(null)
    if (startVal !== stage.window_start || endVal !== stage.window_end)
      submitStage({ window_start: startVal, window_end: endVal })
  }

  const submitNewWork = () => {
    if (!newWork.trim()) return
    props.onAddWork(stage, newWork.trim())
    setNewWork("")
    setAdding(false)
  }

  return (
    <section
      data-testid={`plan-canvas-stage-${sk}`}
      className={cn(
        "flex min-w-0 flex-col gap-2 rounded-lg border border-surface-border bg-muted/30 p-3",
        outOfBounds && "border-amber-400 bg-amber-50/40",
      )}
    >
      <div className="space-y-1">
        <div className="flex flex-wrap items-center justify-between gap-1">
          {mode === "title" && editable ? (
            <InlineTextRow
              value={textVal}
              testId={`plan-stage-title-input-${sk}`}
              onChange={setTextVal}
              onSave={() => {
                setMode(null)
                submitStage({ title: textVal })
              }}
            />
          ) : (
            <button
              type="button"
              disabled={!editable}
              data-testid={`plan-stage-title-btn-${sk}`}
              onClick={() => {
                if (!editable) return
                setTextVal(stage.title)
                setMode("title")
              }}
              className={cn(
                "text-left text-sm font-semibold",
                editable && "hover:text-blue-700",
              )}
            >
              {stageIndex + 1} {stage.title}
            </button>
          )}
          {stage.is_implicit && (
            <Badge variant="outline" className="text-[11px]">
              {t("collab.planCanvas.singleStageBadge")}
            </Badge>
          )}
        </div>
        {mode === "dates" && editable ? (
          <div className="flex flex-wrap items-center gap-1">
            <Input
              type="date"
              value={startVal}
              data-testid={`plan-stage-start-input-${sk}`}
              className="h-7 w-32 text-[11px]"
              onChange={(e) => setStartVal(e.target.value)}
            />
            <Input
              type="date"
              value={endVal}
              data-testid={`plan-stage-end-input-${sk}`}
              className="h-7 w-32 text-[11px]"
              onChange={(e) => setEndVal(e.target.value)}
            />
            <button
              type="button"
              data-testid={`plan-stage-dates-save-${sk}`}
              onClick={saveDates}
              className="rounded border px-2 py-1 text-xs hover:bg-muted"
            >
              <Check aria-hidden="true" className="size-3" />
            </button>
          </div>
        ) : (
          <button
            type="button"
            disabled={!editable}
            data-testid={`plan-stage-dates-btn-${sk}`}
            onClick={() => {
              if (!editable) return
              setStartVal(effStart)
              setEndVal(effEnd)
              setMode("dates")
            }}
            className={cn(
              "text-left text-[11px] text-muted-foreground",
              editable && "hover:underline",
            )}
          >
            {H.formatPlanDateRange(effStart, effEnd)}
          </button>
        )}
        {outOfBounds && (
          <div
            data-testid={`plan-stage-oob-alert-${sk}`}
            className="flex flex-wrap items-center justify-between gap-1.5 rounded border border-amber-300 bg-amber-50 px-2 py-1 text-[11px] text-amber-900"
          >
            <span className="inline-flex items-center gap-1">
              <TriangleAlert aria-hidden="true" className="size-3 shrink-0" />
              {t("collab.planCanvas.stageOutOfBounds", {
                start: projectStart.slice(5),
                end: projectEnd.slice(5),
              })}
            </span>
            <button
              type="button"
              data-testid={`plan-stage-extend-project-btn-${sk}`}
              onClick={() => {
                setPendingOut(null)
                submitStage(
                  { window_start: effStart, window_end: effEnd },
                  true,
                )
              }}
              className="rounded border border-amber-400 bg-white px-2 py-0.5 text-[11px]"
            >
              {t("collab.planCanvas.extendProjectBtn")}
            </button>
          </div>
        )}
        {mode === "goal" && editable ? (
          <InlineTextRow
            value={textVal}
            testId={`plan-stage-goal-input-${sk}`}
            placeholder={t("collab.planCanvas.stageGoalPlaceholder")}
            onChange={setTextVal}
            onSave={() => {
              setMode(null)
              submitStage({ stage_goal: textVal })
            }}
          />
        ) : stage.stage_goal || editable ? (
          <button
            type="button"
            disabled={!editable}
            data-testid={`plan-stage-goal-btn-${sk}`}
            onClick={() => {
              if (!editable) return
              setTextVal(stage.stage_goal ?? "")
              setMode("goal")
            }}
            className={cn(
              "flex w-full items-start gap-1 rounded border border-surface-border bg-surface px-2 py-1 text-left text-xs",
              !stage.stage_goal && "text-muted-foreground",
              editable && "hover:border-blue-300",
            )}
          >
            <Target
              aria-hidden="true"
              className="mt-0.5 size-3 shrink-0 text-blue-600"
            />
            <span>
              {stage.stage_goal || t("collab.planCanvas.stageGoalPlaceholder")}
            </span>
          </button>
        ) : null}
      </div>
      <div className="space-y-2">
        {works.length === 0 ? (
          <p className="py-2 text-center text-xs text-muted-foreground">
            {t("collab.planCanvas.stageEmptyWorks")}
          </p>
        ) : (
          works.map((w) => (
            <WorkCard
              key={w.id}
              work={w}
              commitments={props.commitmentsByWorkId.get(w.id) ?? []}
              assessment={props.assessments[w.id]}
              editable={editable}
              selected={props.selectedWorkId === w.id}
              onSelect={() => props.onSelectWork(w.id)}
              onDropPerson={(pid, pnm) => props.onDropPerson(w, pid, pnm)}
              onToggleMentor={(c) => props.onToggleMentor(w, c)}
            />
          ))
        )}
      </div>
      {editable &&
        (adding ? (
          <div className="flex items-center gap-1 pt-1">
            <Input
              value={newWork}
              data-testid={`plan-stage-new-work-input-${sk}`}
              className="h-7 text-xs"
              placeholder={t("collab.planCanvas.newWorkPlaceholder")}
              onChange={(e) => setNewWork(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") submitNewWork()
                if (e.key === "Escape") setAdding(false)
              }}
            />
            <button
              type="button"
              data-testid={`plan-stage-new-work-submit-${sk}`}
              onClick={submitNewWork}
              className="rounded border px-2 py-1 text-xs hover:bg-muted"
            >
              <Check aria-hidden="true" className="size-3" />
            </button>
          </div>
        ) : (
          <button
            type="button"
            data-testid={`plan-stage-add-work-${sk}`}
            onClick={() => setAdding(true)}
            className="mt-auto flex items-center justify-center gap-1 rounded-md border border-dashed border-border py-1.5 text-xs text-muted-foreground hover:border-blue-400 hover:text-foreground"
          >
            <Plus aria-hidden="true" className="size-3" />
            {t("collab.planCanvas.addWorkBtn").replace(/^＋\s*/, "")}
          </button>
        ))}
    </section>
  )
}
