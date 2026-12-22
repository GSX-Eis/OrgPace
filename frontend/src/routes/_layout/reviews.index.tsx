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
  type ApprovalRow,
  matchesBucket,
  parseApprovalFilter,
  SAFE_BATCH_MAX,
} from "@/components/Reviews/approvalRows"
import { MyAppealsPanel } from "@/components/Reviews/MyAppealsPanel"
import { SafeBatchBar } from "@/components/Reviews/SafeBatchBar"
import { useOrg } from "@/hooks/useOrg"
import { useApprovalWorkbench } from "@/hooks/usePendingApprovals"
import i18n from "@/i18n"

/** Sources behind each filter; a deep link only waits for, and fails with, its own sources. */
const SOURCES: Record<ApprovalFilter, readonly ApprovalRow["kind"][]> = {
  all: ["profile", "workload", "collab", "appeal"],
  delegated: ["profile", "workload", "collab"],
  profile: ["profile"],
  workload: ["workload"],
  self_consent: ["collab"],
  appeals: ["appeal"],
}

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
  const queue = useApprovalWorkbench()
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set())
  const [openKey, setOpenKey] = useState<string | null>(null)
  const [now] = useState(() => Date.now())
  if (!org) return <OrgState />
  const visible = queue.rows.filter((r) => matchesBucket(r, type))
  // One validated selection feeds the ticks, the same-employee lock, the 50-item limit
  // and the batch list. A pick that lost eligibility or left the current filter is dropped
  // for good, so a hidden pick can neither block the limit nor return after a refresh.
  const picked = new Set(
    visible
      .filter((r) => r.safeBatchEligible && selected.has(r.key))
      .map((r) => r.key),
  )
  if (picked.size !== selected.size) setSelected(picked)
  const batch = visible.filter((r) => picked.has(r.key))
  const isOrgAdmin = roles.includes("org_admin")
  const showMyAppeals = type === "appeals" && !isOrgAdmin
  const myAppealsStatus =
    queue.myAppealsStatus ??
    (!isOrgAdmin && (queue.myAppeals?.length ?? 0) === 0
      ? queue.queries.appeal.some((q) => q.isError)
        ? "error"
        : queue.queries.appeal.some((q) => q.isPending)
          ? "loading"
          : "ready"
      : "ready")
  const relevant = SOURCES[type]
    .filter((kind) => isOrgAdmin || type !== "all" || kind !== "appeal")
    .flatMap((kind) => queue.queries[kind])
  const loading = relevant.some((q) => q.isPending)
  const failed = relevant.some((q) => q.isError)
  if (showMyAppeals && openKey !== null) setOpenKey(null)
  const open = showMyAppeals
    ? null
    : (queue.rows.find((r) => r.key === openKey) ?? null)
  const toggle = (key: string) =>
    setSelected((prev) => {
      const next = new Set(prev)
      if (!next.delete(key) && next.size < SAFE_BATCH_MAX) next.add(key)
      return next
    })
  return (
    <WorkspacePage className="space-y-3">
      <h1 className="sr-only">{t("reviews.list.heading")}</h1>
      <ApprovalSummaryCards
        counts={queue.counts}
        bucket={type}
        delegates={queue.delegates}
        isOrgAdmin={isOrgAdmin}
        myOpenAppealsCount={queue.myOpenAppealsCount}
        myAppealsStatus={myAppealsStatus}
      />
      {failed && (
        <ProfileError
          retry={() =>
            relevant.forEach((q) => {
              if (q.isError) void q.refetch()
            })
          }
        />
      )}
      {showMyAppeals ? (
        loading && !queue.myAppeals.length ? (
          <ProfileLoading />
        ) : (
          (queue.myAppeals.length > 0 || !failed) && (
            <MyAppealsPanel appeals={queue.myAppeals} />
          )
        )
      ) : loading && !visible.length ? (
        <ProfileLoading />
      ) : (
        (visible.length > 0 || !failed) && (
          <ApprovalQueueTable
            rows={visible}
            selected={picked}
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
        isOrgAdmin={isOrgAdmin}
        onDone={() => setSelected(new Set())}
      />
      <ApprovalRowDrawer
        row={open}
        orgId={org.id}
        revocable={isOrgAdmin ? "admin" : "request"}
        onClose={() => setOpenKey(null)}
        onDecided={() => setOpenKey(null)}
      />
    </WorkspacePage>
  )
}
