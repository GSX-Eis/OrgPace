import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { Link } from "@tanstack/react-router"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { type AppealPublic, AppealsService } from "@/client"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { SetupError } from "@/components/Setup/SetupError"
import { Button } from "@/components/ui/button"
import { useOrg } from "@/hooks/useOrg"

export function useDisputes(orgId?: string, employeeId?: string) {
  return useQuery({
    queryKey: ["disputes", orgId, employeeId],
    enabled: !!orgId,
    queryFn: async () =>
      (
        await AppealsService.listDisputes({
          path: { org_id: orgId! },
          query: { employee_id: employeeId },
        })
      ).data,
  })
}

export function Disputes({
  orgId,
  employeeId,
}: {
  orgId: string
  employeeId?: string
}) {
  const { t } = useTranslation()
  const { employeeId: currentEmployeeId } = useOrg()
  const query = useDisputes(orgId, employeeId)
  if (query.isPending) return <ProfileLoading />
  if (query.isError) return <ProfileError retry={() => query.refetch()} />
  return (
    <div className="mx-auto max-w-3xl space-y-5">
      <h1 className="text-2xl font-semibold">{t("admin.disputes.heading")}</h1>
      <p>{t("admin.disputes.description")}</p>
      <p role="status">
        {t("admin.disputes.pendingCount", { count: query.data.length })}
      </p>
      {query.data.map((appeal) => (
        <AppealResolve
          key={appeal.id}
          orgId={orgId}
          appeal={appeal}
          isOwn={appeal.employee_id === currentEmployeeId}
        />
      ))}
    </div>
  )
}
const dash = "—"

/** The appealed item before and after the decision, with the employee's pre-approval feedback. */
export function AppealDetails({ appeal }: { appeal: AppealPublic }) {
  const { t } = useTranslation()
  const sides = [
    ["before", appeal.before_level, appeal.before_statement],
    ["after", appeal.after_level, appeal.after_statement],
  ] as const
  return (
    <div className="space-y-3 text-sm">
      <section
        aria-label={t("admin.disputes.diffHeading")}
        data-testid="appeal-diff"
        className="space-y-2 rounded-md border border-surface-border p-3"
      >
        <h3 className="font-semibold">{t("admin.disputes.diffHeading")}</h3>
        <div className="grid grid-cols-2 gap-2 text-xs">
          {sides.map(([side, level, statement]) => (
            <div key={side} data-testid={`appeal-${side}`} className="min-w-0">
              <p className="font-medium">{t(`admin.disputes.${side}`)}</p>
              <p className="font-mono">{level || dash}</p>
              <p className="whitespace-pre-wrap break-words text-muted-foreground">
                {statement || dash}
              </p>
            </div>
          ))}
        </div>
      </section>
      {appeal.employee_feedback && (
        <p
          data-testid="appeal-feedback"
          className="whitespace-pre-wrap break-words"
        >
          {t("admin.disputes.feedback", { text: appeal.employee_feedback })}
        </p>
      )}
      <p className="whitespace-pre-wrap break-words">
        {t("admin.disputes.appealReason", { reason: appeal.reason })}
      </p>
    </div>
  )
}

export function AppealResolve({
  orgId,
  appeal,
  isOwn,
  onResolved,
}: {
  orgId: string
  appeal: AppealPublic
  isOwn: boolean
  onResolved?: () => void
}) {
  const { t } = useTranslation()
  const [reason, setReason] = useState("")
  // The tick belongs to this appeal: another appeal starts unticked.
  const [confirmedId, setConfirmedId] = useState<string | null>(null)
  const confirmed = confirmedId === appeal.id
  const client = useQueryClient()
  const resolve = useMutation({
    mutationFn: (status: "upheld" | "reopened") =>
      AppealsService.resolveAppeal({
        path: { org_id: orgId, appeal_id: appeal.id },
        body: { status, reason },
      }),
    onSuccess: async () => {
      await client.invalidateQueries()
      onResolved?.()
    },
  })
  return (
    <section
      aria-label={t("admin.disputes.itemAriaLabel")}
      className="space-y-3 rounded-xl border p-5"
    >
      <Link
        className="text-primary underline"
        to="/employees/$employeeId"
        params={{ employeeId: appeal.employee_id }}
      >
        {t("admin.disputes.viewProfileLink")}
      </Link>
      <AppealDetails appeal={appeal} />
      <SetupError error={resolve.error} />
      {isOwn && (
        <div
          id={`self-appeal-${appeal.id}`}
          role="alert"
          data-testid="self-approval-forbidden"
          className="rounded-md border border-destructive/50 bg-destructive/10 p-3 text-sm text-destructive"
        >
          <p className="font-semibold">
            {t("reviews.gate.selfTitle")} · SelfApprovalForbidden
          </p>
          <p>{t("admin.disputes.ownAppealNotice")}</p>
        </div>
      )}
      {!isOwn && (
        <>
          <label className="block" htmlFor={`resolution-${appeal.id}`}>
            {t("admin.disputes.resolutionLabel")}
            <textarea
              className="w-full rounded-md border bg-background p-3"
              id={`resolution-${appeal.id}`}
              aria-label={t("admin.disputes.resolutionAriaLabel")}
              maxLength={4000}
              value={reason}
              onChange={(event) => setReason(event.target.value)}
            />
          </label>
          <p
            role="note"
            data-testid="appeal-privacy-note"
            className="text-xs text-muted-foreground"
          >
            {t("admin.disputes.reasonPrivacyNote")}
          </p>
          <label className="flex items-start gap-2 text-xs">
            <input
              type="checkbox"
              data-testid="appeal-confirm-check"
              className="mt-0.5"
              checked={confirmed}
              onChange={(e) =>
                setConfirmedId(e.target.checked ? appeal.id : null)
              }
            />
            <span>{t("admin.disputes.confirmLabel")}</span>
          </label>
          <div className="flex flex-wrap gap-3">
            {(["upheld", "reopened"] as const).map((status) => (
              <Button
                key={status}
                disabled={!reason.trim() || !confirmed || resolve.isPending}
                onClick={() => resolve.mutate(status)}
              >
                {status === "upheld"
                  ? t("admin.disputes.uphold")
                  : t("admin.disputes.reopen")}
              </Button>
            ))}
          </div>
        </>
      )}
    </section>
  )
}
