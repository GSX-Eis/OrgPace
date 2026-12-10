import {
  keepPreviousData,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query"
import { useEffect, useState } from "react"
import { toast } from "sonner"
import {
  CollabService as CS,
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
import { Button } from "@/components/ui/button"
import { PlanField, PlanFormDialog, usePlanI18n } from "./ArchiveDecisionModal"
import { CommandCenterTopbar } from "./CommandCenterTopbar"
import {
  buildHref,
  type CommandCenterDestination,
  planGoalToCollabTarget,
  projectChipToCollabTarget,
  switchViewTarget,
} from "./contextRouting"
import { GoalDetailPanel } from "./GoalDetailPanel"
import { GoalTreePanel } from "./GoalTreePanel"
import {
  consumeCollabReturnFlag,
  currentQuarter,
  deriveQuarterOptions,
  partitionPlanTree,
  planKeys,
  resolveSelectedPlanGoal,
} from "./planUtils"

type Dlg = {
  open: boolean
  kind: PlanGoalKind
  editing?: PlanGoalNodeOut | PlanGoalDetailOut
}

export function PlanWorkspace(p: {
  orgId: string
  currentUserId?: string
  roles?: readonly string[]
  managedDepartmentIds?: readonly string[]
  goalId?: string
  quarter?: string
  q?: string
  overview?: boolean
  focusDocs?: boolean
  onUpdateSearch: (next: { quarter?: string; q?: string }) => void
  onNavigate: (dest: CommandCenterDestination) => void
}) {
  const { t, tp } = usePlanI18n()
  const qc = useQueryClient()
  const [dlg, setDlg] = useState<Dlg>({ open: false, kind: "objective" })
  const [err, setErr] = useState<string | null>(null)
  const [fromCollab, setFromCollab] = useState(false)
  const hasFilters = Boolean(p.quarter || p.q)
  const shared = { quarter: p.quarter, q: p.q }
  const collabQ = p.quarter ? { quarter: p.quarter } : undefined
  const goGoal = (id: string, s?: { quarter?: string; q?: string }) =>
    p.onNavigate({
      to: "/plan/goal/$goalId",
      params: { goalId: id },
      search: s,
      href: buildHref(`/plan/goal/${encodeURIComponent(id)}`, s),
    })

  useEffect(() => {
    try {
      setFromCollab(consumeCollabReturnFlag(sessionStorage, p.goalId))
    } catch {}
  }, [p.goalId])

  const fetchTree = (query?: { quarter?: string; q?: string }) =>
    CS.listPlanGoals({ path: { org_id: p.orgId }, query }).then((r) => r.data)
  const baseQ = useQuery({
    queryKey: planKeys.tree(p.orgId),
    queryFn: () => fetchTree(),
  })
  const filtQ = useQuery({
    queryKey: planKeys.tree(p.orgId, p.quarter, p.q),
    enabled: hasFilters,
    placeholderData: keepPreviousData,
    queryFn: () =>
      fetchTree({ quarter: p.quarter || undefined, q: p.q || undefined }),
  })

  const baseItems = baseQ.data?.items ?? []
  const visItems = hasFilters ? (filtQ.data?.items ?? []) : baseItems
  const { northStars: baseNs, objectives: baseObjs } =
    partitionPlanTree(baseItems)
  const { northStars: visNs, objectives: visObjs } = partitionPlanTree(visItems)
  const { selectedId, requestedMissing } = resolveSelectedPlanGoal(
    baseItems,
    p.goalId,
    {
      overview: p.overview,
      fallbackItems: visItems,
    },
  )
  const selSum = [...baseNs, ...baseObjs].find((g) => g.id === selectedId)
  const detQ = useQuery({
    queryKey: planKeys.detail(p.orgId, selectedId ?? ""),
    enabled: Boolean(selectedId),
    queryFn: () =>
      CS.getPlanGoalDetail({
        path: { org_id: p.orgId, plan_goal_id: selectedId! },
      }).then((r) => r.data),
  })

  const inv = () => qc.invalidateQueries({ queryKey: collabKeys.all(p.orgId) })
  const saveGoal = useMutation({
    mutationFn: async (fd: FormData) => {
      const body = {
        title: String(fd.get("title") ?? "").trim(),
        description: String(fd.get("description") ?? "").trim(),
        ...(dlg.kind === "objective"
          ? { quarter: String(fd.get("quarter") ?? "").trim() || null }
          : {}),
      }
      const r = dlg.editing
        ? await CS.updatePlanGoal({
            path: { org_id: p.orgId, plan_goal_id: dlg.editing.id },
            body,
          })
        : await CS.createPlanGoal({
            path: { org_id: p.orgId },
            body: {
              kind: dlg.kind,
              parent_id:
                dlg.kind === "objective" ? (baseNs[0]?.id ?? null) : null,
              quarter: null,
              ...body,
            },
          })
      return r.data
    },
    onSuccess: async (saved) => {
      await inv()
      toast.success(tp(dlg.editing ? "goalUpdated" : "goalCreated"))
      const created = !dlg.editing
      setDlg((s) => ({ ...s, open: false }))
      setErr(null)
      const nextQ =
        saved.quarter && p.quarter && saved.quarter !== p.quarter
          ? saved.quarter
          : p.quarter
      if (created || nextQ !== p.quarter) {
        goGoal(
          created ? saved.id : (p.goalId ?? saved.id),
          nextQ ? { quarter: nextQ } : undefined,
        )
      }
    },
    onError: (e) => setErr(collabErrorMessage(e, t)),
  })

  const showMissing = Boolean(baseQ.data && requestedMissing)
  const loading =
    baseQ.isPending || (hasFilters && filtQ.isPending && !filtQ.data)
  const treeErr = baseQ.isError || (hasFilters && filtQ.isError)
  const clearS = { ...shared, overview: "1" as const }
  const ovEmpty = Boolean(p.overview && baseItems.length > 0)

  return (
    <WorkspacePage className="space-y-4">
      <CommandCenterTopbar
        activeView="plan"
        quarter={p.quarter}
        quarters={deriveQuarterOptions({
          availableQuarters: baseQ.data?.available_quarters,
          projects: detQ.data?.projects,
        })}
        searchQuery={p.q}
        onQuarterChange={(next) =>
          p.onUpdateSearch({ quarter: next || undefined, q: p.q })
        }
        onSearchQueryChange={(next) =>
          p.onUpdateSearch({ quarter: p.quarter, q: next || undefined })
        }
        contextChip={
          selectedId
            ? {
                kind: "goal",
                id: selectedId,
                label: selSum?.title ?? selectedId,
              }
            : null
        }
        onClearContext={() =>
          p.onNavigate({
            to: "/plan",
            search: clearS,
            href: buildHref("/plan", clearS),
          })
        }
        onSwitchView={(view) =>
          p.onNavigate(
            switchViewTarget(view, {
              view: "plan",
              selectedPlanGoalId: selectedId,
              quarter: p.quarter,
            }),
          )
        }
      />
      {showMissing && (
        <Alert data-testid="plan-goal-not-found">
          <AlertDescription>{tp("notFoundFallback")}</AlertDescription>
        </Alert>
      )}
      {loading ? (
        <ProfileLoading />
      ) : treeErr ? (
        <ProfileError
          retry={() => {
            void baseQ.refetch()
            if (hasFilters) void filtQ.refetch()
          }}
        />
      ) : (
        <div className="grid gap-4 lg:grid-cols-[360px_1fr]">
          <GoalTreePanel
            northStars={visNs.length ? visNs : baseNs}
            objectives={visObjs}
            selectedGoalId={selectedId}
            hasFilters={hasFilters}
            onSelectGoal={(id) => goGoal(id, shared)}
            onNorthStarAction={(g) =>
              setDlg({ open: true, kind: "north_star", editing: g })
            }
            onCreateObjective={() => setDlg({ open: true, kind: "objective" })}
            onClearFilters={() => p.onUpdateSearch({})}
          />
          <div className="min-w-0">
            {!selectedId ? (
              <div className="space-y-3 rounded-lg border border-dashed border-surface-border bg-surface p-8 text-center text-sm text-muted-foreground">
                <p>
                  {t(
                    ovEmpty
                      ? "collab.commandCenter.planShellOverview"
                      : "collab.plan.emptyTree",
                  )}
                </p>
                {ovEmpty && (
                  <Button
                    type="button"
                    size="sm"
                    onClick={() =>
                      p.onNavigate(
                        switchViewTarget("collab", {
                          view: "plan",
                          quarter: p.quarter,
                        }),
                      )
                    }
                  >
                    {t("collab.commandCenter.goToCollab")}
                  </Button>
                )}
              </div>
            ) : detQ.isPending ? (
              <ProfileLoading />
            ) : detQ.isError ? (
              <ProfileError retry={() => detQ.refetch()} />
            ) : (
              <GoalDetailPanel
                orgId={p.orgId}
                currentUserId={p.currentUserId}
                roles={p.roles}
                managedDepartmentIds={p.managedDepartmentIds}
                goal={detQ.data}
                highlightDocs={Boolean(p.focusDocs || fromCollab)}
                onGoToCollab={(id) =>
                  p.onNavigate(planGoalToCollabTarget(id, collabQ))
                }
                onOpenProject={(pid) =>
                  p.onNavigate(projectChipToCollabTarget(pid, collabQ))
                }
                onEditGoal={(g) =>
                  setDlg({ open: true, kind: g.kind, editing: g })
                }
              />
            )}
          </div>
        </div>
      )}
      <PlanFormDialog
        open={dlg.open}
        onOpenChange={(v) => {
          if (!v) setErr(null)
          setDlg((s) => ({ ...s, open: v }))
        }}
        testId="plan-goal-dialog"
        title={tp(
          dlg.editing
            ? "editGoalBtn"
            : dlg.kind === "north_star"
              ? "newNorthStarBtn"
              : "newObjectiveBtn",
        )}
        submitLabel={t("common.actions.save")}
        pending={saveGoal.isPending}
        errMsg={err}
        formKey={`${dlg.kind}-${dlg.editing?.id ?? "new"}`}
        onSubmit={(fd) => {
          if (!String(fd.get("title") ?? "").trim())
            return setErr(tp("errTitleRequired"))
          setErr(null)
          saveGoal.mutate(fd)
        }}
      >
        <PlanField
          label={tp("objectiveTitleLabel")}
          name="title"
          defaultValue={dlg.editing?.title ?? ""}
          required
        />
        {dlg.kind === "objective" && (
          <PlanField
            label={tp("objectiveQuarterLabel")}
            name="quarter"
            defaultValue={dlg.editing?.quarter ?? p.quarter ?? currentQuarter()}
            placeholder={currentQuarter()}
          />
        )}
        <PlanField
          area
          label={tp("objectiveDescLabel")}
          name="description"
          defaultValue={dlg.editing?.description ?? ""}
        />
      </PlanFormDialog>
    </WorkspacePage>
  )
}
