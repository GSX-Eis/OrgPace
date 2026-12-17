import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { createFileRoute } from "@tanstack/react-router"
import type { ColumnDef } from "@tanstack/react-table"
import { useRef, useState } from "react"
import { useTranslation } from "react-i18next"
import { type AuditEventPublic, AuditService } from "@/client"
import { AdminPermissionBoundary } from "@/components/Admin/AdminTabs"
import {
  actorLabels,
  auditLabels,
  auditSummary,
  localMidnight,
  targetLabels,
} from "@/components/Admin/auditLabels"
import {
  hasRollbackSnapshot,
  isRollbackEligible,
  ROLLBACKABLE_ACTIONS,
  ROLLBACKABLE_DECISION_ACTIONS,
} from "@/components/Admin/EnterprisePolicyWriteGate"
import { capacityKeys } from "@/components/Capacity/queries"
import {
  DataTable,
  type DataTableFeatures,
} from "@/components/Common/DataTable"
import {
  SideDrawer,
  WorkspacePage,
} from "@/components/Common/WorkbenchPrimitives"
import { OrgState } from "@/components/Profile/OrgState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { useOrg } from "@/hooks/useOrg"
import { i18n } from "@/i18n"
import { cn } from "@/lib/utils"
import { handleError } from "@/utils"

export const Route = createFileRoute("/_layout/admin/audit")({
  component: AuditPage,
  head: () => ({ meta: [{ title: i18n.t("audit.page.title") }] }),
})

function AuditPage() {
  const { org, roles } = useOrg()
  if (!org) return <OrgState />
  if (!roles.includes("org_admin")) return <AdminPermissionBoundary />
  return <AuditList key={org.id} orgId={org.id} />
}

function auditTime(date: string) {
  const d = new Date(date)
  const pad = (n: number) => String(n).padStart(2, "0")
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

function auditActor(
  { actor, actor_type }: AuditEventPublic,
  formatActor: (name: string, username: string) => string,
) {
  if (!actor) return actorLabels[actor_type] ?? actor_type
  return actor.full_name
    ? formatActor(actor.full_name, actor.username)
    : actor.username
}

function auditTarget({ target_label, target_type }: AuditEventPublic) {
  return target_label ?? targetLabels[target_type] ?? target_type
}

function AuditAction({ action }: { action: string }) {
  const tone =
    /[._](revoked|disabled|deleted|denied|failed|retracted|withdrawn|unlinked|unbound|disconnected)$/.test(
      action,
    )
      ? "border-rose-500/25 bg-rose-500/10 text-rose-700 dark:text-rose-300"
      : /[._](succeeded|granted|enabled|approved|allowed|accepted|published|connected|linked|bound)$/.test(
            action,
          )
        ? "border-emerald-500/25 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
        : /[._](updated|saved|reset|returned|changed|renamed|moved)$/.test(
              action,
            )
          ? "border-amber-500/25 bg-amber-500/10 text-amber-700 dark:text-amber-300"
          : "border-primary/25 bg-primary/10 text-primary"
  return (
    <Badge variant="outline" className={cn("py-0 leading-5", tone)}>
      {auditLabels[action] ?? action}
    </Badge>
  )
}

function AuditList({ orgId }: { orgId: string }) {
  const { t } = useTranslation()
  const [selected, setSelected] = useState<AuditEventPublic | null>(null)
  const trigger = useRef<HTMLElement | null>(null)
  const [action, setAction] = useState("all")
  const [since, setSince] = useState("")
  const [until, setUntil] = useState("")
  const [pagination, setPagination] = useState({ pageIndex: 0, pageSize: 50 })
  const reset = () => setPagination((old) => ({ ...old, pageIndex: 0 }))
  const formatActor = (name: string, username: string) =>
    t("audit.page.actorWithUsername", { name, username })
  const columns: ColumnDef<DataTableFeatures, AuditEventPublic>[] = [
    {
      id: "time",
      header: t("audit.page.columns.time"),
      cell: ({ row: { original: event } }) => (
        <time
          dateTime={event.created_at}
          className="whitespace-nowrap font-mono text-xs tabular-nums text-muted-foreground"
        >
          {auditTime(event.created_at)}
        </time>
      ),
    },
    {
      id: "actor",
      header: t("audit.page.columns.actor"),
      cell: ({ row }) => auditActor(row.original, formatActor),
    },
    {
      id: "action",
      header: t("audit.page.columns.action"),
      cell: ({ row }) => <AuditAction action={row.original.action} />,
    },
    {
      id: "target",
      header: t("audit.page.columns.target"),
      cell: ({ row }) => auditTarget(row.original),
    },
    {
      id: "summary",
      header: t("audit.page.columns.summary"),
      cell: ({ row }) => {
        const summary = auditSummary(row.original)
        return (
          <span
            className="block max-w-xs truncate text-muted-foreground"
            title={summary}
          >
            {summary}
          </span>
        )
      },
    },
  ]
  const events = useQuery({
    queryKey: ["audit", orgId, action, since, until, pagination],
    queryFn: async () =>
      (
        await AuditService.readAuditEvents({
          path: { org_id: orgId },
          query: {
            action: action === "all" ? undefined : action,
            since: localMidnight(since),
            until: localMidnight(until, true),
            skip: pagination.pageIndex * 50,
            limit: 50,
          },
        })
      ).data,
    retry: false,
  })
  let error = ""
  if (events.error)
    handleError.call((message) => {
      error = message
    }, events.error)
  return (
    <WorkspacePage
      className="space-y-2 [&_tbody_tr[tabindex]>td]:h-11"
      onKeyDownCapture={(event) => {
        // Keep Enter from activating the close button after the drawer takes focus.
        if (
          event.key === "Enter" &&
          event.target instanceof HTMLTableRowElement
        )
          event.preventDefault()
      }}
    >
      <h1 className="sr-only">{t("audit.page.heading")}</h1>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-surface-border bg-surface px-3 py-2 text-sm">
        <div className="flex items-center gap-2">
          <Label htmlFor="audit-action">
            {t("audit.page.filters.actionLabel")}
          </Label>
          <Select
            value={action}
            onValueChange={(value) => {
              setAction(value)
              reset()
            }}
          >
            <SelectTrigger
              id="audit-action"
              aria-label={t("audit.page.filters.actionAriaLabel")}
              size="sm"
              className="w-44"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">
                {t("audit.page.filters.allActions")}
              </SelectItem>
              {Object.entries({
                "account.": t("audit.page.filters.groupAccount"),
                "role.": t("audit.page.filters.groupRole"),
                "setup.": t("audit.page.filters.groupSetup"),
                "roster.": t("audit.page.filters.groupRoster"),
                ...auditLabels,
              }).map(([key, label]) => (
                <SelectItem key={key} value={key}>
                  {label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="flex items-center gap-2">
          <Label htmlFor="audit-since">
            {t("audit.page.filters.sinceLabel")}
          </Label>
          <Input
            id="audit-since"
            className="h-8 w-36 min-w-0 text-sm"
            type="date"
            value={since}
            onChange={(e) => {
              setSince(e.target.value)
              reset()
            }}
          />
        </div>
        <div className="flex items-center gap-2">
          <Label htmlFor="audit-until">
            {t("audit.page.filters.untilLabel")}
          </Label>
          <Input
            id="audit-until"
            className="h-8 w-36 min-w-0 text-sm"
            type="date"
            value={until}
            onChange={(e) => {
              setUntil(e.target.value)
              reset()
            }}
          />
        </div>
        <p className="ml-auto whitespace-nowrap text-xs tabular-nums text-muted-foreground">
          {t("audit.page.filters.totalCount", {
            count: events.data?.count ?? "—",
          })}
        </p>
      </div>
      {events.isPending ? (
        <p role="status">{t("audit.page.loading")}</p>
      ) : events.isError ? (
        <div role="alert">
          {error}
          <Button variant="outline" onClick={() => events.refetch()}>
            {t("audit.page.retry")}
          </Button>
        </div>
      ) : (
        <DataTable
          columns={columns}
          data={events.data.data}
          rowCount={events.data.count}
          pagination={pagination}
          onPaginationChange={setPagination}
          pageSizeOptions={[50]}
          getRowId={(event) => event.id}
          onRowClick={(event) => {
            trigger.current =
              document.activeElement instanceof HTMLElement
                ? document.activeElement
                : null
            setSelected(event)
          }}
        />
      )}
      <SideDrawer
        title={t("audit.page.drawerTitle")}
        open={selected !== null}
        onOpenChange={(open) => {
          if (!open) {
            setSelected(null)
            requestAnimationFrame(() => trigger.current?.focus())
          }
        }}
      >
        {selected && (
          <AuditDetails key={selected.id} orgId={orgId} event={selected} />
        )}
      </SideDrawer>
    </WorkspacePage>
  )
}

function AuditDetails({
  orgId,
  event,
}: {
  orgId: string
  event: AuditEventPublic
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [confirming, setConfirming] = useState(false)
  const [rolledBackLocal, setRolledBackLocal] = useState(false)
  const [rollbackError, setRollbackError] = useState("")
  const rollback = useMutation({
    mutationFn: () =>
      AuditService.rollbackAuditEvent({
        path: { org_id: orgId, event_id: event.id },
      }),
    onSuccess: () => {
      setRolledBackLocal(true)
      setConfirming(false)
      setRollbackError("")
      for (const key of [
        "audit",
        "approval-policy",
        "capacity",
        "collab",
        "update-settings",
      ])
        client.invalidateQueries({ queryKey: [key, orgId] })
      client.invalidateQueries({ queryKey: capacityKeys.settings(orgId) })
      client.invalidateQueries({ queryKey: capacityKeys.all(orgId) })
    },
    onError: (err) => handleError.call(setRollbackError, err),
  })
  // Decisions without a snapshot (e.g. a rejection) were never revocable: no section.
  const isPolicyEvent =
    ROLLBACKABLE_ACTIONS.has(event.action) &&
    (!ROLLBACKABLE_DECISION_ACTIONS.has(event.action) ||
      hasRollbackSnapshot(event))
  const alreadyRolledBack = Boolean(event.rolled_back) || rolledBackLocal
  const canRollback = !alreadyRolledBack && isRollbackEligible(event)
  const sfx = ROLLBACKABLE_DECISION_ACTIONS.has(event.action) ? "Decision" : ""
  // Reporting-line delegation: the decider acted for another manager.
  const delegatorId = event.details?.acting_for_user_id
  const actingFor = event.acting_for_names?.length
    ? event.acting_for_names
    : [
        event.acting_for_name ??
          (typeof delegatorId === "string" ? delegatorId : null),
      ].filter((n): n is string => Boolean(n))
  const metadata = {
    [t("audit.page.details.time")]: (
      <time dateTime={event.created_at} className="font-mono tabular-nums">
        {auditTime(event.created_at)}
      </time>
    ),
    [t("audit.page.details.actor")]: auditActor(event, (name, username) =>
      t("audit.page.actorWithUsername", { name, username }),
    ),
    [t("audit.page.details.action")]: (
      <>
        <AuditAction action={event.action} />
        <p className="mt-1 font-mono text-xs text-muted-foreground">
          {event.action}
        </p>
      </>
    ),
    [t("audit.page.details.target")]: auditTarget(event),
    [t("audit.page.details.targetId")]: (
      <span className="font-mono text-xs">{event.target_id ?? "—"}</span>
    ),
    ...(actingFor.length > 0 && {
      [t("audit.page.details.actingFor")]: (
        <span className="flex flex-wrap gap-1">
          {actingFor.map((name) => (
            <span
              key={name}
              data-testid="audit-acting-for"
              className="inline-block rounded-full border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-xs text-amber-800 dark:text-amber-200"
            >
              {t("reviews.gate.actingBanner", { name })}
            </span>
          ))}
        </span>
      ),
    }),
  }
  return (
    <div className="space-y-4 text-sm">
      <dl className="space-y-2 rounded-lg border border-surface-border p-3">
        {Object.entries(metadata).map(([label, value]) => (
          <div
            key={label}
            className="grid grid-cols-[minmax(5.5rem,auto)_minmax(0,1fr)] items-baseline gap-2"
          >
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="[overflow-wrap:anywhere]">{value}</dd>
          </div>
        ))}
      </dl>
      {isPolicyEvent && (
        <section
          aria-labelledby="audit-rollback"
          data-testid="audit-rollback-section"
          className="space-y-2 rounded-lg border border-amber-500/40 bg-amber-500/5 p-3"
        >
          <h3 id="audit-rollback" className="font-semibold">
            {t("audit.rollback.heading")}
          </h3>
          {rolledBackLocal ? (
            <p
              role="status"
              className="text-xs text-emerald-700 dark:text-emerald-300"
            >
              {t(`audit.rollback.success${sfx}`)}
            </p>
          ) : alreadyRolledBack || !canRollback ? (
            <p className="text-xs text-muted-foreground">
              {t(
                alreadyRolledBack
                  ? "audit.rollback.alreadyRolledBack"
                  : "audit.rollback.expired",
              )}
            </p>
          ) : confirming ? (
            <div className="space-y-2">
              <p className="text-xs text-muted-foreground">
                {t(`audit.rollback.confirmPrompt${sfx}`)}
              </p>
              <div className="flex flex-wrap gap-2">
                <Button
                  size="sm"
                  variant="destructive"
                  data-testid="audit-rollback-confirm"
                  disabled={rollback.isPending}
                  onClick={() => rollback.mutate()}
                >
                  {t(
                    rollback.isPending
                      ? "audit.rollback.rollingBack"
                      : "audit.rollback.confirmButton",
                  )}
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={rollback.isPending}
                  onClick={() => setConfirming(false)}
                >
                  {t("audit.rollback.cancelButton")}
                </Button>
              </div>
            </div>
          ) : (
            <Button
              size="sm"
              variant="outline"
              data-testid="audit-rollback-trigger"
              onClick={() => setConfirming(true)}
            >
              {t("audit.rollback.triggerButton")}
            </Button>
          )}
          {rollbackError && (
            <p role="alert" className="text-xs text-destructive">
              {rollbackError}
            </p>
          )}
        </section>
      )}
      <section aria-labelledby="audit-payload">
        <h3 id="audit-payload" className="mb-2 font-semibold">
          {t("audit.page.details.payloadHeading")}
        </h3>
        <pre className="whitespace-pre-wrap rounded-lg bg-slate-900 p-3 font-mono text-xs leading-relaxed text-slate-100 [overflow-wrap:anywhere]">
          {JSON.stringify(event.details, null, 2)}
        </pre>
      </section>
    </div>
  )
}
