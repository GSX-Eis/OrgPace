import { Check, GraduationCap, Plus, Target, TriangleAlert } from "lucide-react"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import type {
  GoalCommitmentOut,
  GoalStageOut,
  GoalWorkOut,
  StageUpsertInput,
  WorkDraftAssessmentOut,
} from "@/client"
import { collabLabel } from "@/components/Collab/plainLabels"
import { cn } from "@/lib/utils"
import { ActiveWorkCard } from "./ActiveWorkCard"
import * as H from "./planCanvasHelpers"

const S_IN = "h-7 w-full rounded border bg-background px-2 text-xs"
const S_BTN = "rounded border px-2 py-1 text-xs hover:bg-muted"
const BDG =
  "inline-flex items-center rounded-full border px-1.5 py-0.5 text-[10px]"

const txtIn = (
  val: string,
  tid: string,
  onChange: (v: string) => void,
  onSave: () => void,
  ph?: string,
) => (
  <div className="flex flex-1 items-center gap-1">
    <input
      value={val}
      data-testid={tid}
      placeholder={ph}
      className={S_IN}
      onChange={(e) => onChange(e.target.value)}
      onKeyDown={(e) => e.key === "Enter" && onSave()}
    />
    <button type="button" onClick={onSave} className={S_BTN}>
      <Check aria-hidden="true" className="size-3" />
    </button>
  </div>
)

function renderWorkBody(
  work: GoalWorkOut,
  commitments: GoalCommitmentOut[],
  assessment: WorkDraftAssessmentOut | undefined,
  editable: boolean,
  t: ReturnType<typeof useTranslation>["t"],
  aiHighlighted = false,
) {
  const assignees = H.resolveDraftAssignees(work, assessment)
  const isOver = Boolean(assessment?.blocked_over_100)
  const isSp = Boolean(assessment?.needs_sprint_quota)
  const days = H.formatDaysPerWeek(work.allocation_percent)
  const effort =
    work.allocation_percent === 10
      ? t("collab.planCanvas.halfDayPerWeek")
      : t("collab.planCanvas.daysPerWeek", { days })
  const badgCls = (sp: boolean, ov: boolean) =>
    ov
      ? "border-red-200 bg-red-100/80 text-red-900"
      : sp
        ? "border-amber-200 bg-amber-100/80 text-amber-900"
        : "border-border bg-muted text-muted-foreground"
  const visibleExec = commitments.filter(
    (c) => !c.person_redacted && c.role_in_work !== "mentor",
  )
  const redactedCmts = commitments.filter((c) => c.person_redacted)
  const visibleMentors = commitments.filter(
    (c) => !c.person_redacted && c.role_in_work === "mentor",
  )
  const hasExec = editable
    ? Boolean(assignees.length || visibleExec.length)
    : visibleExec.length > 0 || work.has_execution_commitment === true
  const chips = editable
    ? assignees.map((a, i) => ({
        k: a.employee_id ?? `${work.id}-a-${i}`,
        red: a.redacted,
        nm: a.display_name,
        d: undefined as string | undefined,
      }))
    : [...visibleExec, ...redactedCmts].map((c, i) => ({
        k: c.id ?? `${work.id}-${i}`,
        red: c.person_redacted,
        nm: c.employee_name || t("collab.planCanvas.workUnassigned"),
        d: c.person_redacted
          ? undefined
          : H.formatDaysPerWeek(c.allocation_percent),
      }))
  const mentorChips = editable
    ? []
    : visibleMentors.map((c, i) => ({
        k: c.id ?? `${work.id}-m-${i}`,
        red: false,
        nm: c.employee_name,
        d: H.formatDaysPerWeek(c.allocation_percent),
      }))
  const chipBg =
    editable && (isOver || isSp)
      ? "border-amber-400 bg-amber-50/80"
      : "border-border"
  return {
    alert: editable && (isOver || !hasExec),
    body: (
      <>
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
          {!editable && (
            <span
              className={cn(
                BDG,
                "shrink-0 border-border bg-secondary px-2 text-[11px]",
              )}
            >
              {collabLabel(work.status)}
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {!hasExec && (
            <span
              className={cn(
                "inline-flex items-center gap-1 rounded-full border border-dashed px-2 py-0.5 text-[11px]",
                editable
                  ? "border-red-300 text-red-700"
                  : "border-border text-muted-foreground",
              )}
            >
              {t(
                editable
                  ? "collab.planCanvas.workMissingPerson"
                  : "collab.planCanvas.workUnassigned",
              )}
            </span>
          )}
          {chips.map((it) => (
            <span
              key={it.k}
              className={cn(
                "inline-flex items-center gap-1 rounded-full border bg-background py-0.5 text-[11px]",
                it.red ? "border-border px-2" : "pr-2 pl-0.5",
                chipBg,
              )}
            >
              {!it.red && editable && (
                <span className="flex size-4 items-center justify-center rounded-full bg-indigo-100 text-[10px] font-medium text-indigo-800">
                  {(it.nm ?? "?").slice(0, 1)}
                </span>
              )}
              <span>{it.red ? t("collab.redactedPerson") : it.nm}</span>
              {it.d && (
                <span className="text-muted-foreground">
                  {t("collab.planCanvas.daysPerWeek", { days: it.d })}
                </span>
              )}
            </span>
          ))}
          {editable && days && hasExec && (
            <span className="text-[11px] text-muted-foreground">{effort}</span>
          )}
          {mentorChips.map((m) => (
            <span
              key={m.k}
              className="inline-flex items-center gap-1 rounded-full border border-indigo-200 bg-indigo-50/60 px-2 py-0.5 text-[11px] text-indigo-800 dark:border-indigo-500/30 dark:bg-indigo-500/10 dark:text-indigo-200"
            >
              <GraduationCap
                aria-hidden="true"
                className="size-3 text-indigo-600"
              />
              <span>
                {m.red
                  ? t("collab.redactedPerson")
                  : t("collab.planCanvas.mentorLabel", {
                      name: m.nm || t("collab.planCanvas.workUnassigned"),
                    })}
              </span>
              {m.d && (
                <span className="text-muted-foreground">
                  {t("collab.planCanvas.daysPerWeek", { days: m.d })}
                </span>
              )}
            </span>
          ))}
        </div>
        {editable && (
          <div className="flex flex-wrap items-center gap-1">
            {assessment?.availability_unknown && (
              <span
                data-testid={`plan-work-unknown-badge-${work.id}`}
                className={cn(BDG, badgCls(false, false))}
              >
                {t("collab.planCanvas.availabilityUnknown")}
              </span>
            )}
            {isSp && !isOver && (
              <span className={cn(BDG, badgCls(true, false))}>
                {t("collab.planCanvas.sprintQuotaBadge")}
              </span>
            )}
            {isOver && (
              <span
                data-testid={`plan-work-overload-badge-${work.id}`}
                className={cn(BDG, badgCls(false, true))}
              >
                <TriangleAlert aria-hidden="true" className="mr-0.5 size-2.5" />
                {(() => {
                  const mainPct = assessment?.projected_load_percent ?? null
                  const rawPeak = assessment?.participant_peak_load_percent
                  const peakPct =
                    rawPeak === null
                      ? null
                      : (rawPeak ??
                        (mainPct != null && mainPct > 100 ? mainPct : null))
                  if (peakPct == null) {
                    return t("collab.planCanvas.overloadRedactedAlert")
                  }
                  if (mainPct == null || peakPct > mainPct) {
                    const spec = work.draft_spec as
                      | Record<string, unknown>
                      | null
                      | undefined
                    const cid =
                      typeof spec?.candidate_id === "string" &&
                      spec.candidate_id.length > 0
                        ? spec.candidate_id
                        : null
                    const mid =
                      typeof spec?.mentor_employee_id === "string" &&
                      spec.mentor_employee_id.length > 0
                        ? spec.mentor_employee_id
                        : null
                    const days = spec?.mentor_days_per_week
                    const topMentorActive =
                      spec?.mentor_checked === true &&
                      mid !== null &&
                      mid !== cid &&
                      (typeof days !== "number" ||
                        (Number.isFinite(days) && days > 0))
                    let hasMentorAssignment = false
                    let hasNonMentorParticipant = false
                    if (Array.isArray(spec?.assignments)) {
                      for (const it of spec.assignments) {
                        if (!it || typeof it !== "object") continue
                        const rec = it as Record<string, unknown>
                        const eid =
                          typeof rec.employee_id === "string" &&
                          rec.employee_id.length > 0
                            ? rec.employee_id
                            : null
                        if (!eid) continue
                        const role =
                          typeof rec.role_in_work === "string" &&
                          rec.role_in_work.length > 0
                            ? rec.role_in_work
                            : "execution"
                        if (eid !== cid && role === "mentor") {
                          hasMentorAssignment = true
                        } else if (!(eid === cid && role === "execution")) {
                          hasNonMentorParticipant = true
                        }
                      }
                    }
                    return t(
                      (topMentorActive || hasMentorAssignment) &&
                        !hasNonMentorParticipant
                        ? "collab.planCanvas.mentorOverloadCardAlert"
                        : "collab.planCanvas.participantOverloadCardAlert",
                      { pct: peakPct },
                    )
                  }
                  return t("collab.planCanvas.overloadCardAlert", {
                    pct: peakPct,
                  })
                })()}
              </span>
            )}
          </div>
        )}
      </>
    ),
  }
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
  goalStatus?: string
  selectedWorkId: string | null
  aiHighlightedIds?: ReadonlySet<string>
  onSaveStage: (
    s: StageUpsertInput & { rawId?: string | null },
    extendProjectDates?: boolean,
  ) => void
  onAddWork: (stage: GoalStageOut, title: string) => void
  onSelectWork: (workId: string) => void
  onDropPerson: (w: GoalWorkOut, pid: string, pnm: string) => void
  onToggleMentor: (work: GoalWorkOut, checked: boolean) => void
  onOpenFeedback?: (work: GoalWorkOut, cmts: GoalCommitmentOut[]) => void
}) {
  const {
    stage,
    stageIndex,
    works,
    editable,
    goalStatus,
    projectStart,
    projectEnd,
  } = props
  const isLifecycle =
    !editable && (goalStatus === "active" || goalStatus === "completed")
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
  const [dragId, setDragId] = useState<string | null>(null)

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

  const handleDrop = (w: GoalWorkOut, e: React.DragEvent) => {
    e.preventDefault()
    setDragId(null)
    try {
      const raw =
        e.dataTransfer.getData("application/x-orgpace-person") ||
        e.dataTransfer.getData("text/plain")
      const p = JSON.parse(raw || "{}") as {
        employee_id?: string
        display_name?: string
      }
      if (p.employee_id && p.display_name)
        props.onDropPerson(w, p.employee_id, p.display_name)
    } catch {
      /* ignore */
    }
  }

  const trig = (
    tid: string,
    cls: string,
    onOpen: () => void,
    body: React.ReactNode,
  ) => (
    <button
      type="button"
      disabled={!editable}
      data-testid={tid}
      className={cls}
      onClick={() => editable && onOpen()}
    >
      {body}
    </button>
  )

  return (
    <section
      data-testid={`plan-canvas-stage-${sk}`}
      className={cn(
        "flex min-w-0 flex-col gap-2 rounded-lg border border-surface-border bg-muted/30 p-3",
        isLifecycle && stage.status === "completed" && "opacity-75",
        isLifecycle &&
          stage.status === "in_progress" &&
          "border-blue-400 bg-blue-50/40",
        outOfBounds && "border-amber-400 bg-amber-50/40",
      )}
    >
      <div className="space-y-1">
        <div className="flex flex-wrap items-center justify-between gap-1">
          {mode === "title" && editable
            ? txtIn(textVal, `plan-stage-title-input-${sk}`, setTextVal, () => {
                setMode(null)
                submitStage({ title: textVal })
              })
            : trig(
                `plan-stage-title-btn-${sk}`,
                cn(
                  "text-left text-sm font-semibold",
                  editable && "hover:text-blue-700",
                ),
                () => {
                  setTextVal(stage.title)
                  setMode("title")
                },
                `${stageIndex + 1} ${stage.title}`,
              )}
          {isLifecycle && (
            <span
              data-testid={`plan-stage-status-${sk}`}
              className={cn(
                BDG,
                stage.status === "completed"
                  ? "border-emerald-200 bg-emerald-100/80 text-emerald-900"
                  : stage.status === "in_progress"
                    ? "border-blue-200 bg-blue-100/80 text-blue-900"
                    : "border-border bg-muted text-muted-foreground",
              )}
            >
              {stage.status === "completed"
                ? "✓"
                : stage.status === "in_progress"
                  ? t("collab.planCanvas.stageInProgress")
                  : t("collab.planCanvas.stageNotStarted")}
            </span>
          )}
          {stage.is_implicit && (
            <span className="rounded-full border px-2 py-0.5 text-[11px]">
              {t("collab.planCanvas.singleStageBadge")}
            </span>
          )}
        </div>
        {mode === "dates" && editable ? (
          <div className="flex flex-wrap items-center gap-1">
            {[
              { k: "start", v: startVal, s: setStartVal },
              { k: "end", v: endVal, s: setEndVal },
            ].map((d) => (
              <input
                key={d.k}
                type="date"
                value={d.v}
                data-testid={`plan-stage-${d.k}-input-${sk}`}
                className="h-7 w-32 rounded border bg-background px-1 text-[11px]"
                onChange={(e) => d.s(e.target.value)}
              />
            ))}
            <button
              type="button"
              data-testid={`plan-stage-dates-save-${sk}`}
              onClick={saveDates}
              className={S_BTN}
            >
              <Check aria-hidden="true" className="size-3" />
            </button>
          </div>
        ) : (
          trig(
            `plan-stage-dates-btn-${sk}`,
            cn(
              "text-left text-[11px] text-muted-foreground",
              editable && "hover:underline",
            ),
            () => {
              setStartVal(effStart)
              setEndVal(effEnd)
              setMode("dates")
            },
            H.formatPlanDateRange(effStart, effEnd),
          )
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
        {mode === "goal" && editable
          ? txtIn(
              textVal,
              `plan-stage-goal-input-${sk}`,
              setTextVal,
              () => {
                setMode(null)
                submitStage({ stage_goal: textVal })
              },
              t("collab.planCanvas.stageGoalPlaceholder"),
            )
          : (stage.stage_goal || editable) &&
            trig(
              `plan-stage-goal-btn-${sk}`,
              cn(
                "flex w-full items-start gap-1 rounded border border-surface-border bg-surface px-2 py-1 text-left text-xs",
                !stage.stage_goal && "text-muted-foreground",
                editable && "hover:border-blue-300",
              ),
              () => {
                setTextVal(stage.stage_goal ?? "")
                setMode("goal")
              },
              <>
                <Target
                  aria-hidden="true"
                  className="mt-0.5 size-3 shrink-0 text-blue-600"
                />
                <span>
                  {stage.stage_goal ||
                    t("collab.planCanvas.stageGoalPlaceholder")}
                </span>
              </>,
            )}
      </div>
      <div className="space-y-2">
        {!works.length ? (
          <p className="py-2 text-center text-xs text-muted-foreground">
            {t("collab.planCanvas.stageEmptyWorks")}
          </p>
        ) : (
          works.map((w) => {
            const cmts = props.commitmentsByWorkId.get(w.id) ?? []
            const aiHl = Boolean(props.aiHighlightedIds?.has(w.id))
            if (isLifecycle && w.display_status != null) {
              return (
                <ActiveWorkCard
                  key={w.id}
                  work={w}
                  commitments={cmts}
                  aiHighlighted={aiHl}
                  onOpenFeedback={props.onOpenFeedback}
                />
              )
            }
            const asmt = props.assessments[w.id]
            const { alert, body } = renderWorkBody(
              w,
              cmts,
              asmt,
              editable,
              t,
              aiHl,
            )
            const sp = (w.draft_spec ?? {}) as Record<string, unknown>
            const mId =
              typeof sp.mentor_employee_id === "string"
                ? sp.mentor_employee_id
                : null
            const mName =
              (typeof sp.mentor_name === "string" ? sp.mentor_name : null) ??
              asmt?.default_mentor?.mentor_name ??
              null
            const mOn = Boolean(mId) && sp.mentor_checked !== false
            const sel = props.selectedWorkId === w.id
            const dragProps = editable
              ? {
                  onDragOver: (e: React.DragEvent) => {
                    e.preventDefault()
                    setDragId(w.id)
                  },
                  onDragLeave: () =>
                    setDragId((cur) => (cur === w.id ? null : cur)),
                  onDrop: (e: React.DragEvent) => handleDrop(w, e),
                }
              : {}
            const cls = cn(
              "space-y-1.5 rounded-md border border-surface-border bg-surface p-2.5 text-xs",
              editable && "hover:border-blue-400",
              alert && "border-l-4 border-l-red-500",
              sel && "ring-2 ring-blue-600",
              aiHl && "outline-2 outline-dashed outline-emerald-600",
              dragId === w.id && "bg-blue-50/80 ring-2 ring-blue-400",
            )
            return (
              <section
                key={w.id}
                aria-label={w.title}
                data-testid={`plan-canvas-work-${w.id}`}
                {...dragProps}
                className={cls}
              >
                {editable ? (
                  <button
                    type="button"
                    data-testid={`plan-work-select-${w.id}`}
                    aria-pressed={sel}
                    onClick={() => props.onSelectWork(w.id)}
                    className="w-full space-y-1.5 text-left"
                  >
                    {body}
                  </button>
                ) : (
                  body
                )}
                {editable && Boolean(mId || asmt?.default_mentor) && mName && (
                  <label className="flex cursor-pointer items-center gap-1 text-[11px] text-muted-foreground">
                    <input
                      type="checkbox"
                      data-testid={`plan-work-mentor-toggle-${w.id}`}
                      checked={mOn}
                      onChange={(e) =>
                        props.onToggleMentor(w, e.target.checked)
                      }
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
          })
        )}
      </div>
      {editable &&
        (adding ? (
          <div className="flex items-center gap-1 pt-1">
            <input
              value={newWork}
              data-testid={`plan-stage-new-work-input-${sk}`}
              className={S_IN}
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
              className={S_BTN}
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
