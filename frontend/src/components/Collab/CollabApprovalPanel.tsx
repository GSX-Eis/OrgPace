import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect, useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  CapabilitiesService,
  CollabService,
  type FeedbackInput,
  type GoalCommitmentOut,
  type GoalDetail,
  type GoalWorkOut,
  type PatchOut,
} from "@/client"
import { SectionCard } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import useAuth from "@/hooks/useAuth"
import { useOrg } from "@/hooks/useOrg"
import { cn } from "@/lib/utils"
import {
  approvalDecisionLabel,
  collabErrorMessage,
  collabKeys,
  collabLabel,
  patchFailReasonText,
  patchOpSummary,
  visibleRejectionReason,
} from "./plainLabels"

const alertCls =
  "rounded-lg border border-destructive/40 p-3 text-sm text-destructive"

export function partitionPatches(
  pendingPatches: readonly PatchOut[],
  allPatches: readonly PatchOut[],
  userId?: string | null,
): { pending: PatchOut[]; proposed: PatchOut[]; other: PatchOut[] } {
  const pendingIds = new Set(pendingPatches.map((p) => p.id))
  const proposed = allPatches.filter((p) => p.proposed_by_user_id === userId)
  const proposedIds = new Set(proposed.map((p) => p.id))
  const other = allPatches.filter(
    (p) => !pendingIds.has(p.id) && !proposedIds.has(p.id),
  )
  return { pending: [...pendingPatches], proposed, other }
}

export function filterFeedbackCommitments(
  commitments: readonly GoalCommitmentOut[] | undefined,
  canManage: boolean,
  selfEmployeeId?: string | null,
): Array<GoalCommitmentOut & { id: string }> {
  if (!canManage || !commitments?.length) return []
  return commitments.filter(
    (c): c is GoalCommitmentOut & { id: string } =>
      c.status === "done" &&
      typeof c.id === "string" &&
      !c.person_redacted &&
      c.employee_id !== selfEmployeeId,
  )
}

export function extractWorkCapabilityKeys(
  works: readonly GoalWorkOut[] | undefined,
  workId: string,
): string[] {
  const work = works?.find((w) => w.id === workId)
  if (!work?.required_capabilities?.length) return []
  const keys: string[] = []
  for (const item of work.required_capabilities) {
    if (typeof item?.key === "string" && item.key) keys.push(item.key)
  }
  return keys
}

export function CollabApprovalPanel({
  orgId,
  goalId,
  goalDetail,
  highlightPatchId,
  onLocateGoal,
  onRefresh,
}: {
  orgId: string
  goalId?: string
  goalDetail?: GoalDetail
  highlightPatchId?: string
  onLocateGoal?: (goalId: string) => void
  onRefresh?: () => Promise<void>
}) {
  const { t } = useTranslation()
  const { user } = useAuth()
  const { roles, employeeId } = useOrg()
  const client = useQueryClient()
  const [rejectingId, setRejectingId] = useState<string | null>(null)
  const [rejectReason, setRejectReason] = useState("")

  const pendingQuery = useQuery({
    queryKey: collabKeys.patches(orgId, goalId, true),
    queryFn: async () =>
      (
        await CollabService.listCollabPatches({
          path: { org_id: orgId },
          query: { goal_id: goalId ?? null, pending_for_me: true },
        })
      ).data,
  })
  const allQuery = useQuery({
    queryKey: collabKeys.patches(orgId, goalId, false),
    queryFn: async () =>
      (
        await CollabService.listCollabPatches({
          path: { org_id: orgId },
          query: { goal_id: goalId ?? null },
        })
      ).data,
  })

  const pendingPatches = pendingQuery.data ?? []
  const allPatches = allQuery.data ?? []
  const { pending, proposed, other } = partitionPatches(
    pendingPatches,
    allPatches,
    user?.id,
  )
  const patchInCurrentGoal =
    !!highlightPatchId &&
    (pending.some((p) => p.id === highlightPatchId) ||
      allPatches.some((p) => p.id === highlightPatchId))
  const focusQuery = useQuery({
    queryKey: collabKeys.patch(orgId, highlightPatchId ?? ""),
    queryFn: async () =>
      (
        await CollabService.getCollabPatchDetail({
          path: { org_id: orgId, patch_id: highlightPatchId! },
        })
      ).data,
    enabled:
      !!highlightPatchId &&
      pendingQuery.isSuccess &&
      allQuery.isSuccess &&
      !patchInCurrentGoal,
    retry: false,
  })

  useEffect(() => {
    const targetGoalId = focusQuery.data?.goal_id
    if (targetGoalId && targetGoalId !== goalId && onLocateGoal) {
      onLocateGoal(targetGoalId)
    }
  }, [focusQuery.data?.goal_id, goalId, onLocateGoal])

  const refresh = async () => {
    if (onRefresh) await onRefresh()
    else await client.invalidateQueries({ queryKey: collabKeys.all(orgId) })
  }

  const decide = useMutation({
    mutationFn: (v: {
      patchId: string
      decision: "approved" | "rejected"
      reason?: string | null
    }) =>
      CollabService.decideCollabPatch({
        path: { org_id: orgId, patch_id: v.patchId },
        body: { decision: v.decision, reason: v.reason ?? null },
      }),
    onSuccess: async () => {
      setRejectingId(null)
      setRejectReason("")
      toast.success(t("collab.decidedToast"))
      await refresh()
    },
  })
  const withdraw = useMutation({
    mutationFn: (patchId: string) =>
      CollabService.withdrawCollabPatch({
        path: { org_id: orgId, patch_id: patchId },
      }),
    onSuccess: async () => {
      toast.success(t("collab.withdrawnToast"))
      await refresh()
    },
  })
  const submitDecision = (v: {
    patchId: string
    decision: "approved" | "rejected"
    reason?: string | null
  }) => {
    withdraw.reset()
    decide.mutate(v)
  }
  const submitWithdraw = (patchId: string) => {
    decide.reset()
    withdraw.mutate(patchId)
  }

  if (pendingQuery.isPending || allQuery.isPending) return <ProfileLoading />
  if (pendingQuery.isError || allQuery.isError) {
    return (
      <ProfileError
        retry={() => {
          void pendingQuery.refetch()
          void allQuery.refetch()
        }}
      />
    )
  }

  const isAdmin = roles.includes("org_admin")
  const manages = isAdmin || roles.includes("dept_manager")
  const doneCommitments = filterFeedbackCommitments(
    goalDetail?.commitments,
    manages,
    employeeId,
  )
  const mutErr = collabErrorMessage(decide.error ?? withdraw.error, t)

  const renderCard = (patch: PatchOut, actionable: boolean) => {
    const isHighlighted = highlightPatchId === patch.id
    const canWithdraw =
      patch.status === "pending" &&
      (patch.proposed_by_user_id === user?.id || isAdmin)
    const isRejecting = rejectingId === patch.id
    const failText = patchFailReasonText(patch.fail_reason, t)
    const reasons = (patch.approvals ?? [])
      .map((a) => visibleRejectionReason(a))
      .filter((r): r is string => r !== null)

    return (
      <li
        key={patch.id}
        ref={
          isHighlighted
            ? (el) => {
                el?.scrollIntoView?.({ block: "nearest" })
              }
            : undefined
        }
        data-patch-id={patch.id}
        data-highlighted={isHighlighted ? "true" : undefined}
        aria-current={isHighlighted ? "true" : undefined}
        className={cn(
          "space-y-2 rounded-lg border border-surface-border bg-background p-3",
          isHighlighted && "ring-2 ring-primary",
        )}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-sm">
              {collabLabel(patch.kind)}
            </span>
            <Badge variant="outline">{collabLabel(patch.status)}</Badge>
            {failText && <Badge variant="secondary">{failText}</Badge>}
            {patch.goal_title && (
              <span className="text-xs text-muted-foreground">
                {patch.goal_title}
              </span>
            )}
          </div>
          <span className="text-xs text-muted-foreground">
            {t("collab.proposedBy", {
              name: patch.proposed_by_name || t("collab.unknownProposer"),
            })}
          </span>
        </div>
        {!!patch.ops?.length && (
          <ul className="list-disc space-y-0.5 pl-4 text-xs text-muted-foreground">
            {patch.ops.map((op, i) => (
              <li key={i}>{patchOpSummary(op)}</li>
            ))}
          </ul>
        )}
        {!!patch.approvals?.length && (
          <div className="flex flex-wrap gap-1.5">
            {patch.approvals.map((a, i) => {
              const redacted = Boolean(
                a.is_redacted || a.decision === "not_reached",
              )
              const roleBase = collabLabel(a.approval_role)
              const role =
                !redacted && a.subject_employee_name
                  ? t("collab.approvalRoleFor", {
                      role: roleBase,
                      name: a.subject_employee_name,
                    })
                  : roleBase
              return (
                <Badge key={a.id ?? i} variant="secondary">
                  {t("collab.approvalLine", {
                    role,
                    status: approvalDecisionLabel(a.decision, a.is_redacted),
                  })}
                </Badge>
              )
            })}
          </div>
        )}
        {reasons.map((reason, idx) => (
          <p key={idx} className="text-xs text-muted-foreground">
            {t("collab.rejectionReason", { reason })}
          </p>
        ))}
        {(actionable || canWithdraw) && (
          <div className="flex flex-wrap gap-2">
            {actionable && (
              <>
                <Button
                  size="sm"
                  disabled={decide.isPending}
                  onClick={() =>
                    submitDecision({
                      patchId: patch.id,
                      decision: "approved",
                    })
                  }
                >
                  {t("collab.approveBtn")}
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={decide.isPending}
                  onClick={() => {
                    decide.reset()
                    withdraw.reset()
                    setRejectingId(isRejecting ? null : patch.id)
                    setRejectReason("")
                  }}
                >
                  {t("collab.rejectBtn")}
                </Button>
              </>
            )}
            {canWithdraw && (
              <Button
                size="sm"
                variant="ghost"
                disabled={withdraw.isPending}
                onClick={() => submitWithdraw(patch.id)}
              >
                {t("collab.withdrawBtn")}
              </Button>
            )}
          </div>
        )}
        {isRejecting && (
          <form
            className="space-y-2 rounded-md border border-surface-border bg-muted/30 p-3"
            onSubmit={(e) => {
              e.preventDefault()
              submitDecision({
                patchId: patch.id,
                decision: "rejected",
                reason: rejectReason.trim() || null,
              })
            }}
          >
            <p
              role="note"
              className="rounded-md border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs font-medium text-emerald-800 dark:text-emerald-200"
            >
              {t("collab.rejectPrivacyNotice")}
            </p>
            <label className="block space-y-1 text-xs">
              <span>{t("collab.rejectReasonLabel")}</span>
              <textarea
                value={rejectReason}
                onChange={(e) => setRejectReason(e.target.value)}
                maxLength={500}
                className="block min-h-16 w-full rounded-md border bg-background p-2 text-sm"
              />
            </label>
            <div className="flex gap-2">
              <Button
                size="sm"
                variant="destructive"
                type="submit"
                disabled={decide.isPending}
              >
                {t("collab.confirmRejectBtn")}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                type="button"
                onClick={() => setRejectingId(null)}
              >
                {t("common.actions.cancel")}
              </Button>
            </div>
          </form>
        )}
      </li>
    )
  }

  const sections: Array<{
    key: string
    title: string
    items: PatchOut[]
    empty: string
    actionable: boolean
  }> = [
    ...(focusQuery.data && !patchInCurrentGoal
      ? [
          {
            key: "focused",
            title: t("collab.focusedSection"),
            items: [focusQuery.data],
            empty: "",
            actionable: false,
          },
        ]
      : []),
    {
      key: "pending",
      title: t("collab.pendingSection"),
      items: pending,
      empty: t("collab.emptyPending"),
      actionable: true,
    },
    {
      key: "proposed",
      title: t("collab.proposedSection"),
      items: proposed,
      empty: t("collab.emptyProposed"),
      actionable: false,
    },
    ...(other.length > 0
      ? [
          {
            key: "other",
            title: t("collab.otherSection"),
            items: other,
            empty: "",
            actionable: false,
          },
        ]
      : []),
  ]

  return (
    <div className="space-y-4">
      {mutErr && (
        <p role="alert" className={alertCls}>
          {mutErr}
        </p>
      )}
      {sections.map((sec) => (
        <SectionCard key={sec.key} className="space-y-3">
          <h3 className="text-sm font-semibold">{sec.title}</h3>
          {sec.items.length === 0 ? (
            <p className="text-sm text-muted-foreground">{sec.empty}</p>
          ) : (
            <ul className="space-y-2">
              {sec.items.map((p) => renderCard(p, sec.actionable))}
            </ul>
          )}
        </SectionCard>
      ))}
      {doneCommitments.length > 0 && (
        <SectionCard className="space-y-3">
          <h3 className="text-sm font-semibold">
            {t("collab.feedbackSection")}
          </h3>
          <ul className="space-y-2">
            {doneCommitments.map((c) => (
              <CommitmentFeedbackCard
                key={c.id}
                orgId={orgId}
                commitment={c}
                workTitle={
                  goalDetail?.works?.find((w) => w.id === c.work_id)?.title
                }
                defaultKeys={extractWorkCapabilityKeys(
                  goalDetail?.works,
                  c.work_id,
                )}
                onSubmitted={refresh}
              />
            ))}
          </ul>
        </SectionCard>
      )}
    </div>
  )
}

function CommitmentFeedbackCard({
  orgId,
  commitment,
  workTitle,
  defaultKeys,
  onSubmitted,
}: {
  orgId: string
  commitment: GoalCommitmentOut & { id: string }
  workTitle?: string
  defaultKeys: string[]
  onSubmitted: () => Promise<void>
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [formErr, setFormErr] = useState<string | null>(null)
  const dict = useQuery({
    queryKey: ["assignment-feedback-capabilities", orgId],
    queryFn: async () =>
      (await CapabilitiesService.readCapabilities({ path: { org_id: orgId } }))
        .data.data,
    enabled: open,
  })
  const submit = useMutation({
    mutationFn: (body: FeedbackInput) =>
      CollabService.createCommitmentFeedback({
        path: { org_id: orgId, commitment_id: commitment.id },
        body,
      }),
    onSuccess: async () => {
      setOpen(false)
      setFormErr(null)
      toast.success(t("collab.feedbackSubmitted"))
      await onSubmitted()
    },
  })
  const errMsg = formErr ?? collabErrorMessage(dict.error ?? submit.error, t)
  return (
    <li className="space-y-2 rounded-lg border border-surface-border bg-background p-3">
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <div className="space-y-0.5">
          <p className="font-medium">
            {commitment.employee_name || t("collab.redactedPerson")}
            {workTitle ? ` · ${workTitle}` : ""}
          </p>
          {commitment.start_date && commitment.end_date && (
            <p className="text-xs text-muted-foreground">
              {t("collab.allocationSummary", {
                percent: commitment.allocation_percent ?? 0,
                start: commitment.start_date,
                end: commitment.end_date,
              })}
            </p>
          )}
        </div>
        {!open && !submit.isSuccess && (
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              setFormErr(null)
              submit.reset()
              setOpen(true)
            }}
          >
            {t("collab.feedbackBtn")}
          </Button>
        )}
        {submit.isSuccess && (
          <span className="text-xs text-muted-foreground">
            {t("collab.feedbackSubmitted")}
          </span>
        )}
      </div>
      {open && (
        <form
          aria-label={t("collab.feedbackFormAria")}
          className="space-y-2"
          onSubmit={(e) => {
            e.preventDefault()
            const fd = new FormData(e.currentTarget)
            const text = String(fd.get("feedback") ?? "").trim()
            const capabilityKeys = fd.getAll("capability").map(String)
            if (text.length < 20 || text.length > 500) {
              setFormErr(t("collab.errFeedbackLength"))
              return
            }
            if (capabilityKeys.length === 0) {
              setFormErr(t("collab.errFeedbackCapabilities"))
              return
            }
            setFormErr(null)
            submit.mutate({ text, capability_keys: capabilityKeys })
          }}
        >
          <label className="block space-y-1 text-xs">
            <span>{t("collab.feedbackLabel")}</span>
            <textarea
              name="feedback"
              required
              minLength={20}
              maxLength={500}
              className="block min-h-20 w-full rounded-md border bg-background p-2 text-sm"
            />
          </label>
          <fieldset className="grid gap-1.5 sm:grid-cols-2">
            <legend className="text-xs text-muted-foreground">
              {t("collab.feedbackCapabilities")}
            </legend>
            {dict.data?.map(({ key, name }) => (
              <label key={key} className="flex items-center gap-1.5 text-xs">
                <input
                  type="checkbox"
                  name="capability"
                  value={key}
                  defaultChecked={defaultKeys.includes(key)}
                />
                {name}
              </label>
            ))}
          </fieldset>
          {errMsg && (
            <p role="alert" className={alertCls}>
              {errMsg}
            </p>
          )}
          <div className="flex gap-2">
            <Button
              size="sm"
              type="submit"
              disabled={!dict.isSuccess || submit.isPending}
            >
              {t("collab.feedbackSubmitBtn")}
            </Button>
            <Button
              size="sm"
              type="button"
              variant="ghost"
              onClick={() => {
                setFormErr(null)
                setOpen(false)
              }}
            >
              {t("common.actions.cancel")}
            </Button>
          </div>
        </form>
      )}
    </li>
  )
}
