import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { ReviewsService } from "@/client"
import { SetupError } from "@/components/Setup/SetupError"
import { Button } from "@/components/ui/button"
import type { ApprovalRow } from "./approvalRows"

/** The confirm button needs at least one item and the explicit tick for exactly this list. */
export const canSubmitBatch = (selected: number, confirmedKey: boolean) =>
  selected > 0 && confirmedKey

/** Dark bottom bar for the restricted batch of low-risk, server-eligible profile approvals. */
export function SafeBatchBar({
  orgId,
  rows,
  excluded,
  onDone,
}: {
  orgId: string
  rows: ApprovalRow[]
  /** High-risk items of the current queue that cannot be batched. */
  excluded: number
  onDone: () => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  // The tick belongs to this exact list; any change of selection clears it.
  const listKey = rows.map((r) => r.key).join("|")
  const [ticked, setTicked] = useState({ key: "", on: false })
  const confirmed = ticked.key === listKey && ticked.on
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
                change: (r.source.capability_preview ?? []).join("、"),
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
          onChange={(e) => setTicked({ key: listKey, on: e.target.checked })}
        />
        {t("reviews.workbench.batch.confirm", { count: rows.length })}
      </label>
      <SetupError error={submit.error} />
      <div className="flex justify-end">
        <Button
          data-testid="batch-submit"
          disabled={!canSubmitBatch(rows.length, confirmed) || submit.isPending}
          onClick={() => confirmed && submit.mutate()}
        >
          {t("reviews.workbench.batch.submit", { count: rows.length })}
        </Button>
      </div>
    </section>
  )
}
