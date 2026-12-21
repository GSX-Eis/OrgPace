import { Link } from "@tanstack/react-router"
import type { TFunction } from "i18next"
import { useTranslation } from "react-i18next"
import type { AutoDelegatePublic } from "@/client"
import { formatIsoDateRange } from "@/components/Capacity/shared"
import { collabLabel } from "@/components/Collab/plainLabels"
import { labels } from "@/components/Profile/labels"
import {
  requestClientName,
  viaLabels,
} from "@/components/Profile/RequestTimeline"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import {
  type ApprovalBucket,
  type ApprovalFilter,
  type ApprovalRow,
  SAFE_BATCH_MAX,
  sharesBatchEmployee,
  type summarizeRows,
  waitedDays,
} from "./approvalRows"

const CARDS: readonly ApprovalBucket[] = [
  "all",
  "self_consent",
  "appeals",
  "delegated",
]

const tagTone = (key: ApprovalBucket) =>
  key === "appeals"
    ? "bg-red-500/10 text-red-700 dark:text-red-300"
    : key === "delegated"
      ? "bg-amber-500/15 text-amber-800 dark:text-amber-300"
      : "bg-primary/10 text-primary"

function cardCopy(
  key: ApprovalBucket,
  counts: ReturnType<typeof summarizeRows>,
  t: TFunction,
  isOrgAdmin: boolean,
  myOpenAppealsCount: number,
  myAppealsStatus: "loading" | "error" | "ready",
) {
  if (key === "appeals" && !isOrgAdmin) {
    return {
      title: t("reviews.workbench.cards.myAppeals.title"),
      tag: t("reviews.workbench.cards.myAppeals.tag"),
      value: myAppealsStatus === "ready" ? myOpenAppealsCount : "—",
      sub: t(
        myAppealsStatus === "loading"
          ? "reviews.workbench.cards.myAppeals.subLoading"
          : myAppealsStatus === "error"
            ? "reviews.workbench.cards.myAppeals.subError"
            : myOpenAppealsCount > 0
              ? "reviews.workbench.cards.myAppeals.subOpen"
              : "reviews.workbench.cards.myAppeals.subEmpty",
      ),
    }
  }
  return {
    title: t(`reviews.workbench.cards.${key}.title`),
    tag: t(`reviews.workbench.cards.${key}.tag`, { count: counts.decidable }),
    value: counts[key],
    sub: t(`reviews.workbench.cards.${key}.sub`, { count: counts.safe }),
  }
}

/** Four read-only filter cards. Switching a filter never asks for confirmation. */
export function ApprovalSummaryCards({
  counts,
  bucket,
  delegates,
  isOrgAdmin = true,
  myOpenAppealsCount = 0,
  myAppealsStatus = "ready",
}: {
  counts: ReturnType<typeof summarizeRows>
  bucket: ApprovalFilter
  delegates: readonly AutoDelegatePublic[]
  isOrgAdmin?: boolean
  myOpenAppealsCount?: number
  myAppealsStatus?: "loading" | "error" | "ready"
}) {
  const { t } = useTranslation()
  return (
    <div className="space-y-2">
      <nav
        aria-label={t("reviews.list.filterNavAria")}
        className="grid grid-cols-2 gap-2 lg:grid-cols-4"
      >
        {CARDS.map((key) => ({
          key,
          ...cardCopy(
            key,
            counts,
            t,
            isOrgAdmin,
            myOpenAppealsCount,
            myAppealsStatus,
          ),
        })).map((card) => (
          <Link
            key={card.key}
            to="/reviews"
            search={{ type: card.key === "all" ? undefined : card.key }}
            activeOptions={{
              exact: true,
              includeSearch: true,
              explicitUndefined: true,
            }}
            aria-current={bucket === card.key ? "page" : undefined}
            data-testid={`summary-card-${card.key}`}
            className="min-w-0 rounded-lg border border-surface-border bg-surface p-3 text-sm hover:bg-muted aria-[current=page]:border-primary aria-[current=page]:ring-1 aria-[current=page]:ring-primary"
          >
            <span className="flex flex-wrap items-center justify-between gap-1">
              <span className="font-medium wrap-anywhere">{card.title}</span>
              <span
                className={cn(
                  "rounded-full px-2 py-0.5 text-xs font-medium wrap-anywhere",
                  tagTone(card.key),
                )}
              >
                {card.tag}
              </span>
            </span>
            <span className="block text-2xl font-semibold tabular-nums">
              {card.value}
            </span>
            <span className="block text-xs text-muted-foreground wrap-anywhere">
              {card.sub}
            </span>
          </Link>
        ))}
      </nav>
      {bucket === "delegated" && delegates.length > 0 && (
        <p
          data-testid="delegates-summary"
          className="rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs wrap-anywhere"
        >
          {t("reviews.workbench.delegates", {
            names: delegates.map((d) => d.name).join("、"),
          })}
        </p>
      )}
    </div>
  )
}

const text = (v: string | null | undefined) => v?.trim() || null

const LEVELS = ["needs_support", "routine", "independent_complex"] as const
/**
 * The server joins free-text names and level keys as `name：before → after`
 * without escaping. Only a line with exactly one `：` and one ` → ` splits
 * unambiguously; anything else, and any non built-in key, stays as written.
 */
export function localizePreview(line: string) {
  const parts = line.split("：")
  const levels = parts.length === 2 ? parts[1].split(" → ") : []
  if (levels.length !== 2) return line
  const level = (key: string) =>
    (LEVELS as readonly string[]).includes(key)
      ? labels.review_answer[key as (typeof LEVELS)[number]].label
      : key
  return `${parts[0]}：${level(levels[0])} → ${level(levels[1])}`
}

/** Title, subtitle, risk label and risk note shown for one row. Cross-department rows never name people. */
export function rowSummary(row: ApprovalRow, t: TFunction) {
  const kind = (k: ApprovalRow["kind"]) => t(`reviews.workbench.kind.${k}`)
  const risk = t(`reviews.workbench.risk.${row.risk}`)
  const note = (key: string, projects = "") =>
    t(`reviews.workbench.riskSub.${key}`, { projects })
  switch (row.kind) {
    case "profile": {
      const r = row.source
      const preview = (r.capability_preview ?? [])
        .map(localizePreview)
        .join("、")
      const via = r.submitted_via
      const source =
        via === "mcp"
          ? t("reviews.list.profile.mcpSource")
          : via === "web"
            ? t("reviews.list.profile.webSource")
            : via && viaLabels[via]
      return {
        title: `${r.employee_name} · ${r.department_name ?? t("reviews.list.profile.deptEmpty")}`,
        sub: [
          kind("profile"),
          t("reviews.list.profile.itemCount", { count: r.item_count }),
          source &&
            `${source}${r.client_name ? ` · ${requestClientName(r.client_name, via)}` : ""}`,
          preview,
        ]
          .filter(Boolean)
          .join(" · "),
        risk,
        note:
          row.risk === "safe" || row.risk === "feedback"
            ? note(row.risk)
            : null,
      }
    }
    case "workload": {
      const w = row.source
      return {
        title: text(w.employee_name) ?? kind("workload"),
        sub: [
          t("reviews.workbench.workloadSub", { percent: w.requested_percent }),
          w.start_week &&
            w.end_week &&
            formatIsoDateRange(w.start_week, w.end_week),
        ]
          .filter(Boolean)
          .join(" · "),
        risk,
        note: null,
      }
    }
    case "collab": {
      const p = row.source
      const redacted = Boolean(p.has_redacted_cross_department)
      const projects = (p.displaced_projects ?? [])
        .filter((d) => d.is_critical_path)
        .map((d) => d.project_name)
        .join("、")
      return {
        title: text(p.goal_title) ?? text(p.new_goal?.title) ?? kind("collab"),
        sub: redacted
          ? t("reviews.workbench.redactedSub")
          : [kind("collab"), text(p.proposed_by_name)]
              .filter(Boolean)
              .join(" · "),
        risk,
        note:
          row.risk === "critical" && !redacted
            ? note("critical", projects)
            : null,
      }
    }
    case "appeal": {
      const a = row.source
      return {
        title: text(a.employee_name) ?? kind("appeal"),
        sub: [text(a.capability_name) ?? kind("appeal"), text(a.reason)]
          .filter(Boolean)
          .join(" · "),
        risk,
        note: row.risk === "ownAppeal" ? note("ownAppeal") : null,
      }
    }
  }
}

const riskTone = (risk: ApprovalRow["risk"]) =>
  risk === "safe"
    ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-800 dark:text-emerald-300"
    : risk === "ownAppeal"
      ? "border-red-500/40 bg-red-500/10 text-red-700 dark:text-red-300"
      : "border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-300"

/** Waiting time tone: under 3 days neutral, 3-4 amber, 5 and more red. */
export const waitTone = (days: number | null) =>
  days == null || days < 3
    ? "text-muted-foreground"
    : days < 5
      ? "font-medium text-amber-700 dark:text-amber-300"
      : "font-medium text-red-600 dark:text-red-400"

function roleText(row: ApprovalRow, t: TFunction) {
  switch (row.kind) {
    case "profile":
      return row.decidable
        ? t("reviews.workbench.role.manager")
        : (text(row.source.unavailable_reason) ??
            t("reviews.workbench.role.readOnly"))
    case "workload":
      return t("reviews.workbench.role.manager")
    case "collab": {
      const roles = row.source.my_pending_roles ?? []
      return roles.length
        ? roles.map((r) => collabLabel(r)).join("、")
        : t("reviews.workbench.role.manager")
    }
    case "appeal":
      return row.isOwnAppeal
        ? t("reviews.workbench.role.routedUp")
        : t("reviews.workbench.role.admin")
  }
}

const COLUMNS = [
  ["batch", "w-[7%]"],
  ["item", "w-[25%]"],
  ["impact", "w-[24%]"],
  ["role", "w-[20%]"],
  ["sla", "w-[10%]"],
  ["action", "w-[14%]"],
] as const
const th = "px-2 py-2 text-left text-xs font-medium text-muted-foreground"
const td = "min-w-0 px-2 py-2 align-top wrap-anywhere"

function QueueRow({
  row,
  selected,
  locked,
  capped,
  now,
  onToggle,
  onOpen,
}: {
  row: ApprovalRow
  selected: boolean
  /** Another row of the same employee is already in the batch. */
  locked: boolean
  /** The batch already holds SAFE_BATCH_MAX rows and this one is not among them. */
  capped: boolean
  now: number
  onToggle: (key: string) => void
  onOpen: (key: string) => void
}) {
  const { t } = useTranslation()
  const s = rowSummary(row, t)
  const days = waitedDays(row.createdAt, now)
  const disabled = locked || capped || !row.safeBatchEligible
  const reason = locked
    ? t("reviews.workbench.batch.sameEmployee")
    : capped
      ? t("reviews.workbench.batch.limit", { max: SAFE_BATCH_MAX })
      : s.risk
  return (
    <tr
      data-testid={`approval-row-${row.key}`}
      onClick={(e) => {
        if (!(e.target as HTMLElement).closest("button, input, a"))
          onOpen(row.key)
      }}
      className={cn(
        "border-t border-surface-border",
        row.isOwnAppeal && "bg-red-500/5",
        selected && "bg-emerald-500/5",
      )}
    >
      <td className={td}>
        {/* A disabled input swallows the click; passing it through opens the drawer. */}
        <input
          type="checkbox"
          data-testid={`batch-select-${row.key}`}
          aria-label={t("reviews.workbench.batchSelect", { name: s.title })}
          title={disabled ? reason : undefined}
          className={cn(disabled && "pointer-events-none")}
          checked={selected && row.safeBatchEligible}
          disabled={disabled}
          onChange={() => onToggle(row.key)}
        />
      </td>
      <td className={td}>
        <button
          type="button"
          onClick={() => onOpen(row.key)}
          className="block max-w-full text-left font-medium wrap-anywhere hover:underline"
        >
          {s.title}
        </button>
        <span className="line-clamp-2 text-xs text-muted-foreground">
          {s.sub}
        </span>
      </td>
      <td className={td}>
        <span
          className={cn(
            "inline-block max-w-full rounded-full border px-2 py-0.5 text-xs font-medium",
            riskTone(row.risk),
          )}
        >
          {s.risk}
        </span>
        {s.note && (
          <span className="block text-xs text-muted-foreground">{s.note}</span>
        )}
        {(locked || capped) && (
          <span
            data-testid={locked ? "same-employee-note" : "batch-limit-note"}
            className="block text-xs text-amber-700 dark:text-amber-300"
          >
            {reason}
          </span>
        )}
      </td>
      <td className={td}>
        <span className="block text-xs">{roleText(row, t)}</span>
        {row.actingForName && (
          <span
            data-testid="acting-for-badge"
            className="mt-1 inline-block max-w-full rounded-full border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-xs text-amber-800 dark:text-amber-300"
          >
            {t("reviews.gate.actingBanner", { name: row.actingForName })}
          </span>
        )}
      </td>
      <td className={cn(td, "text-xs", waitTone(days))}>
        {row.isOwnAppeal
          ? t("reviews.workbench.sla.locked")
          : days == null
            ? "—"
            : t("reviews.workbench.sla.waited", { count: days })}
      </td>
      <td className={td}>
        <Button
          size="sm"
          variant={row.decidable ? "outline" : "secondary"}
          className="h-auto max-w-full py-1 text-left whitespace-normal"
          onClick={() => onOpen(row.key)}
        >
          {t(
            !row.decidable
              ? "reviews.workbench.action.readonly"
              : row.safeBatchEligible
                ? "reviews.workbench.action.review"
                : "reviews.workbench.action.reviewEach",
          )}
        </Button>
      </td>
    </tr>
  )
}

/** Six-column review table. Only server-eligible low-risk profile rows can be ticked. */
export function ApprovalQueueTable({
  rows,
  selected,
  now,
  onToggle,
  onOpen,
}: {
  rows: readonly ApprovalRow[]
  selected: ReadonlySet<string>
  now: number
  onToggle: (key: string) => void
  onOpen: (key: string) => void
}) {
  const { t } = useTranslation()
  if (!rows.length)
    return (
      <p role="status" className="p-3 text-sm text-muted-foreground">
        {t("reviews.workbench.emptyBucket")}
      </p>
    )
  return (
    <div className="overflow-hidden rounded-lg border border-surface-border bg-surface">
      <table className="w-full table-fixed text-sm">
        <thead>
          <tr>
            {COLUMNS.map(([c, width]) => (
              <th key={c} scope="col" className={cn(th, width)}>
                {t(`reviews.workbench.columns.${c}`)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <QueueRow
              key={row.key}
              row={row}
              selected={selected.has(row.key)}
              locked={sharesBatchEmployee(row, rows, selected)}
              capped={
                selected.size >= SAFE_BATCH_MAX &&
                !selected.has(row.key) &&
                row.safeBatchEligible
              }
              now={now}
              onToggle={onToggle}
              onOpen={onOpen}
            />
          ))}
        </tbody>
      </table>
    </div>
  )
}
