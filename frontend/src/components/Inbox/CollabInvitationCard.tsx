import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { CalendarClock, Check, X } from "lucide-react"
import { type ReactNode, useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  CollabService,
  EmployeeRequestsService,
  type InboxCollabInvitationDetail,
  type InboxCollabInvitationItem,
  type InboxPublic,
} from "@/client"
import { useCapacitySettings } from "@/components/Capacity/shared"
import {
  collabErrorMessage,
  collabKeys,
} from "@/components/Collab/collabShared"
import { formatPlanDateRange } from "@/components/PlanCanvas/planCanvasHelpers"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import {
  approveHardLock,
  canConfirmApprove,
  collabHardImpacts,
  invitationWeeks,
  isBlankReason,
  lockMessageKey,
  needsDefaultCap,
  signableGoalIds,
} from "@/components/Reviews/approvalGates"
import {
  ActingForBadge,
  ConfirmApproveCheck,
  RejectPrivacyNote,
} from "@/components/Reviews/GateControls"
import {
  ApprovalChain,
  ImpactPreview,
} from "@/components/Reviews/ImpactPreview"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { useOrg } from "@/hooks/useOrg"

const BOX =
  "space-y-1 rounded-md border border-surface-border bg-background px-3 py-2 text-xs"
const K_ST: Record<string, string> = {
  committed: "statusApproved",
  withdrawn: "statusSuperseded",
}
const statusKey = (inv: InboxCollabInvitationDetail) =>
  `inbox.collabInvitation.${inv.patch_status === "pending" ? (inv.is_self_consent ? "statusPendingSelf" : inv.is_manager_approval || inv.can_decide ? "statusPending" : "statusPendingNeutral") : (K_ST[inv.patch_status] ?? (inv.my_decision === "rejected" || inv.fail_reason === "rejected" ? "statusRejected" : "statusFailed"))}`
const actBtn = (
  id: string,
  lbl: ReactNode,
  onClick: () => void,
  dis: boolean,
  v: "default" | "outline" | "destructive" | "ghost" = "outline",
  type: "button" | "submit" = "button",
) => (
  <Button
    type={type}
    variant={v}
    size="sm"
    data-testid={id}
    disabled={dis}
    onClick={onClick}
  >
    {lbl}
  </Button>
)

function WorkRow({ row }: { row: InboxCollabInvitationItem }) {
  const { t } = useTranslation()
  const st =
    row.stage_index != null && row.stage_title
      ? t("inbox.collabInvitation.stageIndexed", {
          index: row.stage_index,
          title: row.stage_title,
        })
      : (row.stage_title ?? "")
  const subj = row.person_redacted
    ? t("collab.redactedPerson")
    : row.subject_employee_name
  const meta = [
    subj && t("inbox.collabInvitation.subjectPerson", { name: subj }),
    row.days_per_week != null &&
      row.allocation_percent != null &&
      t("inbox.collabInvitation.weeklyEffort", {
        days: row.days_per_week,
        percent: row.allocation_percent,
      }),
    row.mentor_name &&
      (row.mentor_days_per_week != null
        ? t("inbox.collabInvitation.mentorWithDays", {
            name: row.mentor_name,
            days: row.mentor_days_per_week,
          })
        : t("inbox.collabInvitation.mentor", { name: row.mentor_name })),
    row.mentee_name &&
      !row.person_redacted &&
      t("inbox.collabInvitation.mentee", { name: row.mentee_name }),
  ].filter(Boolean) as string[]
  const prevWin =
    row.previous_window_start && row.previous_window_end
      ? formatPlanDateRange(row.previous_window_start, row.previous_window_end)
      : ""
  const stWin =
    row.stage_start && row.stage_end
      ? formatPlanDateRange(row.stage_start, row.stage_end)
      : ""
  const wkWin =
    row.window_start && row.window_end
      ? formatPlanDateRange(row.window_start, row.window_end)
      : ""
  return (
    <div className={BOX}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-medium text-foreground">
          {st ? `${st} · ` : ""}
          {row.work_title}
        </span>
        {wkWin && <span className="text-muted-foreground">{wkWin}</span>}
      </div>
      {prevWin && wkWin && prevWin !== wkWin && (
        <div
          data-testid={`invitation-reschedule-window-${row.work_id ?? "item"}`}
          className="font-medium text-amber-700 dark:text-amber-300"
        >
          {t("inbox.collabInvitation.rescheduleWindow", {
            prev: prevWin,
            next: wkWin,
          })}
        </div>
      )}
      {stWin && stWin !== wkWin && (
        <div
          data-testid={`invitation-stage-window-${row.work_id ?? "item"}`}
          className="text-muted-foreground"
        >
          {t("inbox.collabInvitation.stageWindow", { range: stWin })}
        </div>
      )}
      {row.stage_goal && (
        <div className="text-muted-foreground">
          {t("inbox.collabInvitation.stageGoal", { goal: row.stage_goal })}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-muted-foreground">
        {meta.map((d, i) => (
          <span key={i}>{d}</span>
        ))}
      </div>
    </div>
  )
}

export function CollabInvitationCard({
  orgId,
  item,
  onDecided,
}: {
  orgId: string
  item: InboxPublic
  onDecided?: () => void
}) {
  const { t, i18n } = useTranslation()
  const { employeeId } = useOrg()
  const qc = useQueryClient()
  const [selfPct, setSelfPct] = useState("")
  const [form, setForm] = useState<"none" | "adjust" | "reject">("none")
  const [adjStart, setAdjStart] = useState("")
  const [adjEnd, setAdjEnd] = useState("")
  const [text, setText] = useState("")
  const [errMsg, setErrMsg] = useState("")
  // The preview the viewer confirmed; any change of the preview voids it.
  const [confirmedKey, setConfirmedKey] = useState<string | null>(null)

  const detailQ = useQuery({
    queryKey: ["inbox-detail", orgId, item.id, i18n.language],
    queryFn: async () =>
      (
        await EmployeeRequestsService.readInboxItemDetail({
          path: { org_id: orgId, inbox_id: item.id },
        })
      ).data,
    retry: false,
  })
  const inv = detailQ.data?.collab_invitation
  // Authorized projection: signer states, affected projects and load impact.
  const patchQ = useQuery({
    queryKey: ["inbox-patch", orgId, inv?.patch_id],
    enabled: Boolean(inv?.patch_id),
    queryFn: async () =>
      (
        await CollabService.getCollabPatchDetail({
          path: { org_id: orgId, patch_id: inv!.patch_id },
        })
      ).data,
    retry: false,
  })
  // Without elastic load a self-reported week is capped by the organization's
  // regular cap unless the server sent the viewer's own week.
  const needsOrgCap = Boolean(
    inv?.can_decide &&
      inv.patch_status === "pending" &&
      inv.is_self_consent &&
      inv.workload_unknown &&
      !inv.allow_elastic &&
      needsDefaultCap(
        inv.items ?? [],
        patchQ.data?.load_impact ?? [],
        employeeId,
      ),
  )
  const settingsQ = useCapacitySettings(needsOrgCap ? orgId : undefined)
  const orgRegularCap = settingsQ.data?.default_allocation_cap_percent ?? null
  const doneRefresh = async () => {
    await Promise.all([
      qc.invalidateQueries({ queryKey: ["inbox", orgId] }),
      qc.invalidateQueries({ queryKey: ["inbox-detail", orgId, item.id] }),
      qc.invalidateQueries({ queryKey: collabKeys.all(orgId) }),
    ])
    onDecided?.()
  }
  const onErr = (err: unknown) => {
    const m = collabErrorMessage(err, t) ?? t("collab.errInvalid")
    setErrMsg(m)
    toast.error(m)
  }
  const doneClear = () => {
    setErrMsg("")
    setForm("none")
    setText("")
  }

  const doneMut = async (msgKey: string) => {
    doneClear()
    toast.success(t(msgKey))
    await doneRefresh()
  }
  const decideMut = useMutation({
    mutationFn: async (v: {
      decision: "approved" | "rejected"
      reason?: string
      pct?: number | null
    }) =>
      (
        await CollabService.decideCollabPatch({
          path: { org_id: orgId, patch_id: inv!.patch_id },
          body: {
            decision: v.decision,
            reason: v.reason || undefined,
            allow_elastic: Boolean(inv!.allow_elastic),
            self_workload_percent: v.pct ?? undefined,
          },
        })
      ).data,
    onSuccess: (_r, v) =>
      doneMut(
        v.decision === "approved"
          ? "inbox.collabInvitation.approveSuccess"
          : "inbox.collabInvitation.rejectSuccess",
      ),
    onError: onErr,
  })
  const adjustMut = useMutation({
    mutationFn: async () =>
      (
        await CollabService.requestCollabPatchAdjust({
          path: { org_id: orgId, patch_id: inv!.patch_id },
          body: {
            message: text.trim(),
            suggested_start: adjStart || undefined,
            suggested_end: adjEnd || undefined,
          },
        })
      ).data,
    onSuccess: () => doneMut("inbox.collabInvitation.adjustSuccess"),
    onError: onErr,
  })

  if (detailQ.isPending) return <ProfileLoading />
  if (detailQ.isError) return <ProfileError retry={() => detailQ.refetch()} />
  if (!inv) return null

  const items = inv.items ?? [],
    hasItems = items.length > 0,
    canAct = Boolean(inv.can_decide && inv.patch_status === "pending"),
    busy = decideMut.isPending || adjustMut.isPending,
    isAdj = form === "adjust",
    patch = patchQ.data,
    // Approving needs the authorized projection: signers, projects and weeks.
    // A failed refresh keeps the last data, and a projection the server could
    // not compute is "unknown", not "no impact"; neither is current.
    projectionFailed =
      patchQ.isError ||
      patch?.impact_available === false ||
      (needsOrgCap && settingsQ.isError),
    ready =
      Boolean(patch) &&
      !projectionFailed &&
      !(needsOrgCap && orgRegularCap == null),
    selfPctNum = selfPct.trim() === "" ? null : Number(selfPct),
    // Only the server-flagged own allocations stack on the self-reported load.
    weeks = invitationWeeks(
      items,
      patch?.load_impact ?? [],
      inv.is_self_consent && selfPctNum != null && Number.isFinite(selfPctNum)
        ? selfPctNum
        : null,
      employeeId,
      Boolean(inv.allow_elastic),
      orgRegularCap,
    ),
    lock = approveHardLock(
      [
        ...collabHardImpacts(
          patch?.load_impact ?? [],
          Boolean(inv.allow_elastic),
        ),
        ...weeks,
        { after_percent: inv.after_percent },
      ],
      patch?.displaced_projects,
      patch ? signableGoalIds(patch) : [],
    ),
    // Everything the card shows as impact: the confirmation is only valid for it.
    previewKey = JSON.stringify([
      inv.patch_id,
      items,
      weeks,
      [
        inv.workload_unknown,
        inv.current_percent,
        inv.after_percent,
        inv.current_days_per_week,
        inv.after_days_per_week,
        inv.overloaded,
        inv.needs_sprint_quota,
      ],
      orgRegularCap,
      patch?.load_impact,
      patch?.displaced_projects,
      patch?.required_approvals,
      patch?.has_redacted_cross_department,
      inv.is_self_consent ? selfPct.trim() : null,
    ]),
    confirmed = confirmedKey === previewKey
  // The first change of what was confirmed voids the tick for good.
  if (confirmedKey && confirmedKey !== previewKey) setConfirmedKey(null)
  const approve = () => {
    if (!ready || !hasItems || !canConfirmApprove(confirmed, lock)) return
    setErrMsg("")
    const s = selfPct.trim()
    let pct: number | null = null
    if (s !== "") {
      const n = Number(s)
      if (!Number.isFinite(n) || n < 0 || n > 100)
        return void setErrMsg(t("inbox.collabInvitation.invalidPercent"))
      pct = Math.round(n)
    }
    decideMut.mutate({ decision: "approved", pct })
  }
  const toggle = (m: "adjust" | "reject") => {
    setErrMsg("")
    setText("")
    setForm((c) => (c === m ? "none" : m))
  }
  const submitForm = (e: React.FormEvent) => {
    e.preventDefault()
    const v = text.trim()
    if (isBlankReason(v))
      return void setErrMsg(
        t(
          isAdj
            ? "inbox.collabInvitation.adjustCommentRequired"
            : "reviews.gate.rejectReasonLabel",
        ),
      )
    if (isAdj) adjustMut.mutate()
    else decideMut.mutate({ decision: "rejected", reason: v })
  }

  return (
    <div
      data-testid="collab-invitation-card"
      className="space-y-3 rounded-lg border border-surface-border bg-muted/20 p-3 text-sm"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="space-y-0.5">
          <div className="font-medium text-foreground">
            {inv.is_manager_approval
              ? t("inbox.collabInvitation.managerHeading", {
                  goal: inv.goal_title,
                })
              : t("inbox.collabInvitation.inviteHeading", {
                  proposer: inv.proposer_name,
                  goal: inv.goal_title,
                })}
          </div>
          <div className="text-xs text-muted-foreground">
            {t("inbox.collabInvitation.proposerLabel", {
              name: inv.proposer_name,
            })}
          </div>
        </div>
        <Badge variant="outline" className="text-xs">
          {t(statusKey(inv))}
        </Badge>
      </div>
      {items.length > 0 && (
        <div className="space-y-2">
          {items.map((r, i) => (
            <WorkRow
              key={`${r.work_id ?? i}-${r.role_in_work ?? "e"}`}
              row={r}
            />
          ))}
        </div>
      )}
      {inv.workload_unknown ? (
        <div
          data-testid="invitation-workload-unknown"
          className="space-y-2 rounded-md border border-amber-500/40 bg-amber-500/10 p-2.5 text-xs text-amber-800 dark:text-amber-200"
        >
          <div>{t("inbox.collabInvitation.workloadUnknownHint")}</div>
          {canAct && inv.is_self_consent && (
            <label className="flex flex-wrap items-center gap-2">
              <span className="font-medium">
                {t("inbox.collabInvitation.selfWorkloadLabel")}
              </span>
              <input
                type="number"
                min={0}
                max={100}
                step={10}
                value={selfPct}
                onChange={(e) => setSelfPct(e.target.value)}
                placeholder={t(
                  "inbox.collabInvitation.selfWorkloadPlaceholder",
                )}
                data-testid="invitation-self-workload-input"
                className="h-7 w-28 rounded border border-border bg-background px-2 text-xs text-foreground"
              />
              <span>%</span>
            </label>
          )}
        </div>
      ) : inv.current_percent != null && inv.after_percent != null ? (
        <div
          data-testid="invitation-workload-comparison"
          className={`flex flex-wrap items-center justify-between gap-2 ${BOX}`}
        >
          <span>
            {t("inbox.collabInvitation.workloadCompare", {
              currentDays: inv.current_days_per_week ?? 0,
              currentPercent: inv.current_percent,
              afterDays: inv.after_days_per_week ?? 0,
              afterPercent: inv.after_percent,
            })}
          </span>
          {inv.overloaded && (
            <Badge
              variant="outline"
              className="border-destructive/40 bg-destructive/10 text-destructive"
            >
              {t("inbox.collabInvitation.overloadedBadge")}
            </Badge>
          )}
          {inv.needs_sprint_quota && !inv.overloaded && (
            <Badge
              variant="outline"
              className="border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300"
            >
              {t("inbox.collabInvitation.sprintBadge")}
            </Badge>
          )}
        </div>
      ) : null}
      {inv.my_decision && (
        <div data-testid="invitation-my-decision" className={BOX}>
          <div className="font-medium">
            {t("inbox.collabInvitation.myDecisionLabel", {
              decision: t(
                inv.my_decision === "approved"
                  ? "inbox.collabInvitation.decisionApproved"
                  : "inbox.collabInvitation.decisionRejected",
              ),
            })}
          </div>
          {inv.my_rejection_reason && (
            <div
              data-testid="invitation-my-rejection-reason"
              className="text-muted-foreground"
            >
              {t("inbox.collabInvitation.myRejectionReason", {
                reason: inv.my_rejection_reason,
              })}
            </div>
          )}
        </div>
      )}
      {errMsg && (
        <p role="alert" className="text-xs text-destructive">
          {errMsg}
        </p>
      )}
      {canAct && (
        <div className="space-y-2 pt-1">
          {projectionFailed && (
            <p role="alert" className="text-xs text-destructive">
              {t("collab.projectionError")}{" "}
              <button
                type="button"
                className="underline"
                data-testid="invitation-projection-retry"
                onClick={() => {
                  patchQ.refetch()
                  if (needsOrgCap) settingsQ.refetch()
                }}
              >
                {t("common.actions.retry")}
              </button>
            </p>
          )}
          {!ready && !projectionFailed && (
            <p
              role="status"
              data-testid="invitation-projection-loading"
              className="text-xs text-muted-foreground"
            >
              {t("collab.projectionLoading")}
            </p>
          )}
          {ready && (
            <>
              <ImpactPreview
                weeks={weeks}
                displaced={patch?.displaced_projects}
                redacted={patch?.has_redacted_cross_department}
                requesterProject={inv.goal_title}
                requestedPercent={Math.max(
                  0,
                  ...items.map((r) => r.allocation_percent ?? 0),
                )}
              />
              <ApprovalChain chain={patch?.required_approvals ?? []} />
            </>
          )}
          <ActingForBadge name={patch?.acting_for_name} />
          <ConfirmApproveCheck
            checked={confirmed}
            onChange={(c) => setConfirmedKey(c ? previewKey : null)}
            disabled={!ready}
            revocable="none"
          />
          {ready && lock && (
            <p role="alert" className="text-xs text-destructive">
              {t(
                lockMessageKey(lock, [
                  ...(patch?.load_impact ?? []).map((i) => i.after_percent),
                  ...weeks.map((w) => w.after_percent),
                  inv.after_percent,
                ]),
              )}
            </p>
          )}
          {!hasItems && (
            <p
              data-testid="invitation-empty-details-hint"
              className="text-xs text-muted-foreground"
            >
              {t("inbox.collabInvitation.emptyDetailsHint")}
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            {actBtn(
              "invitation-approve-btn",
              <>
                <Check className="mr-1 size-3.5" />
                {t("inbox.collabInvitation.approveBtn")}
              </>,
              approve,
              busy ||
                !hasItems ||
                !ready ||
                !canConfirmApprove(confirmed, lock),
              "default",
            )}
            {inv.is_self_consent &&
              actBtn(
                "invitation-adjust-toggle-btn",
                <>
                  <CalendarClock className="mr-1 size-3.5" />
                  {t("inbox.collabInvitation.adjustBtn")}
                </>,
                () => toggle("adjust"),
                busy || !hasItems,
              )}
            {actBtn(
              "invitation-reject-toggle-btn",
              <>
                <X className="mr-1 size-3.5" />
                {t("inbox.collabInvitation.rejectBtn")}
              </>,
              () => toggle("reject"),
              busy || !hasItems,
            )}
          </div>
          {form !== "none" && (
            <form
              data-testid={
                isAdj ? "invitation-adjust-form" : "invitation-reject-form"
              }
              className={`space-y-2 rounded-md border bg-background p-3 text-xs ${isAdj ? "border-surface-border" : "border-destructive/30"}`}
              onSubmit={submitForm}
            >
              {isAdj ? (
                <div className="flex flex-wrap items-center gap-2">
                  <label className="flex items-center gap-1">
                    <span className="text-muted-foreground">
                      {t("inbox.collabInvitation.adjustStartLabel")}
                    </span>
                    <input
                      type="date"
                      value={adjStart}
                      onChange={(e) => setAdjStart(e.target.value)}
                      data-testid="invitation-adjust-start"
                      className="h-7 rounded border border-border px-1.5"
                    />
                  </label>
                  <label className="flex items-center gap-1">
                    <span className="text-muted-foreground">
                      {t("inbox.collabInvitation.adjustEndLabel")}
                    </span>
                    <input
                      type="date"
                      value={adjEnd}
                      onChange={(e) => setAdjEnd(e.target.value)}
                      data-testid="invitation-adjust-end"
                      className="h-7 rounded border border-border px-1.5"
                    />
                  </label>
                </div>
              ) : (
                <RejectPrivacyNote
                  i18nKey={
                    inv.is_manager_approval && !inv.is_self_consent
                      ? inv.is_group
                        ? "inbox.collabInvitation.rejectPrivacyNoteGroupManager"
                        : "inbox.collabInvitation.rejectPrivacyNoteManager"
                      : "inbox.collabInvitation.rejectPrivacyNote"
                  }
                />
              )}
              <textarea
                rows={2}
                required
                value={text}
                onChange={(e) => setText(e.target.value)}
                placeholder={t(
                  isAdj
                    ? "inbox.collabInvitation.adjustPlaceholder"
                    : "inbox.collabInvitation.rejectPlaceholder",
                )}
                data-testid={
                  isAdj
                    ? "invitation-adjust-comment"
                    : "invitation-reject-reason"
                }
                className="w-full rounded border border-border px-2 py-1 text-xs"
              />
              <div className="flex gap-2">
                {actBtn(
                  isAdj
                    ? "invitation-adjust-submit-btn"
                    : "invitation-reject-submit-btn",
                  t(
                    isAdj
                      ? "inbox.collabInvitation.adjustSubmitBtn"
                      : "inbox.collabInvitation.rejectSubmitBtn",
                  ),
                  () => {},
                  busy || isBlankReason(text),
                  isAdj ? "default" : "destructive",
                  "submit",
                )}
                {actBtn(
                  "invitation-form-cancel-btn",
                  t("common.actions.cancel"),
                  () => setForm("none"),
                  false,
                  "ghost",
                )}
              </div>
            </form>
          )}
        </div>
      )}
    </div>
  )
}
