import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  CapabilitiesService,
  CollabService,
  type GoalCommitmentOut,
  type GoalWorkOut,
} from "@/client"
import {
  collabErrorMessage,
  collabKeys,
} from "@/components/Collab/CollabWorkbench"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"

export function WorkFeedbackModal({
  orgId,
  goalId,
  work,
  commitments,
  open,
  onOpenChange,
  onSubmitted,
}: {
  orgId: string
  goalId: string
  work: GoalWorkOut
  commitments: GoalCommitmentOut[]
  open: boolean
  onOpenChange: (o: boolean) => void
  onSubmitted?: () => void
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [selectedCid, setSelectedCid] = useState(() => commitments[0]?.id ?? "")
  const [completedIds, setCompletedIds] = useState<Set<string>>(() => new Set())
  const [formErr, setFormErr] = useState<string | null>(null)
  const cmt = commitments.find((c) => c.id === selectedCid) ?? null
  const canAct = Boolean(
    cmt?.id && (cmt.can_complete || cmt.can_submit_feedback),
  )
  const defaultCaps = (work.required_capabilities ?? [])
    .map((r) => (typeof r.key === "string" ? r.key : ""))
    .filter(Boolean)

  const dictQ = useQuery({
    queryKey: ["assignment-feedback-capabilities", orgId],
    enabled: open,
    queryFn: async () =>
      (await CapabilitiesService.readCapabilities({ path: { org_id: orgId } }))
        .data.data,
  })

  const mut = useMutation({
    mutationFn: async (v: {
      cid: string
      needComplete: boolean
      text: string
      capability_keys: string[]
    }) => {
      if (v.needComplete) {
        await CollabService.completeCollabCommitment({
          path: { org_id: orgId, commitment_id: v.cid },
        })
        setCompletedIds((prev) => new Set([...prev, v.cid]))
      }
      await CollabService.createCommitmentFeedback({
        path: { org_id: orgId, commitment_id: v.cid },
        body: { text: v.text, capability_keys: v.capability_keys },
      })
    },
    onSuccess: async () => {
      setFormErr(null)
      toast.success(t("collab.feedbackSubmitted"))
      await Promise.all([
        qc.invalidateQueries({ queryKey: collabKeys.goal(orgId, goalId) }),
        qc.invalidateQueries({ queryKey: collabKeys.goals(orgId) }),
      ])
      onOpenChange(false)
      onSubmitted?.()
    },
    onError: (err) => {
      void qc.invalidateQueries({ queryKey: collabKeys.goal(orgId, goalId) })
      void qc.invalidateQueries({ queryKey: collabKeys.goals(orgId) })
      setFormErr(collabErrorMessage(err, t) ?? t("common.errors.fallback"))
    },
  })

  const onSubmit = (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    if (!cmt?.id || !canAct)
      return setFormErr(t("collab.planCanvas.feedbackTargetUnavailable"))
    const fd = new FormData(e.currentTarget)
    const text = String(fd.get("feedback") ?? "").trim()
    const keys = fd.getAll("capability").map(String)
    if (text.length < 20 || text.length > 500)
      return setFormErr(t("collab.errFeedbackLength"))
    if (keys.length === 0)
      return setFormErr(t("collab.errFeedbackCapabilities"))
    setFormErr(null)
    mut.mutate({
      cid: cmt.id,
      needComplete: Boolean(cmt.can_complete && !completedIds.has(cmt.id)),
      text,
      capability_keys: keys,
    })
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent data-testid="work-feedback-modal" className="max-w-md">
        <DialogHeader>
          <DialogTitle>
            {t("collab.planCanvas.feedbackModalTitle", { work: work.title })}
          </DialogTitle>
        </DialogHeader>
        <form onSubmit={onSubmit} className="space-y-3 text-xs">
          {commitments.length > 1 ? (
            <label className="block space-y-1">
              <span className="font-medium">
                {t("collab.planCanvas.feedbackTargetMember")}
              </span>
              <select
                value={cmt?.id ?? ""}
                data-testid="work-feedback-member-select"
                onChange={(e) => {
                  setSelectedCid(e.target.value)
                  setFormErr(null)
                }}
                className="h-8 w-full rounded border bg-background px-2 text-xs"
              >
                {!cmt && (
                  <option value="" disabled>
                    {t("collab.planCanvas.feedbackTargetSelect")}
                  </option>
                )}
                {commitments.map((c) => (
                  <option key={c.id} value={c.id ?? ""}>
                    {c.employee_name || t("collab.redactedPerson")}
                  </option>
                ))}
              </select>
            </label>
          ) : cmt ? (
            <p className="text-muted-foreground">
              {t("collab.planCanvas.feedbackTargetMember")}：
              <span className="font-medium text-foreground">
                {cmt.employee_name || t("collab.redactedPerson")}
              </span>
            </p>
          ) : (
            <p className="text-destructive">
              {t("collab.planCanvas.feedbackTargetUnavailable")}
            </p>
          )}
          {!canAct && cmt && !formErr && (
            <p className="text-destructive">
              {t("collab.planCanvas.feedbackTargetUnavailable")}
            </p>
          )}
          <label className="block space-y-1">
            <span>{t("collab.feedbackLabel")}</span>
            <textarea
              name="feedback"
              required
              minLength={20}
              maxLength={500}
              data-testid="work-feedback-textarea"
              className="min-h-20 w-full rounded border bg-background p-2 text-xs"
            />
          </label>
          <fieldset className="grid gap-1.5 sm:grid-cols-2">
            <legend className="mb-1 text-muted-foreground">
              {t("collab.feedbackCapabilities")}
            </legend>
            {(dictQ.data ?? []).map(({ key, name }) => (
              <label key={key} className="flex items-center gap-1.5">
                <input
                  type="checkbox"
                  name="capability"
                  value={key}
                  defaultChecked={defaultCaps.includes(key)}
                />
                <span>{name}</span>
              </label>
            ))}
          </fieldset>
          {formErr && (
            <p role="alert" className="text-destructive">
              {formErr}
            </p>
          )}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => onOpenChange(false)}
            >
              {t("common.actions.cancel")}
            </Button>
            <Button
              type="submit"
              size="sm"
              data-testid="work-feedback-submit-btn"
              disabled={!dictQ.isSuccess || mut.isPending || !canAct}
            >
              {t("collab.feedbackSubmitBtn")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
