import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { AxiosError } from "axios"
import {
  ArrowLeft,
  CalendarRange,
  Check,
  Plus,
  Sparkles,
  Undo2,
} from "lucide-react"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  type AvailablePersonOut,
  CollabService,
  type GoalDetail,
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
} from "@/components/Collab/CollabWorkbench"
import {
  buildHref,
  type CommandCenterDestination,
} from "@/components/CommandCenter/contextRouting"
import { WorkspacePage } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { CandidateSwapDrawer } from "./CandidateSwapDrawer"
import * as H from "./planCanvasHelpers"
import { StageColumn } from "./StageColumn"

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
  const qc = useQueryClient()
  const [selectedWorkId, setSelectedWorkId] = useState<string | null>(null)
  const [undoStack, setUndoStack] = useState<GoalDetail[]>([])
  const [editMode, setEditMode] = useState<"title" | "dates" | null>(null)
  const [titleVal, setTitleVal] = useState("")
  const [startVal, setStartVal] = useState("")
  const [endVal, setEndVal] = useState("")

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
    detail && detail.status === "draft" && detail.can_manage,
  )
  const availQ = useQuery({
    queryKey: [...collabKeys.goal(orgId, goalId), "available-people"] as const,
    enabled: editable,
    queryFn: () =>
      CollabService.listAvailablePeople({
        path: { org_id: orgId, goal_id: goalId },
      }).then((r) => r.data),
  })
  const patchMut = useMutation({
    mutationFn: ({
      body,
    }: {
      body: GoalPatchInput
      prevSnapshot?: GoalDetail
    }) =>
      CollabService.updateCollabGoal({
        path: { org_id: orgId, goal_id: goalId },
        body,
      }).then((r) => r.data),
    onSuccess: async (_u, v) => {
      if (v.prevSnapshot)
        setUndoStack((s) => [...s.slice(-19), v.prevSnapshot!])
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

  const { stages, commitmentsByWorkId } = H.resolveCanvasStages(detail)
  const assessments = availQ.data?.work_assessments ?? {}
  const selectedPair = selectedWorkId
    ? stages
        .flatMap((s) => s.works.map((w) => ({ stage: s.stage, work: w })))
        .find((x) => x.work.id === selectedWorkId)
    : undefined

  const mutateWithUndo = (body: GoalPatchInput) => {
    if (editable && !patchMut.isPending)
      patchMut.mutate({ body, prevSnapshot: detail })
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

  const handleSaveStage = (
    stIn: StageUpsertInput & { rawId?: string | null },
    extend = false,
  ) => {
    const sid = stIn.rawId || H.newLocalNodeId()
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
        : [],
    })
  }

  const handleDropPerson = (w: GoalWorkOut, pid: string, pnm: string) =>
    mutateWithUndo({
      upsert_works: [
        H.toWorkUpsert(w, {
          allocation_percent: w.allocation_percent ?? 20,
          draft_spec: H.buildAssigneeDraftSpec(w.draft_spec, {
            employee_id: pid,
            display_name: pnm,
          }),
        }),
      ],
    })

  const handleSelectCandidate = (
    w: GoalWorkOut,
    c: WorkCandidateOut,
    o: {
      allocationPercent: number
      windowStart: string
      windowEnd: string
      sprintConfirmed: boolean
    },
  ) =>
    mutateWithUndo({
      upsert_works: [
        H.toWorkUpsert(w, {
          allocation_percent: o.allocationPercent,
          window_start: o.windowStart,
          window_end: o.windowEnd,
          draft_spec: H.buildAssigneeDraftSpec(w.draft_spec, {
            employee_id: c.employee_id,
            display_name: c.display_name,
            default_mentor: c.default_mentor,
            sprint_quota_confirmed: o.sprintConfirmed,
          }),
        }),
      ],
    })

  const handleQuickAssignPool = (p: AvailablePersonOut) => {
    const target =
      selectedPair?.work ??
      stages
        .flatMap((s) => s.works)
        .find(
          (w) =>
            !((w.draft_spec ?? {}) as Record<string, unknown>).candidate_id,
        )
    if (!target) {
      toast.info(t("collab.planCanvas.availablePoolAssignHint"))
      return
    }
    setSelectedWorkId(target.id)
    handleDropPerson(target, p.employee_id, p.display_name)
  }

  const handleCheckAndSend = () => {
    const r = H.validateDraftSendReadiness(detail.works ?? [], assessments)
    const blk = r.blockedWorks[0] ?? r.unconfirmedSprintWorks[0]
    if (blk) {
      toast.error(
        t(
          r.blockedWorks.length
            ? "collab.planCanvas.checkBlockedMsg"
            : "collab.planCanvas.checkSprintMsg",
          {
            count: r.blockedWorks.length || r.unconfirmedSprintWorks.length,
          },
        ),
      )
      setSelectedWorkId(blk.id)
      return
    }
    toast.success(
      r.unassignedWorks.length
        ? t("collab.planCanvas.checkReadyWithGapMsg", {
            count: r.unassignedWorks.length,
          })
        : t("collab.planCanvas.checkReadyMsg"),
    )
  }

  const addStage = () =>
    mutateWithUndo({
      upsert_stages: [
        {
          id: H.newLocalNodeId(),
          title: `${t("collab.planCanvas.newStageDefaultTitle")} ${stages.length + 1}`,
          stage_goal: "",
          window_start: detail.target_start,
          window_end: detail.target_end,
          sort_order: stages.length,
        },
      ],
    })

  const saveTitle = () => {
    if (!titleVal.trim()) return
    setEditMode(null)
    mutateWithUndo({ title: titleVal.trim() })
  }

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
      <header className="space-y-2 rounded-lg border border-surface-border bg-surface p-4">
        <div className="flex flex-wrap items-center gap-2">
          {editMode === "title" && editable ? (
            <div className="flex items-center gap-1">
              <Input
                value={titleVal}
                data-testid="plan-title-input"
                className="h-8 w-56 text-sm font-semibold"
                onChange={(e) => setTitleVal(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && saveTitle()}
              />
              <button
                type="button"
                onClick={saveTitle}
                className="rounded p-1 hover:bg-muted"
              >
                <Check aria-hidden="true" className="size-3.5" />
              </button>
            </div>
          ) : (
            <h1 className="text-lg font-semibold">
              {editable ? (
                <button
                  type="button"
                  data-testid="plan-title-edit-btn"
                  onClick={() => {
                    setTitleVal(detail.title)
                    setEditMode("title")
                  }}
                  className="hover:text-blue-700"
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
              <Input
                type="date"
                value={startVal}
                data-testid="plan-project-start-input"
                className="h-7 w-32 text-xs"
                onChange={(e) => setStartVal(e.target.value)}
              />
              <Input
                type="date"
                value={endVal}
                data-testid="plan-project-end-input"
                className="h-7 w-32 text-xs"
                onChange={(e) => setEndVal(e.target.value)}
              />
              <button
                type="button"
                data-testid="plan-project-dates-save"
                onClick={() => {
                  if (!startVal || !endVal || endVal < startVal) return
                  setEditMode(null)
                  mutateWithUndo({ target_start: startVal, target_end: endVal })
                }}
                className="rounded border px-2 py-1 text-xs hover:bg-muted"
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
                onClick={() => {
                  if (!editable) return
                  setStartVal(detail.target_start)
                  setEndVal(detail.target_end)
                  setEditMode("dates")
                }}
                className={editable ? "hover:underline" : undefined}
              >
                {H.formatPlanDateRange(detail.target_start, detail.target_end)}
              </button>
              {" · "}
              {detail.owner_name || t("collab.planCanvas.ownerUnassigned")}
            </span>
          )}
          {editable && (
            <div className="ml-auto flex items-center gap-1.5">
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={!undoStack.length || patchMut.isPending}
                data-testid="plan-undo-btn"
                onClick={() => {
                  const prev = undoStack[undoStack.length - 1]
                  if (!prev || patchMut.isPending) return
                  setUndoStack((s) => s.slice(0, -1))
                  patchMut.mutate({ body: H.buildGoalUndoPatch(detail, prev) })
                }}
              >
                <Undo2 aria-hidden="true" className="mr-1 size-3.5" />
                {t("collab.planCanvas.undoBtn")}
              </Button>
              <Button
                type="button"
                size="sm"
                data-testid="plan-check-send-btn"
                onClick={handleCheckAndSend}
              >
                {t("collab.planCanvas.checkAndSendBtn")}
              </Button>
            </div>
          )}
        </div>
        {detail.description && (
          <p className="text-xs text-muted-foreground">{detail.description}</p>
        )}
      </header>
      {editable && (
        <div className="flex items-center gap-1.5 rounded-lg border border-violet-200 bg-violet-50/70 px-3 py-2 text-xs text-violet-900">
          <Sparkles aria-hidden="true" className="size-3.5 shrink-0" />
          <span>{t("collab.planCanvas.canvasHint")}</span>
        </div>
      )}
      <div className="flex flex-col gap-3 lg:flex-row lg:items-start">
        <div className="min-w-0 flex-1 space-y-3">
          {stages.length === 0 ? (
            <div
              data-testid="plan-canvas-empty-stages"
              className="space-y-3 rounded-lg border border-dashed border-surface-border bg-surface p-6 text-center text-xs text-muted-foreground"
            >
              <p>{t("collab.planCanvas.emptyStages")}</p>
              {editable && (
                <button
                  type="button"
                  data-testid="plan-add-stage-btn"
                  onClick={addStage}
                  className="inline-flex items-center gap-1 rounded border px-2.5 py-1 text-xs hover:bg-muted"
                >
                  <Plus aria-hidden="true" className="size-3.5" />
                  {t("collab.planCanvas.addStageBtn").replace(/^＋\s*/, "")}
                </button>
              )}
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
                    selectedWorkId={selectedWorkId}
                    onSaveStage={handleSaveStage}
                    onSelectWork={setSelectedWorkId}
                    onDropPerson={handleDropPerson}
                    onToggleMentor={(w, chk) =>
                      mutateWithUndo({
                        upsert_works: [
                          H.toWorkUpsert(w, {
                            draft_spec: H.buildMentorToggleDraftSpec(
                              w.draft_spec,
                              chk,
                              assessments[w.id]?.default_mentor,
                            ),
                          }),
                        ],
                      })
                    }
                    onAddWork={(st, ttl) => {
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
                    }}
                  />
                ))}
              </div>
              {editable && (
                <button
                  type="button"
                  data-testid="plan-add-stage-btn"
                  onClick={addStage}
                  className="flex shrink-0 items-center justify-center rounded-lg border border-dashed border-border px-3 py-4 text-xs text-muted-foreground hover:border-blue-400 hover:text-foreground lg:w-14 lg:flex-col"
                >
                  <Plus aria-hidden="true" className="size-4" />
                  <span>
                    {t("collab.planCanvas.addStageBtn").replace(/^＋\s*/, "")}
                  </span>
                </button>
              )}
            </div>
          )}
          {editable && (
            <section
              data-testid="plan-available-pool"
              className="space-y-1.5 rounded-lg border border-surface-border bg-surface p-3"
            >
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
                    const pct = Math.min(
                      100,
                      Math.max(
                        10,
                        Math.round(
                          (p.free_percent /
                            Math.max(1, p.regular_cap_percent ?? 70)) *
                            100,
                        ),
                      ),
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
                    return (
                      <button
                        key={p.employee_id}
                        type="button"
                        draggable
                        title={tip}
                        data-testid={`plan-pool-person-${p.employee_id}`}
                        onDragStart={(e) =>
                          e.dataTransfer.setData(
                            "application/x-orgpace-person",
                            JSON.stringify({
                              employee_id: p.employee_id,
                              display_name: p.display_name,
                            }),
                          )
                        }
                        onClick={() => handleQuickAssignPool(p)}
                        className="inline-flex cursor-grab items-center gap-1.5 rounded-full border border-border bg-background py-1 pr-2.5 pl-1 text-xs hover:border-blue-400 active:cursor-grabbing"
                      >
                        <span className="flex size-4 items-center justify-center rounded-full bg-indigo-100 text-[10px] font-medium text-indigo-800">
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
              mutateWithUndo({
                upsert_works: [
                  H.toWorkUpsert(selectedPair.work, {
                    allocation_percent: o.allocationPercent,
                    window_start: o.windowStart,
                    window_end: o.windowEnd,
                  }),
                ],
              })
            }
          />
        )}
      </div>
    </WorkspacePage>
  )
}
