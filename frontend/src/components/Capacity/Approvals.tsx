import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { ChevronDown } from "lucide-react"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import {
  CapacityService,
  type WorkloadRequestPreview,
  type WorkloadRequestPublic,
} from "@/client"
import {
  approveHardLock,
  canConfirmApprove,
  isBlankReason,
  workloadImpact,
} from "@/components/Reviews/approvalGates"
import {
  ConfirmApproveCheck,
  RejectPrivacyNote,
} from "@/components/Reviews/GateControls"
import { LoadImpactBar } from "@/components/Reviews/LoadImpactBar"
import { SetupError } from "@/components/Setup/SetupError"
import { Button } from "@/components/ui/button"
import { Label } from "@/components/ui/label"
import { useOrg } from "@/hooks/useOrg"
import { capacityKeys, invalidateWorkloadMutation } from "./queries"
import { formatCapacityPercent, formatIsoDateRange } from "./shared"

const WEEK_MS = 7 * 86_400_000

/** The preview belongs to this request and holds a row for every week it covers. */
export function previewCovers(
  preview: WorkloadRequestPreview,
  request: WorkloadRequestPublic,
): boolean {
  if (preview.request_id !== request.id) return false
  if (
    request.start_week &&
    (preview.start_week !== request.start_week ||
      preview.end_week !== (request.end_week ?? request.start_week))
  )
    return false
  const have = new Set(preview.weeks.map((w) => w.week_start))
  const end = Date.parse(`${preview.end_week}T00:00:00Z`)
  let covered = false
  for (
    let ms = Date.parse(`${preview.start_week}T00:00:00Z`);
    ms <= end;
    ms += WEEK_MS
  ) {
    if (!have.has(new Date(ms).toISOString().slice(0, 10))) return false
    covered = true
  }
  return covered
}

export function Approvals({
  orgId,
  pendingWorkloads,
}: {
  orgId: string
  pendingWorkloads: WorkloadRequestPublic[]
}) {
  const { t } = useTranslation()
  return (
    <div className="divide-y divide-surface-border">
      {!pendingWorkloads.length && (
        <p role="status" className="p-3 text-sm text-muted-foreground">
          {t("capacity.approvals.empty")}
        </p>
      )}
      <section
        aria-label={t("capacity.approvals.sectionAria")}
        className="divide-y divide-surface-border"
      >
        <h2 className="sr-only">{t("capacity.approvals.sectionAria")}</h2>
        {pendingWorkloads.map((request) => (
          <WorkloadDecision key={request.id} orgId={orgId} request={request} />
        ))}
      </section>
    </div>
  )
}

function WorkloadDecision({
  orgId,
  request,
}: {
  orgId: string
  request: WorkloadRequestPublic
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [note, setNote] = useState("")
  const [confirm, setConfirm] = useState<{
    key: string | null
    checked: boolean
  }>({ key: null, checked: false })
  const { roles } = useOrg()
  // Authorized by the request itself, so a reporting-line delegate without the
  // team matrix permission still sees the base load of every requested week.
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
  // Loading, a failed refresh (even over cached data) or a partial range never unlocks approval.
  const ready = !preview.isPending && !preview.isError && Boolean(impact)
  const lock = approveHardLock([{ after_percent: impact?.after_percent }])
  // The tick belongs to the exact reviewed preview. Any other state (loading,
  // failure, partial weeks, a changed preview) clears it, so it never revives
  // when the earlier preview comes back.
  const previewKey =
    ready && preview.data
      ? JSON.stringify([
          request.id,
          request.requested_percent,
          preview.data.start_week,
          preview.data.end_week,
          preview.data.weeks,
        ])
      : null
  if (confirm.key !== previewKey)
    setConfirm({ key: previewKey, checked: false })
  const confirmed =
    previewKey !== null && confirm.key === previewKey && confirm.checked
  const canApprove = ready && canConfirmApprove(confirmed, lock)
  const revocable = roles.includes("org_admin") ? "admin" : "request"
  const decide = useMutation({
    mutationFn: (approve: boolean) =>
      CapacityService.decideWorkloadRequest({
        path: { org_id: orgId, request_id: request.id },
        body: { approve, note: note.trim() || null },
      }),
    onSuccess: () => {
      void invalidateWorkloadMutation(client, orgId, { inbox: true })
    },
  })
  return (
    <details className="group">
      <summary className="flex min-h-11 cursor-pointer list-none flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1.5 text-sm hover:bg-muted/60 [&::-webkit-details-marker]:hidden">
        <span className="rounded-full border border-surface-border bg-muted px-2 py-0.5 text-xs font-medium text-muted-foreground">
          {t("capacity.approvals.typeBadge")}
        </span>
        <span className="font-medium">
          {t("capacity.approvals.summaryRequest", {
            name:
              request.employee_name || t("capacity.approvals.employeeFallback"),
            percent: formatCapacityPercent(request.requested_percent),
          })}
        </span>
        <span className="text-xs text-muted-foreground">
          {request.start_week && request.end_week
            ? formatIsoDateRange(request.start_week, request.end_week)
            : t("capacity.approvals.approvedWeek")}
        </span>
        <span className="ml-auto inline-flex items-center gap-1 text-primary">
          {t("capacity.approvals.handle")}{" "}
          <ChevronDown
            aria-hidden="true"
            className="size-4 group-open:rotate-180"
          />
        </span>
      </summary>
      <article
        aria-label={t("capacity.approvals.articleAria")}
        className="space-y-3 border-surface-border border-t p-3"
      >
        {request.on_behalf_of_name && (
          <>
            <p
              data-testid="acting-for-badge"
              className="inline-block rounded-full border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-xs text-amber-800 dark:text-amber-200"
            >
              {t("reviews.gate.actingBanner", {
                name: request.on_behalf_of_name,
              })}
            </p>
            <p className="text-sm text-muted-foreground">
              {t("capacity.approvals.delegatedNote", {
                name: request.on_behalf_of_name,
              })}
            </p>
          </>
        )}
        <p className="whitespace-pre-wrap break-words">{request.reason}</p>
        {ready && impact ? (
          <LoadImpactBar
            before={impact.before_percent}
            after={impact.after_percent}
          />
        ) : (
          <p
            role={preview.isPending ? "status" : "alert"}
            data-testid="workload-base-state"
            className="text-xs text-muted-foreground"
          >
            {t(
              preview.isPending
                ? "capacity.approvals.baseLoading"
                : "capacity.approvals.baseUnavailable",
            )}
            {!preview.isPending && (
              <>
                {" "}
                <button
                  type="button"
                  className="underline"
                  onClick={() => preview.refetch()}
                >
                  {t("common.actions.retry")}
                </button>
              </>
            )}
          </p>
        )}
        <Label htmlFor={`decision-${request.id}`}>
          {t("capacity.approvals.decisionLabel")}
        </Label>
        <textarea
          className="w-full rounded-md border bg-transparent p-3 text-sm"
          id={`decision-${request.id}`}
          maxLength={500}
          value={note}
          disabled={decide.isPending}
          onChange={(event) => setNote(event.target.value)}
        />
        <RejectPrivacyNote i18nKey="capacity.approvals.returnPrivacyNote" />
        {previewKey !== null ? (
          <ConfirmApproveCheck
            checked={confirmed}
            onChange={(checked) => setConfirm({ key: previewKey, checked })}
            revocable={revocable}
          />
        ) : (
          <p
            data-testid="approve-revoke-note"
            className="text-xs text-muted-foreground"
          >
            {t(
              revocable === "admin"
                ? "reviews.gate.revokeNote"
                : "reviews.gate.revokeNoteRequest",
            )}
          </p>
        )}
        {ready && lock && (
          <p role="alert" className="text-xs text-destructive">
            {t("reviews.gate.lockOverCap")}
          </p>
        )}
        <div className="flex gap-2">
          <Button
            disabled={decide.isPending || !canApprove}
            onClick={() => canApprove && decide.mutate(true)}
          >
            {t("capacity.approvals.approve")}
          </Button>
          <Button
            variant="outline"
            disabled={decide.isPending || isBlankReason(note)}
            onClick={() => !isBlankReason(note) && decide.mutate(false)}
          >
            {t("capacity.approvals.return")}
          </Button>
        </div>
        <SetupError error={decide.error} />
      </article>
    </details>
  )
}
