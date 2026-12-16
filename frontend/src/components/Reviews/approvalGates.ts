import { isAxiosError } from "axios"

export type ReviewErrorKind = "self" | "forbidden" | "notFound" | "other"
export type HardLock = "overCap" | "goalOwnerMissing" | null

/** Empty or whitespace-only reasons (including `\n` and `\t`) are blank. */
export const isBlankReason = (reason?: string | null): boolean =>
  !reason?.trim()

type Impact = { after_percent?: number | null; exceeds_hard_cap?: boolean }

/**
 * Hard locks that stay in force even after the explicit confirmation is ticked.
 * A missing goal-owner sign on a `signable` goal is the viewer's own pending
 * signature, or one the group still waits for, so it does not lock the viewer.
 */
export function approveHardLock(
  impacts: ReadonlyArray<Impact> = [],
  displaced: ReadonlyArray<{
    goal_id?: string
    goal_owner_approval_missing?: boolean
  }> = [],
  signable?: string | null | ReadonlyArray<string>,
): HardLock {
  if (impacts.some((i) => i.exceeds_hard_cap || (i.after_percent ?? 0) > 100))
    return "overCap"
  const ok = typeof signable === "string" ? [signable] : (signable ?? [])
  if (
    displaced.some(
      (d) =>
        d.goal_owner_approval_missing && !(d.goal_id && ok.includes(d.goal_id)),
    )
  )
    return "goalOwnerMissing"
  return null
}

/**
 * Goals whose owner sign the viewer may add: only when the viewer's own
 * goal_owner sign is pending, and then the patch goal plus every goal of its
 * all-or-nothing group (the group commits once everyone has signed).
 */
export function signableGoalIds(patch: {
  goal_id?: string | null
  group_members?: ReadonlyArray<{ goal_id?: string | null }>
  my_pending_roles?: ReadonlyArray<string>
}): string[] {
  if (!patch.my_pending_roles?.includes("goal_owner")) return []
  return [
    patch.goal_id,
    ...(patch.group_members ?? []).map((m) => m.goal_id),
  ].filter((g): g is string => Boolean(g))
}

/** The worst visible week of a load preview, for the before/after bar. */
export function worstImpact(
  impacts: ReadonlyArray<
    Impact & { before_percent?: number | null; is_redacted?: boolean }
  >,
) {
  const rows = impacts.filter((i) => !i.is_redacted && i.after_percent != null)
  return rows.reduce<(typeof rows)[number] | undefined>(
    (w, i) => (!w || (i.after_percent ?? 0) > (w.after_percent ?? 0) ? i : w),
    undefined,
  )
}

/** Per-request confirmation state; switching the reviewed object resets it. */
export type GateState = {
  key: string
  confirmed: boolean
  rejecting: boolean
  reason: string
}
export const freshGate = (key: string): GateState => ({
  key,
  confirmed: false,
  rejecting: false,
  reason: "",
})
export const gateFor = (state: GateState, key: string): GateState =>
  state.key === key ? state : freshGate(key)

/**
 * Total load before/after a workload request, taken at its worst week.
 * Like the server, a missing start means the org's current week (the first
 * week of the team load list) and a missing end means the start week.
 * An unknown outside load keeps the before-approval total unknown.
 */
export function workloadImpact(
  weeks: ReadonlyArray<{
    week_start: string
    other_percent: number | null
    platform_percent: number
  }>,
  request: {
    requested_percent: number
    start_week: string | null
    end_week: string | null
  },
) {
  const start = request.start_week ?? weeks[0]?.week_start
  const end = request.end_week ?? start
  return worstImpact(
    weeks
      .filter(
        (w) => start && w.week_start >= start && w.week_start <= (end ?? start),
      )
      .map((w) => ({
        before_percent:
          w.other_percent == null ? null : w.other_percent + w.platform_percent,
        after_percent: request.requested_percent + w.platform_percent,
      })),
  )
}

export const canConfirmApprove = (confirmed: boolean, lock: HardLock) =>
  confirmed && lock === null

/** Splits self-approval 403 from plain 403 and 404 (`X-Error-Code` header). */
export function classifyReviewError(error: unknown): ReviewErrorKind {
  if (!isAxiosError(error)) return "other"
  const status = error.response?.status
  if (status === 404) return "notFound"
  if (status !== 403) return "other"
  const headers = error.response?.headers as Record<string, unknown> | undefined
  return headers?.["x-error-code"] === "self_approval_forbidden"
    ? "self"
    : "forbidden"
}
