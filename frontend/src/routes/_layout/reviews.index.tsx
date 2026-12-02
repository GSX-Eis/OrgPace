import { createFileRoute, Link } from "@tanstack/react-router"
import { useTranslation } from "react-i18next"
import type { PendingReviews } from "@/client"
import { Approvals } from "@/components/Capacity/Approvals"
import { WorkspacePage } from "@/components/Common/WorkbenchPrimitives"
import { OrgState } from "@/components/Profile/OrgState"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import {
  requestClientName,
  viaLabels,
} from "@/components/Profile/RequestTimeline"
import { Button } from "@/components/ui/button"
import { useOrg } from "@/hooks/useOrg"
import { usePendingApprovals } from "@/hooks/usePendingApprovals"
import i18n from "@/i18n"
import { formatDate } from "@/i18n/format"
import { cn } from "@/lib/utils"

const filterKeys = ["all", "profile", "workload"] as const

type ApprovalType = (typeof filterKeys)[number]

const filterStyles = {
  all: "aria-[current=page]:border-primary/40 aria-[current=page]:bg-primary/10 aria-[current=page]:text-primary",
  profile:
    "aria-[current=page]:border-primary/40 aria-[current=page]:bg-primary/10 aria-[current=page]:text-primary",
  workload:
    "aria-[current=page]:border-muted-foreground/40 aria-[current=page]:bg-muted",
}

const rowClass =
  "flex min-h-11 min-w-0 flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1.5 text-sm"
const badgeClass =
  "rounded-full border border-surface-border bg-muted px-2 py-0.5 text-xs font-medium text-muted-foreground"

export const Route = createFileRoute("/_layout/reviews/")({
  component: ReviewsPage,
  validateSearch: (
    search: Record<string, unknown>,
  ): { type?: ApprovalType } => ({
    type:
      typeof search.type === "string" &&
      (filterKeys as readonly string[]).includes(search.type)
        ? (search.type as ApprovalType)
        : undefined,
  }),
  head: () => ({ meta: [{ title: i18n.t("reviews.list.pageTitle") }] }),
})

function ReviewsPage() {
  const { t } = useTranslation()
  const filters: Record<ApprovalType, string> = {
    all: t("reviews.list.filters.all"),
    profile: t("reviews.list.filters.profile"),
    workload: t("reviews.list.filters.workload"),
  }
  const { type = "all" } = Route.useSearch()
  const { org } = useOrg()
  const pending = usePendingApprovals()
  if (!org) return <OrgState />
  const { capacity, profileData, profileQueries, counts, totalCount } = pending
  const sections = [
    {
      type: "profile",
      queries: profileQueries,
      count: counts.profile,
      content: <ProfileReviews data={profileData} />,
    },
    {
      type: "workload",
      queries: pending.workloadQueries,
      count: counts.workload,
      content: (
        <Approvals orgId={org.id} pendingWorkloads={pending.pendingWorkloads} />
      ),
    },
  ] as const
  return (
    <WorkspacePage className="space-y-3">
      <header>
        <h1 className="sr-only">{t("reviews.list.heading")}</h1>
        <nav
          aria-label={t("reviews.list.filterNavAria")}
          className="flex flex-wrap gap-2"
        >
          {filterKeys.map((filter) => (
            <Link
              key={filter}
              to="/reviews"
              search={{ type: filter === "all" ? undefined : filter }}
              activeOptions={{
                exact: true,
                includeSearch: true,
                explicitUndefined: true,
              }}
              aria-current={type === filter ? "page" : undefined}
              className={cn(
                "flex items-center gap-1.5 rounded-full border border-surface-border bg-surface px-3 py-1 text-sm hover:bg-muted aria-[current=page]:font-medium",
                filterStyles[filter],
              )}
            >
              {filters[filter]}
              <span className="tabular-nums">
                {filter === "all" ? totalCount : counts[filter]}
              </span>
            </Link>
          ))}
        </nav>
      </header>
      {type !== "profile" && capacity.isLoading && <ProfileLoading />}
      {type !== "profile" && capacity.isError && (
        <ProfileError retry={() => capacity.refetch()} />
      )}
      {type === "all" &&
        !totalCount &&
        capacity.isSuccess &&
        sections.every(({ queries }) =>
          queries.every((query) => query.isSuccess),
        ) && (
          <p role="status" className="text-muted-foreground">
            {t("reviews.list.emptyAll")}
          </p>
        )}
      <div className="divide-y divide-surface-border rounded-lg border border-surface-border bg-surface empty:hidden">
        {sections
          .filter(
            ({ type: sectionType }) =>
              (type === "all" || sectionType === type) &&
              (sectionType === "profile" || capacity.isSuccess),
          )
          .map((section) => {
            const loading = section.queries.some((query) => query.isPending)
            const failed = section.queries.some((query) => query.isError)
            if (type === "all" && !section.count && !loading && !failed)
              return null
            return (
              <section
                key={section.type}
                aria-label={filters[section.type]}
                className="min-w-0"
              >
                <h2 className="sr-only">{filters[section.type]}</h2>
                {loading ? (
                  <ProfileLoading />
                ) : failed ? (
                  <ProfileError
                    retry={() =>
                      section.queries.forEach((query) => void query.refetch())
                    }
                  />
                ) : section.type === "profile" ||
                  (section.type === "workload" &&
                    capacity.data?.enabled === true) ||
                  section.count ? (
                  section.content
                ) : (
                  <p
                    role="status"
                    className="p-3 text-sm text-muted-foreground"
                  >
                    {t("reviews.list.emptyAll")}
                  </p>
                )}
              </section>
            )
          })}
      </div>
    </WorkspacePage>
  )
}

function ProfileReviews({ data }: { data?: PendingReviews }) {
  const { t } = useTranslation()
  return (
    <>
      <p
        role="status"
        className={
          data?.count ? "sr-only" : "p-3 text-sm text-muted-foreground"
        }
      >
        {t("reviews.list.profile.countStatus", { count: data?.count ?? 0 })}
      </p>
      <ul className="divide-y divide-surface-border">
        {(data?.data ?? []).map((request) => {
          const via = request.submitted_via
          const source =
            via === "mcp"
              ? t("reviews.list.profile.mcpSource")
              : via === "web"
                ? t("reviews.list.profile.webSource")
                : via && viaLabels[via]
          return (
            <li key={request.id} className={rowClass}>
              <span className={cn(badgeClass, "bg-primary/10 text-primary")}>
                {t("reviews.list.profile.badge")}
              </span>
              <h3 className="min-w-0 grow basis-40 wrap-anywhere font-medium">
                {request.employee_name}
                <span className="ml-2 font-normal text-muted-foreground">
                  {request.department_name ??
                    t("reviews.list.profile.deptEmpty")}
                </span>
              </h3>
              <span>
                {t("reviews.list.profile.itemCount", {
                  count: request.item_count,
                })}
              </span>
              {!request.owner_reviewed && (
                <span className="text-xs text-amber-700 dark:text-amber-300">
                  {t("reviews.list.profile.ownerUnreviewed")}
                </span>
              )}
              {source && (
                <span
                  className={cn(
                    badgeClass,
                    "wrap-anywhere",
                    via === "mcp" &&
                      "border-violet-500/20 bg-violet-500/10 text-violet-700 dark:text-violet-300",
                    via === "bot" && "bg-primary/10 text-primary",
                  )}
                >
                  {source}
                  {request.client_name &&
                    ` · ${requestClientName(request.client_name, via)}`}
                </span>
              )}
              {request.submitted_at && (
                <time
                  dateTime={request.submitted_at}
                  className="text-xs whitespace-nowrap text-muted-foreground"
                >
                  {formatDate(request.submitted_at, {
                    year: "numeric",
                    month: "numeric",
                    day: "numeric",
                    hour: "2-digit",
                    minute: "2-digit",
                    second: "2-digit",
                    hour12: false,
                  })}
                </time>
              )}
              {request.can_decide ? (
                <Button size="sm" variant="outline" className="ml-auto" asChild>
                  <Link
                    to="/reviews/$requestId"
                    params={{ requestId: request.id }}
                  >
                    {t("reviews.list.profile.reviewAction")}
                  </Link>
                </Button>
              ) : (
                <p
                  role="status"
                  className="ml-auto text-xs text-muted-foreground"
                >
                  {request.unavailable_reason}
                </p>
              )}
            </li>
          )
        })}
      </ul>
    </>
  )
}
