import { useQueryClient } from "@tanstack/react-query"
import { createFileRoute, Link } from "@tanstack/react-router"
import type { TFunction } from "i18next"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { WorkspacePage } from "@/components/Common/WorkbenchPrimitives"
import { OrgState } from "@/components/Profile/OrgState"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import {
  requestClientName,
  viaLabels,
} from "@/components/Profile/RequestTimeline"
import { ApprovalRowDrawer } from "@/components/Reviews/ApprovalRowDrawer"
import {
  type ApprovalFilter,
  type ApprovalRow,
  matchesBucket,
  parseApprovalFilter,
  type RiskKey,
  waitedDays,
} from "@/components/Reviews/approvalRows"
import { SafeBatchBar } from "@/components/Reviews/SafeBatchBar"
import { Button } from "@/components/ui/button"
import { useOrg } from "@/hooks/useOrg"
import { useApprovalWorkbench } from "@/hooks/usePendingApprovals"
import i18n from "@/i18n"
import { cn } from "@/lib/utils"

const CARDS = [
  { bucket: "all", tag: null },
  { bucket: "self_consent", tag: "self_consent" },
  { bucket: "appeals", tag: "lock" },
  { bucket: "delegated", tag: "actingFor" },
] as const

const badge = "rounded-full border px-2 py-0.5 text-xs font-medium"
const tone = {
  neutral: "border-surface-border bg-muted text-muted-foreground",
  safe: "border-emerald-500/40 bg-emerald-500/10 text-emerald-800 dark:text-emerald-200",
  warn: "border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-200",
  danger: "border-destructive/40 bg-destructive/10 text-destructive",
}
const riskTone: Record<RiskKey, keyof typeof tone> = {
  safe: "safe",
  feedback: "warn",
  blocked: "warn",
  workload: "neutral",
  elastic: "warn",
  overCap: "danger",
  collab: "warn",
  critical: "danger",
  appeal: "warn",
  ownAppeal: "danger",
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
  const client = useQueryClient()
  const queue = useApprovalWorkbench()
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set())
  const [openKey, setOpenKey] = useState<string | null>(null)
  const [now] = useState(() => Date.now())
  if (!org) return <OrgState />
  const visible = queue.rows.filter((r) => matchesBucket(r, type))
  const batch = queue.rows.filter(
    (r) => r.safeBatchEligible && selected.has(r.key),
  )
  const loading = queue.queries.some((q) => q.isPending)
  const failed = queue.queries.some((q) => q.isError)
  const open = queue.rows.find((r) => r.key === openKey) ?? null
  const counts = queue.counts
  const subtitle = {
    all: t("reviews.workbench.cards.allSub", { count: counts.safe }),
    self_consent: t("reviews.workbench.cards.selfConsentSub"),
    appeals: "SelfApprovalForbidden",
    delegated: t("reviews.workbench.cards.delegatedSub"),
  }
  const tags = {
    self_consent: ["self_consent", tone.neutral],
    lock: [t("reviews.workbench.cards.hardLock"), tone.danger],
    actingFor: ["actingFor", tone.warn],
  } as const
  return (
    <WorkspacePage className="space-y-3">
      <h1 className="sr-only">{t("reviews.list.heading")}</h1>
      <nav
        aria-label={t("reviews.list.filterNavAria")}
        className="grid grid-cols-2 gap-3 lg:grid-cols-4"
      >
        {CARDS.map(({ bucket, tag }) => (
          <Link
            key={bucket}
            to="/reviews"
            search={{ type: bucket === "all" ? undefined : bucket }}
            aria-current={type === bucket ? "page" : undefined}
            className="min-w-0 space-y-1 rounded-lg border border-surface-border bg-surface p-3 hover:bg-muted aria-[current=page]:border-primary aria-[current=page]:bg-primary/5"
          >
            <span className="flex items-center justify-between gap-2 text-sm font-medium">
              {t(`reviews.workbench.cards.${bucket}`)}
              {tag && (
                <span className={cn(badge, tags[tag][1])}>{tags[tag][0]}</span>
              )}
              {bucket === "all" && (
                <span className={cn(badge, tone.safe)}>
                  {t("reviews.workbench.cards.decidable", {
                    count: counts.decidable,
                  })}
                </span>
              )}
            </span>
            <span className="block text-2xl font-semibold tabular-nums">
              {counts[bucket]}
            </span>
            <span className="block text-xs text-muted-foreground">
              {subtitle[bucket]}
            </span>
          </Link>
        ))}
      </nav>
      {type === "delegated" && queue.delegates.length > 0 && (
        <p className="text-xs text-muted-foreground">
          {t("reviews.workbench.delegates", {
            names: queue.delegates.map((d) => d.name).join("、"),
          })}
        </p>
      )}
      {failed && (
        <ProfileError
          retry={() => queue.queries.forEach((q) => void q.refetch())}
        />
      )}
      {loading ? (
        <ProfileLoading />
      ) : !visible.length ? (
        !failed && (
          <p role="status" className="p-3 text-sm text-muted-foreground">
            {t(
              type === "all"
                ? "reviews.list.emptyAll"
                : "reviews.workbench.emptyBucket",
            )}
          </p>
        )
      ) : (
        <div className="overflow-hidden rounded-lg border border-surface-border bg-surface">
          <table className="w-full table-fixed text-left text-sm">
            <caption className="sr-only">{t("reviews.list.heading")}</caption>
            <thead className="border-b border-surface-border text-xs text-muted-foreground">
              <tr>
                {[
                  ["batch", "w-14"],
                  ["subject", "w-[26%]"],
                  ["risk", "w-[28%]"],
                  ["role", "w-[17%]"],
                  ["sla", "w-[11%]"],
                  ["action", "w-[18%]"],
                ].map(([col, w]) => (
                  <th key={col} scope="col" className={cn("px-3 py-2", w)}>
                    {t(`reviews.workbench.columns.${col}`)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-surface-border">
              {visible.map((row) => (
                <QueueRow
                  key={row.key}
                  row={row}
                  now={now}
                  checked={selected.has(row.key)}
                  onToggle={() =>
                    setSelected((prev) => {
                      const next = new Set(prev)
                      if (!next.delete(row.key)) next.add(row.key)
                      return next
                    })
                  }
                  onOpen={() => setOpenKey(row.key)}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
      <SafeBatchBar
        orgId={org.id}
        rows={batch}
        excluded={queue.rows.length - counts.safe}
        onDone={() => setSelected(new Set())}
      />
      <ApprovalRowDrawer
        row={open}
        onClose={() => setOpenKey(null)}
        revocable={roles.includes("org_admin") ? "admin" : "request"}
        onDecided={() => void client.invalidateQueries()}
      />
    </WorkspacePage>
  )
}

function rowSummary(row: ApprovalRow, t: TFunction) {
  switch (row.kind) {
    case "profile": {
      const via = row.source.submitted_via
      const source =
        via === "mcp"
          ? t("reviews.list.profile.mcpSource")
          : via === "web"
            ? t("reviews.list.profile.webSource")
            : via && viaLabels[via]
      return {
        name: row.source.employee_name,
        sub: [
          row.source.department_name ?? t("reviews.list.profile.deptEmpty"),
          source &&
            `${source}${row.source.client_name ? ` · ${requestClientName(row.source.client_name, via)}` : ""}`,
          (row.source.capability_preview ?? []).join("、") ||
            t("reviews.list.profile.itemCount", {
              count: row.source.item_count,
            }),
        ]
          .filter(Boolean)
          .join(" · "),
      }
    }
    case "workload":
      return {
        name: row.source.employee_name ?? "",
        sub: t("reviews.workbench.workloadSub", {
          percent: row.source.requested_percent,
        }),
      }
    case "collab":
      // Cross-department items show the requester project only.
      return {
        name: row.source.goal_title ?? "",
        sub:
          row.source.visibility_mode === "department_scoped"
            ? t("reviews.workbench.redactedSub")
            : (row.source.proposed_by_name ?? ""),
      }
    case "appeal":
      return {
        name: t("reviews.workbench.kind.appeal"),
        sub: row.source.reason.slice(0, 120),
      }
  }
}

function QueueRow({
  row,
  now,
  checked,
  onToggle,
  onOpen,
}: {
  row: ApprovalRow
  now: number
  checked: boolean
  onToggle: () => void
  onOpen: () => void
}) {
  const { t } = useTranslation()
  const { name, sub } = rowSummary(row, t)
  const days = waitedDays(row.createdAt, now)
  const stop = (e: { stopPropagation: () => void }) => e.stopPropagation()
  const roleLabel = row.isOwnAppeal
    ? t("reviews.workbench.role.routedUp")
    : row.kind === "collab"
      ? (row.source.my_pending_roles ?? [])
          .map((r) => t(`reviews.workbench.role.${r}`))
          .join(" · ")
      : t(
          row.kind === "appeal"
            ? "reviews.workbench.role.orgAdmin"
            : "reviews.workbench.role.directManager",
        )
  return (
    <tr
      data-testid="queue-row"
      data-kind={row.kind}
      data-safe={row.safeBatchEligible}
      onClick={onOpen}
      className={cn(
        "cursor-pointer align-top hover:bg-muted/50",
        row.isOwnAppeal && "bg-destructive/5",
      )}
    >
      <td className="px-3 py-2">
        <input
          onClick={stop}
          type="checkbox"
          aria-label={t("reviews.workbench.batchSelect", { name })}
          title={
            row.safeBatchEligible
              ? undefined
              : [
                  t(`reviews.workbench.risk.${row.risk}.hint`),
                  ...(row.kind === "profile"
                    ? (row.source.batch_block_reasons ?? [])
                    : []),
                ].join("；")
          }
          checked={checked && row.safeBatchEligible}
          disabled={!row.safeBatchEligible}
          onChange={onToggle}
        />
      </td>
      <td className="min-w-0 px-3 py-2 wrap-anywhere">
        {row.kind === "profile" ? (
          <Link
            to="/reviews/$requestId"
            params={{ requestId: row.id }}
            onClick={stop}
            className="font-medium hover:underline"
          >
            {name}
          </Link>
        ) : (
          <span className="font-medium">{name}</span>
        )}
        <p className="text-xs text-muted-foreground">{sub}</p>
      </td>
      <td className="px-3 py-2 wrap-anywhere">
        <span className={cn(badge, tone[riskTone[row.risk]])}>
          {t(`reviews.workbench.risk.${row.risk}.badge`)}
        </span>
        <p className="mt-0.5 text-xs text-muted-foreground">
          {t(`reviews.workbench.risk.${row.risk}.desc`)}
        </p>
      </td>
      <td className="px-3 py-2 wrap-anywhere">
        <span className={cn(badge, tone.neutral)}>{roleLabel}</span>
        {row.actingForName && (
          <p
            data-testid="acting-for-badge"
            className={cn(badge, tone.warn, "mt-1 inline-block")}
          >
            {t("reviews.gate.actingBanner", { name: row.actingForName })}
          </p>
        )}
      </td>
      <td
        className={cn(
          "px-3 py-2 text-xs",
          (days ?? 0) >= 5
            ? "text-destructive"
            : (days ?? 0) >= 3
              ? "text-amber-700 dark:text-amber-300"
              : "text-muted-foreground",
        )}
      >
        {row.isOwnAppeal
          ? t("reviews.workbench.sla.locked")
          : days === null
            ? "—"
            : t("reviews.workbench.sla.waited", { count: days })}
      </td>
      <td className="px-3 py-2">
        <Button
          size="sm"
          variant={
            row.isOwnAppeal || row.safeBatchEligible ? "outline" : "default"
          }
          onClick={(e) => {
            stop(e)
            onOpen()
          }}
        >
          {t(
            row.isOwnAppeal
              ? "reviews.workbench.action.readOnly"
              : row.safeBatchEligible
                ? "reviews.workbench.action.review"
                : "reviews.workbench.action.reviewEach",
          )}
        </Button>
      </td>
    </tr>
  )
}
