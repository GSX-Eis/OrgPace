import { useMutation, useQuery } from "@tanstack/react-query"
import { Link } from "@tanstack/react-router"
import { useRef } from "react"
import { useTranslation } from "react-i18next"
import {
  CapacityService,
  CollabService,
  type PatchOut,
  type WorkloadRequestPublic,
} from "@/client"
import { AppealResolve } from "@/components/Admin/Disputes"
import { previewCovers } from "@/components/Capacity/Approvals"
import { capacityKeys } from "@/components/Capacity/queries"
import { getOrCreateIdempotencyKey } from "@/components/Collab/CollabApprovalPanel"
import { SetupError } from "@/components/Setup/SetupError"
import { Button } from "@/components/ui/button"
import { useOrg } from "@/hooks/useOrg"
import { ApprovalReviewDrawer } from "./ApprovalReviewDrawer"
import { signableGoalIds, workloadImpact, worstImpact } from "./approvalGates"
import type { ApprovalRow } from "./approvalRows"

type Common = {
  actingForName: string | null
  revocable: "admin" | "request"
  onDecided: () => void
}

/** The 420px review drawer for one queue row. Opening it never writes. */
export function ApprovalRowDrawer({
  row,
  onClose,
  ...common
}: { row: ApprovalRow | null; onClose: () => void } & Omit<
  Common,
  "actingForName"
>) {
  const { t } = useTranslation()
  const orgId = useOrgId()
  const shared = { ...common, actingForName: row?.actingForName ?? null }
  const props = (title: string, key: string) => ({
    open: true,
    onOpenChange: (open: boolean) => !open && onClose(),
    title,
    requestKey: key,
    actingForName: shared.actingForName,
    revocable: shared.revocable,
    onApprove: () => {},
    onReject: () => {},
  })
  if (!row) return null
  if (row.kind === "profile")
    return (
      <ApprovalReviewDrawer
        {...props(row.source.employee_name, row.key)}
        childrenTitle={t("reviews.workbench.capabilities")}
        decision={
          <Button asChild>
            <Link
              to="/reviews/$requestId"
              params={{ requestId: row.id }}
              data-testid="drawer-open-detail"
            >
              {t("reviews.workbench.openDetail")}
            </Link>
          </Button>
        }
      >
        <ul className="list-disc space-y-1 pl-4 text-xs">
          {(row.source.capability_preview ?? []).map((c) => (
            <li key={c}>{c}</li>
          ))}
          {(row.source.batch_block_reasons ?? []).map((r) => (
            <li key={r} className="text-amber-700 dark:text-amber-300">
              {r}
            </li>
          ))}
        </ul>
      </ApprovalReviewDrawer>
    )
  if (row.kind === "appeal")
    return (
      <ApprovalReviewDrawer
        {...props(t("reviews.workbench.kind.appeal"), row.key)}
        ownRequest={row.isOwnAppeal}
        decision={
          row.isOwnAppeal ? undefined : (
            <AppealResolve
              orgId={orgId}
              appeal={row.source}
              isOwn={false}
              onResolved={() => {
                shared.onDecided()
                onClose()
              }}
            />
          )
        }
      />
    )
  if (row.kind === "workload")
    return (
      <WorkloadDrawer
        request={row.source}
        {...shared}
        base={props(row.source.employee_name ?? "", row.key)}
        onClose={onClose}
      />
    )
  return (
    <CollabDrawer
      patch={row.source}
      {...shared}
      base={props(row.source.goal_title ?? "", row.key)}
      onClose={onClose}
    />
  )
}

const useOrgId = () => useOrg().org?.id ?? ""

type Body = {
  open: boolean
  onOpenChange: (open: boolean) => void
  title: string
  requestKey: string
  actingForName: string | null
  revocable: "admin" | "request"
  onApprove: () => void
  onReject: (reason: string) => void
}

function WorkloadDrawer({
  request,
  base,
  onDecided,
  onClose,
}: Common & {
  request: WorkloadRequestPublic
  base: Body
  onClose: () => void
}) {
  const { t } = useTranslation()
  const orgId = useOrgId()
  const { employeeId } = useOrg()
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
  // A loading, failed or partial preview never unlocks approval.
  const ready = !preview.isPending && !preview.isError && Boolean(impact)
  const decide = useMutation({
    mutationFn: (v: { approve: boolean; note?: string }) =>
      CapacityService.decideWorkloadRequest({
        path: { org_id: orgId, request_id: request.id },
        body: { approve: v.approve, note: v.note ?? null },
      }),
    onSuccess: () => {
      onDecided()
      onClose()
    },
  })
  return (
    <ApprovalReviewDrawer
      {...base}
      requestKey={
        ready
          ? `${base.requestKey}:${JSON.stringify(preview.data?.weeks)}`
          : base.requestKey
      }
      ownRequest={Boolean(employeeId) && request.employee_id === employeeId}
      load={
        ready && impact
          ? { before: impact.before_percent, after: impact.after_percent }
          : undefined
      }
      childrenTitle={t("reviews.workbench.reason")}
      approveDisabled={!ready}
      busy={decide.isPending}
      onApprove={() => decide.mutate({ approve: true })}
      onReject={(note) => decide.mutate({ approve: false, note })}
      footer={<SetupError error={decide.error} />}
    >
      <p className="whitespace-pre-wrap break-words">{request.reason}</p>
      {!ready && (
        <p role="status" className="text-xs text-muted-foreground">
          {t(
            preview.isPending
              ? "capacity.approvals.baseLoading"
              : "capacity.approvals.baseUnavailable",
          )}
        </p>
      )}
    </ApprovalReviewDrawer>
  )
}

// Held at module scope so a retry after close/reopen reuses the same key.
const decisionKeys = new Map<string, string>()

function CollabDrawer({
  patch,
  base,
  onDecided,
  onClose,
}: Common & { patch: PatchOut; base: Body; onClose: () => void }) {
  const orgId = useOrgId()
  const keys = useRef(decisionKeys)
  const redacted = patch.visibility_mode === "department_scoped"
  const worst = worstImpact(patch.load_impact ?? [])
  const decide = useMutation({
    mutationFn: (v: { decision: "approved" | "rejected"; reason?: string }) =>
      CollabService.decideCollabPatch({
        path: { org_id: orgId, patch_id: patch.id },
        headers: {
          "Idempotency-Key": getOrCreateIdempotencyKey(
            keys.current,
            patch.id,
            v.decision,
          ),
        },
        body: {
          decision: v.decision,
          reason: v.reason ?? null,
          allow_elastic: Boolean(patch.allow_elastic),
        },
      }),
    onSuccess: (_d, v) => {
      keys.current.delete(`${patch.id}:${v.decision}`)
      onDecided()
      onClose()
    },
  })
  return (
    <ApprovalReviewDrawer
      {...base}
      redacted={redacted}
      requesterProject={patch.goal_title}
      load={
        worst
          ? {
              before: worst.before_percent,
              after: worst.after_percent,
              exceedsHardCap: worst.exceeds_hard_cap,
            }
          : undefined
      }
      displaced={patch.displaced_projects}
      chain={patch.required_approvals}
      signableGoalId={signableGoalIds(patch)}
      approveDisabled={patch.impact_available === false}
      busy={decide.isPending}
      onApprove={() => decide.mutate({ decision: "approved" })}
      onReject={(reason) => decide.mutate({ decision: "rejected", reason })}
      footer={<SetupError error={decide.error} />}
    />
  )
}
