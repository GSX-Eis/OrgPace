import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect, useState } from "react"
import { toast } from "sonner"
import {
  type CollaboratorCandidateOut,
  CollabService as CS,
  type DerivedProjectOut,
} from "@/client"
import {
  collabErrorMessage,
  collabKeys,
  localIsoDate,
} from "@/components/Collab/CollabWorkbench"
import { PlanField, PlanFormDialog, usePlanI18n } from "./ArchiveDecisionModal"
import { validateDeriveProjectForm } from "./planUtils"

export function DeriveProjectModal(p: {
  open: boolean
  onOpenChange: (open: boolean) => void
  orgId: string
  currentUserId?: string
  roles?: readonly string[]
  managedDepartmentIds?: readonly string[]
  planGoalId: string
  planGoalTitle?: string
  onOpenProject?: (projectId: string) => void
  onDerived?: (res: DerivedProjectOut) => void
}) {
  const { t, tp } = usePlanI18n()
  const qc = useQueryClient()
  const [errMsg, setErrMsg] = useState<string | null>(null)
  const [ownerUserId, setOwnerUserId] = useState("")
  useEffect(() => {
    if (p.open) setOwnerUserId("")
  }, [p.open])

  const candidatesQ = useQuery({
    queryKey: ["collab", p.orgId, "collaborator-candidates"] as const,
    queryFn: async () =>
      (await CS.listCollaboratorCandidates({ path: { org_id: p.orgId } })).data,
    enabled: p.open,
  })
  const roles = p.roles ?? []
  const managedSet = new Set(p.managedDepartmentIds ?? [])
  const allow = (c: CollaboratorCandidateOut) =>
    Boolean(c.user_id) &&
    (roles.includes("org_admin") ||
      c.user_id === p.currentUserId ||
      (roles.includes("dept_manager") &&
        Boolean(c.department_id && managedSet.has(c.department_id))))
  const ownerOptions = Array.from(
    new Map(
      (candidatesQ.data ?? [])
        .filter((c): c is CollaboratorCandidateOut & { user_id: string } =>
          allow(c),
        )
        .map((c) => [c.user_id, c]),
    ).values(),
  )
  const selfInOptions = Boolean(
    p.currentUserId && ownerOptions.some((c) => c.user_id === p.currentUserId),
  )
  const effectiveOwnerId =
    ownerUserId || (selfInOptions ? (p.currentUserId ?? "") : "")

  const m = useMutation({
    mutationFn: async (fd: FormData) =>
      (
        await CS.deriveProjectFromPlanGoal({
          path: { org_id: p.orgId, plan_goal_id: p.planGoalId },
          body: {
            title: String(fd.get("title") ?? "").trim(),
            target_start: String(fd.get("target_start") ?? ""),
            target_end: String(fd.get("target_end") ?? ""),
            initial_work_title:
              String(fd.get("initial_work_title") ?? "").trim() || null,
            owner_user_id:
              String(fd.get("owner_user_id") ?? effectiveOwnerId).trim() ||
              null,
          },
        })
      ).data,
    onSuccess: async (res) => {
      await qc.invalidateQueries({ queryKey: collabKeys.all(p.orgId) })
      toast.success(
        tp("deriveSuccess", { title: res.project.title }),
        p.onOpenProject
          ? {
              action: {
                label: tp("openProjectLane"),
                onClick: () => p.onOpenProject?.(res.project.id),
              },
            }
          : undefined,
      )
      p.onDerived?.(res)
      p.onOpenChange(false)
    },
    onError: (err) => setErrMsg(collabErrorMessage(err, t)),
  })

  return (
    <PlanFormDialog
      open={p.open}
      onOpenChange={(v) => {
        if (!v) setErrMsg(null)
        p.onOpenChange(v)
      }}
      testId="derive-project-modal"
      title={tp("deriveModalTitle")}
      subtitle={
        p.planGoalTitle && tp("deriveModalSubtitle", { title: p.planGoalTitle })
      }
      submitLabel={tp("deriveSubmit")}
      pending={m.isPending}
      errMsg={errMsg}
      onSubmit={(fd) => {
        const vErr = validateDeriveProjectForm({
          title: String(fd.get("title") ?? ""),
          targetStart: String(fd.get("target_start") ?? ""),
          targetEnd: String(fd.get("target_end") ?? ""),
        })
        if (vErr) return setErrMsg(t(vErr))
        setErrMsg(null)
        m.mutate(fd)
      }}
    >
      <PlanField
        label={tp("deriveTitleLabel")}
        name="title"
        placeholder={tp("deriveTitlePlaceholder")}
        required
      />
      <div className="grid grid-cols-2 gap-3">
        <PlanField
          label={t("collab.goalStart")}
          name="target_start"
          type="date"
          defaultValue={localIsoDate(0)}
          required
        />
        <PlanField
          label={t("collab.goalEnd")}
          name="target_end"
          type="date"
          defaultValue={localIsoDate(28)}
          required
        />
      </div>
      <label className="block space-y-1">
        <span className="block font-medium">{tp("deriveOwnerLabel")}</span>
        <select
          name="owner_user_id"
          aria-label={tp("deriveOwnerLabel")}
          data-testid="derive-project-owner-select"
          value={effectiveOwnerId}
          onChange={(e) => setOwnerUserId(e.target.value)}
          className="block h-9 w-full rounded-md border border-input bg-background px-2 text-xs"
        >
          {!selfInOptions && <option value="">{tp("deriveOwnerSelf")}</option>}
          {ownerOptions.map((c) => (
            <option key={c.user_id} value={c.user_id}>
              {c.department_name
                ? `${c.display_name} (${c.department_name})`
                : c.display_name}
            </option>
          ))}
        </select>
      </label>
      <PlanField
        label={tp("deriveInitialWorkLabel")}
        name="initial_work_title"
        placeholder={tp("deriveInitialWorkPlaceholder")}
      />
    </PlanFormDialog>
  )
}
