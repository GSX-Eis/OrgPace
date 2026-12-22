import { AxiosError } from "axios"

export const collabKeys = {
  all: (orgId: string) => ["collab", orgId] as const,
  goals: (orgId: string) => ["collab", orgId, "goals"] as const,
  goal: (orgId: string, id: string) => ["collab", orgId, "goal", id] as const,
}

const ERR_ORDER: readonly [string, string][] = [
  ["insufficient_data", "collab.errInsufficientData"],
  ["over_capacity", "collab.errOverCapacity"],
  ["over_regular_cap", "collab.errOverload"],
  ["overload", "collab.errOverload"],
  ["expired", "collab.errExpired"],
  ["patch_invalid", "collab.errInvalid"],
  ["patch_error", "collab.errInvalid"],
  ["patch_apply_failed", "collab.errInvalid"],
]

export const localIsoDate = (daysOffset = 0, now = new Date()): string => {
  const dt = new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate() + daysOffset,
  )
  const pad = (n: number) => String(n).padStart(2, "0")
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}`
}

export function collabErrorMessage(
  err: unknown,
  t: (k: string) => string,
): string | null {
  if (!err) return null
  if (!(err instanceof AxiosError)) return t("common.errors.fallback")
  const d = err.response?.data as { detail?: unknown } | undefined
  const detail = d?.detail
  if (typeof detail === "string") return detail
  if (detail && typeof detail === "object") {
    const obj = detail as {
      codes?: unknown
      message?: unknown
      msg?: unknown
    }
    const codes = Array.isArray(obj.codes) ? obj.codes : []
    for (const [c, key] of ERR_ORDER) if (codes.includes(c)) return t(key)
    if (typeof obj.message === "string" && obj.message) return obj.message
    if (typeof obj.msg === "string" && obj.msg) return obj.msg
  }
  const s = err.response?.status
  return s === 403
    ? t("common.errors.http403")
    : s === 404
      ? t("common.errors.http404")
      : s === 409
        ? t("common.errors.http409")
        : t("common.errors.fallback")
}
