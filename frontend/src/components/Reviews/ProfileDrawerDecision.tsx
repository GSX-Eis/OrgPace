import { useMutation, useQuery } from "@tanstack/react-query"
import { isAxiosError } from "axios"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import {
  type ClaimAfter,
  type ClaimPublic,
  type DecisionInput,
  ReviewsService,
} from "@/client"
import { levelLabel } from "@/components/Profile/fields"
import { LevelBadge } from "@/components/Profile/LevelBadge"
import { StatusBadge } from "@/components/Profile/StatusBadge"
import { SetupError } from "@/components/Setup/SetupError"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { classifyReviewError, isBlankReason } from "./approvalGates"
import {
  assertOnline,
  type DecisionVerdict,
  decisionMessage,
  useDecisionFeedback,
} from "./decisionFeedback"
import { ConfirmApproveCheck, RejectPrivacyNote } from "./GateControls"
import { sectionBox } from "./ImpactPreview"

const optionStyle: Record<DecisionInput["decision"], string> = {
  approved:
    "aria-pressed:bg-emerald-600 aria-pressed:text-white aria-pressed:hover:bg-emerald-600",
  rejected:
    "aria-pressed:bg-destructive aria-pressed:text-white aria-pressed:hover:bg-destructive",
}

/** Drawer-sized item-by-item decision on one profile change request. */
export function ProfileDrawerDecision({
  orgId,
  requestId,
  employeeName,
  revocable,
  onDecided,
}: {
  orgId: string
  requestId: string
  employeeName: string
  revocable: "admin" | "request"
  /** Called once the decision was saved; the host closes the drawer. */
  onDecided: () => void
}) {
  const { t } = useTranslation()
  const feedback = useDecisionFeedback(orgId)
  const [decisions, setDecisions] = useState<Record<string, DecisionInput>>({})
  const [comment, setComment] = useState("")
  const [ack, setAck] = useState(false)
  const [stale, setStale] = useState(false)
  const query = useQuery({
    queryKey: ["review", orgId, requestId],
    // Review access can expire; discard restricted content when the view closes.
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: false,
    queryFn: async () =>
      (
        await ReviewsService.getReview({
          path: { org_id: orgId, request_id: requestId },
        })
      ).data,
  })
  const mutation = useMutation({
    networkMode: "always",
    mutationFn: (revision: number) => {
      assertOnline()
      return ReviewsService.decide({
        path: { org_id: orgId, request_id: requestId },
        body: {
          revision,
          decisions: Object.values(decisions).map((d) => ({
            ...d,
            reason: d.decision === "approved" ? null : d.reason?.trim(),
          })),
          comment: comment.trim() || null,
        },
      })
    },
    // The decision is saved: the row leaves the lists and the drawer closes
    // at once, the server re-read follows without blocking either.
    onSuccess: () => {
      const picked = Object.values(decisions)
      const approved = picked.filter((d) => d.decision === "approved").length
      const verdict: DecisionVerdict =
        approved === 0
          ? "rejected"
          : approved < picked.length
            ? "mixed"
            : "approved"
      const parts = picked.map((d) => {
        const item = query.data?.items.find((i) => i.after.id === d.item_id)
        const name = item?.after.capability.name ?? ""
        const level = item?.after.after?.level
          ? levelLabel(
              item.after.capability.level_rubric,
              item.after.after.level,
            )
          : null
        if (d.decision === "rejected")
          return verdict === "mixed"
            ? t("reviews.feedback.itemRejected", { name })
            : name
        return level
          ? t("reviews.feedback.itemApproved", { name, level })
          : name
      })
      return feedback.decided(
        { kind: "profile", id: requestId },
        verdict,
        decisionMessage(
          t,
          verdict,
          [employeeName, ...parts].join(" · "),
          revocable,
        ),
        onDecided,
      )
    },
    onError: (error) => {
      feedback.failed(error)
      setAck(false)
      if (isAxiosError(error) && error.response?.status === 409) {
        // The request changed under us: drop every choice and read it again.
        setStale(true)
        setDecisions({})
        query.refetch()
      }
    },
  })
  if (query.isPending)
    return (
      <p role="status" className="text-xs text-muted-foreground">
        {t("profile.query.loading")}
      </p>
    )
  if (query.isError) {
    const kind = classifyReviewError(query.error)
    // After a 409 the request left the pending state: say so, stay read-only.
    const staleNote = stale && (
      <p role="alert" className="text-xs text-destructive">
        {t("reviews.detail.staleError")}
      </p>
    )
    if (stale && (kind === "forbidden" || kind === "notFound")) return staleNote
    if (kind === "other")
      return (
        <div role="alert" className="space-y-2 text-xs">
          {staleNote}
          <Button variant="outline" size="sm" onClick={() => query.refetch()}>
            {t("profile.query.retry")}
          </Button>
        </div>
      )
    return (
      <div
        role="alert"
        data-testid={kind === "self" ? "self-approval-forbidden" : undefined}
        className={cn(
          "space-y-1 text-xs",
          kind === "self" &&
            "rounded-md border border-destructive/50 bg-destructive/10 p-3 text-destructive",
        )}
      >
        {kind === "self" && (
          <p className="font-semibold">
            {t("reviews.gate.selfTitle")} · SelfApprovalForbidden
          </p>
        )}
        <p>
          {t(
            {
              self: "reviews.gate.selfBody",
              forbidden: "reviews.gate.forbiddenError",
              notFound: "reviews.gate.notFoundError",
            }[kind],
          )}
        </p>
      </div>
    )
  }
  const items = query.data.items.filter((item) => !item.after.decision)
  const hasApproval = Object.values(decisions).some(
    (d) => d.decision === "approved",
  )
  const valid =
    items.length > 0 &&
    items.every((item) => {
      const value = decisions[item.after.id]
      return (
        value &&
        (value.decision === "approved"
          ? item.approvable
          : !isBlankReason(value.reason))
      )
    })
  // A refetch in flight may carry a newer revision: never submit meanwhile.
  const canSubmit =
    valid && !mutation.isPending && !query.isFetching && (!hasApproval || ack)
  const choose = (itemId: string, decision: DecisionInput["decision"]) => {
    setAck(false)
    setDecisions((previous) => ({
      ...previous,
      [itemId]: {
        item_id: itemId,
        decision,
        reason: decision === "approved" ? "" : (previous[itemId]?.reason ?? ""),
      },
    }))
  }
  const claim = (
    c: ClaimPublic | ClaimAfter | null | undefined,
    rubric: unknown,
    fallback: string,
  ) =>
    c ? (
      <span className="flex flex-wrap items-center gap-1">
        <LevelBadge rubric={rubric} level={c.level} />
        <StatusBadge kind="assessment_status" value={c.assessment_status} />
        <span className="wrap-anywhere">{c.statement}</span>
      </span>
    ) : (
      <span>{fallback}</span>
    )
  return (
    <form
      data-testid="profile-drawer-decision"
      className="space-y-3"
      onSubmit={(event) => {
        event.preventDefault()
        if (!canSubmit) return
        setStale(false)
        mutation.mutate(query.data.revision)
      }}
    >
      {stale && (
        <p role="alert" className="text-xs text-destructive">
          {t("reviews.detail.staleError")}
        </p>
      )}
      {items.map(({ before, after, approvable, approval_blocked_reason }) => {
        const value = decisions[after.id]
        const name = after.capability.name
        const notes = [
          [t("reviews.detail.labelOwnerStatement"), after.owner_statement],
          [t("reviews.detail.labelObjection"), after.objection],
        ] as const
        return (
          <fieldset key={after.id} className={cn(sectionBox, "min-w-0")}>
            <legend className="sr-only">
              {t("reviews.detail.itemLegend", { name })}
            </legend>
            <h3 className="wrap-anywhere font-semibold">{name}</h3>
            <div className="space-y-1 text-xs">
              <p>
                {t("reviews.detail.fieldColon", {
                  label: t("reviews.detail.beforeTitle"),
                })}
                {claim(
                  before,
                  after.capability.level_rubric,
                  t("reviews.detail.beforeFallback"),
                )}
              </p>
              <p>
                {t("reviews.detail.fieldColon", {
                  label: t("reviews.detail.afterTitle"),
                })}
                {claim(
                  after.after,
                  after.capability.level_rubric,
                  t(
                    after.op === "retract"
                      ? "reviews.detail.afterRetractFallback"
                      : "reviews.detail.afterAttachFallback",
                  ),
                )}
              </p>
            </div>
            {notes.map(
              ([label, text]) =>
                text?.trim() && (
                  <p
                    key={label}
                    className="whitespace-pre-wrap wrap-anywhere border-l-2 px-2 text-xs"
                  >
                    <span className="font-medium">
                      {t("reviews.detail.fieldColon", { label })}
                    </span>
                    {text}
                  </p>
                ),
            )}
            <div className="grid grid-cols-2 gap-0.5 rounded-md bg-muted p-0.5">
              {(["approved", "rejected"] as const).map((decision) => (
                <Button
                  key={decision}
                  type="button"
                  variant="ghost"
                  size="sm"
                  data-testid={`item-${decision}`}
                  className={cn("px-1", optionStyle[decision])}
                  aria-pressed={value?.decision === decision}
                  disabled={
                    (decision === "approved" && !approvable) ||
                    mutation.isPending
                  }
                  onClick={() => choose(after.id, decision)}
                >
                  {t(`reviews.detail.decisions.${decision}`)}
                </Button>
              ))}
            </div>
            {!approvable && (
              <p role="status" className="text-xs text-destructive">
                {t("reviews.detail.cannotApprove", {
                  reason: approval_blocked_reason,
                })}
              </p>
            )}
            {value?.decision === "rejected" && (
              <>
                <label className="block space-y-1 text-xs text-muted-foreground">
                  <span>{t("reviews.detail.reasonRequired")}</span>
                  <textarea
                    aria-label={t("reviews.detail.reasonAria", { name })}
                    className="min-h-16 w-full rounded-md border bg-background p-2 text-sm text-foreground"
                    required
                    maxLength={500}
                    value={value.reason ?? ""}
                    onChange={(event) =>
                      setDecisions({
                        ...decisions,
                        [after.id]: { ...value, reason: event.target.value },
                      })
                    }
                  />
                </label>
                <RejectPrivacyNote i18nKey="reviews.gate.rejectPrivacyProfile" />
              </>
            )}
          </fieldset>
        )
      })}
      <label className="block space-y-1 text-xs text-muted-foreground">
        <span>{t("reviews.detail.overallComment")}</span>
        <textarea
          className="min-h-16 w-full rounded-md border bg-background p-2 text-sm text-foreground"
          value={comment}
          onChange={(event) => setComment(event.target.value)}
        />
      </label>
      {hasApproval && (
        <ConfirmApproveCheck
          checked={ack}
          onChange={setAck}
          revocable={revocable}
        />
      )}
      <Button
        type="submit"
        data-testid="profile-decision-submit"
        disabled={!canSubmit}
      >
        {t(
          mutation.isPending
            ? "reviews.detail.submitting"
            : "reviews.detail.submitButton",
        )}
      </Button>
      <p className="text-xs text-muted-foreground">
        {t("reviews.detail.visibilityNote")}
      </p>
      {!stale && <SetupError error={mutation.error} />}
    </form>
  )
}
