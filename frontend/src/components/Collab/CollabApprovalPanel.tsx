import { useMutation, useQuery } from "@tanstack/react-query"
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
  type PatchApprovalOut,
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
  collabLabel,
  patchFailReasonText,
  patchOpSummary,
  visibleRejectionReason,
} from "./plainLabels"

const muted = "text-xs text-muted-foreground"
const cardCls =
  "space-y-2 rounded-lg border border-surface-border bg-background p-3"
const errCls =
  "rounded-lg border border-destructive/40 p-3 text-sm text-destructive"
const areaCls =
  "block min-h-16 w-full rounded-md border bg-background p-2 text-sm"
const noteCls =
  "rounded-md border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs font-medium text-emerald-800 dark:text-emerald-200"
const rejBox =
  "space-y-2 rounded-md border border-surface-border bg-muted/30 p-3"

export const partitionPatches = (
  pending: readonly PatchOut[],
  all: readonly PatchOut[],
  userId?: string | null,
) => {
  const pids = new Set(pending.map((p) => p.id))
  const proposed = all.filter((p) => p.proposed_by_user_id === userId)
  const mids = new Set(proposed.map((p) => p.id))
  return {
    pending: [...pending],
    proposed,
    other: all.filter((p) => !pids.has(p.id) && !mids.has(p.id)),
  }
}

export const filterFeedbackCommitments = (
  commitments: readonly GoalCommitmentOut[] | undefined,
  canManage: boolean,
  selfEmployeeId?: string | null,
): Array<GoalCommitmentOut & { id: string }> =>
  canManage && commitments?.length
    ? commitments.filter(
        (c): c is GoalCommitmentOut & { id: string } =>
          c.status === "done" &&
          typeof c.id === "string" &&
          !c.person_redacted &&
          c.employee_id !== selfEmployeeId,
      )
    : []

export const extractWorkCapabilityKeys = (
  works: readonly GoalWorkOut[] | undefined,
  workId: string,
): string[] =>
  works
    ?.find((w) => w.id === workId)
    ?.required_capabilities?.map((x) =>
      typeof x?.key === "string" ? x.key : "",
    )
    .filter(Boolean) ?? []

type Props = {
  orgId: string
  goalId?: string
  goalDetail?: GoalDetail
  highlightPatchId?: string
  formatError: (err: unknown) => string | null
  onLocateGoal?: (goalId: string) => void
  onRefresh: () => Promise<void>
}

export function CollabApprovalPanel({
  orgId,
  goalId,
  goalDetail,
  highlightPatchId,
  formatError,
  onLocateGoal,
  onRefresh,
}: Props) {
  const { t } = useTranslation()
  const { user } = useAuth()
  const { roles, employeeId } = useOrg()
  const [rejId, setRejId] = useState<string | null>(null)
  const [reason, setReason] = useState("")
  const path = { org_id: orgId }
  const qOpts = (mine: boolean) => ({
    queryKey: ["collab", orgId, "patches", goalId ?? "all", mine] as const,
    queryFn: async () =>
      (
        await CollabService.listCollabPatches({
          path,
          query: {
            goal_id: goalId ?? null,
            ...(mine ? { pending_for_me: true } : {}),
          },
        })
      ).data,
  })
  const pendingQ = useQuery(qOpts(true))
  const allQ = useQuery(qOpts(false))
  const { pending, proposed, other } = partitionPatches(
    pendingQ.data ?? [],
    allQ.data ?? [],
    user?.id,
  )
  const inGoal =
    !!highlightPatchId &&
    [...pending, ...(allQ.data ?? [])].some((p) => p.id === highlightPatchId)
  const focusQ = useQuery({
    queryKey: ["collab", orgId, "patch", highlightPatchId ?? ""] as const,
    queryFn: async () =>
      (
        await CollabService.getCollabPatchDetail({
          path: { ...path, patch_id: highlightPatchId! },
        })
      ).data,
    enabled:
      !!highlightPatchId && pendingQ.isSuccess && allQ.isSuccess && !inGoal,
    retry: false,
  })
  useEffect(() => {
    const gid = focusQ.data?.goal_id
    if (gid && gid !== goalId && onLocateGoal) onLocateGoal(gid)
  }, [focusQ.data?.goal_id, goalId, onLocateGoal])

  const decide = useMutation({
    mutationFn: (v: {
      patchId: string
      decision: "approved" | "rejected"
      reason?: string | null
    }) =>
      CollabService.decideCollabPatch({
        path: { ...path, patch_id: v.patchId },
        body: { decision: v.decision, reason: v.reason ?? null },
      }),
    onSuccess: async () => {
      setRejId(null)
      setReason("")
      toast.success(t("collab.decidedToast"))
      await onRefresh()
    },
  })
  const withdraw = useMutation({
    mutationFn: (patchId: string) =>
      CollabService.withdrawCollabPatch({
        path: { ...path, patch_id: patchId },
      }),
    onSuccess: async () => {
      toast.success(t("collab.withdrawnToast"))
      await onRefresh()
    },
  })

  if (pendingQ.isPending || allQ.isPending) return <ProfileLoading />
  if (pendingQ.isError || allQ.isError)
    return (
      <ProfileError
        retry={() => [pendingQ, allQ].forEach((q) => void q.refetch())}
      />
    )

  const isAdmin = roles.includes("org_admin")
  const manages = isAdmin || roles.includes("dept_manager")
  const doneCmts = filterFeedbackCommitments(
    goalDetail?.commitments,
    manages,
    employeeId,
  )
  const mutErr = formatError(decide.error ?? withdraw.error)
  const roleText = (a: PatchApprovalOut) => {
    const rb = collabLabel(a.approval_role)
    return !(a.is_redacted || a.decision === "not_reached") &&
      a.subject_employee_name
      ? t("collab.approvalRoleFor", { role: rb, name: a.subject_employee_name })
      : rb
  }

  const renderCard = (p: PatchOut, actionable: boolean) => {
    const hi = highlightPatchId === p.id
    const canW =
      p.status === "pending" && (p.proposed_by_user_id === user?.id || isAdmin)
    const isRej = rejId === p.id
    const fail = patchFailReasonText(p.fail_reason, t)
    const reasons = (p.approvals ?? [])
      .map(visibleRejectionReason)
      .filter((r): r is string => !!r)
    const act = (d: "approved" | "rejected", r?: string | null) => {
      withdraw.reset()
      decide.mutate({ patchId: p.id, decision: d, reason: r })
    }
    return (
      <li
        key={p.id}
        ref={
          hi ? (el) => el?.scrollIntoView?.({ block: "nearest" }) : undefined
        }
        data-patch-id={p.id}
        data-highlighted={hi ? "true" : undefined}
        aria-current={hi ? "true" : undefined}
        className={cn(cardCls, hi && "ring-2 ring-primary")}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-sm">{collabLabel(p.kind)}</span>
            <Badge variant="outline">{collabLabel(p.status)}</Badge>
            {fail && <Badge variant="secondary">{fail}</Badge>}
            {p.goal_title && <span className={muted}>{p.goal_title}</span>}
          </div>
          <span className={muted}>
            {t("collab.proposedBy", {
              name: p.proposed_by_name || t("collab.unknownProposer"),
            })}
          </span>
        </div>
        {!!p.ops?.length && (
          <ul className={`list-disc space-y-0.5 pl-4 ${muted}`}>
            {p.ops.map((op, i) => (
              <li key={i}>{patchOpSummary(op)}</li>
            ))}
          </ul>
        )}
        {!!p.approvals?.length && (
          <div className="flex flex-wrap gap-1.5">
            {p.approvals.map((a, i) => (
              <Badge key={a.id ?? i} variant="secondary">
                {t("collab.approvalLine", {
                  role: roleText(a),
                  status: approvalDecisionLabel(a.decision, a.is_redacted),
                })}
              </Badge>
            ))}
          </div>
        )}
        {reasons.map((r, i) => (
          <p key={i} className={muted}>
            {t("collab.rejectionReason", { reason: r })}
          </p>
        ))}
        {(actionable || canW) && (
          <div className="flex flex-wrap gap-2">
            {actionable && (
              <>
                <Button
                  size="sm"
                  disabled={decide.isPending}
                  onClick={() => act("approved")}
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
                    setRejId(isRej ? null : p.id)
                    setReason("")
                  }}
                >
                  {t("collab.rejectBtn")}
                </Button>
              </>
            )}
            {canW && (
              <Button
                size="sm"
                variant="ghost"
                disabled={withdraw.isPending}
                onClick={() => {
                  decide.reset()
                  withdraw.mutate(p.id)
                }}
              >
                {t("collab.withdrawBtn")}
              </Button>
            )}
          </div>
        )}
        {isRej && (
          <form
            className={rejBox}
            onSubmit={(e) => {
              e.preventDefault()
              act("rejected", reason.trim() || null)
            }}
          >
            <p role="note" className={noteCls}>
              {t("collab.rejectPrivacyNotice")}
            </p>
            <label className="block space-y-1 text-xs">
              <span>{t("collab.rejectReasonLabel")}</span>
              <textarea
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                maxLength={500}
                className={areaCls}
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
                onClick={() => setRejId(null)}
              >
                {t("common.actions.cancel")}
              </Button>
            </div>
          </form>
        )}
      </li>
    )
  }

  const sections = [
    ...(focusQ.data && !inGoal
      ? [
          [
            "focused",
            "collab.focusedSection",
            [focusQ.data],
            "",
            false,
          ] as const,
        ]
      : []),
    [
      "pending",
      "collab.pendingSection",
      pending,
      "collab.emptyPending",
      true,
    ] as const,
    [
      "proposed",
      "collab.proposedSection",
      proposed,
      "collab.emptyProposed",
      false,
    ] as const,
    ...(other.length > 0
      ? [["other", "collab.otherSection", other, "", false] as const]
      : []),
  ]

  return (
    <div className="space-y-4">
      {mutErr && (
        <p role="alert" className={errCls}>
          {mutErr}
        </p>
      )}
      {sections.map(([k, titleKey, items, emptyKey, act]) => (
        <SectionCard key={k} className="space-y-3">
          <h3 className="text-sm font-semibold">{t(titleKey)}</h3>
          {items.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t(emptyKey)}</p>
          ) : (
            <ul className="space-y-2">
              {items.map((p) => renderCard(p, act))}
            </ul>
          )}
        </SectionCard>
      ))}
      {doneCmts.length > 0 && (
        <SectionCard className="space-y-3">
          <h3 className="text-sm font-semibold">
            {t("collab.feedbackSection")}
          </h3>
          <ul className="space-y-2">
            {doneCmts.map((c) => (
              <FeedbackCard
                key={c.id}
                orgId={orgId}
                c={c}
                works={goalDetail?.works}
                formatError={formatError}
                onSubmitted={onRefresh}
              />
            ))}
          </ul>
        </SectionCard>
      )}
    </div>
  )
}

function FeedbackCard({
  orgId,
  c,
  works,
  formatError,
  onSubmitted,
}: {
  orgId: string
  c: GoalCommitmentOut & { id: string }
  works?: readonly GoalWorkOut[]
  formatError: (err: unknown) => string | null
  onSubmitted: () => Promise<void>
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [formErr, setFormErr] = useState<string | null>(null)
  const workTitle = works?.find((w) => w.id === c.work_id)?.title
  const defaultKeys = extractWorkCapabilityKeys(works, c.work_id)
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
        path: { org_id: orgId, commitment_id: c.id },
        body,
      }),
    onSuccess: async () => {
      setOpen(false)
      setFormErr(null)
      toast.success(t("collab.feedbackSubmitted"))
      await onSubmitted()
    },
  })
  const errMsg = formErr ?? formatError(dict.error ?? submit.error)
  return (
    <li className={cardCls}>
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <div>
          <p className="font-medium">
            {c.employee_name || t("collab.redactedPerson")}
            {workTitle ? ` · ${workTitle}` : ""}
          </p>
          {c.start_date && c.end_date && (
            <p className={muted}>
              {t("collab.allocationSummary", {
                percent: c.allocation_percent ?? 0,
                start: c.start_date,
                end: c.end_date,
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
          <span className={muted}>{t("collab.feedbackSubmitted")}</span>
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
            const keys = fd.getAll("capability").map(String)
            if (text.length < 20 || text.length > 500)
              return setFormErr(t("collab.errFeedbackLength"))
            if (keys.length === 0)
              return setFormErr(t("collab.errFeedbackCapabilities"))
            setFormErr(null)
            submit.mutate({ text, capability_keys: keys })
          }}
        >
          <label className="block space-y-1 text-xs">
            <span>{t("collab.feedbackLabel")}</span>
            <textarea
              name="feedback"
              required
              minLength={20}
              maxLength={500}
              className={areaCls}
            />
          </label>
          <fieldset className="grid gap-1.5 sm:grid-cols-2">
            <legend className={muted}>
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
            <p role="alert" className={errCls}>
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
