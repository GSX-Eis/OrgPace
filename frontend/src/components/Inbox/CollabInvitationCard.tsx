import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { CalendarClock, Check, Lock, X } from "lucide-react"
import { type ReactNode, useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  CollabService,
  EmployeeRequestsService,
  type InboxCollabInvitationItem,
  type InboxPublic,
} from "@/client"
import {
  collabErrorMessage,
  collabKeys,
} from "@/components/Collab/CollabWorkbench"
import { formatPlanDateRange } from "@/components/PlanCanvas/planCanvasHelpers"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"

const S = {
  card: "space-y-3 rounded-lg border border-surface-border bg-muted/20 p-3 text-sm",
  box: "space-y-1 rounded-md border border-surface-border bg-background px-3 py-2 text-xs",
  warn: "space-y-2 rounded-md border border-amber-500/40 bg-amber-500/10 p-2.5 text-xs text-amber-800 dark:text-amber-200",
  inDate: "h-7 rounded border border-border px-1.5",
  area: "w-full rounded border border-border px-2 py-1 text-xs",
  bErr: "border-destructive/40 bg-destructive/10 text-destructive",
  bWarn:
    "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300",
} as const
const ST_K: Record<string, string> = {
  pending_approval: "inbox.collabInvitation.statusPending",
  applied: "inbox.collabInvitation.statusApproved",
  rejected: "inbox.collabInvitation.statusRejected",
  superseded: "inbox.collabInvitation.statusSuperseded",
}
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
  return (
    <div className={S.box}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-medium text-foreground">
          {st ? `${st} · ` : ""}
          {row.work_title}
        </span>
        {row.window_start && row.window_end && (
          <span className="text-muted-foreground">
            {formatPlanDateRange(row.window_start, row.window_end)}
          </span>
        )}
      </div>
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
  const qc = useQueryClient()
  const [selfPct, setSelfPct] = useState("")
  const [form, setForm] = useState<"none" | "adjust" | "reject">("none")
  const [adjStart, setAdjStart] = useState("")
  const [adjEnd, setAdjEnd] = useState("")
  const [text, setText] = useState("")
  const [errMsg, setErrMsg] = useState("")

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

  const decideMut = useMutation({
    mutationFn: async (v: {
      decision: "approved" | "rejected"
      reason?: string
      pct?: number | null
    }) => {
      if (!inv) throw new Error("Missing")
      return (
        await CollabService.decideCollabPatch({
          path: { org_id: orgId, patch_id: inv.patch_id },
          body: {
            decision: v.decision,
            reason: v.reason || undefined,
            allow_elastic: Boolean(inv.allow_elastic),
            self_workload_percent: v.pct ?? undefined,
          },
        })
      ).data
    },
    onSuccess: async (_r, v) => {
      doneClear()
      toast.success(
        t(
          v.decision === "approved"
            ? "inbox.collabInvitation.approveSuccess"
            : "inbox.collabInvitation.rejectSuccess",
        ),
      )
      await doneRefresh()
    },
    onError: onErr,
  })
  const adjustMut = useMutation({
    mutationFn: async () => {
      if (!inv) throw new Error("Missing")
      return (
        await CollabService.requestCollabPatchAdjust({
          path: { org_id: orgId, patch_id: inv.patch_id },
          body: {
            message: text.trim(),
            suggested_start: adjStart || undefined,
            suggested_end: adjEnd || undefined,
          },
        })
      ).data
    },
    onSuccess: async () => {
      doneClear()
      toast.success(t("inbox.collabInvitation.adjustSuccess"))
      await doneRefresh()
    },
    onError: onErr,
  })

  if (detailQ.isPending) return <ProfileLoading />
  if (detailQ.isError) return <ProfileError retry={() => detailQ.refetch()} />
  if (!inv) return null

  const items = inv.items ?? [],
    canAct = Boolean(inv.can_decide && inv.patch_status === "pending_approval"),
    busy = decideMut.isPending || adjustMut.isPending,
    isAdj = form === "adjust"
  const approve = () => {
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
    if (!v)
      return void setErrMsg(
        t(
          isAdj
            ? "inbox.collabInvitation.adjustCommentRequired"
            : "inbox.collabInvitation.rejectReasonRequired",
        ),
      )
    if (isAdj) adjustMut.mutate()
    else decideMut.mutate({ decision: "rejected", reason: v })
  }

  return (
    <div data-testid="collab-invitation-card" className={S.card}>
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
          {t(ST_K[inv.patch_status] ?? "inbox.collabInvitation.statusFailed")}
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
        <div data-testid="invitation-workload-unknown" className={S.warn}>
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
          className={`flex flex-wrap items-center justify-between gap-2 ${S.box}`}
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
            <Badge variant="outline" className={S.bErr}>
              {t("inbox.collabInvitation.overloadedBadge")}
            </Badge>
          )}
          {inv.needs_sprint_quota && !inv.overloaded && (
            <Badge variant="outline" className={S.bWarn}>
              {t("inbox.collabInvitation.sprintBadge")}
            </Badge>
          )}
        </div>
      ) : null}
      {inv.my_decision && (
        <div data-testid="invitation-my-decision" className={S.box}>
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
          <div className="flex flex-wrap items-center gap-2">
            {actBtn(
              "invitation-approve-btn",
              <>
                <Check className="mr-1 size-3.5" />
                {t("inbox.collabInvitation.approveBtn")}
              </>,
              approve,
              busy,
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
                busy,
              )}
            {actBtn(
              "invitation-reject-toggle-btn",
              <>
                <X className="mr-1 size-3.5" />
                {t("inbox.collabInvitation.rejectBtn")}
              </>,
              () => toggle("reject"),
              busy,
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
                  {(
                    [
                      [
                        adjStart,
                        setAdjStart,
                        t("inbox.collabInvitation.adjustStartLabel"),
                        "invitation-adjust-start",
                      ],
                      [
                        adjEnd,
                        setAdjEnd,
                        t("inbox.collabInvitation.adjustEndLabel"),
                        "invitation-adjust-end",
                      ],
                    ] as const
                  ).map(([v, setV, lbl, tid]) => (
                    <label key={tid} className="flex items-center gap-1">
                      <span className="text-muted-foreground">{lbl}</span>
                      <input
                        type="date"
                        value={v}
                        onChange={(e) => setV(e.target.value)}
                        data-testid={tid}
                        className={S.inDate}
                      />
                    </label>
                  ))}
                </div>
              ) : (
                <div className="flex items-center gap-1.5 text-muted-foreground">
                  <Lock className="size-3.5 shrink-0" />
                  <span>{t("inbox.collabInvitation.rejectPrivacyNote")}</span>
                </div>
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
                className={S.area}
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
                  busy,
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
