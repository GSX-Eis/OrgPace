import type { TFunction } from "i18next"
import { useTranslation } from "react-i18next"
import type { DispatchAuditOut } from "@/client"
import { SideDrawer } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { getLocale } from "@/i18n"

const ACTION_KEYS: Record<string, string> = {
  "collab.dispatch_adopted": "collab.dispatch.actions.adopted",
  "collab.dispatch_auto_executed": "collab.dispatch.actions.auto_executed",
  "collab.dispatch_auto_toggled": "collab.dispatch.actions.auto_toggled",
}
const TRIGGER_KEYS: Record<string, string> = {
  wake_downstream: "collab.dispatch.triggers.wake_downstream",
  critical_path_blocker: "collab.dispatch.triggers.critical_path_blocker",
  load_rebalance: "collab.dispatch.triggers.load_rebalance",
  auto_execute_toggle: "collab.dispatch.triggers.auto_execute_toggle",
}
const ROLE_KEYS: Record<string, string> = {
  project_owner: "collab.dispatch.roles.project_owner",
  assignee: "collab.dispatch.roles.assignee",
  moved_member: "collab.dispatch.roles.moved_member",
  source_owner: "collab.dispatch.roles.source_owner",
  target_owner: "collab.dispatch.roles.target_owner",
  member: "collab.dispatch.roles.member",
  manager: "collab.dispatch.roles.manager",
  affected_member: "collab.dispatch.roles.affected_member",
  owner: "collab.dispatch.roles.owner",
}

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

export function formatSnapshot(val: unknown): string {
  if (val === null || val === undefined) return "—"
  if (typeof val !== "object") return String(val)
  if (Array.isArray(val))
    return val.length ? val.map(formatSnapshot).join(", ") : "—"
  const entries = Object.entries(val as Record<string, unknown>)
  return entries.length
    ? entries
        .map(
          ([k, v]) =>
            `${k}: ${typeof v === "object" && v !== null ? JSON.stringify(v) : String(v)}`,
        )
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
  isPending,
  isError,
  onRetry,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  items: readonly DispatchAuditOut[]
  isPending: boolean
  isError: boolean
  onRetry: () => void
}) {
  const { t } = useTranslation()
  return (
    <SideDrawer
      title={t("collab.dispatch.auditDrawerTitle")}
      open={open}
      onOpenChange={onOpenChange}
      className="sm:max-w-[540px]"
    >
      <div data-testid="dispatch-audit-drawer" className="space-y-3">
        {isPending ? (
          <ProfileLoading />
        ) : isError ? (
          <ProfileError retry={onRetry} />
        ) : !items.length ? (
          <p className="py-8 text-center text-xs text-muted-foreground">
            {t("collab.dispatch.auditEmpty")}
          </p>
        ) : (
          <ul className="space-y-3">
            {items.map((item) => {
              const actionText = formatAuditAction(item, t)
              const projs =
                item.affected_projects?.map((p) => p.title).join("、") || "—"
              const people =
                item.affected_people
                  ?.map((p) => {
                    const r = formatDispatchRole(p.role, t)
                    return r ? `${p.display_name} (${r})` : p.display_name
                  })
                  .join("、") || "—"
              const rows: [string, string, string][] = [
                ["action", t("collab.dispatch.auditFields.action"), actionText],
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
              return (
                <li
                  key={item.id}
                  data-testid="dispatch-audit-item"
                  data-audit-mode={item.mode}
                  className="overflow-hidden rounded-lg border border-surface-border bg-muted/20 text-xs"
                >
                  <div className="flex items-center justify-between gap-2 border-b border-surface-border bg-surface px-3 py-2">
                    <span className="font-semibold">{actionText}</span>
                    <Badge
                      variant={item.mode === "auto" ? "default" : "secondary"}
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
                        <div className="text-destructive line-through">
                          {formatSnapshot(item.before)}
                        </div>
                        <div className="text-emerald-700 dark:text-emerald-300">
                          {formatSnapshot(item.after)}
                        </div>
                      </dd>
                    </div>
                  </dl>
                </li>
              )
            })}
          </ul>
        )}
      </div>
    </SideDrawer>
  )
}
