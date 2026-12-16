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

const DAY = 86_400_000
const mondayMs = (iso: string) => {
  const ms = Date.parse(`${iso}T00:00:00Z`)
  return ms - ((new Date(ms).getUTCDay() + 6) % 7) * DAY
}

/** Mondays of every week touched by `start`..`end` (ISO dates). */
export function weeksBetween(start: string, end: string = start): string[] {
  const out: string[] = []
  for (
    let ms = mondayMs(start);
    ms <= mondayMs(end) && out.length < 53;
    ms += 7 * DAY
  )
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
}

type InvitedAllocation = {
  allocation_percent?: number | null
  window_start?: string | null
  window_end?: string | null
  stage_start?: string | null
  stage_end?: string | null
}

const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v)

/**
 * The viewer's own invited allocations. The authorized `ops` carry the
 * structured owner of every commitment (`person_id`), the same data the server
 * reads for the self-reported load, so a colleague's allocation in a shared
 * proposal is never charged to the viewer. Without commitments (a pure window
 * shift) the inbox items are the viewer's own, unless the viewer also manages
 * or owns the goal; then the server's own `added_days_per_week` is used.
 */
export function ownInvitationAllocations(
  ops: ReadonlyArray<Record<string, unknown>> | null | undefined,
  items: ReadonlyArray<InvitedAllocation & { person_redacted?: boolean }>,
  selfEmployeeId: string | null | undefined,
  options: {
    isMultiRoleViewer?: boolean
    addedDaysPerWeek?: number | null
  } = {},
): InvitedAllocation[] {
  const commitments = (ops ?? [])
    .flatMap((op) =>
      op.op === "upsert_commitment"
        ? [op.commitment]
        : op.op === "split_work" || op.op === "merge_works"
          ? Array.isArray(op.new_commitments)
            ? op.new_commitments
            : []
          : [],
    )
    .filter(isRecord)
  if (commitments.length)
    return commitments
      .filter(
        (c) =>
          c.person_redacted !== true &&
          Boolean(selfEmployeeId) &&
          c.person_id === selfEmployeeId,
      )
      .map((c) => ({
        allocation_percent: Number(c.allocation_percent) || 0,
        window_start: typeof c.start_date === "string" ? c.start_date : null,
        window_end: typeof c.end_date === "string" ? c.end_date : null,
      }))
  const visible = items.filter((it) => !it.person_redacted)
  if (
    !(ops ?? []).some((op) => op.op === "shift_work_window") ||
    !options.isMultiRoleViewer
  )
    return visible
  return options.addedDaysPerWeek == null
    ? []
    : [{ allocation_percent: Math.round(options.addedDaysPerWeek * 20) }]
}

/**
 * Visible per-week load of an invitation, one row per employee and week.
 * Every invited allocation covering the same week adds up, like the server
 * does. The self-reported current load is the viewer's base only for weeks
 * where the server has no known load for the viewer; other people's rows are
 * neither merged nor treated as the viewer's base.
 */
export function invitationWeeks(
  items: ReadonlyArray<InvitedAllocation>,
  projection: ReadonlyArray<WeekRow>,
  selfPercent: number | null,
  selfEmployeeId?: string | null,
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
          (r) =>
            r.before_percent != null &&
            (r.employee_id == null ||
              (Boolean(selfEmployeeId) && r.employee_id === selfEmployeeId)),
        )
        .map((r) => r.week_start),
    )
    const invited = new Map<string, number>()
    let undated = 0
    for (const it of items) {
      const start = it.window_start ?? it.stage_start
      const pct = it.allocation_percent ?? 0
      if (!start) undated += pct
      for (const w of start
        ? weeksBetween(start, it.window_end ?? it.stage_end ?? start)
        : [])
        invited.set(w, (invited.get(w) ?? 0) + pct)
    }
    for (const [week, pct] of invited.size ? invited : [["", 0] as const]) {
      if (known.has(week)) continue
      const k = key(selfEmployeeId, week)
      rows.set(k, {
        employee_id: selfEmployeeId,
        week_start: week,
        before_percent: selfPercent,
        after_percent: Math.max(
          selfPercent + pct + undated,
          rows.get(k)?.after_percent ?? 0,
        ),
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
