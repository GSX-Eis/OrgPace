import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect, useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  CollabService,
  type PlanGoalDetailOut,
  type PlanGoalKind,
  type PlanGoalNodeOut,
} from "@/client"
import {
  collabErrorMessage,
  collabKeys,
} from "@/components/Collab/CollabWorkbench"
import { WorkspacePage } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { PlanField, PlanFormDialog } from "./ArchiveDecisionModal"
import { CommandCenterTopbar } from "./CommandCenterTopbar"
import {
  type CommandCenterDestination,
  planGoalToCollabTarget,
  projectChipToCollabTarget,
  switchViewTarget,
} from "./contextRouting"
import { GoalDetailPanel } from "./GoalDetailPanel"
import { GoalTreePanel } from "./GoalTreePanel"
import {
  consumeCollabReturnFlag,
  mergeQuarterOptions,
  partitionPlanTree,
  planKeys,
  resolveSelectedPlanGoal,
} from "./planUtils"

type GoalDialogState = {
  open: boolean
  kind: PlanGoalKind
  editing?: PlanGoalNodeOut | PlanGoalDetailOut
}

export function PlanWorkspace(p: {
  orgId: string
  goalId?: string
  quarter?: string
  q?: string
  focusDocs?: boolean
  onUpdateSearch: (next: { quarter?: string; q?: string }) => void
  onNavigate: (dest: CommandCenterDestination) => void
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [dialog, setDialog] = useState<GoalDialogState>({
    open: false,
    kind: "objective",
  })
  const [formErr, setFormErr] = useState<string | null>(null)
  const [fromCollab, setFromCollab] = useState(false)
  const shared = { quarter: p.quarter, q: p.q }

  useEffect(() => {
    try {
      setFromCollab(consumeCollabReturnFlag(sessionStorage, p.goalId))
    } catch {}
  }, [p.goalId])

  const treeQuery = useQuery({
    queryKey: planKeys.tree(p.orgId, p.quarter, p.q),
    queryFn: async () =>
      (
        await CollabService.listPlanGoals({
          path: { org_id: p.orgId },
          query: { quarter: p.quarter || undefined, q: p.q || undefined },
        })
      ).data,
  })
  const items = treeQuery.data?.items ?? []
  const { northStars, objectives } = partitionPlanTree(items)
  const { selectedId, requestedMissing } = resolveSelectedPlanGoal(
    items,
    p.goalId,
  )
  const selectedSummary = [...northStars, ...objectives].find(
    (g) => g.id === selectedId,
  )
  const detailQuery = useQuery({
    queryKey: planKeys.detail(p.orgId, selectedId ?? ""),
    enabled: Boolean(selectedId),
    queryFn: async () =>
      (
        await CollabService.getPlanGoalDetail({
          path: { org_id: p.orgId, plan_goal_id: selectedId! },
        })
      ).data,
  })

  const saveGoal = useMutation({
    mutationFn: async (fd: FormData) => {
      const title = String(fd.get("title") ?? "").trim()
      const description = String(fd.get("description") ?? "").trim()
      const qtr =
        dialog.kind === "objective"
          ? String(fd.get("quarter") ?? "").trim() || null
          : null
      if (dialog.editing) {
        return (
          await CollabService.updatePlanGoal({
            path: { org_id: p.orgId, plan_goal_id: dialog.editing.id },
            body: {
              title,
              description,
              ...(dialog.kind === "objective" ? { quarter: qtr } : {}),
            },
          })
        ).data
      }
      return (
        await CollabService.createPlanGoal({
          path: { org_id: p.orgId },
          body: {
            kind: dialog.kind,
            parent_id:
              dialog.kind === "objective" ? (northStars[0]?.id ?? null) : null,
            quarter: qtr,
            title,
            description,
          },
        })
      ).data
    },
    onSuccess: async (saved) => {
      await qc.invalidateQueries({ queryKey: collabKeys.all(p.orgId) })
      toast.success(
        t(
          dialog.editing
            ? "collab.plan.goalUpdated"
            : "collab.plan.goalCreated",
        ),
      )
      const created = !dialog.editing
      setDialog((s) => ({ ...s, open: false }))
      setFormErr(null)
      if (created) {
        const nextQ =
          saved.quarter && p.quarter && saved.quarter !== p.quarter
            ? saved.quarter
            : p.quarter
        p.onNavigate({
          to: "/plan/goal/$goalId",
          params: { goalId: saved.id },
          search: { quarter: nextQ, q: p.q },
          href: `/plan/goal/${encodeURIComponent(saved.id)}`,
        })
      }
    },
    onError: (err) => setFormErr(collabErrorMessage(err, t)),
  })

  if (treeQuery.isPending)
    return (
      <WorkspacePage>
        <ProfileLoading />
      </WorkspacePage>
    )
  if (treeQuery.isError)
    return (
      <WorkspacePage>
        <ProfileError retry={() => treeQuery.refetch()} />
      </WorkspacePage>
    )

  return (
    <WorkspacePage className="space-y-4">
      <CommandCenterTopbar
        activeView="plan"
        quarter={p.quarter}
        quarters={mergeQuarterOptions(treeQuery.data?.available_quarters)}
        searchQuery={p.q}
        onQuarterChange={(next) => p.onUpdateSearch({ quarter: next, q: p.q })}
        onSearchQueryChange={(next) =>
          p.onUpdateSearch({ quarter: p.quarter, q: next || undefined })
        }
        contextChip={
          selectedId
            ? {
                kind: "goal",
                id: selectedId,
                label: selectedSummary?.title ?? selectedId,
              }
            : null
        }
        onClearContext={() =>
          p.onNavigate({ to: "/plan", search: shared, href: "/plan" })
        }
        onSwitchView={(view) =>
          p.onNavigate(
            switchViewTarget(view, {
              view: "plan",
              selectedPlanGoalId: selectedId,
              ...shared,
            }),
          )
        }
      />
      {requestedMissing && (
        <Alert data-testid="plan-goal-not-found">
          <AlertDescription>
            {t("collab.plan.notFoundFallback")}
          </AlertDescription>
        </Alert>
      )}
      <div className="grid gap-4 lg:grid-cols-[360px_1fr]">
        <GoalTreePanel
          northStars={northStars}
          objectives={objectives}
          selectedGoalId={selectedId}
          hasFilters={Boolean(p.quarter || p.q)}
          onSelectGoal={(id) =>
            p.onNavigate({
              to: "/plan/goal/$goalId",
              params: { goalId: id },
              search: shared,
              href: `/plan/goal/${encodeURIComponent(id)}`,
            })
          }
          onCreateNorthStar={() =>
            setDialog({ open: true, kind: "north_star" })
          }
          onEditNorthStar={(g) =>
            setDialog({ open: true, kind: "north_star", editing: g })
          }
          onCreateObjective={() => setDialog({ open: true, kind: "objective" })}
          onClearFilters={() => p.onUpdateSearch({})}
        />
        <div className="min-w-0">
          {!selectedId ? (
            <div className="rounded-lg border border-dashed border-surface-border bg-surface p-8 text-center text-sm text-muted-foreground">
              {t("collab.plan.emptyTree")}
            </div>
          ) : detailQuery.isPending ? (
            <ProfileLoading />
          ) : detailQuery.isError ? (
            <ProfileError retry={() => detailQuery.refetch()} />
          ) : (
            <GoalDetailPanel
              orgId={p.orgId}
              goal={detailQuery.data}
              highlightDocs={Boolean(p.focusDocs || fromCollab)}
              onGoToCollab={(id) =>
                p.onNavigate(planGoalToCollabTarget(id, shared))
              }
              onOpenProject={(pid) =>
                p.onNavigate(projectChipToCollabTarget(pid, shared))
              }
              onEditGoal={(g) =>
                setDialog({ open: true, kind: g.kind, editing: g })
              }
            />
          )}
        </div>
      </div>
      <PlanFormDialog
        open={dialog.open}
        onOpenChange={(v) => {
          if (!v) setFormErr(null)
          setDialog((s) => ({ ...s, open: v }))
        }}
        testId="plan-goal-dialog"
        title={t(
          dialog.editing
            ? "collab.plan.editGoalBtn"
            : dialog.kind === "north_star"
              ? "collab.plan.newNorthStarBtn"
              : "collab.plan.newObjectiveBtn",
        )}
        submitLabel={t("common.actions.save")}
        pending={saveGoal.isPending}
        errMsg={formErr}
        formKey={`${dialog.kind}-${dialog.editing?.id ?? "new"}`}
        onSubmit={(fd) => {
          if (!String(fd.get("title") ?? "").trim())
            return setFormErr(t("collab.plan.errTitleRequired"))
          setFormErr(null)
          saveGoal.mutate(fd)
        }}
      >
        <PlanField
          label={t("collab.plan.objectiveTitleLabel")}
          name="title"
          defaultValue={dialog.editing?.title ?? ""}
          required
        />
        {dialog.kind === "objective" && (
          <PlanField
            label={t("collab.plan.objectiveQuarterLabel")}
            name="quarter"
            defaultValue={dialog.editing?.quarter ?? p.quarter ?? "2026 Q4"}
            placeholder="2026 Q4"
          />
        )}
        <PlanField
          area
          label={t("collab.plan.objectiveDescLabel")}
          name="description"
          defaultValue={dialog.editing?.description ?? ""}
        />
      </PlanFormDialog>
    </WorkspacePage>
  )
}
