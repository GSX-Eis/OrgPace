import type { TFunction } from "i18next"
import { useEffect, useRef } from "react"
import { useTranslation } from "react-i18next"
import type { DispatchAuditOut } from "@/client"
import { SideDrawer } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import i18n, { getLocale } from "@/i18n"

const keysMap = (prefix: string, keys: string) =>
  Object.fromEntries(keys.split(",").map((k) => [k, `${prefix}.${k}`]))
const ACTION_KEYS: Record<string, string> = {
  "collab.dispatch_adopted": "collab.dispatch.actions.adopted",
  "collab.dispatch_auto_executed": "collab.dispatch.actions.auto_executed",
  "collab.dispatch_auto_toggled": "collab.dispatch.actions.auto_toggled",
}
const TRIGGER_KEYS = keysMap(
  "collab.dispatch.triggers",
  "wake_downstream,critical_path_blocker,load_rebalance,auto_execute_toggle",
)
const ROLE_KEYS = keysMap(
  "collab.dispatch.roles",
  "project_owner,assignee,moved_member,source_owner,target_owner,member,manager,affected_member,owner",
)

export const formatDispatchRole = (
  role: string | null | undefined,
  t: (k: string) => string,
) => {
  const k = role ? ROLE_KEYS[role] : undefined
  return k ? t(k) : (role ?? "")
}

export const formatAuditAction = (item: DispatchAuditOut, t: TFunction) => {
  const k = ACTION_KEYS[item.action] ?? ACTION_KEYS[item.event_action]
  return k ? t(k) : item.action
}

export const formatAuditTrigger = (trigger: string, t: TFunction) => {
  const k = TRIGGER_KEYS[trigger]
  return k ? t(k) : trigger || "—"
}

const SNAP_KEYS = keysMap(
  "collab.dispatch.snapshotKeys",
  "project_id,work_id,status,auto_execute_enabled,commitments,employee_id,allocation_percent,start_date,end_date",
)
const SNAP_VALS = keysMap(
  "collab.dispatch.snapshotValues",
  "open,in_progress,done,completed,cancelled,pending,active,adopted,ignored,auto_executed",
)

export type SnapshotFormatContext = {
  t?: TFunction
  names?: ReadonlyMap<string, string>
  projects?: ReadonlyMap<string, string>
}

export function formatSnapshot(
  val: unknown,
  ctx?: SnapshotFormatContext,
): string {
  const tr = (k: string) => (ctx?.t ? ctx.t(k) : i18n.t(k))
  if (val === null || val === undefined) return "—"
  if (typeof val === "boolean")
    return tr(`collab.dispatch.snapshotValues.${val ? "true" : "false"}`)
  if (typeof val !== "object") return String(val)
  if (Array.isArray(val))
    return val.length ? val.map((x) => formatSnapshot(x, ctx)).join("; ") : "—"
  const entries = Object.entries(val as Record<string, unknown>)
  return entries.length
    ? entries
        .map(([k, v]) => {
          const label = SNAP_KEYS[k] ? tr(SNAP_KEYS[k]) : k
          const fmt =
            k === "status" && typeof v === "string" && SNAP_VALS[v]
              ? tr(SNAP_VALS[v])
              : k === "project_id" && typeof v === "string"
                ? (ctx?.projects?.get(v) ?? v)
                : k === "employee_id" && typeof v === "string"
                  ? (ctx?.names?.get(v) ?? v)
                  : k === "allocation_percent" && typeof v === "number"
                    ? `${v}%`
                    : formatSnapshot(v, ctx)
          return `${label}: ${fmt}`
        })
        .join(" · ")
    : "—"
}

const formatTs = (iso: string) => {
  const dt = new Date(iso)
  return Number.isNaN(dt.getTime())
    ? iso
    : new Intl.DateTimeFormat(getLocale(), {
        dateStyle: "short",
        timeStyle: "medium",
      }).format(dt)
}

export function DispatchAuditDrawer({
  open,
  onOpenChange,
  items,
  highlightedAuditId,
  isPending,
  isError,
  isForbidden = false,
  onRetry,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  items: readonly DispatchAuditOut[]
  highlightedAuditId?: string
  isPending: boolean
  isError: boolean
  isForbidden?: boolean
  onRetry: () => void
}) {
  const { t } = useTranslation()
  const highlightedRef = useRef<HTMLLIElement | null>(null)
  const targetIndex = highlightedAuditId
    ? items.findIndex((item) => item.id === highlightedAuditId)
    : -1
  const targetAuditId = targetIndex >= 0 ? highlightedAuditId! : null
  useEffect(() => {
    if (
      !open ||
      isPending ||
      isForbidden ||
      isError ||
      !targetAuditId ||
      targetIndex < 0
    )
      return
    const raf = requestAnimationFrame(() =>
      highlightedRef.current?.scrollIntoView({
        behavior: "auto",
        block: "nearest",
      }),
    )
    return () => cancelAnimationFrame(raf)
  }, [open, isPending, isForbidden, isError, targetAuditId, targetIndex])
  const showMissingNotice = Boolean(
    !isForbidden &&
      !isPending &&
      !isError &&
      highlightedAuditId &&
      !targetAuditId,
  )
  return (
    <SideDrawer
      title={t("collab.dispatch.auditDrawerTitle")}
      open={open}
      onOpenChange={onOpenChange}
      className="sm:max-w-[540px]"
    >
      <div data-testid="dispatch-audit-drawer" className="space-y-3">
        {isForbidden ? (
          <p
            role="status"
            data-testid="dispatch-audit-not-found"
            className="rounded-md border border-surface-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground"
          >
            {t("collab.dispatch.auditNotFound")}
          </p>
        ) : isPending ? (
          <ProfileLoading />
        ) : isError ? (
          <ProfileError retry={onRetry} />
        ) : (
          <>
            {showMissingNotice && (
              <p
                role="status"
                data-testid="dispatch-audit-not-found"
                className="rounded-md border border-surface-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground"
              >
                {t("collab.dispatch.auditNotFound")}
              </p>
            )}
            {!items.length ? (
              !showMissingNotice && (
                <p className="py-8 text-center text-xs text-muted-foreground">
                  {t("collab.dispatch.auditEmpty")}
                </p>
              )
            ) : (
              <ul className="space-y-3">
                {items.map((item) => {
                  const actionText = formatAuditAction(item, t)
                  const projs =
                    item.affected_projects?.map((p) => p.title).join("、") ||
                    "—"
                  const people =
                    item.affected_people
                      ?.map((p) => {
                        const r = formatDispatchRole(p.role, t)
                        return r ? `${p.display_name} (${r})` : p.display_name
                      })
                      .join("、") || "—"
                  const rows: [string, string, string][] = [
                    [
                      "action",
                      t("collab.dispatch.auditFields.action"),
                      actionText,
                    ],
                    [
                      "trigger",
                      t("collab.dispatch.auditFields.trigger"),
                      formatAuditTrigger(item.trigger, t),
                    ],
                    [
                      "actor",
                      t("collab.dispatch.auditFields.actor"),
                      item.actor || "—",
                    ],
                    [
                      "affected_projects",
                      t("collab.dispatch.auditFields.affectedProjects"),
                      projs,
                    ],
                    [
                      "affected_people",
                      t("collab.dispatch.auditFields.affectedPeople"),
                      people,
                    ],
                    [
                      "timestamp",
                      t("collab.dispatch.auditFields.timestamp"),
                      formatTs(item.timestamp),
                    ],
                    ["mode", t("collab.dispatch.auditFields.mode"), item.mode],
                  ]
                  const snapCtx: SnapshotFormatContext = {
                    t,
                    names: new Map(
                      (item.affected_people ?? []).flatMap((p) =>
                        p.employee_id ? [[p.employee_id, p.display_name]] : [],
                      ),
                    ),
                    projects: new Map(
                      (item.affected_projects ?? []).flatMap((p) =>
                        p.project_id ? [[p.project_id, p.title]] : [],
                      ),
                    ),
                  }
                  const isHighlighted = highlightedAuditId === item.id
                  return (
                    <li
                      key={item.id}
                      ref={isHighlighted ? highlightedRef : undefined}
                      data-testid="dispatch-audit-item"
                      data-audit-id={item.id}
                      data-audit-highlighted={
                        isHighlighted ? "true" : undefined
                      }
                      data-audit-trigger={item.trigger}
                      data-audit-mode={item.mode}
                      className={`overflow-hidden rounded-lg border text-xs transition-colors ${isHighlighted ? "border-primary bg-primary/5 ring-2 ring-primary/40" : "border-surface-border bg-muted/20"}`}
                    >
                      <div className="flex items-center justify-between gap-2 border-b border-surface-border bg-surface px-3 py-2">
                        <span className="font-semibold">{actionText}</span>
                        <Badge
                          variant={
                            item.mode === "auto" ? "default" : "secondary"
                          }
                          data-testid="audit-mode-badge"
                          className="text-[10px]"
                        >
                          {item.mode}
                        </Badge>
                      </div>
                      <dl className="divide-y divide-surface-border/60">
                        {rows.map(([field, label, val]) => (
                          <div
                            key={field}
                            data-audit-field={field}
                            className="grid grid-cols-[100px_1fr] gap-2 px-3 py-1.5"
                          >
                            <dt className="text-muted-foreground">{label}</dt>
                            <dd
                              className={
                                field === "actor"
                                  ? "font-medium"
                                  : field === "timestamp"
                                    ? "tabular-nums"
                                    : undefined
                              }
                            >
                              {val}
                            </dd>
                          </div>
                        ))}
                        <div
                          data-audit-field="before_after"
                          className="grid grid-cols-[100px_1fr] gap-2 px-3 py-1.5"
                        >
                          <dt className="text-muted-foreground">
                            {t("collab.dispatch.auditFields.beforeAfter")}
                          </dt>
                          <dd className="space-y-0.5 font-mono text-[11px]">
                            <div
                              data-audit-snapshot="before"
                              className="text-destructive line-through"
                            >
                              {formatSnapshot(item.before, snapCtx)}
                            </div>
                            <div
                              data-audit-snapshot="after"
                              className="text-emerald-700 dark:text-emerald-300"
                            >
                              {formatSnapshot(item.after, snapCtx)}
                            </div>
                          </dd>
                        </div>
                      </dl>
                    </li>
                  )
                })}
              </ul>
            )}
          </>
        )}
      </div>
    </SideDrawer>
  )
}
