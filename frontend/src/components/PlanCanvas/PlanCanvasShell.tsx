import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { AxiosError } from "axios"
import {
  ArrowLeft,
  CalendarRange,
  Check,
  Plus,
  Sparkles,
  TriangleAlert,
  Undo2,
  X,
} from "lucide-react"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  type AvailablePersonOut,
  CollabService,
  type GoalCommitmentOut,
  type GoalPatchInput,
  type GoalStageOut,
  type GoalSummary,
  type GoalWorkOut,
  type StageUpsertInput,
  type WorkCandidateOut,
} from "@/client"
import {
  collabErrorMessage,
  collabKeys,
} from "@/components/Collab/collabShared"
import {
  buildHref,
  type CommandCenterDestination,
} from "@/components/CommandCenter/contextRouting"
import { WorkspacePage } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { CandidateSwapDrawer } from "./CandidateSwapDrawer"
import { PlanSideChat } from "./PlanSideChat"
import { PlanTimelineView } from "./PlanTimelineView"
import { PublishPlanModal } from "./PublishPlanModal"
import * as H from "./planCanvasHelpers"
import { StageColumn } from "./StageColumn"
import { WorkFeedbackModal } from "./WorkFeedbackModal"

const S = {
  box: "space-y-2 rounded-lg border border-surface-border bg-surface p-4",
  row: "flex flex-wrap items-center gap-2",
  btn: "rounded border px-2 py-1 text-xs hover:bg-muted",
  inSm: "h-7 w-32 rounded border px-1 text-xs",
  pool: "space-y-1.5 rounded-lg border border-surface-border bg-surface p-3",
  chip: "inline-flex cursor-grab items-center gap-1.5 rounded-full border border-border bg-background py-1 pr-2.5 pl-1 text-xs hover:border-blue-400 active:cursor-grabbing",
  av: "flex size-4 items-center justify-center rounded-full bg-indigo-100 text-[10px] font-medium text-indigo-800",
  hint: "flex items-center gap-1.5 rounded-lg border border-violet-200 bg-violet-50/70 px-3 py-2 text-xs text-violet-900",
  emp: "space-y-3 rounded-lg border border-dashed border-surface-border bg-surface p-6 text-center text-xs text-muted-foreground",
  addS: "flex shrink-0 items-center justify-center rounded-lg border border-dashed border-border px-3 py-4 text-xs text-muted-foreground hover:border-blue-400 hover:text-foreground lg:w-14 lg:flex-col",
}
const TONE_CLS: Record<H.PlanStatusBadge["tone"], string> = {
  neutral: "border-border bg-muted text-muted-foreground",
  amber: "border-amber-200 bg-amber-100/80 text-amber-900",
  green: "border-emerald-200 bg-emerald-100/80 text-emerald-900",
  red: "border-red-200 bg-red-100/80 text-red-900",
}

export function PlanStatusBadgeView({ goal }: { goal: GoalSummary }) {
  const { t } = useTranslation()
  const b = H.deriveGoalStatusBadge(goal)
  const label = b.count != null ? t(b.key, { count: b.count }) : t(b.key)
  return (
    <Badge
      variant="outline"
      className={TONE_CLS[b.tone]}
      data-testid={`plan-status-badge-${goal.id}`}
    >
      {label}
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
  const qc = useQueryClient()
  const [selectedWorkId, setSelectedWorkId] = useState<string | null>(null)
  const [undoStack, setUndoStack] = useState<H.UndoEntry[]>([])
  const [aiHighlightedIds, setAiHighlightedIds] = useState<Set<string>>(
    () => new Set(),
  )
  const [pendingNewStage, setPendingNewStage] = useState<{
    start: string
    end: string
    baseRevision: number
    body: GoalPatchInput
  } | null>(null)
  const [editMode, setEditMode] = useState<"title" | "dates" | null>(null)
  const [titleVal, setTitleVal] = useState("")
  const [startVal, setStartVal] = useState("")
  const [endVal, setEndVal] = useState("")
  const [publishOpen, setPublishOpen] = useState(false)
  const [viewMode, setViewMode] = useState<"board" | "timeline">("board")
  const [feedbackTarget, setFeedbackTarget] = useState<{
    work: GoalWorkOut
    commitments: GoalCommitmentOut[]
  } | null>(null)

  const detailQ = useQuery({
    queryKey: [...collabKeys.goal(orgId, goalId), "plan-scope"] as const,
    enabled: Boolean(goalId),
    queryFn: () =>
      CollabService.getCollabGoalDetail({
        path: { org_id: orgId, goal_id: goalId },
        query: { plan_scope: true },
      }).then((r) => r.data),
  })
  const detail = detailQ.data
  const editable = Boolean(
    detail &&
      detail.status === "draft" &&
      detail.can_manage &&
      (detail.pending_approval_count ?? 0) === 0,
  )
  const availQ = useQuery({
    queryKey: [
      ...collabKeys.goal(orgId, goalId),
      "available-people",
      detail?.revision ?? null,
    ] as const,
    enabled: editable,
    // Subscribe to fetchStatus changes during render so handleCheckAndSend never closes over a stale isFetching snapshot after structuralSharing keeps data unchanged.
    notifyOnChangeProps: ["data", "isPending", "isFetching", "isError"],
    queryFn: () =>
      CollabService.listAvailablePeople({
        path: { org_id: orgId, goal_id: goalId },
      }).then((r) => r.data),
  })
  const {
    data: availData,
    isPending: availPending,
    isFetching: availFetching,
    isError: availError,
  } = availQ
  const patchMut = useMutation({
    mutationFn: ({
      body,
    }: {
      body: GoalPatchInput
      undoEntry?: H.UndoEntry
      isUndo?: boolean
    }) =>
      CollabService.updateCollabGoal({
        path: { org_id: orgId, goal_id: goalId },
        body,
      }).then((r) => r.data),
    onSuccess: async (updated, v) => {
      setPendingNewStage(null)
      if (v.isUndo) {
        setAiHighlightedIds(new Set())
        setUndoStack((s) => {
          const popped = s[s.length - 1]
          const next = s.slice(0, -1)
          const top = next[next.length - 1]
          if (top && popped && top.afterRevision === popped.prev.revision) {
            next[next.length - 1] = {
              ...top,
              afterRevision: updated.revision,
            }
          }
          return next
        })
      } else if (v.undoEntry) {
        const gk = new Set(v.undoEntry.goalKeys)
        if (updated.target_start !== v.undoEntry.prev.target_start)
          gk.add("target_start")
        if (updated.target_end !== v.undoEntry.prev.target_end)
          gk.add("target_end")
        const entry: H.UndoEntry = {
          ...v.undoEntry,
          afterRevision: updated.revision,
          goalKeys: Array.from(gk),
        }
        setUndoStack((s) => [...s.slice(-19), entry])
      }
      await Promise.all([
        qc.invalidateQueries({ queryKey: collabKeys.goal(orgId, goalId) }),
        qc.invalidateQueries({ queryKey: collabKeys.goals(orgId) }),
      ])
    },
    onError: (e) =>
      toast.error(collabErrorMessage(e, t) ?? t("common.errors.fallback")),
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
  if (detailQ.isError || !detail) {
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

  const isLifecycle =
    detail.status === "active" || detail.status === "completed"
  const { stages, commitmentsByWorkId } = H.resolveCanvasStages(detail)
  const assessments = availQ.data?.work_assessments ?? {}
  const selectedPair = selectedWorkId
    ? stages
        .flatMap((s) => s.works.map((w) => ({ stage: s.stage, work: w })))
        .find((x) => x.work.id === selectedWorkId)
    : undefined

  const mutateWithUndo = (body: GoalPatchInput) => {
    if (editable && !patchMut.isPending)
      patchMut.mutate({
        body: { expected_revision: detail.revision, ...body },
        undoEntry: H.buildUndoEntry(detail, body),
      })
  }

  const materialize = (st: GoalStageOut, sid: string) => ({
    upsert_stages: st.id
      ? []
      : [
          {
            id: sid,
            title: st.title,
            stage_goal: st.stage_goal ?? "",
            window_start: st.window_start,
            window_end: st.window_end,
            sort_order: 0,
          },
        ],
    reparent: st.id
      ? []
      : (detail.works ?? [])
          .filter((w) => !w.is_stage && !w.parent_work_id)
          .map((w) => H.toWorkUpsert(w, { parent_work_id: sid })),
  })

  const patchWork = (
    w: GoalWorkOut,
    over: Parameters<typeof H.toWorkUpsert>[1],
  ) => mutateWithUndo({ upsert_works: [H.toWorkUpsert(w, over)] })

  const handleSaveStage = (
    stIn: StageUpsertInput & { rawId?: string | null },
    extend = false,
  ) => {
    const sid = stIn.rawId || H.newLocalNodeId()
    const old = stIn.rawId ? stages.find((s) => s.stage.id === sid) : undefined
    const mv =
      old &&
      (old.stage.window_start !== stIn.window_start ||
        old.stage.window_end !== stIn.window_end)
    mutateWithUndo({
      extend_project_dates: extend,
      upsert_stages: [
        {
          id: sid,
          title: stIn.title,
          stage_goal: stIn.stage_goal ?? "",
          window_start: stIn.window_start,
          window_end: stIn.window_end,
          sort_order: stIn.sort_order ?? 0,
        },
      ],
      upsert_works: !stIn.rawId
        ? materialize(stIn as GoalStageOut, sid).reparent
        : mv
          ? old.works
              .filter((w) => H.workFollowsStage(w, old.stage))
              .map((w) =>
                H.toWorkUpsert(w, {
                  window_start: stIn.window_start,
                  window_end: stIn.window_end,
                  draft_spec: H.buildScheduleDraftSpec(w.draft_spec, true, {
                    windowStart: stIn.window_start,
                    windowEnd: stIn.window_end,
                  }),
                }),
              )
          : [],
    })
  }

  const handleDropPerson = (w: GoalWorkOut, pid: string, pnm: string) =>
    patchWork(w, {
      allocation_percent: w.allocation_percent ?? 20,
      draft_spec: H.buildAssigneeDraftSpec(w.draft_spec, {
        employee_id: pid,
        display_name: pnm,
      }),
    })

  const handleSelectCandidate = (
    w: GoalWorkOut,
    c: WorkCandidateOut,
    o: {
      allocationPercent: number
      windowStart: string
      windowEnd: string
      sprintConfirmed: boolean
      followStage: boolean
    },
  ) =>
    patchWork(w, {
      allocation_percent: o.allocationPercent,
      window_start: o.windowStart,
      window_end: o.windowEnd,
      draft_spec: H.buildAssigneeDraftSpec(w.draft_spec, {
        employee_id: c.employee_id,
        display_name: c.display_name,
        default_mentor: c.default_mentor,
        sprint_quota_confirmed: o.sprintConfirmed,
        follow_stage: o.followStage,
      }),
    })

  const handleQuickAssignPool = (p: AvailablePersonOut) => {
    const target =
      selectedPair?.work ??
      stages
        .flatMap((s) => s.works)
        .find((w) => !H.resolveDraftAssignees(w).length)
    if (!target) {
      toast.info(t("collab.planCanvas.availablePoolAssignHint"))
      return
    }
    setSelectedWorkId(target.id)
    handleDropPerson(target, p.employee_id, p.display_name)
  }

  const handleCheckAndSend = () => {
    if (availPending || availFetching || availError || !availData) {
      return void toast.error(t("collab.planCanvas.checkMissingAssessmentsMsg"))
    }
    setPublishOpen(true)
  }

  const addStage = () => {
    const { window_start, window_end } = H.nextStageDefaultDates(
      stages,
      detail.target_start,
      detail.target_end,
    )
    const imp = stages[0] && !stages[0].stage.id ? stages[0] : null
    const impId = imp ? H.newLocalNodeId() : null
    const impUpserts: StageUpsertInput[] =
      imp && impId
        ? [
            {
              id: impId,
              title: imp.stage.title,
              stage_goal: imp.stage.stage_goal ?? "",
              window_start: imp.stage.window_start,
              window_end: imp.stage.window_end,
              sort_order: 0,
            },
          ]
        : []
    const reparent =
      imp && impId
        ? imp.works
            .filter((w) => !w.parent_work_id)
            .map((w) => H.toWorkUpsert(w, { parent_work_id: impId }))
        : []
    const body: GoalPatchInput = {
      extend_project_dates: false,
      upsert_stages: [
        ...impUpserts,
        {
          id: H.newLocalNodeId(),
          title: `${t("collab.planCanvas.newStageDefaultTitle")} ${stages.length + 1}`,
          stage_goal: "",
          window_start,
          window_end,
          sort_order: stages.length,
        },
      ],
      ...(reparent.length ? { upsert_works: reparent } : {}),
    }
    if (window_start < detail.target_start || window_end > detail.target_end) {
      setPendingNewStage({
        start: window_start,
        end: window_end,
        baseRevision: detail.revision,
        body,
      })
      return
    }
    setPendingNewStage(null)
    mutateWithUndo(body)
  }

  const saveTitle = () => {
    if (!titleVal.trim()) return
    setEditMode(null)
    mutateWithUndo({ title: titleVal.trim() })
  }

  const addWorkOnStage = (st: GoalStageOut, ttl: string) => {
    const sid = st.id ?? H.newLocalNodeId()
    const m = materialize(st, sid)
    mutateWithUndo({
      upsert_stages: m.upsert_stages,
      upsert_works: [
        ...m.reparent,
        {
          id: H.newLocalNodeId(),
          parent_work_id: sid,
          title: ttl,
          deliverable: "",
          window_start: st.window_start,
          window_end: st.window_end,
          sort_order: (detail.works ?? []).length,
          allocation_percent: 20,
        },
      ],
    })
  }

  const toggleMentor = (w: GoalWorkOut, chk: boolean) =>
    patchWork(w, {
      draft_spec: H.buildMentorToggleDraftSpec(
        w.draft_spec,
        chk,
        assessments[w.id]?.default_mentor,
      ),
    })

  const pool = availQ.data?.people ?? []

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
      <header className={S.box}>
        <div className={S.row}>
          {editMode === "title" && editable ? (
            <div className="flex items-center gap-1">
              <input
                value={titleVal}
                data-testid="plan-title-input"
                className="h-8 w-56 rounded border px-2 text-sm font-semibold"
                onChange={(e) => setTitleVal(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && saveTitle()}
              />
              <button type="button" onClick={saveTitle} className={S.btn}>
                <Check aria-hidden="true" className="size-3.5" />
              </button>
            </div>
          ) : (
            <h1 className="text-lg font-semibold">
              {editable ? (
                <button
                  type="button"
                  data-testid="plan-title-edit-btn"
                  className="hover:text-blue-700"
                  onClick={() => {
                    setTitleVal(detail.title)
                    setEditMode("title")
                  }}
                >
                  {detail.title}
                </button>
              ) : (
                detail.title
              )}
            </h1>
          )}
          <PlanStatusBadgeView goal={detail} />
          {editMode === "dates" && editable ? (
            <div className="flex items-center gap-1">
              {[
                { k: "start", v: startVal, s: setStartVal },
                { k: "end", v: endVal, s: setEndVal },
              ].map((d) => (
                <input
                  key={d.k}
                  type="date"
                  value={d.v}
                  data-testid={`plan-project-${d.k}-input`}
                  className={S.inSm}
                  onChange={(e) => d.s(e.target.value)}
                />
              ))}
              <button
                type="button"
                data-testid="plan-project-dates-save"
                className={S.btn}
                onClick={() => {
                  if (startVal && endVal && endVal >= startVal) {
                    setEditMode(null)
                    mutateWithUndo({
                      target_start: startVal,
                      target_end: endVal,
                    })
                  }
                }}
              >
                <Check aria-hidden="true" className="size-3" />
              </button>
            </div>
          ) : (
            <span className="text-xs text-muted-foreground">
              <button
                type="button"
                disabled={!editable}
                data-testid="plan-project-dates-btn"
                className={editable ? "hover:underline" : undefined}
                onClick={() => {
                  if (editable) {
                    setStartVal(detail.target_start)
                    setEndVal(detail.target_end)
                    setEditMode("dates")
                  }
                }}
              >
                {H.formatPlanDateRange(detail.target_start, detail.target_end)}
              </button>
              {" · "}
              {detail.owner_name || t("collab.planCanvas.ownerUnassigned")}
            </span>
          )}
          {isLifecycle && detail.expected_end_date && (
            <span
              data-testid="plan-expected-finish"
              className="text-xs text-muted-foreground"
            >
              {t("collab.planCanvas.expectedFinish", {
                date: detail.expected_end_date.slice(5),
              })}
              {(detail.delay_days ?? 0) > 0 && (
                <span className="ml-1 font-medium text-red-700">
                  ·{" "}
                  {t("collab.planCanvas.delayDaysBadge", {
                    days: detail.delay_days,
                  })}
                </span>
              )}
            </span>
          )}
          {isLifecycle && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              data-testid="plan-view-toggle-btn"
              className="ml-auto h-7 text-xs"
              onClick={() =>
                setViewMode((v) => (v === "board" ? "timeline" : "board"))
              }
            >
              {t(
                viewMode === "board"
                  ? "collab.planCanvas.timelineViewBtn"
                  : "collab.planCanvas.boardViewBtn",
              )}
            </Button>
          )}
          {editable && (
            <div className="ml-auto flex items-center gap-1.5">
              <button
                type="button"
                disabled={!undoStack.length || patchMut.isPending}
                data-testid="plan-undo-btn"
                className={`${S.btn} inline-flex items-center disabled:opacity-50`}
                onClick={() => {
                  const p = undoStack[undoStack.length - 1]
                  if (!p || patchMut.isPending) return
                  const body = H.buildGoalUndoPatch(detail, p)
                  if (!body) {
                    setUndoStack((s) => s.slice(0, -1))
                    toast.info(t("collab.planCanvas.undoBlockedMsg"))
                    return
                  }
                  patchMut.mutate({ body, isUndo: true })
                }}
              >
                <Undo2 aria-hidden="true" className="mr-1 size-3.5" />
                {t("collab.planCanvas.undoBtn")}
              </button>
              <button
                type="button"
                data-testid="plan-check-send-btn"
                onClick={handleCheckAndSend}
                className="rounded bg-primary px-2.5 py-1 text-xs text-primary-foreground"
              >
                {t("collab.planCanvas.checkAndSendBtn")}
              </button>
            </div>
          )}
        </div>
        {detail.description && (
          <p className="text-xs text-muted-foreground">{detail.description}</p>
        )}
        {isLifecycle && stages.length > 0 && (
          <div
            data-testid="plan-mini-stage-progress"
            className="flex h-2 gap-1 overflow-hidden pt-0.5"
          >
            {stages.map(({ stage }, idx) => {
              const days = Math.max(
                1,
                Math.round(
                  (new Date(`${stage.window_end}T00:00:00Z`).getTime() -
                    new Date(`${stage.window_start}T00:00:00Z`).getTime()) /
                    86_400_000,
                ) + 1,
              )
              const segCls =
                stage.status === "completed"
                  ? "bg-slate-400"
                  : stage.status === "in_progress"
                    ? "bg-blue-600"
                    : "bg-indigo-200"
              return (
                <span
                  key={stage.id ?? `mini-${idx}`}
                  title={`${idx + 1} ${stage.title}`}
                  style={{ flexGrow: days }}
                  className={`block h-full rounded-sm ${segCls}`}
                />
              )
            })}
          </div>
        )}
      </header>
      {editable && (
        <div className={S.hint}>
          <Sparkles aria-hidden="true" className="size-3.5 shrink-0" />
          <span>{t("collab.planCanvas.canvasHint")}</span>
        </div>
      )}
      <div className="flex flex-col gap-3 lg:flex-row lg:items-start">
        <div className="min-w-0 flex-1 space-y-3">
          {editable &&
            pendingNewStage &&
            pendingNewStage.baseRevision === detail.revision && (
              <div
                data-testid="plan-add-stage-oob-alert"
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900"
              >
                <span className="inline-flex items-center gap-1.5">
                  <TriangleAlert
                    aria-hidden="true"
                    className="size-3.5 shrink-0"
                  />
                  {t("collab.planCanvas.stageOutOfBounds", {
                    start: detail.target_start.slice(5),
                    end: detail.target_end.slice(5),
                  })}
                  {` (${H.formatPlanDateRange(pendingNewStage.start, pendingNewStage.end)})`}
                </span>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    data-testid="plan-add-stage-extend-project-btn"
                    onClick={() => {
                      if (pendingNewStage.baseRevision !== detail.revision) {
                        setPendingNewStage(null)
                        return
                      }
                      const b: GoalPatchInput = {
                        ...pendingNewStage.body,
                        expected_revision: pendingNewStage.baseRevision,
                        extend_project_dates: true,
                      }
                      setPendingNewStage(null)
                      mutateWithUndo(b)
                    }}
                    className="rounded border border-amber-400 bg-white px-2.5 py-1 text-xs font-medium hover:bg-amber-100/60"
                  >
                    {t("collab.planCanvas.extendProjectBtn")}
                  </button>
                  <button
                    type="button"
                    data-testid="plan-add-stage-cancel-btn"
                    onClick={() => setPendingNewStage(null)}
                    className="rounded p-1 hover:bg-amber-100"
                  >
                    <X aria-hidden="true" className="size-3.5" />
                  </button>
                </div>
              </div>
            )}
          {(() => {
            const addLbl = t("collab.planCanvas.addStageBtn").replace(
              /^＋\s*/,
              "",
            )
            const addBtn = (cls: string, ic: string) =>
              editable && (
                <button
                  type="button"
                  data-testid="plan-add-stage-btn"
                  onClick={addStage}
                  className={cls}
                >
                  <Plus aria-hidden="true" className={ic} />
                  <span>{addLbl}</span>
                </button>
              )
            return isLifecycle && viewMode === "timeline" ? (
              <PlanTimelineView
                detail={detail}
                stages={stages}
                commitmentsByWorkId={commitmentsByWorkId}
                onOpenFeedback={(work, commitments) =>
                  setFeedbackTarget({ work, commitments })
                }
              />
            ) : stages.length === 0 ? (
              <div data-testid="plan-canvas-empty-stages" className={S.emp}>
                <p>{t("collab.planCanvas.emptyStages")}</p>
                {addBtn(`${S.btn} inline-flex items-center gap-1`, "size-3.5")}
              </div>
            ) : (
              <div className="flex flex-col gap-3 lg:flex-row lg:items-stretch">
                <div
                  data-testid="plan-canvas-board"
                  className="grid flex-1 grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-3"
                >
                  {stages.map(({ stage, works }, idx) => (
                    <StageColumn
                      key={stage.id ?? `implicit-${idx}`}
                      stage={stage}
                      stageIndex={idx}
                      works={works}
                      commitmentsByWorkId={commitmentsByWorkId}
                      assessments={assessments}
                      projectStart={detail.target_start}
                      projectEnd={detail.target_end}
                      editable={editable}
                      goalStatus={detail.status}
                      selectedWorkId={selectedWorkId}
                      aiHighlightedIds={aiHighlightedIds}
                      onSaveStage={handleSaveStage}
                      onSelectWork={setSelectedWorkId}
                      onDropPerson={handleDropPerson}
                      onToggleMentor={toggleMentor}
                      onAddWork={addWorkOnStage}
                      onOpenFeedback={(work, commitments) =>
                        setFeedbackTarget({ work, commitments })
                      }
                    />
                  ))}
                </div>
                {addBtn(S.addS, "size-4")}
              </div>
            )
          })()}
          {editable && (
            <section data-testid="plan-available-pool" className={S.pool}>
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <span className="text-muted-foreground">
                  {t("collab.planCanvas.availablePoolTitle")}
                </span>
                {selectedPair && (
                  <span className="text-[11px] text-blue-700">
                    {t("collab.planCanvas.availablePoolAssignHint")}
                  </span>
                )}
              </div>
              {!pool.length ? (
                <p className="text-xs text-muted-foreground">
                  {t("collab.planCanvas.availablePoolEmpty")}
                </p>
              ) : (
                <div className="flex flex-wrap gap-1.5">
                  {pool.map((p) => {
                    const cap = Math.max(1, p.regular_cap_percent ?? 70)
                    const pct = Math.min(
                      100,
                      Math.max(10, Math.round((p.free_percent / cap) * 100)),
                    )
                    const tip = [
                      t("collab.planCanvas.freeDaysBadge", {
                        days: p.free_days_per_week,
                      }),
                      p.cross_department && p.approver_manager_name
                        ? t("collab.planCanvas.drawerCrossDept", {
                            manager: p.approver_manager_name,
                          })
                        : "",
                    ]
                      .filter(Boolean)
                      .join(" · ")
                    const pay = JSON.stringify({
                      employee_id: p.employee_id,
                      display_name: p.display_name,
                    })
                    return (
                      <button
                        key={p.employee_id}
                        type="button"
                        draggable
                        title={tip}
                        data-testid={`plan-pool-person-${p.employee_id}`}
                        className={S.chip}
                        onClick={() => handleQuickAssignPool(p)}
                        onDragStart={(e) =>
                          e.dataTransfer.setData(
                            "application/x-orgpace-person",
                            pay,
                          )
                        }
                      >
                        <span className={S.av}>
                          {p.display_name.slice(0, 1)}
                        </span>
                        <span>{p.display_name}</span>
                        <span className="h-1.5 w-7 overflow-hidden rounded-full bg-muted">
                          <span
                            className="block h-full bg-emerald-600"
                            style={{ width: `${pct}%` }}
                          />
                        </span>
                      </button>
                    )
                  })}
                </div>
              )}
            </section>
          )}
        </div>
        {editable && selectedPair && (
          <CandidateSwapDrawer
            key={selectedPair.work.id}
            orgId={orgId}
            goalId={goalId}
            work={selectedPair.work}
            stage={selectedPair.stage}
            assessment={assessments[selectedPair.work.id]}
            onClose={() => setSelectedWorkId(null)}
            onSelectCandidate={(c, opts) =>
              handleSelectCandidate(selectedPair.work, c, opts)
            }
            onUpdateWorkSchedule={(o) =>
              patchWork(selectedPair.work, {
                allocation_percent: o.allocationPercent,
                window_start: o.windowStart,
                window_end: o.windowEnd,
                draft_spec: H.buildScheduleDraftSpec(
                  selectedPair.work.draft_spec,
                  o.followStage,
                  {
                    allocationPercent: o.allocationPercent,
                    windowStart: o.windowStart,
                    windowEnd: o.windowEnd,
                  },
                ),
              })
            }
          />
        )}
        {(editable || (detail.status === "active" && detail.can_manage)) && (
          <PlanSideChat
            orgId={orgId}
            goalId={goalId}
            detail={detail}
            alertCount={
              (detail.works ?? []).filter(
                (w) =>
                  !w.is_stage &&
                  (assessments[w.id]?.blocked_over_100 ||
                    !H.resolveDraftAssignees(w, assessments[w.id]).length),
              ).length
            }
            onApplied={(updated, hlIds) => {
              if (editable) {
                setUndoStack((s) => [
                  ...s.slice(-19),
                  H.buildUndoEntryFromDiff(detail, updated),
                ])
              }
              setAiHighlightedIds(new Set(hlIds))
              qc.setQueryData(
                [...collabKeys.goal(orgId, goalId), "plan-scope"],
                updated,
              )
            }}
          />
        )}
        {feedbackTarget && (
          <WorkFeedbackModal
            orgId={orgId}
            goalId={goalId}
            work={feedbackTarget.work}
            commitments={(detail.commitments ?? []).filter(
              (c) =>
                c.work_id === feedbackTarget.work.id &&
                !c.person_redacted &&
                (c.can_complete || c.can_submit_feedback) &&
                Boolean(c.id),
            )}
            open={Boolean(feedbackTarget)}
            onOpenChange={(o) => {
              if (!o) setFeedbackTarget(null)
            }}
          />
        )}
        {editable && detail && publishOpen && (
          <PublishPlanModal
            orgId={orgId}
            goalId={goalId}
            goalTitle={detail.title}
            expectedRevision={detail.revision ?? 1}
            open={publishOpen}
            onOpenChange={setPublishOpen}
            onPublished={(updated) => {
              qc.setQueryData(
                [...collabKeys.goal(orgId, goalId), "plan-scope"],
                updated,
              )
              setSelectedWorkId(null)
            }}
          />
        )}
      </div>
    </WorkspacePage>
  )
}
