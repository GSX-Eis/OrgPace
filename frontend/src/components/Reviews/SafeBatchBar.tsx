import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { ReviewsService } from "@/client"
import { SetupError } from "@/components/Setup/SetupError"
import { Button } from "@/components/ui/button"
import { localizePreview } from "./ApprovalWorkbench"
import { type ApprovalRow, SAFE_BATCH_MAX } from "./approvalRows"

/** The confirm button needs 1..SAFE_BATCH_MAX items and the explicit tick for exactly this list. */
export const canSubmitBatch = (selected: number, confirmedKey: boolean) =>
  selected > 0 && selected <= SAFE_BATCH_MAX && confirmedKey

/** Identity of what the user confirmed: org, each request and revision, and the shown summary. */
export const batchKey = (orgId: string, rows: readonly ApprovalRow[]) =>
  JSON.stringify([
    orgId,
    rows.map((r) =>
      r.kind === "profile"
        ? [
            r.key,
            r.source.revision,
            r.source.employee_name,
            r.source.department_name,
            r.source.capability_preview,
            r.actingForName,
          ]
        : [r.key],
    ),
  ])

type Tick = { key: string; on: boolean }
/** A tick never outlives a change of the confirmed list, even if the old list comes back. */
export const syncTick = (tick: Tick, key: string): Tick =>
  tick.key === key ? tick : { key, on: false }

/** Dark bottom bar for the restricted batch of low-risk, server-eligible profile approvals. */
export function SafeBatchBar({
  orgId,
  rows,
  excluded,
  isOrgAdmin,
  onDone,
}: {
  orgId: string
  rows: ApprovalRow[]
  /** High-risk items of the current queue that cannot be batched. */
  excluded: number
  /** Only an org admin can revoke in the audit log; other approvers must ask one. */
  isOrgAdmin: boolean
  onDone: () => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const listKey = batchKey(orgId, rows)
  const [stored, setStored] = useState<Tick>({ key: "", on: false })
  const tick = syncTick(stored, listKey)
  if (tick !== stored) setStored(tick)
  const confirmed = tick.on
  const submit = useMutation({
    mutationFn: () =>
      ReviewsService.batchApprove({
        path: { org_id: orgId },
        body: {
          confirmed: true,
          items: rows.flatMap((r) =>
            r.kind === "profile"
              ? [{ request_id: r.id, revision: r.source.revision }]
              : [],
          ),
        },
      }),
    onSuccess: () => {
      void client.invalidateQueries()
      onDone()
    },
  })
  if (!rows.length) return null
  return (
    <section
      aria-label={t("reviews.workbench.batch.title", { count: rows.length })}
      data-testid="safe-batch-bar"
      className="space-y-2 rounded-lg bg-slate-900 p-4 text-sm text-slate-50 dark:bg-slate-800"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-semibold">
          {t("reviews.workbench.batch.title", { count: rows.length })}
        </h2>
        <p className="text-xs text-slate-300" data-testid="batch-excluded">
          {t("reviews.workbench.batch.excluded", { count: excluded })}
        </p>
      </div>
      <ul className="space-y-0.5 rounded-md border border-slate-600 p-2 text-xs">
        {rows.map((r) => (
          <li key={r.key}>
            {r.kind === "profile" &&
              t("reviews.workbench.batch.line", {
                name: r.source.employee_name,
                dept:
                  r.source.department_name ??
                  t("reviews.list.profile.deptEmpty"),
                change: (r.source.capability_preview ?? [])
                  .map(localizePreview)
                  .join("、"),
              })}
            {r.actingForName &&
              ` · ${t("reviews.workbench.batch.acting", { name: r.actingForName })}`}
          </li>
        ))}
      </ul>
      <label className="flex items-start gap-2 text-xs">
        <input
          type="checkbox"
          data-testid="batch-confirm-check"
          className="mt-0.5"
          checked={confirmed}
          disabled={submit.isPending}
          onChange={(e) => setStored({ key: listKey, on: e.target.checked })}
        />
        {t(
          isOrgAdmin
            ? "reviews.workbench.batch.confirmAdmin"
            : "reviews.workbench.batch.confirmRequest",
          { count: rows.length },
        )}
      </label>
      {rows.length >= SAFE_BATCH_MAX && (
        <p
          role="status"
          data-testid="batch-limit-note"
          className="text-xs text-amber-300"
        >
          {t("reviews.workbench.batch.limit", { max: SAFE_BATCH_MAX })}
        </p>
      )}
      <SetupError error={submit.error} />
      <div className="flex justify-end">
        <Button
          data-testid="batch-submit"
          disabled={!canSubmitBatch(rows.length, confirmed) || submit.isPending}
          onClick={() =>
            canSubmitBatch(rows.length, confirmed) && submit.mutate()
          }
        >
          {t("reviews.workbench.batch.submit", { count: rows.length })}
        </Button>
      </div>
    </section>
  )
}
