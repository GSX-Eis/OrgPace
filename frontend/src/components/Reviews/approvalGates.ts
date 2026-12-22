import { isAxiosError } from "axios"
import type { PatchLoadImpactOut } from "@/client"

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
 * Per-week hard flags of a collaboration request, shared by every approval
 * entry. Every week counts, redacted ones too; without elastic load the
 * regular cap is a hard cap as well.
 */
export const collabHardImpacts = (
  impacts: readonly PatchLoadImpactOut[],
  allowElastic: boolean,
) =>
  impacts.map((i) => ({
    after_percent: i.after_percent,
    exceeds_hard_cap: Boolean(
      i.exceeds_hard_cap ||
        i.load_state === "over_limit" ||
        (!allowElastic && i.exceeds_effective_cap),
    ),
  }))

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

const DAY = 86_400_000
const mondayMs = (iso: string) => {
  const ms = Date.parse(`${iso}T00:00:00Z`)
  return ms - ((new Date(ms).getUTCDay() + 6) % 7) * DAY
}

/** Mondays of every week touched by `start`..`end` (ISO dates), like the server. */
export function weeksBetween(start: string, end: string = start): string[] {
  const out: string[] = []
  for (let ms = mondayMs(start); ms <= mondayMs(end); ms += 7 * DAY)
    out.push(new Date(ms).toISOString().slice(0, 10))
  return out
}

type WeekRow = {
  employee_id?: string | null
  employee_name?: string | null
  week_start: string
  before_percent?: number | null
  after_percent?: number | null
  is_redacted?: boolean
  regular_cap?: number
  elastic_cap?: number
  exceeds_hard_cap?: boolean
  /** Known load the write gate adds to the self-reported load of an unconfirmed week. */
  self_report_base_percent?: number | null
}

type InvitedItem = {
  allocation_percent?: number | null
  window_start?: string | null
  window_end?: string | null
  stage_start?: string | null
  stage_end?: string | null
  previous_window_start?: string | null
  is_own?: boolean
  is_shift?: boolean
  person_redacted?: boolean
}

const isOwnWeekRow = (r: WeekRow, selfEmployeeId?: string | null) =>
  !r.is_redacted &&
  (selfEmployeeId ? r.employee_id === selfEmployeeId : r.employee_id == null)

/**
 * The viewer's own invited share per week: only server-flagged `is_own` rows
 * count, and a pure shift of an existing commitment does not (it adds no load of
 * its own: the week's known load already holds it, like the write gate that only
 * counts upserted commitments). A row without the flag counts as a shift when it
 * names a previous window.
 */
function ownInvitedByWeek(items: ReadonlyArray<InvitedItem>) {
  const invited = new Map<string, number>()
  for (const it of items) {
    const start = it.window_start ?? it.stage_start
    const shift = it.is_shift ?? Boolean(it.previous_window_start)
    if (!it.is_own || it.person_redacted || shift || !start) continue
    for (const w of weeksBetween(start, it.window_end ?? it.stage_end ?? start))
      invited.set(w, (invited.get(w) ?? 0) + (it.allocation_percent ?? 0))
  }
  return invited
}

/**
 * Whether a week of the viewer's own invited share has no row of its own in the
 * projection, so only the organization's regular cap can judge it.
 */
export const needsDefaultCap = (
  items: ReadonlyArray<InvitedItem>,
  projection: ReadonlyArray<WeekRow>,
  selfEmployeeId?: string | null,
) =>
  [...ownInvitedByWeek(items).keys()].some(
    (w) =>
      !projection.some(
        (r) => r.week_start === w && isOwnWeekRow(r, selfEmployeeId),
      ),
  )

/**
 * Visible per-week load of an invitation, one row per employee and week.
 * Only the viewer's own invited allocations (`is_own`, set by the server)
 * stack on the self-reported load, and only for weeks where the server has no
 * known load for the viewer. The stack is the self-reported load plus the known
 * load the server reports for that week (`self_report_base_percent`, what the
 * write gate counts) plus the invited share. Other people's rows are neither
 * merged nor treated as the viewer's base, redacted rows never count, and
 * without the viewer's id no row of a named person does. A stacked week is
 * checked against the cap the server applies: the viewer's own row cap when it
 * is known, else the organization's regular cap (100% with elastic load). An
 * unknown organization cap (`null`) locks the week.
 */
export function invitationWeeks(
  items: ReadonlyArray<InvitedItem>,
  projection: ReadonlyArray<WeekRow>,
  selfPercent: number | null,
  selfEmployeeId?: string | null,
  allowElastic = true,
  defaultRegularCap: number | null = 70,
): WeekRow[] {
  const key = (employee: string | null | undefined, week: string) =>
    `${employee ?? ""}|${week}`
  const rows = new Map<string, WeekRow>(
    projection
      .filter((r) => !r.is_redacted)
      .map((r) => [key(r.employee_id, r.week_start), r]),
  )
  if (selfPercent != null) {
    const known = new Set(
      projection
        .filter(
          (r) => r.before_percent != null && isOwnWeekRow(r, selfEmployeeId),
        )
        .map((r) => r.week_start),
    )
    for (const [week, pct] of ownInvitedByWeek(items)) {
      if (known.has(week)) continue
      const own = projection.find(
        (r) => r.week_start === week && isOwnWeekRow(r, selfEmployeeId),
      )
      const cap = allowElastic
        ? (own?.elastic_cap ?? 100)
        : (own?.regular_cap ?? defaultRegularCap)
      const base = selfPercent + (own?.self_report_base_percent ?? 0)
      rows.set(key(selfEmployeeId, week), {
        employee_id: selfEmployeeId,
        week_start: week,
        before_percent: base,
        after_percent: base + pct,
        exceeds_hard_cap: cap == null || base + pct > cap,
      })
    }
  }
  return [...rows.values()].sort(
    (a, b) =>
      a.week_start.localeCompare(b.week_start) ||
      (a.employee_id ?? "").localeCompare(b.employee_id ?? ""),
  )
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

/** Message key of a hard lock; a hard cap below 100% is not the >100% no-go zone. */
export const lockMessageKey = (
  lock: NonNullable<HardLock>,
  afterPercents: ReadonlyArray<number | null | undefined>,
) =>
  lock === "goalOwnerMissing"
    ? "reviews.gate.lockGoalOwner"
    : afterPercents.some((n) => (n ?? 0) > 100)
      ? "reviews.gate.lockOverCap"
      : "reviews.gate.lockHardCap"

/** Per-request confirmation state; switching the reviewed object resets it. */
export type GateState = {
  key: string
  /** What the confirmation was given for; a change clears only `confirmed`. */
  confirmKey: string
  confirmed: boolean
  rejecting: boolean
  reason: string
}
export const freshGate = (key: string, confirmKey = key): GateState => ({
  key,
  confirmKey,
  confirmed: false,
  rejecting: false,
  reason: "",
})
export const gateFor = (
  state: GateState,
  key: string,
  confirmKey = key,
): GateState =>
  state.key !== key
    ? freshGate(key, confirmKey)
    : state.confirmKey === confirmKey
      ? state
      : { ...state, confirmed: false, confirmKey }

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
