import { useMutation, useQuery } from "@tanstack/react-query"
import { Link } from "@tanstack/react-router"
import { useTranslation } from "react-i18next"
import {
  CapacityService,
  CollabService,
  type PatchOut,
  type WorkloadRequestPublic,
} from "@/client"
import { AppealDetails, AppealResolve } from "@/components/Admin/Disputes"
import { previewCovers } from "@/components/Capacity/Approvals"
import { capacityKeys } from "@/components/Capacity/queries"
import { formatCapacityPercent } from "@/components/Capacity/shared"
import { getOrCreateIdempotencyKey } from "@/components/Collab/CollabApprovalPanel"
import {
  patchSummaryLines,
  patchWorkTitles,
} from "@/components/Collab/plainLabels"
import { SetupError } from "@/components/Setup/SetupError"
import { ApprovalReviewDrawer } from "./ApprovalReviewDrawer"
import { localizePreview } from "./ApprovalWorkbench"
import {
  collabHardImpacts,
  signableGoalIds,
  workloadImpact,
  worstImpact,
} from "./approvalGates"
import type { ApprovalRow } from "./approvalRows"
import {
  assertOnline,
  decisionMessage,
  useDecisionFeedback,
} from "./decisionFeedback"
import { ProfileDrawerDecision } from "./ProfileDrawerDecision"

type RowOf<K extends ApprovalRow["kind"]> = Extract<ApprovalRow, { kind: K }>
type Ctx = {
  orgId: string
  revocable: "admin" | "request"
  /** Called after a decision was saved; the host closes the drawer. */
  onDecided: () => void
  onClose: () => void
}

const noop = () => {}
const linkClass = "text-primary text-sm underline"
const Notes = ({ items }: { items: readonly string[] }) => (
  <ul className="list-disc space-y-0.5 pl-4 text-xs">
    {items.map((x) => (
      <li key={x}>{x}</li>
    ))}
  </ul>
)

/** Largest per-person load the request asks for; redacted views may show it. */
const requestedPercent = (ops: PatchOut["ops"]) => {
  const pcts = (ops ?? []).flatMap((op) =>
    [
      op.commitment,
      ...(Array.isArray(op.new_commitments) ? op.new_commitments : []),
    ].map((c) =>
      c && typeof c === "object" && !Array.isArray(c)
        ? c.allocation_percent
        : undefined,
    ),
  )
  const nums = pcts.filter((n): n is number => typeof n === "number")
  return nums.length ? Math.max(...nums) : undefined
}

// One key per patch and decision survives retries until the decision is saved.
const decisionKeys = new Map<string, string>()

/** 420px review drawer for any queue row; opening it never writes. */
export function ApprovalRowDrawer({
  row,
  ...ctx
}: Ctx & { row: ApprovalRow | null }) {
  if (!row) return null
  switch (row.kind) {
    case "profile":
      return <ProfileDrawer row={row} {...ctx} />
    case "appeal":
      return <AppealDrawer row={row} {...ctx} />
    case "workload":
      return <WorkloadDrawer row={row} {...ctx} />
    case "collab":
      return <CollabDrawer row={row} {...ctx} />
  }
}

/** Profile changes are decided item by item right here; the detail page shows the evidence text. */
function ProfileDrawer({
  row,
  orgId,
  revocable,
  onDecided,
  onClose,
}: Ctx & { row: RowOf<"profile"> }) {
  const { t } = useTranslation()
  const r = row.source
  return (
    <ApprovalReviewDrawer
      open
      onOpenChange={(open) => !open && onClose()}
      title={r.employee_name}
      requestKey={row.key}
      actingForName={row.actingForName}
      decision={
        row.decidable ? (
          <ProfileDrawerDecision
            key={row.key}
            orgId={orgId}
            requestId={row.id}
            employeeName={r.employee_name}
            revocable={revocable}
            onDecided={onDecided}
          />
        ) : null
      }
      footer={
        row.decidable ? (
          <Link
            className={linkClass}
            to="/reviews/$requestId"
            params={{ requestId: row.id }}
          >
            {t("reviews.list.profile.reviewAction")}
          </Link>
        ) : (
          <p role="status" className="text-xs text-muted-foreground">
            {r.unavailable_reason?.trim() ||
              t("reviews.workbench.role.readOnly")}
          </p>
        )
      }
      onApprove={noop}
      onReject={noop}
    >
      <Notes items={(r.capability_preview ?? []).map(localizePreview)} />
      <Notes items={r.batch_block_reasons ?? []} />
    </ApprovalReviewDrawer>
  )
}

function AppealDrawer({
  row,
  orgId,
  onDecided,
  onClose,
}: Ctx & { row: RowOf<"appeal"> }) {
  const { t } = useTranslation()
  const a = row.source
  const subject = [a.employee_name, a.capability_name]
    .filter(Boolean)
    .join(" · ")
  return (
    <ApprovalReviewDrawer
      open
      onOpenChange={(open) => !open && onClose()}
      title={subject || t("admin.disputes.heading")}
      requestKey={row.key}
      ownRequest={row.isOwnAppeal}
      ownNotice={t("admin.disputes.ownAppealNotice")}
      childrenTitle={t("admin.disputes.heading")}
      decision={
        row.isOwnAppeal ? null : (
          <AppealResolve
            orgId={orgId}
            appeal={a}
            isOwn={false}
            onResolved={onDecided}
          />
        )
      }
      onApprove={noop}
      onReject={noop}
    >
      {subject && <p className="font-medium">{subject}</p>}
      {/* The resolve form shows the comparison and the reason itself. */}
      {row.isOwnAppeal && <AppealDetails appeal={a} />}
    </ApprovalReviewDrawer>
  )
}

function WorkloadDrawer({
  row,
  orgId,
  revocable,
  onDecided,
  onClose,
}: Ctx & { row: RowOf<"workload"> }) {
  const { t } = useTranslation()
  const feedback = useDecisionFeedback(orgId)
  const request: WorkloadRequestPublic = row.source
  // Authorized by the request itself, like the list view, so delegates see every week.
  const preview = useQuery({
    queryKey: [...capacityKeys.workloadRequests(orgId), request.id, "preview"],
    queryFn: async () =>
      (
        await CapacityService.previewWorkloadRequest({
          path: { org_id: orgId, request_id: request.id },
        })
      ).data,
    retry: false,
  })
  const impact =
    preview.data && previewCovers(preview.data, request)
      ? workloadImpact(preview.data.weeks, {
          requested_percent: request.requested_percent,
          start_week: preview.data.start_week,
          end_week: preview.data.end_week,
        })
      : undefined
  // Loading, a refresh in flight, a failed refresh (even over cached data) or a partial range never unlocks approval.
  const loading = preview.isPending || preview.isFetching
  const ready = !loading && !preview.isError && Boolean(impact)
  const decide = useMutation({
    networkMode: "always",
    mutationFn: (v: { approve: boolean; note: string | null }) => {
      assertOnline()
      return CapacityService.decideWorkloadRequest({
        path: { org_id: orgId, request_id: request.id },
        body: v,
      })
    },
    onSuccess: (_data, v) => {
      const verdict = v.approve ? "approved" : "rejected"
      const subject = t("reviews.feedback.workloadSubject", {
        name: request.employee_name || t("capacity.approvals.employeeFallback"),
        percent: formatCapacityPercent(request.requested_percent),
      })
      return feedback.decided(
        { kind: "workload", id: request.id },
        verdict,
        decisionMessage(t, verdict, subject, revocable),
        onDecided,
      )
    },
    onError: feedback.failed,
  })
  return (
    <ApprovalReviewDrawer
      open
      onOpenChange={(open) => !open && onClose()}
      title={t("capacity.approvals.summaryRequest", {
        name: request.employee_name || t("capacity.approvals.employeeFallback"),
        percent: formatCapacityPercent(request.requested_percent),
      })}
      requestKey={row.key}
      // The tick belongs to the exact reviewed preview.
      confirmKey={
        ready
          ? JSON.stringify([row.key, request, preview.data])
          : `${row.key}:pending`
      }
      actingForName={row.actingForName}
      load={
        ready && impact
          ? { before: impact.before_percent, after: impact.after_percent }
          : undefined
      }
      approveDisabled={!ready}
      revocable={revocable}
      rejectNoteKey="capacity.approvals.returnPrivacyNote"
      busy={decide.isPending}
      childrenTitle={t("capacity.approvals.articleAria")}
      onApprove={() => ready && decide.mutate({ approve: true, note: null })}
      onReject={(note) => decide.mutate({ approve: false, note })}
      footer={<SetupError error={decide.error} />}
    >
      <p className="whitespace-pre-wrap break-words">{request.reason}</p>
      {!ready && (
        <p
          role={loading ? "status" : "alert"}
          data-testid="workload-base-state"
          className="text-xs text-muted-foreground"
        >
          {t(
            loading
              ? "capacity.approvals.baseLoading"
              : "capacity.approvals.baseUnavailable",
          )}
        </p>
      )}
    </ApprovalReviewDrawer>
  )
}

function CollabDrawer({
  row,
  orgId,
  onDecided,
  onClose,
}: Ctx & { row: RowOf<"collab"> }) {
  const { t } = useTranslation()
  const feedback = useDecisionFeedback(orgId)
  const p: PatchOut = row.source
  const impacts = p.load_impact ?? []
  const project = p.goal_title || p.new_goal?.title || undefined
  const percent = requestedPercent(p.ops)
  const decide = useMutation({
    networkMode: "always",
    mutationFn: (v: { d: "approved" | "rejected"; reason: string | null }) => {
      assertOnline()
      return CollabService.decideCollabPatch({
        path: { org_id: orgId, patch_id: p.id },
        headers: {
          "Idempotency-Key": getOrCreateIdempotencyKey(decisionKeys, p.id, v.d),
        },
        body: {
          decision: v.d,
          reason: v.reason,
          allow_elastic: Boolean(p.allow_elastic),
        },
      })
    },
    onSuccess: (_data, v) => {
      decisionKeys.delete(`${p.id}:${v.d}`)
      const summary =
        percent !== undefined
          ? formatCapacityPercent(percent)
          : patchSummaryLines(p.ops, { workTitles: patchWorkTitles(p.ops) })[0]
      const subject = [
        !p.has_redacted_cross_department && p.proposed_by_name?.trim(),
        project ?? t("reviews.gate.impactHeading"),
        summary,
      ]
        .filter(Boolean)
        .join(" · ")
      return feedback.decided(
        { kind: "collab", id: p.id },
        v.d,
        decisionMessage(t, v.d, subject, "none"),
        onDecided,
      )
    },
    onError: feedback.failed,
  })
  const worst = worstImpact(impacts)
  // Any pending self_consent (alone or with a manager/owner signature) is
  // decided in the inbox: approving signs every matching role and needs the
  // self-reported load check, and a rejection is recorded as the employee's own.
  const inboxOnly = row.selfConsent
  return (
    <ApprovalReviewDrawer
      open
      onOpenChange={(open) => !open && onClose()}
      title={project ?? t("reviews.gate.impactHeading")}
      // The tick belongs to everything shown: impact, affected projects and chain.
      requestKey={row.key}
      confirmKey={JSON.stringify([
        row.key,
        p.base_revision,
        p.allow_elastic,
        p.visibility_mode,
        p.has_redacted_cross_department,
        p.impact_available,
        p.my_pending_roles,
        impacts,
        p.displaced_projects,
        p.required_approvals,
      ])}
      actingForName={row.actingForName}
      redacted={Boolean(p.has_redacted_cross_department)}
      requesterProject={project}
      requestedPercent={requestedPercent(p.ops)}
      load={
        worst
          ? { before: worst.before_percent, after: worst.after_percent }
          : undefined
      }
      loadImpacts={collabHardImpacts(impacts, Boolean(p.allow_elastic))}
      displaced={p.displaced_projects}
      signableGoalId={signableGoalIds(p)}
      chain={p.required_approvals}
      approveDisabled={p.impact_available === false}
      revocable="none"
      rejectNoteKey={
        p.patch_group_id
          ? "inbox.collabInvitation.rejectPrivacyNoteGroupManager"
          : "collab.rejectManagerNotice"
      }
      busy={decide.isPending}
      decision={inboxOnly ? null : undefined}
      footer={
        inboxOnly ? (
          <Link className={linkClass} to="/inbox">
            {t("common.nav.items.inbox")}
          </Link>
        ) : (
          <SetupError error={decide.error} />
        )
      }
      onApprove={() =>
        !inboxOnly && decide.mutate({ d: "approved", reason: null })
      }
      onReject={(reason) =>
        !inboxOnly && decide.mutate({ d: "rejected", reason })
      }
    />
  )
}
