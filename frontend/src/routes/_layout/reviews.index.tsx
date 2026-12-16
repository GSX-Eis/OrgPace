import { useQueryClient } from "@tanstack/react-query"
import { createFileRoute } from "@tanstack/react-router"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { WorkspacePage } from "@/components/Common/WorkbenchPrimitives"
import { OrgState } from "@/components/Profile/OrgState"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { ApprovalRowDrawer } from "@/components/Reviews/ApprovalRowDrawer"
import {
  ApprovalQueueTable,
  ApprovalSummaryCards,
} from "@/components/Reviews/ApprovalWorkbench"
import {
  type ApprovalFilter,
  matchesBucket,
  parseApprovalFilter,
} from "@/components/Reviews/approvalRows"
import { SafeBatchBar } from "@/components/Reviews/SafeBatchBar"
import { useOrg } from "@/hooks/useOrg"
import { useApprovalWorkbench } from "@/hooks/usePendingApprovals"
import i18n from "@/i18n"

export const Route = createFileRoute("/_layout/reviews/")({
  component: ReviewsPage,
  validateSearch: (
    search: Record<string, unknown>,
  ): { type?: ApprovalFilter } => ({ type: parseApprovalFilter(search.type) }),
  head: () => ({ meta: [{ title: i18n.t("reviews.list.pageTitle") }] }),
})

function ReviewsPage() {
  const { t } = useTranslation()
  const { type = "all" } = Route.useSearch()
  const { org, roles } = useOrg()
  const client = useQueryClient()
  const queue = useApprovalWorkbench()
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set())
  const [openKey, setOpenKey] = useState<string | null>(null)
  const [now] = useState(() => Date.now())
  if (!org) return <OrgState />
  const visible = queue.rows.filter((r) => matchesBucket(r, type))
  const batch = visible.filter(
    (r) => r.safeBatchEligible && selected.has(r.key),
  )
  const loading = queue.queries.some((q) => q.isPending)
  const failed = queue.queries.some((q) => q.isError)
  const open = queue.rows.find((r) => r.key === openKey) ?? null
  const toggle = (key: string) =>
    setSelected((prev) => {
      const next = new Set(prev)
      if (!next.delete(key)) next.add(key)
      return next
    })
  return (
    <WorkspacePage className="space-y-3">
      <h1 className="sr-only">{t("reviews.list.heading")}</h1>
      <ApprovalSummaryCards
        counts={queue.counts}
        bucket={type}
        delegates={queue.delegates}
      />
      {failed && (
        <ProfileError
          retry={() => queue.queries.forEach((q) => void q.refetch())}
        />
      )}
      {loading ? (
        <ProfileLoading />
      ) : (
        !failed && (
          <ApprovalQueueTable
            rows={visible}
            selected={selected}
            now={now}
            onToggle={toggle}
            onOpen={setOpenKey}
          />
        )
      )}
      <SafeBatchBar
        orgId={org.id}
        rows={batch}
        excluded={visible.filter((r) => !r.safeBatchEligible).length}
        onDone={() => setSelected(new Set())}
      />
      <ApprovalRowDrawer
        row={open}
        orgId={org.id}
        revocable={roles.includes("org_admin") ? "admin" : "request"}
        onClose={() => setOpenKey(null)}
        onDecided={() => {
          setOpenKey(null)
          void client.invalidateQueries()
        }}
      />
    </WorkspacePage>
  )
}
