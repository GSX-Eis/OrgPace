import { useQuery } from "@tanstack/react-query"
import { useCallback, useId, useState } from "react"
import { useTranslation } from "react-i18next"
import {
  AdminService,
  type AuditEventPublic,
  type PolicyImpactPublic,
} from "@/client"
import { Button } from "@/components/ui/button"

export type PolicyDiffRow = [label: string, before: string, after: string]

export const ROLLBACKABLE_POLICY_ACTIONS: ReadonlySet<string> = new Set([
  "approval_policy.saved",
  "capacity.settings_updated",
  "collab.settings_updated",
  "update_settings.updated",
])
/** Decision events carry their own restore payload instead of a `before` snapshot. */
export const ROLLBACKABLE_DECISION_ACTIONS: ReadonlySet<string> = new Set([
  "change_request.decided",
  "capacity.workload_request_approved",
])
export const ROLLBACKABLE_ACTIONS: ReadonlySet<string> = new Set([
  ...ROLLBACKABLE_POLICY_ACTIONS,
  ...ROLLBACKABLE_DECISION_ACTIONS,
])
export const ROLLBACK_WINDOW_MS = 24 * 60 * 60 * 1000

/** Admin-assistant functions that rewrite enterprise-wide rules and need the write gate. */
export const ENTERPRISE_POLICY_FUNCTIONS: ReadonlySet<string> = new Set([
  "update_approval_policy",
  "update_capacity_settings",
  "update_collab_settings",
  "update_update_settings",
])

export function requiresPolicyGate(changeSet: {
  status: string
  items: ReadonlyArray<{ function: string }>
}): boolean {
  return (
    changeSet.status === "draft" &&
    changeSet.items.some((item) =>
      ENTERPRISE_POLICY_FUNCTIONS.has(item.function),
    )
  )
}

type RollbackEvent = Pick<
  AuditEventPublic,
  "action" | "created_at" | "details" | "rolled_back"
>

const isRecord = (value: unknown) =>
  Boolean(value) && typeof value === "object" && !Array.isArray(value)

/** True only when the event carries every field its server-side restorer reads. */
export function hasRollbackSnapshot(event: RollbackEvent): boolean {
  const d = event.details ?? {}
  if (event.action === "change_request.decided")
    return (
      Boolean(d.published_version_id) &&
      Array.isArray(d.restorable_claims) &&
      Boolean(d.subject_employee_id)
    )
  if (event.action === "capacity.workload_request_approved")
    return (
      isRecord(d.before_weeks) &&
      isRecord(d.written_weeks) &&
      Boolean(d.employee_id)
    )
  return isRecord(d.before)
}

export function isRollbackEligible(
  event: RollbackEvent,
  nowMs = Date.now(),
): boolean {
  if (!ROLLBACKABLE_ACTIONS.has(event.action) || event.rolled_back) return false
  if (!hasRollbackSnapshot(event)) return false
  const ms = Date.parse(event.created_at)
  return Number.isFinite(ms) && nowMs - ms <= ROLLBACK_WINDOW_MS
}

export function isPolicyWriteBlocked(
  dirty: boolean,
  confirmed: boolean,
  disabled = false,
  impactReady = true,
): boolean {
  return disabled || !dirty || !confirmed || !impactReady
}

/** `paused` is an offline refresh that cannot run: the cached numbers are stale, not current. */
export function isImpactReady(impact: {
  data?: PolicyImpactPublic
  isError: boolean
  isFetching: boolean
  fetchStatus: "fetching" | "paused" | "idle"
}): boolean {
  return (
    Boolean(impact.data) &&
    !impact.isError &&
    !impact.isFetching &&
    impact.fetchStatus !== "paused"
  )
}

export function impactSignature(data?: PolicyImpactPublic): string {
  return data
    ? [
        data.active_employees_count,
        data.department_count,
        data.department_depth,
        data.active_projects_count,
      ].join("/")
    : ""
}

/** Pass `controlled` when the pending change is derived from live data; its `key` must change with the diff. */
export function usePolicyGate<T>(
  orgId: string,
  controlled?: { changes: T | null; key: string },
) {
  const [changesState, setChangesState] = useState<T | null>(null)
  const [epoch, setEpoch] = useState(0)
  const [acked, setAcked] = useState<string | null>(null)
  const changes = controlled ? controlled.changes : changesState
  const impact = useQuery({
    queryKey: ["admin", "policy-impact", orgId],
    queryFn: async () =>
      (await AdminService.getPolicyImpact({ path: { org_id: orgId } })).data,
    enabled: Boolean(changes),
    staleTime: 60_000,
    retry: false,
  })
  const impactReady = isImpactReady(impact)
  // A confirmation belongs to one edit, one pending diff and one set of impact numbers.
  const stamp = [
    epoch,
    controlled?.key ?? "",
    impactSignature(impact.data),
  ].join("|")
  const confirmed = acked === stamp
  // Any observed change, a failed refresh or an offline-paused refresh voids the confirmation
  // for good: a value that later returns to the confirmed one must be confirmed again.
  if (
    acked !== null &&
    (acked !== stamp || impact.isError || impact.fetchStatus === "paused")
  )
    setAcked(null)
  const rearm = useCallback(() => setEpoch((n) => n + 1), [])
  const setChanges = useCallback((next: T | null) => {
    setChangesState(next)
    setEpoch((n) => n + 1)
  }, [])
  return {
    changes,
    setChanges,
    rearm,
    confirmed,
    setConfirmed: (value: boolean) => setAcked(value ? stamp : null),
    impact,
    impactReady,
    canSubmit: !isPolicyWriteBlocked(
      Boolean(changes),
      confirmed,
      false,
      impactReady,
    ),
  }
}

export type PolicyGateState<T> = ReturnType<typeof usePolicyGate<T>>

export function EnterprisePolicyWriteGate<T>({
  gate,
  rows,
  disabled = false,
}: {
  gate: PolicyGateState<T>
  rows: PolicyDiffRow[]
  disabled?: boolean
}) {
  const { t } = useTranslation()
  const id = useId()
  if (!gate.changes) return null
  const failed = gate.impact.isError
  const paused = gate.impact.fetchStatus === "paused"
  const d = failed || paused ? undefined : gate.impact.data
  const diffs = rows.filter(([, a, b]) => a !== b)
  const pills = d
    ? [
        t("audit.writeGate.impactEmployees", {
          count: d.active_employees_count,
        }),
        t("audit.writeGate.impactDepartments", {
          count: d.department_count,
          depth: d.department_depth,
        }),
        t("audit.writeGate.impactProjects", { count: d.active_projects_count }),
      ]
    : []
  return (
    <section
      aria-label={t("audit.writeGate.ariaLabel")}
      data-testid="policy-write-gate"
      className="space-y-2 rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-xs"
    >
      <p className="font-semibold text-amber-900 dark:text-amber-200">
        {t("audit.writeGate.title")}
      </p>
      {d ? (
        <div
          data-testid="policy-write-gate-impact"
          className="flex flex-wrap gap-2"
        >
          {pills.map((text) => (
            <span
              key={text}
              className="rounded-md border border-amber-500/30 bg-background px-2 py-0.5 font-medium tabular-nums"
            >
              {text}
            </span>
          ))}
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2 text-muted-foreground">
          <span>
            {t(
              failed
                ? "audit.writeGate.impactUnavailable"
                : "audit.writeGate.loadingImpact",
            )}
          </span>
          {failed && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => gate.impact.refetch()}
            >
              {t("audit.page.retry")}
            </Button>
          )}
        </div>
      )}
      {diffs.length > 0 && (
        <ul className="space-y-0.5 text-muted-foreground">
          {diffs.map(([label, before, after]) => (
            <li key={label} className="wrap-anywhere">
              <strong className="font-medium text-foreground">{label}</strong>：
              {before} →{" "}
              <strong className="font-medium text-foreground">{after}</strong>
            </li>
          ))}
        </ul>
      )}
      <label
        htmlFor={id}
        className="flex cursor-pointer items-start gap-2 rounded-md border border-amber-500/30 bg-background/80 p-2 font-medium text-foreground"
      >
        <input
          id={id}
          type="checkbox"
          data-testid="policy-write-gate-confirm"
          className="mt-0.5"
          checked={gate.confirmed}
          disabled={disabled || !gate.impactReady}
          onChange={(e) => gate.setConfirmed(e.target.checked)}
        />
        <span>
          {d
            ? t("audit.writeGate.confirmLabel", {
                employees: d.active_employees_count,
                departments: d.department_count,
              })
            : t("audit.writeGate.confirmLabelFallback")}
        </span>
      </label>
      <p
        data-testid="policy-write-gate-rollback-notice"
        className="text-muted-foreground"
      >
        {t("audit.writeGate.rollbackNotice")}
      </p>
    </section>
  )
}
