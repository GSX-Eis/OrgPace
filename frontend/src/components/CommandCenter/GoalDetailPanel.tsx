import { useMutation, useQueryClient } from "@tanstack/react-query"
import { ArrowRight, FileText, Pencil, Plus } from "lucide-react"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  CollabService,
  type PlanDocKind,
  type PlanDocOut,
  type PlanGoalDetailOut,
} from "@/client"
import {
  collabErrorMessage,
  collabKeys,
} from "@/components/Collab/CollabWorkbench"
import { SectionCard } from "@/components/Common/WorkbenchPrimitives"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { ArchiveDecisionModal } from "./ArchiveDecisionModal"
import { DeriveProjectModal } from "./DeriveProjectModal"
import { summarizeObjectiveProgress, workloadDotClass } from "./planUtils"

const okBadge = "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
const chipCls =
  "inline-flex items-center gap-2 rounded-md border border-surface-border bg-muted/40 px-3 py-1.5 text-xs font-medium transition-colors hover:border-primary hover:bg-primary/5"
const docCls =
  "flex w-full items-center justify-between gap-2 rounded-md border border-surface-border bg-muted/30 px-3 py-2 text-left text-xs transition-colors hover:border-primary"

export function GoalDetailPanel(p: {
  orgId: string
  goal: PlanGoalDetailOut
  highlightDocs?: boolean
  onGoToCollab: (id: string) => void
  onOpenProject: (id: string) => void
  onEditGoal: (g: PlanGoalDetailOut) => void
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [krDraft, setKrDraft] = useState("")
  const [krErr, setKrErr] = useState<string | null>(null)
  const [deriveOpen, setDeriveOpen] = useState(false)
  const [docModal, setDocModal] = useState<{
    open: boolean
    kind?: PlanDocKind
    title?: string
    content?: string
  }>({ open: false })
  const [viewingDoc, setViewingDoc] = useState<PlanDocOut | null>(null)
  const { goal } = p
  const krs = goal.key_results ?? []
  const projects = goal.projects ?? []
  const docs = goal.docs ?? []
  const { progressPercent } = summarizeObjectiveProgress(goal, krs)

  const toggleKr = useMutation({
    mutationFn: ({ id, achieved }: { id: string; achieved: boolean }) =>
      CollabService.updatePlanGoal({
        path: { org_id: p.orgId, plan_goal_id: id },
        body: { achieved },
      }),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: collabKeys.all(p.orgId) }),
    onError: (err) =>
      toast.error(collabErrorMessage(err, t) ?? t("common.errors.fallback")),
  })
  const addKr = useMutation({
    mutationFn: (title: string) =>
      CollabService.createPlanGoal({
        path: { org_id: p.orgId },
        body: {
          kind: "key_result",
          parent_id: goal.id,
          quarter: goal.quarter ?? null,
          title,
        },
      }),
    onSuccess: async () => {
      setKrDraft("")
      setKrErr(null)
      await qc.invalidateQueries({ queryKey: collabKeys.all(p.orgId) })
    },
    onError: (err) => setKrErr(collabErrorMessage(err, t)),
  })
  const kindText = t(
    goal.kind === "north_star"
      ? "collab.plan.kindNorthStar"
      : "collab.plan.kindObjective",
  )

  return (
    <div className="min-w-0 space-y-4" data-testid="plan-goal-detail">
      <SectionCard className="space-y-2">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 space-y-1">
            <div className="flex items-center gap-2">
              <h1 className="text-lg font-semibold">{goal.title}</h1>
              <Button
                type="button"
                size="icon-sm"
                variant="ghost"
                aria-label={t("collab.plan.editGoalBtn")}
                onClick={() => p.onEditGoal(goal)}
              >
                <Pencil aria-hidden="true" className="size-3.5" />
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">
              {goal.quarter
                ? `${kindText} · ${goal.quarter} · ${progressPercent}%`
                : t("collab.plan.detailSubtitle", {
                    kind: kindText,
                    percent: progressPercent,
                  })}
            </p>
            {goal.description && (
              <p className="text-sm text-muted-foreground">
                {goal.description}
              </p>
            )}
          </div>
          <Button
            type="button"
            size="sm"
            onClick={() => p.onGoToCollab(goal.id)}
            data-testid="plan-go-collab-btn"
          >
            {t("collab.commandCenter.goToCollab")}
            <ArrowRight aria-hidden="true" className="size-3.5" />
          </Button>
        </div>
      </SectionCard>

      {goal.kind === "objective" && (
        <SectionCard className="space-y-3" data-testid="plan-kr-card">
          <h2 className="text-sm font-semibold">
            {t("collab.plan.krCardTitle")}
          </h2>
          {krs.length === 0 ? (
            <p className="text-xs text-muted-foreground">
              {t("collab.plan.krEmpty")}
            </p>
          ) : (
            <ul className="divide-y divide-surface-border">
              {krs.map((kr) => (
                <li
                  key={kr.id}
                  className="flex items-center justify-between gap-3 py-2"
                >
                  <div className="flex min-w-0 flex-1 items-center gap-2.5 text-sm">
                    <Checkbox
                      id={`kr-${kr.id}`}
                      checked={Boolean(kr.achieved)}
                      disabled={toggleKr.isPending}
                      onCheckedChange={(v) =>
                        toggleKr.mutate({ id: kr.id, achieved: Boolean(v) })
                      }
                    />
                    <label
                      htmlFor={`kr-${kr.id}`}
                      className={`min-w-0 flex-1 cursor-pointer ${kr.achieved ? "line-through text-muted-foreground" : ""}`}
                    >
                      {kr.title}
                    </label>
                  </div>
                  <Badge
                    variant={kr.achieved ? "secondary" : "outline"}
                    className={kr.achieved ? okBadge : ""}
                  >
                    {t(
                      kr.achieved
                        ? "collab.plan.krAchieved"
                        : "collab.plan.krInProgress",
                    )}
                  </Badge>
                </li>
              ))}
            </ul>
          )}
          <form
            className="flex flex-wrap items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault()
              const c = krDraft.trim()
              if (!c) return setKrErr(t("collab.plan.errTitleRequired"))
              addKr.mutate(c)
            }}
          >
            <Input
              value={krDraft}
              onChange={(e) => setKrDraft(e.target.value)}
              placeholder={t("collab.plan.krPlaceholder")}
              aria-label={t("collab.plan.addKrBtn")}
              className="h-8 flex-1 text-xs"
            />
            <Button
              type="submit"
              size="sm"
              variant="outline"
              disabled={addKr.isPending}
              className="h-8 text-xs"
            >
              <Plus aria-hidden="true" className="size-3.5" />
              {t("collab.plan.addKrBtn")}
            </Button>
          </form>
          {krErr && (
            <p role="alert" className="text-xs text-destructive">
              {krErr}
            </p>
          )}
        </SectionCard>
      )}

      <SectionCard
        className="space-y-3"
        data-testid="plan-linked-projects-card"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold">
            {t("collab.plan.linkedProjectsTitle")}
          </h2>
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() => setDeriveOpen(true)}
            data-testid="plan-derive-project-btn"
          >
            <Plus aria-hidden="true" className="size-3.5" />
            {t("collab.plan.deriveProjectBtn")}
          </Button>
        </div>
        {goal.has_redacted_cross_department && (
          <p className="text-xs text-muted-foreground">
            {t("collab.redactedNotice")}
          </p>
        )}
        {projects.length === 0 ? (
          <p className="text-xs text-muted-foreground">
            {t("collab.plan.linkedProjectsEmpty")}
          </p>
        ) : (
          <div className="flex flex-wrap gap-2">
            {projects.map((proj) => (
              <button
                key={proj.id}
                type="button"
                data-testid={`plan-project-chip-${proj.id}`}
                onClick={() => p.onOpenProject(proj.id)}
                className={chipCls}
              >
                <span
                  className={`size-2 rounded-full ${workloadDotClass(proj.workload_summary?.status)}`}
                />
                <span>{proj.title}</span>
                <span className="text-muted-foreground">
                  · {proj.owner_name ?? t("collab.plan.ownerUnknown")}
                </span>
              </button>
            ))}
          </div>
        )}
      </SectionCard>

      <SectionCard
        data-testid="plan-docs-card"
        data-docs-highlighted={p.highlightDocs ? "true" : "false"}
        className={`space-y-3 transition-all ${p.highlightDocs ? "ring-2 ring-primary bg-primary/5" : ""}`}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold">
              {t("collab.plan.docsCardTitle")}
            </h2>
            {p.highlightDocs && (
              <Badge variant="secondary" className="text-[11px]">
                {t("collab.plan.docsHighlightedHint")}
              </Badge>
            )}
          </div>
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() => setDocModal({ open: true, kind: "plan" })}
            data-testid="plan-new-doc-btn"
          >
            <Plus aria-hidden="true" className="size-3.5" />
            {t("collab.plan.newDocBtn")}
          </Button>
        </div>
        {docs.length === 0 ? (
          <p className="text-xs text-muted-foreground">
            {t("collab.plan.docsEmpty")}
          </p>
        ) : (
          <ul className="space-y-2">
            {docs.map((d) => (
              <li key={d.id}>
                <button
                  type="button"
                  data-testid={`plan-doc-item-${d.id}`}
                  onClick={() => setViewingDoc(d)}
                  className={docCls}
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <FileText
                      aria-hidden="true"
                      className="size-3.5 shrink-0 text-primary"
                    />
                    <Badge variant="outline" className="shrink-0 text-[10px]">
                      {t(`collab.plan.docKinds.${d.doc_kind}`)}
                    </Badge>
                    <span className="truncate font-medium text-sm">
                      {d.title}
                    </span>
                  </div>
                  <div className="flex shrink-0 items-center gap-2 text-muted-foreground">
                    {d.source_project_title && (
                      <Badge variant="secondary" className="text-[10px]">
                        {t("collab.plan.sourceProjectTag", {
                          title: d.source_project_title,
                        })}
                      </Badge>
                    )}
                    <span>
                      {d.author_name ?? t("collab.plan.ownerUnknown")}
                    </span>
                  </div>
                </button>
              </li>
            ))}
          </ul>
        )}
      </SectionCard>

      <DeriveProjectModal
        open={deriveOpen}
        onOpenChange={setDeriveOpen}
        orgId={p.orgId}
        planGoalId={goal.id}
        planGoalTitle={goal.title}
        onOpenProject={p.onOpenProject}
      />
      <ArchiveDecisionModal
        open={docModal.open}
        onOpenChange={(o) => setDocModal((s) => ({ ...s, open: o }))}
        orgId={p.orgId}
        planGoalId={goal.id}
        defaultDocKind={docModal.kind ?? "plan"}
        defaultTitle={docModal.title}
        defaultContent={docModal.content}
      />
      <Dialog
        open={Boolean(viewingDoc)}
        onOpenChange={(o) => !o && setViewingDoc(null)}
      >
        <DialogContent data-testid="plan-doc-viewer">
          {viewingDoc && (
            <>
              <DialogHeader>
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant="outline">
                    {t(`collab.plan.docKinds.${viewingDoc.doc_kind}`)}
                  </Badge>
                  {viewingDoc.source_project_title && (
                    <Badge variant="secondary">
                      {t("collab.plan.sourceProjectTag", {
                        title: viewingDoc.source_project_title,
                      })}
                    </Badge>
                  )}
                </div>
                <DialogTitle>{viewingDoc.title}</DialogTitle>
              </DialogHeader>
              <div className="max-h-72 overflow-y-auto whitespace-pre-wrap rounded-md border border-surface-border bg-muted/30 p-3 text-sm">
                {viewingDoc.content || "—"}
              </div>
              <DialogFooter>
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => setViewingDoc(null)}
                >
                  {t("common.actions.close")}
                </Button>
                <Button
                  type="button"
                  onClick={() => {
                    const d = viewingDoc
                    setViewingDoc(null)
                    setDocModal({
                      open: true,
                      kind: d.doc_kind,
                      title: d.title,
                      content: d.content,
                    })
                  }}
                >
                  {t("collab.plan.docCreateRevision")}
                </Button>
              </DialogFooter>
            </>
          )}
        </DialogContent>
      </Dialog>
    </div>
  )
}
