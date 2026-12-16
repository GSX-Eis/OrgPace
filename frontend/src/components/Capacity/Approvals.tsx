import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { ChevronDown } from "lucide-react"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { CapacityService, type WorkloadRequestPublic } from "@/client"
import {
  approveHardLock,
  baseCoversRequest,
  canConfirmApprove,
  isBlankReason,
  weeksBetween,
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
  const [confirmed, setConfirmed] = useState(false)
  const { roles } = useOrg()
  // Only the weeks this request touches, so a long request is never judged on
  // a partial window. Missing, failed or partial data never unlocks approval.
  const team = useQuery({
    queryKey: [...capacityKeys.workloadTeam(orgId), "request", request.id],
    queryFn: async () =>
      (
        await CapacityService.listWorkloads({
          path: { org_id: orgId },
          query: {
            from_week: request.start_week ?? undefined,
            weeks: request.start_week
              ? weeksBetween(request.start_week, request.end_week ?? undefined)
                  .length
              : 1,
          },
        })
      ).data,
    retry: false,
  })
  const weeks =
    team.data?.data.find((row) => row.employee_id === request.employee_id)
      ?.weeks ?? []
  const impact = baseCoversRequest(weeks, request)
    ? workloadImpact(weeks, request)
    : undefined
  const lock = approveHardLock([{ after_percent: impact?.after_percent }])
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
        {impact ? (
          <LoadImpactBar
            before={impact.before_percent}
            after={impact.after_percent}
          />
        ) : (
          <p
            role={team.isPending ? "status" : "alert"}
            data-testid="workload-base-state"
            className="text-xs text-muted-foreground"
          >
            {t(
              team.isPending
                ? "capacity.approvals.baseLoading"
                : "capacity.approvals.baseUnavailable",
            )}
            {team.isError && (
              <>
                {" "}
                <button
                  type="button"
                  className="underline"
                  onClick={() => team.refetch()}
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
        <ConfirmApproveCheck
          checked={confirmed}
          onChange={setConfirmed}
          revocable={roles.includes("org_admin") ? "admin" : "request"}
        />
        {lock && (
          <p role="alert" className="text-xs text-destructive">
            {t("reviews.gate.lockOverCap")}
          </p>
        )}
        <div className="flex gap-2">
          <Button
            disabled={
              decide.isPending || !impact || !canConfirmApprove(confirmed, lock)
            }
            onClick={() => decide.mutate(true)}
          >
            {t("capacity.approvals.approve")}
          </Button>
          <Button
            variant="outline"
            disabled={decide.isPending || isBlankReason(note)}
            onClick={() => decide.mutate(false)}
          >
            {t("capacity.approvals.return")}
          </Button>
        </div>
        <SetupError error={decide.error} />
      </article>
    </details>
  )
}
