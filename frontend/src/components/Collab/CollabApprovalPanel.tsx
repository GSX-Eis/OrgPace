import { useMutation, useQuery } from "@tanstack/react-query"
import { AxiosError } from "axios"
import { Loader2 } from "lucide-react"
import { useEffect, useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  CapabilitiesService,
  CollabService,
  type DisplacedProjectOut,
  type FeedbackInput,
  type GoalCommitmentOut,
  type GoalDetail,
  type GoalWorkOut,
  type PatchLoadImpactOut,
  type PatchOut,
  type SafeAlternativeOut,
} from "@/client"
import { SectionCard } from "@/components/Common/WorkbenchPrimitives"
import {
  formatDaysPerWeek,
  formatPlanDateRange,
} from "@/components/PlanCanvas/planCanvasHelpers"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import {
  approveHardLock,
  canConfirmApprove,
  collabHardImpacts,
  isBlankReason,
  lockMessageKey,
  signableGoalIds,
} from "@/components/Reviews/approvalGates"
import {
  ActingForBadge,
  ConfirmApproveCheck,
  RejectPrivacyNote,
} from "@/components/Reviews/GateControls"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import useAuth from "@/hooks/useAuth"
import { useOrg } from "@/hooks/useOrg"
import { cn } from "@/lib/utils"
import {
  approvalDecisionLabel,
  collabLabel,
  type PatchOpSummaryContext,
  patchFailReasonText,
  patchSummaryLines,
  patchWorkTitles,
  rejectionReasonEntry,
  roleInWorkLabel,
} from "./plainLabels"

const S = CollabService
const muted = "text-xs text-muted-foreground"
const card =
  "space-y-2 rounded-lg border border-surface-border bg-background p-3"
const area = "block min-h-16 w-full rounded-md border bg-background p-2 text-sm"
const rej = "space-y-2 rounded-md border border-surface-border bg-muted/30 p-3"
const box = "space-y-1 rounded-md border px-2.5 py-2 text-xs"
const dangerBox = `${box} border-destructive/40 bg-destructive/5`
const subtleBox = `${box} border-surface-border/70 bg-muted/20`
const errCls =
  "rounded-lg border border-destructive/40 p-3 text-sm text-destructive"
const b = (
  label: string,
  onClick?: () => void,
  variant?: "outline" | "ghost" | "destructive",
  disabled?: boolean,
  type: "button" | "submit" = "button",
) => (
  <Button
    size="sm"
    variant={variant}
    type={type}
    disabled={disabled}
    onClick={onClick}
  >
    {label}
  </Button>
)

export function partitionPatches(
  ps: readonly PatchOut[],
  all: readonly PatchOut[],
  uid?: string | null,
) {
  const pids = new Set(ps.map((p) => p.id))
  const proposed = all.filter((p) => p.proposed_by_user_id === uid)
  const mids = new Set(proposed.map((p) => p.id))
  const other = all.filter((p) => !pids.has(p.id) && !mids.has(p.id))
  return { pending: [...ps], proposed, other }
}

export const selectFeedbackCommitments = (cs?: readonly GoalCommitmentOut[]) =>
  (cs ?? []).filter(
    (c): c is GoalCommitmentOut & { id: string } =>
      typeof c.id === "string" &&
      !c.person_redacted &&
      Boolean(
        c.status === "active" ||
          c.can_complete ||
          c.can_submit_feedback ||
          c.has_feedback,
      ),
  )

export const extractWorkCapabilityKeys = (
  ws: readonly GoalWorkOut[] | undefined,
  wid: string,
) =>
  ws
    ?.find((w) => w.id === wid)
    ?.required_capabilities?.map((x) =>
      typeof x?.key === "string" ? x.key : "",
    )
    .filter(Boolean) ?? []

export const isHighlightPatchInGoal = (
  highlightPatchId: string | undefined,
  pending: readonly Pick<PatchOut, "id">[],
  all: readonly Pick<PatchOut, "id">[],
  extraDrafts: readonly Pick<PatchOut, "id">[] = [],
) =>
  Boolean(highlightPatchId) &&
  [...pending, ...extraDrafts, ...all].some((p) => p.id === highlightPatchId)

const canActOn = (p: Pick<PatchOut, "status" | "my_pending_roles">) =>
  p.status === "pending" && (p.my_pending_roles?.length ?? 0) > 0

type Decision = "approved" | "rejected"
// Held at module scope so the lock and key survive drawer close/reopen.
const inflight = new Map<string, Decision>()
const decisionKeys = new Map<string, string>()
const subscribers = new Set<(n: number) => void>()
let tick = 0
const notifyInflight = () => {
  tick += 1
  for (const f of subscribers) f(tick)
}

export function getOrCreateIdempotencyKey(
  store: Map<string, string>,
  patchId: string,
  decision: "approved" | "rejected",
): string {
  const k = `${patchId}:${decision}`
  const existing = store.get(k)
  if (existing) return existing
  const next =
    globalThis.crypto?.randomUUID?.() ??
    `${patchId}-${decision}-${Date.now()}-${Math.random().toString(16).slice(2)}`
  store.set(k, next)
  return next
}

export function chainStatusLabel(
  role: string,
  decision: string,
  redacted: boolean,
  t: (k: string) => string,
): string {
  const self = role === "self_consent"
  if (redacted || decision === "rejected" || (decision === "approved" && !self))
    return approvalDecisionLabel(decision, redacted)
  const k =
    decision === "approved"
      ? "Confirmed"
      : self
        ? "ConfirmPending"
        : "ApprovalPending"
  return t(`collabApproval.chain${k}`)
}

const isAbsOver100 = (x: PatchLoadImpactOut) =>
  !x.is_redacted && typeof x.after_percent === "number" && x.after_percent > 100
const isHardOver = (x: PatchLoadImpactOut) =>
  Boolean(x.exceeds_hard_cap || x.load_state === "over_limit")

export function overCapacityKey(
  impacts: readonly PatchLoadImpactOut[],
  overCode: boolean,
): string | null {
  const k = impacts.some(isAbsOver100)
    ? "workloadOver100Blocked"
    : impacts.some(isHardOver)
      ? "workloadOverCapBlocked"
      : impacts.some((x) => x.exceeds_effective_cap)
        ? "workloadOverRegularBlocked"
        : overCode
          ? "workloadOverCapacityGeneric"
          : null
  return k && `collabApproval.${k}`
}

export function loadImpactLine(
  x: PatchLoadImpactOut,
  t: (k: string, p?: Record<string, unknown>) => string,
): string {
  const state = t(
    isAbsOver100(x)
      ? "collabApproval.loadStateOver"
      : isHardOver(x)
        ? "collabApproval.loadStateOverLimit"
        : x.exceeds_effective_cap
          ? "collabApproval.loadStateExceeds"
          : `collabApproval.loadState_${x.load_state ?? "unconfirmed"}`,
  )
  const pct = (n?: number | null) => (n == null ? "—" : `${n}%`)
  return x.is_redacted
    ? t("collabApproval.loadImpactRedacted", { week: x.week_start, state })
    : t("collabApproval.loadImpactLine", {
        name: x.employee_name ?? t("collab.redactedPerson"),
        week: x.week_start,
        before: pct(x.before_percent),
        after: pct(x.after_percent),
        state,
      })
}

export function sanitizeDisplacedProject(
  dp: DisplacedProjectOut,
  redacted: boolean,
) {
  const isRed = (s: string) => s.toLowerCase() === "redacted"
  const raw = (dp.affected_employee_names ?? [])
    .map((n) => n.trim())
    .filter(Boolean)
  const owner = str(dp.goal_owner_name)
  return {
    goalId: dp.goal_id,
    projectName: dp.project_name,
    isCriticalPath: Boolean(dp.is_critical_path),
    delayWorkdays: dp.delay_workdays ?? 0,
    goalOwnerMissing: Boolean(dp.goal_owner_approval_missing),
    goalOwnerName: redacted || !owner || isRed(owner) ? null : owner,
    visibleNames: redacted ? [] : raw.filter((n) => !isRed(n)),
    showRedactedAffected: (redacted && raw.length > 0) || raw.some(isRed),
  }
}

export function sanitizeSafeAlternative(
  alt: SafeAlternativeOut,
  redacted: boolean,
) {
  const isBorrowPool =
    alt.kind === "redacted_department_borrow" ||
    (redacted && !str(alt.employee_name))
  return {
    isBorrowPool,
    employeeName: isBorrowPool ? null : (str(alt.employee_name) ?? null),
    departmentName: str(alt.department_name) ?? null,
    availablePercent: alt.available_percent ?? null,
    availableBorrowCount: alt.available_borrow_count ?? 0,
    delayWorkdays: alt.delay_workdays ?? 0,
    managerApprovalRequired: Boolean(alt.manager_approval_required),
  }
}

export function formatSafeAltLine(
  alt: ReturnType<typeof sanitizeSafeAlternative>,
  t: (k: string, p?: Record<string, unknown>) => string,
): string {
  const dept = alt.departmentName
  const key = alt.isBorrowPool
    ? dept
      ? "collabApproval.safeAltBorrow"
      : "collabApproval.safeAltBorrowNoDept"
    : dept
      ? "collabApproval.safeAltVisible"
      : "collabApproval.safeAltVisibleNoDept"
  const base = t(key, {
    name: alt.employeeName ?? t("collab.redactedPerson"),
    dept,
    percent: alt.availablePercent ?? 0,
    count: alt.availableBorrowCount,
  })
  const delay = alt.delayWorkdays
    ? t("collabApproval.delayWorkdays", { days: alt.delayWorkdays })
    : t("collabApproval.safeAltZeroDelay")
  return [
    base,
    delay,
    alt.managerApprovalRequired && t("collabApproval.safeAltManagerApproval"),
  ]
    .filter(Boolean)
    .join(" · ")
}

const str = (v: unknown): string | undefined =>
  typeof v === "string" && v.trim() ? v.trim() : undefined
type CardRow = {
  workTitle: string
  stageTitle?: string
  personLabel: string
  roleLabel?: string
  windowLabel?: string
  daysPerWeek?: string
}

function buildStructuredCardItems(
  ops: Record<string, unknown>[] | null | undefined,
  goalDetail: GoalDetail | undefined,
  opCtx: PatchOpSummaryContext,
  redactedLabel: string,
  stageTitles?: Record<string, string> | null,
): CardRow[] {
  if (!ops?.length) return []
  const stMap = Object.fromEntries(
    (goalDetail?.stages ?? []).map((s) => [s.id, s.title] as const),
  )
  const wMap = Object.fromEntries(
    (goalDetail?.works ?? []).map((w) => [w.id, w] as const),
  )
  const stFor = (id?: string) =>
    id ? (stageTitles?.[id] ?? stMap[id]) : undefined
  const opSt: Record<string, string> = {}
  for (const op of ops)
    if (op.op === "add_work" && op.work && typeof op.work === "object") {
      const w = op.work as Record<string, unknown>,
        wid = str(w.work_id) ?? str(w.id),
        pid = str(w.parent_work_id),
        st = stFor(wid) ?? stFor(pid)
      if (wid && st) opSt[wid] = st
    }
  const out: CardRow[] = []
  const pushCm = (cm: Record<string, unknown>, fb?: string) => {
    const wid = str(cm.work_id) ?? "",
      w = wMap[wid],
      workTitle = opCtx.workTitles?.[wid] ?? w?.title ?? fb ?? wid
    if (!workTitle) return
    const pid = str(cm.person_id) ?? "",
      s = str(cm.start_date) ?? w?.window_start,
      e = str(cm.end_date) ?? w?.window_end,
      pct =
        typeof cm.allocation_percent === "number"
          ? cm.allocation_percent
          : null,
      r = str(cm.role_in_work)
    out.push({
      workTitle,
      stageTitle:
        opSt[wid] ??
        stFor(wid) ??
        (w?.parent_work_id ? stFor(w.parent_work_id) : undefined),
      personLabel: cm.person_redacted
        ? redactedLabel
        : (str(cm.person_name) ?? opCtx.personNames?.[pid] ?? pid),
      roleLabel: r ? roleInWorkLabel(r) : undefined,
      windowLabel: s && e ? formatPlanDateRange(s, e) : undefined,
      daysPerWeek: (pct != null ? formatDaysPerWeek(pct) : null) ?? undefined,
    })
  }
  for (const op of ops) {
    if (
      op.op === "upsert_commitment" &&
      op.commitment &&
      typeof op.commitment === "object"
    )
      pushCm(op.commitment as Record<string, unknown>)
    else if (
      (op.op === "split_work" || op.op === "merge_works") &&
      Array.isArray(op.new_commitments)
    ) {
      const fb =
        op.op === "merge_works" &&
        op.merged_work &&
        typeof op.merged_work === "object"
          ? str((op.merged_work as Record<string, unknown>).title)
          : undefined
      for (const c of op.new_commitments)
        if (c && typeof c === "object") pushCm(c as Record<string, unknown>, fb)
    }
  }
  return out
}

export function CollabApprovalPanel({
  orgId,
  goalId,
  goalDetail,
  highlightPatchId,
  formatError,
  onLocateGoal,
  onRefresh,
}: {
  orgId: string
  goalId?: string
  goalDetail?: GoalDetail
  highlightPatchId?: string
  formatError: (err: unknown) => string | null
  onLocateGoal?: (goalId: string) => void
  onRefresh: () => Promise<void>
}) {
  const { t } = useTranslation()
  const { user } = useAuth()
  const { roles } = useOrg()
  const [rejId, setRejId] = useState<string | null>(null)
  const [reason, setReason] = useState("")
  // Per patch, the preview the viewer confirmed; any change of it voids the tick.
  const [ack, setAck] = useState<Record<string, string | null>>({})
  const [, rerender] = useState(0)
  useEffect(() => {
    subscribers.add(rerender)
    return () => void subscribers.delete(rerender)
  }, [])
  const path = { org_id: orgId }
  const q = (m: boolean) => ({
    queryKey: ["collab", orgId, "patches", goalId ?? "all", m] as const,
    queryFn: async () => {
      const query = {
        goal_id: goalId ?? null,
        ...(m ? { pending_for_me: true } : {}),
      }
      return (await S.listCollabPatches({ path, query })).data
    },
  })
  const pendingQ = useQuery(q(true))
  const allQ = useQuery(q(false))
  const newGoalQ = useQuery({
    queryKey: ["collab", orgId, "new-goal-patches", goalId ?? "all"] as const,
    queryFn: async () =>
      (
        await S.listCollabPatches({ path, query: { goal_id: null } })
      ).data.filter((p) => !p.goal_id),
    enabled: Boolean(goalId),
  })
  const mergeUniq = (base: readonly PatchOut[], extra: readonly PatchOut[]) => {
    const seen = new Set(base.map((p) => p.id))
    return [...base, ...extra.filter((p) => !seen.has(p.id))]
  }
  const extraDrafts = newGoalQ.data ?? []
  const { pending, proposed, other } = partitionPatches(
    mergeUniq(
      pendingQ.data ?? [],
      extraDrafts.filter((p) => canActOn(p)),
    ),
    mergeUniq(allQ.data ?? [], extraDrafts),
    user?.id,
  )
  const inGoal = isHighlightPatchInGoal(
    highlightPatchId,
    pending,
    allQ.data ?? [],
    extraDrafts,
  )
  const focusQ = useQuery({
    queryKey: ["collab", orgId, "patch", highlightPatchId ?? ""] as const,
    queryFn: async () =>
      (
        await S.getCollabPatchDetail({
          path: { ...path, patch_id: highlightPatchId! },
        })
      ).data,
    enabled:
      !!highlightPatchId &&
      pendingQ.isSuccess &&
      allQ.isSuccess &&
      (!goalId || !newGoalQ.isPending) &&
      !inGoal,
    retry: false,
  })
  useEffect(() => {
    const gid = focusQ.data?.goal_id
    if (gid && gid !== goalId && onLocateGoal) onLocateGoal(gid)
  }, [focusQ.data?.goal_id, goalId, onLocateGoal])
  const focus = focusQ.data
  useEffect(() => {
    const ok =
      pending.some((p) => p.id === rejId && canActOn(p)) ||
      (focus?.id === rejId && canActOn(focus))
    if (rejId && !ok) {
      setRejId(null)
      setReason("")
    }
  }, [pending, focus, rejId])

  const onError = async (e: unknown) => {
    const st = e instanceof AxiosError ? e.response?.status : 0
    if (st === 409 || st === 404) await onRefresh()
  }
  const decide = useMutation({
    mutationFn: (v: {
      id: string
      d: "approved" | "rejected"
      r?: string | null
      allowElastic?: boolean
      idempotencyKey: string
    }) =>
      S.decideCollabPatch({
        path: { ...path, patch_id: v.id },
        headers: { "Idempotency-Key": v.idempotencyKey },
        body: {
          decision: v.d,
          reason: v.r ?? null,
          allow_elastic: Boolean(v.allowElastic),
        },
      }),
    onSuccess: async (_data, v) => {
      decisionKeys.delete(`${v.id}:${v.d}`)
      setRejId(null)
      setReason("")
      toast.success(t("collab.decidedToast"))
      await onRefresh()
    },
    onError,
    onSettled: (_data, _err, v) => {
      inflight.delete(v.id)
      notifyInflight()
    },
  })
  const withdraw = useMutation({
    mutationFn: (id: string) =>
      S.withdrawCollabPatch({ path: { ...path, patch_id: id } }),
    onSuccess: async () => {
      toast.success(t("collab.withdrawnToast"))
      await onRefresh()
    },
    onError,
  })

  if (pendingQ.isPending || allQ.isPending) return <ProfileLoading />
  if (pendingQ.isError || allQ.isError)
    return (
      <ProfileError
        retry={() => [pendingQ, allQ].forEach((x) => void x.refetch())}
      />
    )

  const isAdmin = roles.includes("org_admin")
  const doneCmts = selectFeedbackCommitments(goalDetail?.commitments)
  const mutErr = formatError(decide.error ?? withdraw.error)
  const workTitles = Object.fromEntries(
    (goalDetail?.works ?? []).map((w) => [w.id, w.title] as const),
  )
  const baseNames = Object.fromEntries(
    (goalDetail?.commitments ?? [])
      .filter((c) => c.employee_id && c.employee_name && !c.person_redacted)
      .map((c) => [c.employee_id!, c.employee_name!] as const),
  )

  const renderCard = (p: PatchOut, actionable: boolean) => {
    const hi = highlightPatchId === p.id
    const canAct = actionable && canActOn(p)
    const canW =
      p.status === "pending" && (p.proposed_by_user_id === user?.id || isAdmin)
    const isRej = canAct && rejId === p.id
    const isSelf = (p.my_pending_roles ?? []).includes("self_consent")
    const fail = patchFailReasonText(p.fail_reason, t)
    const reasons = (p.approvals ?? [])
      .map((a) => rejectionReasonEntry(a, user?.id))
      .filter((x): x is NonNullable<typeof x> => !!x)
    const opCtx: PatchOpSummaryContext = {
      workTitles: patchWorkTitles(p.ops, workTitles),
      personNames: baseNames,
    }
    const busy = () => inflight.size > 0
    const act = (d: Decision, r?: string | null) => {
      if (busy()) return
      inflight.set(p.id, d)
      notifyInflight()
      const idempotencyKey = getOrCreateIdempotencyKey(decisionKeys, p.id, d)
      withdraw.reset()
      decide.mutate({
        id: p.id,
        d,
        r,
        allowElastic: Boolean(p.allow_elastic),
        idempotencyKey,
      })
    }
    const openRej = () => {
      if (busy()) return
      decide.reset()
      withdraw.reset()
      setRejId(isRej ? null : p.id)
      setReason("")
    }
    const wd = () => {
      if (busy() || withdraw.isPending) return
      decide.reset()
      withdraw.mutate(p.id)
    }
    const proposer = p.proposed_by_name || t("collab.unknownProposer")
    const refCb = hi
      ? (el: HTMLLIElement | null) => el?.scrollIntoView?.({ block: "nearest" })
      : undefined
    const submitting = inflight.get(p.id)
    const decP = busy()
    const redactedCrossDept =
      Boolean(p.has_redacted_cross_department) ||
      (p.approvals ?? []).some((a) => Boolean(a.is_redacted))
    const required = p.required_approvals ?? []
    const decided = p.approvals ?? []
    const chain = [
      ...(required.length ? required : decided).map((a, i) => ({
        key: `${a.approval_role}-${i}`,
        role: a.approval_role,
        decision: a.decision as string,
        red: Boolean(a.is_redacted) || a.decision === "not_reached",
        subject: a.subject_employee_name,
      })),
      ...(required.length ? [] : (p.my_pending_roles ?? []))
        .filter((r) => !decided.some((a) => a.approval_role === r))
        .map((r) => ({
          key: r,
          role: r,
          decision: "pending",
          red: false,
          subject: null,
        })),
    ]
    const impacts = p.load_impact ?? []
    const hardLock = approveHardLock(
      collabHardImpacts(impacts, Boolean(p.allow_elastic)),
      p.displaced_projects,
      signableGoalIds(p),
    )
    // The server could not compute the impact: unknown is not "no impact".
    const impactUnknown = p.impact_available === false
    const previewKey = JSON.stringify([
      p.id,
      p.base_revision,
      p.allow_elastic,
      p.visibility_mode,
      p.has_redacted_cross_department,
      p.impact_available,
      p.my_pending_roles,
      impacts,
      p.displaced_projects,
      p.required_approvals,
    ])
    // The first change of the preview voids the tick for good: reverting the
    // numbers must not bring an old confirmation back.
    const given = ack[p.id]
    if (given && given !== previewKey) setAck((a) => ({ ...a, [p.id]: null }))
    const confirmed = given === previewKey
    const overKey = overCapacityKey(
      impacts,
      Boolean(p.fail_reason?.split(",").includes("over_capacity")),
    )
    const displacedList = (p.displaced_projects ?? []).map((dp) =>
      sanitizeDisplacedProject(dp, redactedCrossDept),
    )
    const safeAltList = (p.safe_alternatives ?? []).map((alt) =>
      sanitizeSafeAlternative(alt, redactedCrossDept),
    )
    return (
      <li
        key={p.id}
        ref={refCb}
        data-patch-id={p.id}
        data-highlighted={hi ? "true" : undefined}
        aria-current={hi ? "true" : undefined}
        className={cn(card, hi && "ring-2 ring-primary")}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-sm">{collabLabel(p.kind)}</span>
            <Badge variant="outline">{collabLabel(p.status)}</Badge>
            {p.new_goal && (
              <Badge variant="secondary">{t("collab.newGoalDraftBadge")}</Badge>
            )}
            {p.patch_group_id && (
              <Badge variant="outline">
                {t("collab.groupBadge", {
                  count: p.group_members?.length || 1,
                })}
              </Badge>
            )}
            {p.allow_elastic && (
              <Badge variant="secondary">{t("collab.elasticBadge")}</Badge>
            )}
            {fail && <Badge variant="secondary">{fail}</Badge>}
            {(p.goal_title || p.new_goal?.title) && (
              <span className={muted}>{p.goal_title || p.new_goal?.title}</span>
            )}
          </div>
          <span className={muted}>
            {t("collab.proposedBy", { name: proposer })}
          </span>
        </div>
        {p.new_goal && (
          <p className={muted}>
            {t("collab.goalWindow", {
              start: p.new_goal.target_start,
              end: p.new_goal.target_end,
            })}
          </p>
        )}
        {p.patch_group_id && (
          <div className="space-y-1 rounded-md bg-muted/40 p-2 text-xs">
            <p className="text-muted-foreground">
              {t("collab.groupAtomicNotice")}
            </p>
            {!!p.group_members?.length && (
              <div className="flex flex-wrap gap-1.5">
                {p.group_members.map((m) => (
                  <Badge key={m.patch_id} variant="secondary">
                    {`${m.goal_title || t("collab.newGoalDraftBadge")} · ${collabLabel(m.status)}`}
                  </Badge>
                ))}
              </div>
            )}
          </div>
        )}
        {overKey && (
          <p
            data-testid={`approval-over-capacity-${p.id}`}
            className={`${dangerBox} font-medium text-destructive`}
          >
            {t(overKey)}
          </p>
        )}
        {impacts.length > 0 && (
          <div
            data-testid={`approval-load-impact-${p.id}`}
            className={subtleBox}
          >
            <p className="font-medium text-foreground">
              {t("collabApproval.loadImpactHeading")}
            </p>
            <ul className="space-y-0.5 tabular-nums">
              {impacts.map((x, i) => (
                <li key={i}>
                  {loadImpactLine(x, (k, v) => (v ? t(k, v) : t(k)))}
                </li>
              ))}
            </ul>
          </div>
        )}
        {displacedList.length > 0 && (
          <div
            data-testid={`approval-displaced-projects-${p.id}`}
            className={dangerBox}
          >
            <p className="font-semibold text-destructive">
              {t("collabApproval.impactHeading")}
            </p>
            <ul className="space-y-1">
              {displacedList.map((dp) => (
                <li
                  key={dp.goalId}
                  className="flex flex-wrap items-center gap-x-2 gap-y-1"
                >
                  <span className="font-medium">{dp.projectName}</span>
                  {dp.isCriticalPath && (
                    <Badge variant="destructive">
                      {t("collabApproval.criticalPathBadge")}
                    </Badge>
                  )}
                  <span className="tabular-nums text-destructive">
                    {dp.delayWorkdays > 0
                      ? t("collabApproval.delayWorkdays", {
                          days: dp.delayWorkdays,
                        })
                      : t("collabApproval.noDelay")}
                  </span>
                  {dp.goalOwnerMissing && (
                    <Badge variant="outline">
                      {t(
                        dp.goalOwnerName
                          ? "collabApproval.goalOwnerMissingNamed"
                          : "collabApproval.goalOwnerMissing",
                        { name: dp.goalOwnerName ?? "" },
                      )}
                    </Badge>
                  )}
                  {dp.visibleNames.length > 0 && (
                    <span className={muted}>
                      {t("collabApproval.affectedEmployees", {
                        names: dp.visibleNames.join("、"),
                      })}
                    </span>
                  )}
                  {dp.showRedactedAffected && (
                    <span className={muted}>
                      {t("collabApproval.redactedAffectedEmployees")}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
        {p.allow_elastic && (
          <p className={muted}>{t("collab.elasticNotice")}</p>
        )}
        {!!p.ops?.length &&
          (() => {
            const cardItems = buildStructuredCardItems(
              p.ops,
              goalDetail,
              opCtx,
              t("collab.redactedPerson"),
              p.stage_titles,
            )
            return (
              <div className="space-y-2">
                {cardItems.length > 0 && (
                  <div
                    data-testid={`approval-structured-card-${p.id}`}
                    className="grid gap-1.5 sm:grid-cols-2"
                  >
                    {cardItems.map((ci, idx) => (
                      <div
                        key={idx}
                        className="space-y-0.5 rounded-md border border-surface-border bg-muted/20 px-2.5 py-2 text-xs"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-1">
                          <span className="font-medium text-foreground">
                            {ci.workTitle}
                          </span>
                          {ci.stageTitle && (
                            <span className="text-muted-foreground">
                              {ci.stageTitle}
                            </span>
                          )}
                        </div>
                        <div className="flex flex-wrap items-center gap-x-2 text-muted-foreground">
                          <span>
                            {t("collab.approvalCardPerson", {
                              name: ci.personLabel,
                            })}
                          </span>
                          {ci.roleLabel && <span>· {ci.roleLabel}</span>}
                          {ci.daysPerWeek != null && (
                            <span>
                              ·{" "}
                              {t("collab.planCanvas.daysPerWeek", {
                                days: ci.daysPerWeek,
                              })}
                            </span>
                          )}
                          {ci.windowLabel && <span>· {ci.windowLabel}</span>}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
                <div
                  data-testid={`approval-op-details-${p.id}`}
                  className={subtleBox}
                >
                  <p className="font-medium text-foreground">
                    {t("collabApproval.opDetailsHeading")}
                  </p>
                  <ul className={`mt-1 list-disc space-y-0.5 pl-4 ${muted}`}>
                    {patchSummaryLines(p.ops, opCtx).map((l, i) => (
                      <li key={i}>{l}</li>
                    ))}
                  </ul>
                </div>
              </div>
            )
          })()}
        {chain.length > 0 && (
          <div data-testid={`approval-chain-${p.id}`} className={subtleBox}>
            <p className="font-medium text-foreground">
              {t("collabApproval.approvalChainHeading")}
            </p>
            <div className="flex flex-wrap gap-1.5">
              {chain.map((a) => {
                const rb = collabLabel(a.role)
                const role =
                  !a.red && a.subject
                    ? t("collab.approvalRoleFor", { role: rb, name: a.subject })
                    : rb
                return (
                  <Badge key={a.key} variant="secondary">
                    {t("collab.approvalLine", {
                      role,
                      status: chainStatusLabel(a.role, a.decision, a.red, t),
                    })}
                  </Badge>
                )
              })}
            </div>
            {redactedCrossDept && (
              <p className={muted}>{t("collabApproval.redactedChainHint")}</p>
            )}
          </div>
        )}
        {safeAltList.length > 0 && (
          <div
            data-testid={`approval-safe-alternatives-${p.id}`}
            className={`${box} border-emerald-500/40 bg-emerald-500/5`}
          >
            <p className="font-medium text-emerald-800 dark:text-emerald-200">
              {t("collabApproval.safeAlternativesHeading")}
            </p>
            <ul className="list-disc space-y-0.5 pl-4">
              {safeAltList.map((alt, idx) => (
                <li key={idx}>
                  {formatSafeAltLine(alt, (k, v) => (v ? t(k, v) : t(k)))}
                </li>
              ))}
            </ul>
          </div>
        )}
        {reasons.map((e, i) => (
          <p key={i} className={muted}>
            {t(e.key, { reason: e.reason })}
          </p>
        ))}
        {submitting && (
          <div
            role="status"
            aria-live="polite"
            data-testid={`approval-submitting-${p.id}`}
            className={`${box} border-primary/30 bg-primary/5`}
          >
            <div className="flex items-center gap-2 font-medium">
              <Loader2 className="size-3.5 animate-spin text-primary" />
              {t("collabApproval.submittingTitle")}
            </div>
            <div className="h-1 w-full overflow-hidden rounded-full bg-primary/15">
              <div className="h-full w-2/5 animate-pulse rounded-full bg-primary" />
            </div>
            <p className={muted}>{t("collabApproval.submittingEta")}</p>
          </div>
        )}
        {canAct && (
          <div className="space-y-1">
            <ActingForBadge name={p.acting_for_name} />
            <ConfirmApproveCheck
              checked={confirmed}
              onChange={(v) =>
                setAck((a) => ({ ...a, [p.id]: v ? previewKey : null }))
              }
              revocable="none"
            />
            {impactUnknown && (
              <p role="alert" className="text-xs text-destructive">
                {t("collab.projectionError")}
              </p>
            )}
            {hardLock && (
              <p role="alert" className="text-xs text-destructive">
                {t(
                  lockMessageKey(
                    hardLock,
                    impacts.map((i) => i.after_percent),
                  ),
                )}
              </p>
            )}
          </div>
        )}
        {(canAct || canW) && (
          <div className="flex flex-wrap gap-2">
            {canAct &&
              b(
                t(
                  submitting === "approved"
                    ? "collabApproval.approvingBtn"
                    : "collab.approveBtn",
                ),
                () => act("approved"),
                undefined,
                decP ||
                  impactUnknown ||
                  !canConfirmApprove(confirmed, hardLock),
              )}
            {canAct &&
              b(
                t(
                  submitting === "rejected"
                    ? "collabApproval.rejectingBtn"
                    : "collab.rejectBtn",
                ),
                openRej,
                "outline",
                decP,
              )}
            {canW &&
              b(
                t("collab.withdrawBtn"),
                wd,
                "ghost",
                withdraw.isPending || decP,
              )}
          </div>
        )}
        {isRej && (
          <form
            className={rej}
            onSubmit={(e) => {
              e.preventDefault()
              if (!isBlankReason(reason)) act("rejected", reason.trim())
            }}
          >
            <RejectPrivacyNote
              i18nKey={
                isSelf
                  ? "collab.rejectPrivacyNotice"
                  : p.patch_group_id
                    ? "inbox.collabInvitation.rejectPrivacyNoteGroupManager"
                    : "collab.rejectManagerNotice"
              }
            />
            <label className="block space-y-1 text-xs">
              <span>
                {t(
                  isSelf
                    ? "collab.rejectReasonLabel"
                    : "collab.rejectManagerReasonLabel",
                )}
              </span>
              <textarea
                required
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                maxLength={500}
                className={area}
              />
            </label>
            <div className="flex gap-2">
              {b(
                t("collab.confirmRejectBtn"),
                undefined,
                "destructive",
                decP || isBlankReason(reason),
                "submit",
              )}
              {b(t("common.actions.cancel"), () => setRejId(null), "ghost")}
            </div>
          </form>
        )}
      </li>
    )
  }

  const secs: [string, string, PatchOut[], string?, boolean?][] = [
    ["pending", "collab.pendingSection", pending, "collab.emptyPending", true],
    ["proposed", "collab.proposedSection", proposed, "collab.emptyProposed"],
  ]
  if (focusQ.data && !inGoal)
    secs.unshift([
      "focused",
      "collab.focusedSection",
      [focusQ.data],
      undefined,
      true,
    ])
  if (other.length) secs.push(["other", "collab.otherSection", other])

  return (
    <div className="space-y-4">
      {mutErr && (
        <p role="alert" className={errCls}>
          {mutErr}
        </p>
      )}
      {secs.map(([k, tk, xs, ek, act]) => (
        <SectionCard key={k} className="space-y-3">
          <h3 className="text-sm font-semibold">{t(tk)}</h3>
          {xs.length ? (
            <ul className="space-y-2">{xs.map((p) => renderCard(p, !!act))}</ul>
          ) : (
            <p className="text-sm text-muted-foreground">{ek ? t(ek) : ""}</p>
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
  const wt = works?.find((w) => w.id === c.work_id)?.title
  const defs = extractWorkCapabilityKeys(works, c.work_id)
  const dict = useQuery({
    queryKey: ["assignment-feedback-capabilities", orgId],
    queryFn: async () =>
      (await CapabilitiesService.readCapabilities({ path: { org_id: orgId } }))
        .data.data,
    enabled: open && Boolean(c.can_submit_feedback),
  })
  const submit = useMutation({
    mutationFn: (body: FeedbackInput) =>
      S.createCommitmentFeedback({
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
  const complete = useMutation({
    mutationFn: () =>
      S.completeCollabCommitment({
        path: { org_id: orgId, commitment_id: c.id },
      }),
    onSuccess: async () => {
      toast.success(t("collab.completedToast"))
      await onSubmitted()
    },
  })
  const done = Boolean(c.has_feedback || submit.isSuccess)
  const canOpen = !done && Boolean(c.can_submit_feedback)
  const canComplete = !done && Boolean(c.can_complete)
  const name = c.employee_name || t("collab.redactedPerson")
  const errMsg =
    formErr ?? formatError(dict.error ?? submit.error ?? complete.error)
  const alloc =
    c.allocation_percent != null && c.start_date && c.end_date
      ? t("collab.allocationSummary", {
          percent: c.allocation_percent,
          start: c.start_date,
          end: c.end_date,
        })
      : ""
  const meta = [c.role_in_work ? roleInWorkLabel(c.role_in_work) : "", alloc]
    .filter(Boolean)
    .join(" · ")
  const toggle = (next: boolean) => {
    setFormErr(null)
    if (next) submit.reset()
    setOpen(next)
  }
  const onFbSubmit = (e: React.FormEvent<HTMLFormElement>) => {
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
  }
  return (
    <li className={card} data-commitment-id={c.id}>
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{wt ? `${name} · ${wt}` : name}</span>
          {c.status === "active" && (
            <Badge variant="outline">{collabLabel(c.status)}</Badge>
          )}
          {meta && <span className={muted}>{meta}</span>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {canComplete &&
            b(
              t("collab.markCompleteBtn"),
              () => complete.mutate(),
              "outline",
              complete.isPending,
            )}
          {canOpen &&
            !open &&
            b(t("collab.feedbackBtn"), () => toggle(true), "outline")}
          {done && (
            <span className={muted}>{t("collab.feedbackSubmitted")}</span>
          )}
        </div>
      </div>
      {!open && errMsg && (
        <p role="alert" className={errCls}>
          {errMsg}
        </p>
      )}
      {canOpen && open && (
        <form
          aria-label={t("collab.feedbackFormAria")}
          className="space-y-2"
          onSubmit={onFbSubmit}
        >
          <label className="block space-y-1 text-xs">
            <span>{t("collab.feedbackLabel")}</span>
            <textarea
              name="feedback"
              required
              minLength={20}
              maxLength={500}
              className={area}
            />
          </label>
          <fieldset className="grid gap-1.5 sm:grid-cols-2">
            <legend className={muted}>
              {t("collab.feedbackCapabilities")}
            </legend>
            {dict.data?.map(({ key, name: cn2 }) => (
              <label key={key} className="flex items-center gap-1.5 text-xs">
                <input
                  type="checkbox"
                  name="capability"
                  value={key}
                  defaultChecked={defs.includes(key)}
                />
                {cn2}
              </label>
            ))}
          </fieldset>
          {errMsg && (
            <p role="alert" className={errCls}>
              {errMsg}
            </p>
          )}
          <div className="flex gap-2">
            {b(
              t("collab.feedbackSubmitBtn"),
              undefined,
              undefined,
              !dict.isSuccess || submit.isPending,
              "submit",
            )}
            {b(t("common.actions.cancel"), () => toggle(false), "ghost")}
          </div>
        </form>
      )}
    </li>
  )
}
