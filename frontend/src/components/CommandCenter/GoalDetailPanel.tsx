import { useMutation, useQueryClient } from "@tanstack/react-query"
import { ArrowRight, FileText, Pencil, Plus } from "lucide-react"
import { useState } from "react"
import { toast } from "sonner"
import {
  CollabService as CS,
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
import { Input } from "@/components/ui/input"
import {
  ArchiveDecisionModal,
  PlanFormDialog,
  usePlanI18n,
} from "./ArchiveDecisionModal"
import { DeriveProjectModal } from "./DeriveProjectModal"
import { summarizeObjectiveProgress, workloadDotClass } from "./planUtils"

const okB = "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
const chipC =
  "inline-flex items-center gap-2 rounded-md border border-surface-border bg-muted/40 px-3 py-1.5 text-xs font-medium transition-colors hover:border-primary hover:bg-primary/5"
const docC =
  "flex w-full items-center justify-between gap-2 rounded-md border border-surface-border bg-muted/30 px-3 py-2 text-left text-xs transition-colors hover:border-primary"

function AddBtn(b: { id?: string; label: string; onClick: () => void }) {
  return (
    <Button
      type="button"
      size="sm"
      variant="outline"
      data-testid={b.id}
      onClick={b.onClick}
    >
      <Plus aria-hidden="true" className="size-3.5" />
      {b.label}
    </Button>
  )
}

export function GoalDetailPanel(p: {
  orgId: string
  currentUserId?: string
  roles?: readonly string[]
  managedDepartmentIds?: readonly string[]
  goal: PlanGoalDetailOut
  highlightDocs?: boolean
  onGoToCollab: (id: string) => void
  onOpenProject: (id: string) => void
  onEditGoal: (g: PlanGoalDetailOut) => void
}) {
  const { t, tp } = usePlanI18n()
  const qc = useQueryClient()
  const inv = () => qc.invalidateQueries({ queryKey: collabKeys.all(p.orgId) })
  const [krDraft, setKrDraft] = useState("")
  const [krErr, setKrErr] = useState<string | null>(null)
  const [deriveOpen, setDeriveOpen] = useState(false)
  const [docM, setDocM] = useState<{
    kind: PlanDocKind
    title?: string
    content?: string
  } | null>(null)
  const [viewDoc, setViewDoc] = useState<PlanDocOut | null>(null)
  const { goal } = p
  const krs = (goal.key_results ?? []).filter((k) => k.kind === "key_result")
  const projects = goal.projects ?? []
  const docs = goal.docs ?? []
  const { progressPercent } = summarizeObjectiveProgress(goal, krs)

  const toggleKr = useMutation({
    mutationFn: ({ id, achieved }: { id: string; achieved: boolean }) =>
      CS.updatePlanGoal({
        path: { org_id: p.orgId, plan_goal_id: id },
        body: { achieved },
      }),
    onSuccess: inv,
    onError: (e) =>
      toast.error(collabErrorMessage(e, t) ?? t("common.errors.fallback")),
  })
  const addKr = useMutation({
    mutationFn: (title: string) =>
      CS.createPlanGoal({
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
      await inv()
    },
    onError: (e) => setKrErr(collabErrorMessage(e, t)),
  })
  const kind = tp(
    goal.kind === "north_star" ? "kindNorthStar" : "kindObjective",
  )
  const sub = goal.quarter
    ? `${kind} · ${goal.quarter} · ${progressPercent}%`
    : tp("detailSubtitle", { kind, percent: progressPercent })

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
                aria-label={tp("editGoalBtn")}
                onClick={() => p.onEditGoal(goal)}
              >
                <Pencil aria-hidden="true" className="size-3.5" />
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">{sub}</p>
            {goal.description && (
              <p className="text-sm text-muted-foreground">
                {goal.description}
              </p>
            )}
          </div>
          <Button
            type="button"
            size="sm"
            data-testid="plan-go-collab-btn"
            onClick={() => p.onGoToCollab(goal.id)}
          >
            {t("collab.commandCenter.goToCollab")}
            <ArrowRight aria-hidden="true" className="size-3.5" />
          </Button>
        </div>
      </SectionCard>

      {goal.kind === "objective" && (
        <SectionCard className="space-y-3" data-testid="plan-kr-card">
          <h2 className="text-sm font-semibold">{tp("krCardTitle")}</h2>
          {!krs.length ? (
            <p className="text-xs text-muted-foreground">{tp("krEmpty")}</p>
          ) : (
            <ul className="divide-y divide-surface-border">
              {krs.map((k) => (
                <li
                  key={k.id}
                  className="flex items-center justify-between gap-3 py-2"
                >
                  <label
                    htmlFor={`kr-${k.id}`}
                    className={`flex min-w-0 flex-1 cursor-pointer items-center gap-2.5 text-sm ${k.achieved ? "line-through text-muted-foreground" : ""}`}
                  >
                    <Checkbox
                      id={`kr-${k.id}`}
                      checked={Boolean(k.achieved)}
                      disabled={toggleKr.isPending}
                      onCheckedChange={(v) =>
                        toggleKr.mutate({ id: k.id, achieved: Boolean(v) })
                      }
                    />
                    <span className="min-w-0 flex-1">{k.title}</span>
                  </label>
                  <Badge
                    variant={k.achieved ? "secondary" : "outline"}
                    className={k.achieved ? okB : ""}
                  >
                    {tp(k.achieved ? "krAchieved" : "krInProgress")}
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
              if (!c) return setKrErr(tp("errTitleRequired"))
              addKr.mutate(c)
            }}
          >
            <Input
              value={krDraft}
              onChange={(e) => setKrDraft(e.target.value)}
              placeholder={tp("krPlaceholder")}
              aria-label={tp("addKrBtn")}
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
              {tp("addKrBtn")}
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
          <h2 className="text-sm font-semibold">{tp("linkedProjectsTitle")}</h2>
          <AddBtn
            id="plan-derive-project-btn"
            label={tp("deriveProjectBtn")}
            onClick={() => setDeriveOpen(true)}
          />
        </div>
        {goal.has_redacted_cross_department && (
          <p className="text-xs text-muted-foreground">
            {t("collab.redactedNotice")}
          </p>
        )}
        {!projects.length ? (
          <p className="text-xs text-muted-foreground">
            {tp("linkedProjectsEmpty")}
          </p>
        ) : (
          <div className="flex flex-wrap gap-2">
            {projects.map((j) => (
              <button
                key={j.id}
                type="button"
                data-testid={`plan-project-chip-${j.id}`}
                onClick={() => p.onOpenProject(j.id)}
                className={chipC}
              >
                <span
                  className={`size-2 rounded-full ${workloadDotClass(j.workload_summary?.status)}`}
                />
                <span>{j.title}</span>
                <span className="text-muted-foreground">
                  · {j.owner_name ?? tp("ownerUnknown")}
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
            <h2 className="text-sm font-semibold">{tp("docsCardTitle")}</h2>
            {p.highlightDocs && (
              <Badge variant="secondary" className="text-[11px]">
                {tp("docsHighlightedHint")}
              </Badge>
            )}
          </div>
          <AddBtn
            id="plan-new-doc-btn"
            label={tp("newDocBtn")}
            onClick={() => setDocM({ kind: "plan" })}
          />
        </div>
        {!docs.length ? (
          <p className="text-xs text-muted-foreground">{tp("docsEmpty")}</p>
        ) : (
          <ul className="space-y-2">
            {docs.map((d) => (
              <li key={d.id}>
                <button
                  type="button"
                  data-testid={`plan-doc-item-${d.id}`}
                  onClick={() => setViewDoc(d)}
                  className={docC}
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <FileText
                      aria-hidden="true"
                      className="size-3.5 shrink-0 text-primary"
                    />
                    <Badge variant="outline" className="shrink-0 text-[10px]">
                      {tp(`docKinds.${d.doc_kind}`)}
                    </Badge>
                    <span className="truncate font-medium text-sm">
                      {d.title}
                    </span>
                  </div>
                  <div className="flex shrink-0 items-center gap-2 text-muted-foreground">
                    {d.source_project_title && (
                      <Badge variant="secondary" className="text-[10px]">
                        {tp("sourceProjectTag", {
                          title: d.source_project_title,
                        })}
                      </Badge>
                    )}
                    <span>{d.author_name ?? tp("ownerUnknown")}</span>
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
        currentUserId={p.currentUserId}
        roles={p.roles}
        managedDepartmentIds={p.managedDepartmentIds}
        planGoalId={goal.id}
        planGoalTitle={goal.title}
        onOpenProject={p.onOpenProject}
      />
      <ArchiveDecisionModal
        open={Boolean(docM)}
        onOpenChange={(o) => !o && setDocM(null)}
        orgId={p.orgId}
        planGoalId={goal.id}
        defaultDocKind={docM?.kind ?? "plan"}
        defaultTitle={docM?.title}
        defaultContent={docM?.content}
      />
      <PlanFormDialog
        open={Boolean(viewDoc)}
        onOpenChange={(o) => !o && setViewDoc(null)}
        testId="plan-doc-viewer"
        title={viewDoc?.title ?? ""}
        cancelLabel={t("common.actions.close")}
        submitLabel={tp("docCreateRevision")}
        onSubmit={() => {
          if (!viewDoc) return
          const { doc_kind: kind, title, content } = viewDoc
          setViewDoc(null)
          setDocM({ kind, title, content })
        }}
      >
        {viewDoc && (
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="outline">
              {tp(`docKinds.${viewDoc.doc_kind}`)}
            </Badge>
            {viewDoc.source_project_title && (
              <Badge variant="secondary">
                {tp("sourceProjectTag", {
                  title: viewDoc.source_project_title,
                })}
              </Badge>
            )}
          </div>
        )}
        <div className="max-h-72 overflow-y-auto whitespace-pre-wrap rounded-md border border-surface-border bg-muted/30 p-3 text-sm">
          {viewDoc?.content || "—"}
        </div>
      </PlanFormDialog>
    </div>
  )
}
