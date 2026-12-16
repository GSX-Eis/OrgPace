import { isAxiosError } from "axios"

export type ReviewErrorKind = "self" | "forbidden" | "notFound" | "other"
export type HardLock = "overCap" | "goalOwnerMissing" | null

/** Empty or whitespace-only reasons (including `\n` and `\t`) are blank. */
export const isBlankReason = (reason?: string | null): boolean =>
  !reason?.trim()

/** Hard locks that stay in force even after the explicit confirmation is ticked. */
export function approveHardLock(
  impacts: ReadonlyArray<{
    after_percent?: number | null
    exceeds_hard_cap?: boolean
  }> = [],
  displaced: ReadonlyArray<{ goal_owner_approval_missing?: boolean }> = [],
): HardLock {
  if (impacts.some((i) => i.exceeds_hard_cap || (i.after_percent ?? 0) > 100))
    return "overCap"
  if (displaced.some((d) => d.goal_owner_approval_missing))
    return "goalOwnerMissing"
  return null
}

export const canConfirmApprove = (confirmed: boolean, lock: HardLock) =>
  confirmed && lock === null

/** Splits self-approval 403 from plain 403 and 404 (header or detail text). */
export function classifyReviewError(error: unknown): ReviewErrorKind {
  if (!isAxiosError(error)) return "other"
  const status = error.response?.status
  if (status === 404) return "notFound"
  if (status !== 403) return "other"
  const headers = error.response?.headers as Record<string, unknown> | undefined
  const detail = (error.response?.data as { detail?: unknown } | undefined)
    ?.detail
  return headers?.["x-error-code"] === "self_approval_forbidden" ||
    (typeof detail === "string" && detail.includes("不能审批本人"))
    ? "self"
    : "forbidden"
}
