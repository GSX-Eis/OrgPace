import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"
import { toast } from "sonner"
import { CollabService as CS, type DerivedProjectOut } from "@/client"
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
  planGoalId: string
  planGoalTitle?: string
  onOpenProject?: (projectId: string) => void
  onDerived?: (res: DerivedProjectOut) => void
}) {
  const { t, tp } = usePlanI18n()
  const qc = useQueryClient()
  const [errMsg, setErrMsg] = useState<string | null>(null)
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
      <PlanField
        label={tp("deriveInitialWorkLabel")}
        name="initial_work_title"
        placeholder={tp("deriveInitialWorkPlaceholder")}
      />
    </PlanFormDialog>
  )
}
