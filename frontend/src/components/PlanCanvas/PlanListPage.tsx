import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { Paperclip, X } from "lucide-react"
import { useEffect, useId, useRef, useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import { BotService, CollabService, type GoalSummary } from "@/client"
import {
  collabErrorMessage,
  collabKeys,
  localIsoDate,
} from "@/components/Collab/collabShared"
import {
  buildHref,
  type CommandCenterDestination,
} from "@/components/CommandCenter/contextRouting"
import { WorkspacePage } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { PlanStatusBadgeView } from "./PlanCanvasShell"
import * as H from "./planCanvasHelpers"

const COLS = [
  "colProject",
  "colOwner",
  "colTimeline",
  "colStage",
  "colProgress",
  "colStatus",
] as const

export function PlanListPage({
  orgId,
  userId,
  canCreate = true,
  onNavigate,
}: {
  orgId: string
  userId?: string | null
  canCreate?: boolean
  onNavigate: (dest: CommandCenterDestination) => void
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const fileRef = useRef<HTMLInputElement | null>(null)
  const fid = useId()
  const [titleId, descId] = [`${fid}-t`, `${fid}-d`]
  const [promptText, setPromptText] = useState("")
  const [files, setFiles] = useState<H.StagedMaterialFile[]>(() =>
    H.getStagedMaterials(orgId, userId),
  )
  useEffect(() => {
    setFiles(H.getStagedMaterials(orgId, userId))
  }, [orgId, userId])
  const [dlg, setDlg] = useState<{
    open: boolean
    mode: "manual" | "aiFallback"
    err: string | null
  }>({
    open: false,
    mode: "manual",
    err: null,
  })
  const [form, setForm] = useState(() => ({
    title: "",
    description: "",
    targetStart: localIsoDate(0),
    targetEnd: localIsoDate(14),
  }))
  const [activeCardId, setActiveCardId] = useState<string | null>(null)
  const [drafting, setDrafting] = useState(false)

  const goalsQ = useQuery({
    queryKey: [
      ...collabKeys.goals(orgId),
      "with-bot-drafts",
      "plan-scope",
    ] as const,
    queryFn: () =>
      CollabService.listCollabGoals({
        path: { org_id: orgId },
        query: { include_bot_drafts: true, plan_scope: true },
      }).then((r) => r.data),
  })
  const goGoal = (goalId: string) =>
    onNavigate({
      to: "/plan/goal/$goalId",
      params: { goalId },
      href: buildHref(`/plan/goal/${encodeURIComponent(goalId)}`),
    })

  const finishOpen = async (goalId: string) => {
    await qc.invalidateQueries({ queryKey: collabKeys.goals(orgId) })
    setDlg((s) => ({ ...s, open: false, err: null }))
    goGoal(goalId)
  }

  const createMut = useMutation({
    mutationFn: () =>
      CollabService.createCollabGoal({
        path: { org_id: orgId },
        body: {
          title: form.title.trim(),
          description: form.description.trim(),
          target_start: form.targetStart,
          target_end: form.targetEnd,
          priority: 0,
          context_department_id: null,
          origin: "web",
        },
      }).then((r) => r.data),
    onSuccess: (created) => finishOpen(created.id),
    onError: (err) =>
      setDlg((s) => ({ ...s, err: collabErrorMessage(err, t) })),
  })

  const materializeMut = useMutation({
    mutationFn: (cardId: string) =>
      CollabService.materializeCollabDraftCard({
        path: { org_id: orgId, card_id: cardId },
      }).then((r) => r.data),
    onMutate: (cardId) => setActiveCardId(cardId),
    onSuccess: (goal) => finishOpen(goal.id),
    onError: (err) =>
      toast.error(collabErrorMessage(err, t) ?? t("common.errors.fallback")),
    onSettled: () => setActiveCardId(null),
  })

  const updateFiles = (next: H.StagedMaterialFile[]) => {
    setFiles(next)
    H.setStagedMaterials(orgId, next, userId)
  }

  const openCreateDialog = (mode: "manual" | "aiFallback") => {
    if (!canCreate) {
      toast.info(t("collab.planCanvas.createPermissionHint"))
      return
    }
    const draft =
      mode === "aiFallback"
        ? H.buildPromptFallbackDraft(promptText)
        : { title: "", description: "" }
    setForm((prev) => ({
      ...draft,
      targetStart: prev.targetStart || localIsoDate(0),
      targetEnd: prev.targetEnd || localIsoDate(14),
    }))
    setDlg({ open: true, mode, err: null })
  }

  const handleAiDraft = async () => {
    if (!canCreate) {
      toast.info(t("collab.planCanvas.createPermissionHint"))
      return
    }
    if (drafting) return
    if (!promptText.trim() && files.length === 0) {
      openCreateDialog("aiFallback")
      return
    }
    setDrafting(true)
    const ac = new AbortController()
    const timer = setTimeout(() => ac.abort(), 90_000)
    try {
      const { data: sess } = await BotService.createSession({
        query: { org_id: orgId },
        signal: ac.signal,
      })
      const settled = await Promise.allSettled(
        files.map(async (f) => {
          const r = await BotService.uploadAttachment({
            path: { session_id: sess.session_id },
            query: { org_id: orgId },
            body: { file: f.file },
            signal: ac.signal,
          })
          return { name: f.name, id: r.data.id }
        }),
      )
      const attIds: string[] = []
      const failedNames = new Set<string>()
      settled.forEach((res, idx) => {
        const fName = files[idx]?.name ?? ""
        if (res.status === "fulfilled") {
          attIds.push(res.value.id)
        } else {
          failedNames.add(fName)
          toast.error(
            t("collab.planCanvas.uploadFileFailed", {
              name: fName,
              reason:
                collabErrorMessage(res.reason, t) ??
                t("common.errors.fallback"),
            }),
          )
        }
      })
      if (!promptText.trim() && attIds.length === 0) {
        return
      }
      const turn = await H.runOneShotBotTurn(
        orgId,
        sess.session_id,
        {
          text: promptText.trim() || t("collab.planCanvas.aiDraftBtn"),
          attachment_ids: attIds,
        },
        ac.signal,
      )
      const gid = H.extractDraftGoalIdFromTurn(turn)
      if (!gid) {
        openCreateDialog("aiFallback")
        return
      }
      if (failedNames.size === 0) {
        setPromptText("")
        updateFiles([])
      } else {
        updateFiles(files.filter((f) => failedNames.has(f.name)))
      }
      await finishOpen(gid)
    } catch {
      openCreateDialog("aiFallback")
    } finally {
      clearTimeout(timer)
      setDrafting(false)
    }
  }

  const handleOpenGoal = (goal: GoalSummary) => {
    if (goal.is_bot_draft && goal.draft_card_id) {
      if (goal.draft_is_group) {
        onNavigate({
          to: "/plan/schedule",
          search: { draft: goal.draft_card_id },
          href: buildHref("/plan/schedule", { draft: goal.draft_card_id }),
        })
        return
      }
      if (activeCardId === goal.draft_card_id || materializeMut.isPending)
        return
      materializeMut.mutate(goal.draft_card_id)
      return
    }
    goGoal(goal.id)
  }

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    const errKey = H.validateManualPlanInput(form)
    if (errKey) {
      setDlg((s) => ({ ...s, err: t(errKey) }))
      return
    }
    setDlg((s) => ({ ...s, err: null }))
    createMut.mutate()
  }

  const goals = goalsQ.data ?? []

  return (
    <WorkspacePage className="space-y-4" data-testid="plan-list-page">
      <header className="space-y-1">
        <h1 className="text-lg font-semibold">
          {t("collab.planCanvas.title")}
        </h1>
        <p className="text-xs text-muted-foreground">
          {t("collab.planCanvas.subtitle")}
        </p>
      </header>
      <section
        data-testid="plan-ai-ask-box"
        className="space-y-2.5 rounded-xl border-2 border-blue-300 bg-blue-50/70 p-3 dark:border-blue-800 dark:bg-blue-950/30"
      >
        <textarea
          data-testid="plan-ai-prompt-input"
          aria-label={t("collab.planCanvas.promptPlaceholder")}
          rows={2}
          value={promptText}
          onChange={(e) => setPromptText(e.target.value)}
          placeholder={t("collab.planCanvas.promptPlaceholder")}
          className="w-full resize-none bg-transparent text-sm outline-none placeholder:text-muted-foreground"
        />
        {files.length > 0 && (
          <div
            className="flex flex-wrap gap-1.5"
            data-testid="plan-staged-files"
          >
            {files.map((f, idx) => (
              <span
                key={`${f.name}-${f.size}-${idx}`}
                className="inline-flex items-center gap-1 rounded-full border border-blue-200 bg-background px-2 py-0.5 text-xs"
              >
                <span className="max-w-44 truncate">{f.name}</span>
                <button
                  type="button"
                  aria-label={t("collab.planCanvas.removeFileAria", {
                    name: f.name,
                  })}
                  className="text-muted-foreground hover:text-foreground"
                  onClick={() => updateFiles(files.filter((_, i) => i !== idx))}
                >
                  <X aria-hidden="true" className="size-3" />
                </button>
              </span>
            ))}
          </div>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={fileRef}
            type="file"
            multiple
            accept=".docx,.pptx,.xlsx,.xls,.pdf,.txt,.md,.csv,.tsv,.json,.yaml,.yml,.log,.xml,.png,.jpg,.jpeg,.webp,.gif"
            className="hidden"
            data-testid="plan-upload-file-input"
            onChange={(e) => {
              const picked = Array.from(e.target.files ?? []).map((file) => ({
                name: file.name,
                size: file.size,
                type: file.type,
                file,
              }))
              if (picked.length > 0) updateFiles([...files, ...picked])
              e.currentTarget.value = ""
            }}
          />
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-auto max-w-full whitespace-normal py-1.5 text-left"
            data-testid="plan-upload-material-btn"
            onClick={() => fileRef.current?.click()}
          >
            <Paperclip aria-hidden="true" className="mr-1 size-3.5" />
            {t("collab.planCanvas.uploadBtn")}
          </Button>
          <div className="flex-1" />
          <button
            type="button"
            data-testid="plan-manual-create-link"
            className="text-xs text-muted-foreground underline hover:text-foreground"
            onClick={() => openCreateDialog("manual")}
          >
            {t("collab.planCanvas.manualCreateLink")}
          </button>
          <Button
            type="button"
            size="sm"
            disabled={drafting}
            data-testid="plan-ai-draft-btn"
            onClick={() => void handleAiDraft()}
          >
            {t(
              drafting
                ? "collab.planCanvas.aiDraftingBtn"
                : "collab.planCanvas.aiDraftBtn",
            )}
          </Button>
        </div>
      </section>

      {goalsQ.isPending ? (
        <ProfileLoading />
      ) : goalsQ.isError ? (
        <ProfileError retry={() => goalsQ.refetch()} />
      ) : (
        <div className="overflow-x-auto rounded-lg border border-surface-border bg-surface">
          <table
            data-testid="plan-list-table"
            className="w-full border-collapse text-left text-xs"
          >
            <thead>
              <tr className="border-b border-surface-border text-muted-foreground">
                {COLS.map((k) => (
                  <th key={k} className="px-3 py-2 font-medium">
                    {t(`collab.planCanvas.${k}`)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {goals.length === 0 ? (
                <tr>
                  <td
                    colSpan={6}
                    className="px-3 py-8 text-center text-muted-foreground"
                  >
                    {t("collab.planCanvas.emptyList")}
                  </td>
                </tr>
              ) : (
                goals.map((goal) => {
                  const hideProg =
                    goal.is_bot_draft ||
                    (goal.status === "draft" &&
                      (goal.pending_approver_count ??
                        goal.pending_approval_count ??
                        0) === 0)
                  const pct = Math.max(
                    0,
                    Math.min(100, goal.progress_percent ?? 0),
                  )
                  return (
                    <tr
                      key={goal.id}
                      data-testid={`plan-list-row-${goal.id}`}
                      onClick={() => handleOpenGoal(goal)}
                      className="cursor-pointer border-b border-surface-border/60 last:border-b-0 hover:bg-muted/40"
                    >
                      <td className="px-3 py-2.5 font-medium">
                        <button
                          type="button"
                          data-testid={`plan-list-open-${goal.id}`}
                          className="text-left font-semibold hover:underline"
                          onClick={(e) => {
                            e.stopPropagation()
                            handleOpenGoal(goal)
                          }}
                        >
                          {goal.title}
                        </button>
                      </td>
                      <td className="px-3 py-2.5 text-muted-foreground">
                        {goal.owner_name ||
                          t("collab.planCanvas.ownerUnassigned")}
                      </td>
                      <td className="px-3 py-2.5 whitespace-nowrap text-muted-foreground">
                        {H.formatPlanDateRange(
                          goal.target_start,
                          goal.target_end,
                        )}
                      </td>
                      <td className="px-3 py-2.5">
                        {H.formatGoalStageSummary(goal, (k, p) =>
                          p ? t(k, p) : t(k),
                        )}
                      </td>
                      <td className="px-3 py-2.5">
                        {!hideProg && (
                          <div
                            role="progressbar"
                            aria-valuenow={pct}
                            aria-valuemin={0}
                            aria-valuemax={100}
                            aria-label={`${pct}%`}
                            className="h-1.5 w-[70px] overflow-hidden rounded-full bg-muted"
                          >
                            <div
                              className="h-full bg-blue-600"
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                        )}
                      </td>
                      <td className="px-3 py-2.5">
                        <PlanStatusBadgeView goal={goal} />
                      </td>
                    </tr>
                  )
                })
              )}
            </tbody>
          </table>
        </div>
      )}

      <p
        data-testid="plan-visibility-note"
        className="text-[11px] text-muted-foreground"
      >
        {t("collab.planCanvas.visibilityNote")}
      </p>

      <Dialog
        open={dlg.open}
        onOpenChange={(open) =>
          !createMut.isPending && setDlg((s) => ({ ...s, open }))
        }
      >
        <DialogContent data-testid="plan-manual-create-dialog">
          <form onSubmit={handleSubmit} className="space-y-3">
            <DialogHeader>
              <DialogTitle>
                {t(
                  dlg.mode === "aiFallback"
                    ? "collab.planCanvas.dialogTitleAiFallback"
                    : "collab.planCanvas.dialogTitle",
                )}
              </DialogTitle>
            </DialogHeader>
            {dlg.mode === "aiFallback" && (
              <p
                data-testid="plan-ai-fallback-notice"
                className="rounded-md border border-blue-200 bg-blue-50 px-2.5 py-2 text-xs text-blue-900"
              >
                {t("collab.planCanvas.aiFallbackNotice")}
              </p>
            )}
            {files.length > 0 && (
              <p className="text-[11px] text-muted-foreground">
                {t("collab.planCanvas.cachedFilesCount", {
                  count: files.length,
                })}
              </p>
            )}
            <div className="space-y-1 text-xs">
              <label htmlFor={titleId} className="block font-medium">
                {t("collab.planCanvas.fieldTitle")}
              </label>
              <Input
                id={titleId}
                data-testid="plan-create-title"
                required
                value={form.title}
                onChange={(e) =>
                  setForm((f) => ({ ...f, title: e.target.value }))
                }
                placeholder={t("collab.planCanvas.fieldTitlePlaceholder")}
              />
            </div>
            <div className="space-y-1 text-xs">
              <label htmlFor={descId} className="block font-medium">
                {t("collab.planCanvas.fieldDesc")}
              </label>
              <textarea
                id={descId}
                data-testid="plan-create-desc"
                rows={3}
                value={form.description}
                onChange={(e) =>
                  setForm((f) => ({ ...f, description: e.target.value }))
                }
                placeholder={t("collab.planCanvas.fieldDescPlaceholder")}
                className="block w-full rounded-md border border-input bg-background p-2 text-xs"
              />
            </div>
            <div className="grid grid-cols-2 gap-2 text-xs">
              {(
                [
                  [
                    "targetStart",
                    `${fid}-s`,
                    "fieldStart",
                    "plan-create-start",
                  ],
                  ["targetEnd", `${fid}-e`, "fieldEnd", "plan-create-end"],
                ] as const
              ).map(([field, id, labelKey, testId]) => (
                <div key={field} className="space-y-1">
                  <label htmlFor={id} className="block font-medium">
                    {t(`collab.planCanvas.${labelKey}`)}
                  </label>
                  <Input
                    id={id}
                    data-testid={testId}
                    type="date"
                    required
                    value={form[field]}
                    onChange={(e) =>
                      setForm((f) => ({ ...f, [field]: e.target.value }))
                    }
                  />
                </div>
              ))}
            </div>
            {dlg.err && (
              <p role="alert" className="text-xs text-destructive">
                {dlg.err}
              </p>
            )}
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={createMut.isPending}
                onClick={() => setDlg((s) => ({ ...s, open: false }))}
              >
                {t("common.actions.cancel")}
              </Button>
              <Button type="submit" disabled={createMut.isPending}>
                {t("collab.planCanvas.createSubmit")}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </WorkspacePage>
  )
}
