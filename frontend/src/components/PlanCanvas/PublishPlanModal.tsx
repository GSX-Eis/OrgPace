import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { AlertTriangle, CheckCircle2, Info, ShieldAlert } from "lucide-react"
import { type ReactNode, useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  CollabService,
  type GoalDetail,
  type PublishInviteItemOut,
} from "@/client"
import {
  collabErrorMessage,
  collabKeys,
} from "@/components/Collab/collabShared"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { formatPlanDateRange } from "./planCanvasHelpers"

// Mirrors PublishPlanInput.elastic_reason max_length on the backend.
const ELASTIC_REASON_MAX_LENGTH = 500

const LEGACY_HIDDEN_DEPARTED_REASONS = new Set([
  "\u5b58\u5728\u4e0d\u53ef\u89c1\u6216\u5df2\u79bb\u804c\u7684\u6210\u5458\uff0c\u8bf7\u91cd\u65b0\u9009\u62e9\u540e\u518d\u53d1\u51fa", // i18n-ignore: match legacy backend blocking reason
  "Includes hidden or departed members; please re-select before publishing",
])

const B = {
  base: "text-[11px]",
  ind: "border-indigo-500/30 bg-indigo-500/10 text-indigo-700 dark:text-indigo-300 text-[11px]",
  err: "border-destructive/40 bg-destructive/10 text-destructive text-[11px]",
  warn: "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300 text-[11px]",
} as const
const BX = {
  row: "flex flex-wrap items-start justify-between gap-2 rounded-md border border-surface-border bg-muted/20 px-3 py-2 text-xs",
  warn: "space-y-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-200",
  err: "flex items-start gap-2 rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-xs text-destructive",
  mode: "space-y-2 rounded-lg border border-surface-border bg-muted/20 p-3",
} as const
const btn = (
  id: string,
  lbl: ReactNode,
  onClick: () => void,
  v: "outline" | "default",
  dis = false,
) => (
  <Button
    type="button"
    variant={v}
    data-testid={id}
    disabled={dis}
    onClick={onClick}
  >
    {lbl}
  </Button>
)

function InvitationRow({ item: it }: { item: PublishInviteItemOut }) {
  const { t } = useTranslation()
  const name = it.person_redacted
    ? t("collab.redactedPerson")
    : it.employee_name
  const role =
    it.role_in_work === "mentor"
      ? it.mentee_name
        ? t("collab.publishModal.roleMentorFor", { name: it.mentee_name })
        : t("collab.publishModal.roleMentor")
      : it.role_in_work === "mentee"
        ? t("collab.publishModal.roleMentee")
        : null
  const st =
    it.stage_index != null && it.stage_title
      ? `${it.stage_index}. ${it.stage_title}`
      : (it.stage_title ?? "")
  const mgr = it.approver_manager_name
    ? t("collab.publishModal.needsManager", { name: it.approver_manager_name })
    : t("collab.publishModal.needsManagerUnknown")
  const tags: [boolean | undefined, string, string][] = [
    [Boolean(role), B.base, role ?? ""],
    [
      it.cross_department && !it.person_redacted,
      B.base,
      t("collab.publishModal.crossDepartmentBadge"),
    ],
    [it.requires_manager_approval, B.ind, mgr],
    [it.blocked_over_100, B.err, t("collab.publishModal.over100Badge")],
    [
      it.availability_unknown,
      B.warn,
      t("collab.planCanvas.availabilityUnknown"),
    ],
    [
      it.needs_sprint_quota && !it.blocked_over_100,
      B.warn,
      t("collab.publishModal.sprintBadge"),
    ],
  ]
  return (
    <div
      data-testid={`publish-invite-row-${it.work_id}-${it.employee_id ?? it.role_in_work}`}
      className={BX.row}
    >
      <div className="min-w-0 space-y-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="font-medium text-foreground">{name}</span>
          {tags.map(([on, cls, txt], i) =>
            on ? (
              <Badge key={i} variant="outline" className={cls}>
                {txt}
              </Badge>
            ) : null,
          )}
        </div>
        <div className="text-muted-foreground">
          {st ? `${st} · ` : ""}
          {it.work_title}
        </div>
        {it.overload_reason && (
          <div className="text-destructive">{it.overload_reason}</div>
        )}
      </div>
      <div className="shrink-0 text-right text-muted-foreground">
        <div>
          {it.allocation_percent}% (
          {t("collab.planCanvas.daysPerWeek", { days: it.days_per_week })})
        </div>
        <div>{formatPlanDateRange(it.window_start, it.window_end)}</div>
      </div>
    </div>
  )
}

export function PublishPlanModal({
  orgId,
  goalId,
  goalTitle,
  expectedRevision,
  open,
  onOpenChange,
  onPublished,
}: {
  orgId: string
  goalId: string
  goalTitle: string
  expectedRevision: number
  open: boolean
  onOpenChange: (open: boolean) => void
  onPublished: (goal: GoalDetail) => void
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [allowElastic, setAllowElastic] = useState(false)
  const [elasticReason, setElasticReason] = useState("")
  const [mode, setMode] = useState<"vacate_one" | "all_or_nothing" | null>(null)
  const reset = () => {
    setAllowElastic(false)
    setElasticReason("")
    setMode(null)
  }

  const pvQ = useQuery({
    queryKey: [
      ...collabKeys.goal(orgId, goalId),
      "publish-preview",
      allowElastic,
      expectedRevision,
    ] as const,
    enabled: open && Boolean(goalId),
    queryFn: () =>
      CollabService.previewCollabGoalPublish({
        path: { org_id: orgId, goal_id: goalId },
        body: { allow_elastic: allowElastic },
      }).then((r) => r.data),
  })
  const pv = pvQ.data
  const activeMode = mode ?? pv?.rejection_mode ?? "vacate_one"

  const pubMut = useMutation({
    mutationFn: () =>
      CollabService.publishCollabGoal({
        path: { org_id: orgId, goal_id: goalId },
        body: {
          rejection_mode: activeMode,
          allow_elastic: allowElastic,
          ...(needsElasticConfirm
            ? { elastic_reason: elasticReason.trim() }
            : {}),
          expected_revision: expectedRevision,
        },
      }).then((r) => r.data),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: collabKeys.all(orgId) })
      qc.invalidateQueries({ queryKey: collabKeys.goal(orgId, goalId) })
      toast.success(
        t("collab.publishModal.successToast", {
          count: res.patches?.length ?? 0,
        }),
      )
      reset()
      onOpenChange(false)
      onPublished(res.goal)
    },
    onError: (err) =>
      void toast.error(collabErrorMessage(err, t) ?? t("collab.errInvalid")),
  })

  const invs = pv?.invitations ?? [],
    gaps = pv?.unassigned_works ?? [],
    blks = pv?.blocking_reasons ?? []
  const formatBlockingReason = (r: string) =>
    LEGACY_HIDDEN_DEPARTED_REASONS.has(r)
      ? t("collab.publishModal.hiddenOrDepartedEmployees")
      : r
  const hasOver100 = Boolean(
    pv?.blocked_over_100 || invs.some((it) => Boolean(it.blocked_over_100)),
  )
  const needsElasticConfirm = Boolean(
    pv?.needs_elastic_confirm ||
      pv?.has_sprint_quota ||
      invs.some((it) => Boolean(it.needs_sprint_quota && !it.blocked_over_100)),
  )
  const elasticReasonLength = Array.from(elasticReason.trim()).length
  const elasticReasonTooLong = elasticReasonLength > ELASTIC_REASON_MAX_LENGTH
  const canSend = Boolean(
    pv?.can_publish &&
      !hasOver100 &&
      (!needsElasticConfirm ||
        (allowElastic && elasticReasonLength > 0 && !elasticReasonTooLong)) &&
      !pubMut.isPending,
  )

  const close = () => {
    reset()
    onOpenChange(false)
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(nx) => (nx ? onOpenChange(true) : close())}
    >
      <DialogContent
        data-testid="publish-plan-modal"
        className="max-h-[85vh] overflow-y-auto sm:max-w-xl"
      >
        <DialogHeader>
          <DialogTitle>
            {t("collab.publishModal.title", { title: goalTitle })}
          </DialogTitle>
          <DialogDescription>
            {t("collab.publishModal.subtitle")}
          </DialogDescription>
        </DialogHeader>
        {pvQ.isPending && <ProfileLoading />}
        {pvQ.isError && <ProfileError retry={() => pvQ.refetch()} />}
        {pv && (
          <div className="space-y-4 text-sm">
            {(!pv.can_publish || hasOver100 || blks.length > 0) && (
              <div
                data-testid="publish-plan-blocking-banner"
                className={BX.err}
              >
                <ShieldAlert className="mt-0.5 size-4 shrink-0" />
                <div className="space-y-1">
                  <div className="font-medium">
                    {t("collab.publishModal.blockedBannerTitle")}
                  </div>
                  {blks.map((r, i) => (
                    <div key={i}>{formatBlockingReason(r)}</div>
                  ))}
                  {hasOver100 && blks.length === 0 && (
                    <div>{t("collab.publishModal.over100BlockedReason")}</div>
                  )}
                </div>
              </div>
            )}
            <div className="space-y-2">
              <div className="text-xs font-medium text-muted-foreground">
                {t("collab.publishModal.inviteeListHeading", {
                  count: invs.length,
                })}
              </div>
              {invs.length === 0 ? (
                <div className="rounded-md border border-dashed p-3 text-xs text-muted-foreground">
                  {t("collab.publishModal.noInvitees")}
                </div>
              ) : (
                <div className="space-y-2">
                  {invs.map((it, i) => (
                    <InvitationRow
                      key={`${it.work_id}-${it.employee_id ?? i}-${it.role_in_work ?? "e"}`}
                      item={it}
                    />
                  ))}
                </div>
              )}
            </div>
            {gaps.length > 0 && (
              <div
                data-testid="publish-plan-unassigned-warning"
                className={BX.warn}
              >
                <div className="flex items-start gap-2 font-medium">
                  <AlertTriangle className="mt-0.5 size-4 shrink-0" />
                  <span>
                    {t("collab.publishModal.unassignedWarning", {
                      count: gaps.length,
                    })}
                  </span>
                </div>
                <ul className="list-disc space-y-0.5 pl-6">
                  {gaps.map((w) => (
                    <li key={w.work_id}>
                      {w.stage_title ? `${w.stage_title} · ` : ""}
                      {w.work_title}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {(needsElasticConfirm || allowElastic) && (
              <div className="space-y-2 rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-xs">
                <label
                  data-testid="publish-plan-sprint-confirm-label"
                  className="flex cursor-pointer items-start gap-2"
                >
                  <input
                    type="checkbox"
                    data-testid="publish-plan-sprint-checkbox"
                    checked={allowElastic}
                    onChange={(e) => setAllowElastic(e.target.checked)}
                    className="mt-0.5"
                  />
                  <span>{t("collab.publishModal.sprintConfirmLabel")}</span>
                </label>
                <input
                  type="text"
                  data-testid="publish-plan-elastic-reason"
                  aria-label={t("collab.publishModal.elasticReasonLabel")}
                  placeholder={t(
                    "collab.publishModal.elasticReasonPlaceholder",
                  )}
                  value={elasticReason}
                  onChange={(e) => setElasticReason(e.target.value)}
                  className="w-full rounded-md border border-amber-500/40 bg-background px-2.5 py-1.5 text-xs text-foreground placeholder:text-muted-foreground"
                />
                {elasticReasonTooLong && (
                  <p
                    role="alert"
                    data-testid="publish-plan-elastic-reason-error"
                    className="text-destructive"
                  >
                    {t("common.errors.reasonTooLong", {
                      max: ELASTIC_REASON_MAX_LENGTH,
                    })}
                  </p>
                )}
              </div>
            )}
            <div className={BX.mode}>
              <div className="flex items-center gap-1.5 text-xs font-medium text-foreground">
                <Info className="size-3.5 text-muted-foreground" />
                {t("collab.publishModal.rejectionModeLabel")}
              </div>
              <div className="space-y-1.5 text-xs">
                {(["vacate_one", "all_or_nothing"] as const).map((m) => (
                  <label
                    key={m}
                    className="flex cursor-pointer items-start gap-2"
                  >
                    <input
                      type="radio"
                      name={`rejection-mode-${goalId}`}
                      data-testid={
                        m === "vacate_one"
                          ? "publish-mode-vacate-one"
                          : "publish-mode-all-or-nothing"
                      }
                      checked={activeMode === m}
                      onChange={() => setMode(m)}
                      className="mt-0.5"
                    />
                    <span>
                      {t(
                        m === "vacate_one"
                          ? "collab.publishModal.modeVacateOne"
                          : "collab.publishModal.modeAllOrNothing",
                      )}
                    </span>
                  </label>
                ))}
              </div>
            </div>
          </div>
        )}
        <DialogFooter className="gap-2 sm:gap-2">
          {btn(
            "publish-plan-cancel-btn",
            t("collab.publishModal.cancelBtn"),
            close,
            "outline",
          )}
          {btn(
            "publish-plan-submit-btn",
            <>
              <CheckCircle2 className="mr-1.5 size-4" />
              {pubMut.isPending
                ? t("collab.publishModal.submittingBtn")
                : t("collab.publishModal.submitBtn")}
            </>,
            () => pubMut.mutate(),
            "default",
            !canSend,
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
