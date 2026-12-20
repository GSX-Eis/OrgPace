export const DAY_MS = 86_400_000
export const WEEK_MS = 7 * DAY_MS

const MIN_ISO_YEAR = 1
const MAX_ISO_YEAR = 9999

/** Inclusive date bounds whose snapped Monday and exclusive +8-week end stay within 4-digit ISO years. */
export const MIN_WINDOW_DATE = "0001-01-01"
export const MAX_WINDOW_DATE = "9999-11-07"

export type DateRange = {
  start_date: string
  end_date: string
}

function formatIsoDateUtc(ms: number): string | null {
  if (!Number.isFinite(ms)) return null
  const date = new Date(ms)
  const year = date.getUTCFullYear()
  // Guard against NaN from out-of-range Date timestamps before calling toISOString().
  if (!(year >= MIN_ISO_YEAR && year <= MAX_ISO_YEAR)) return null
  return date.toISOString().slice(0, 10)
}

/** Parse a strict YYYY-MM-DD calendar date (years 0001-9999) into UTC midnight, rejecting rollovers like 2026-02-30. */
export function parseIsoDateUtc(value: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value)
  if (!match) return null
  const year = Number(match[1])
  if (year < MIN_ISO_YEAR || year > MAX_ISO_YEAR) return null
  const month = Number(match[2]) - 1
  const day = Number(match[3])
  const date = new Date(0)
  // Avoid Date.UTC's 0..99 -> 1900..1999 remapping so years 0001-0099 parse accurately.
  date.setUTCFullYear(year, month, day)
  if (
    date.getUTCFullYear() !== year ||
    date.getUTCMonth() !== month ||
    date.getUTCDate() !== day
  ) {
    return null
  }
  return date
}

export function mondayUtcMs(date: Date): number {
  const day = date.getUTCDay()
  const diffToMonday = day === 0 ? -6 : 1 - day
  return date.getTime() + diffToMonday * DAY_MS
}

export function addDaysIso(isoDate: string, days: number): string | null {
  const parsed = parseIsoDateUtc(isoDate)
  if (!parsed) return null
  return formatIsoDateUtc(parsed.getTime() + days * DAY_MS)
}

export function addWeeks(start: string, weeks: number): string {
  return addDaysIso(start, weeks * 7) ?? start
}

/** Normalize any valid calendar date to the Monday of its week; null when invalid or outside years 0001-9999. */
export function toMondayIso(value: string): string | null {
  const parsed = parseIsoDateUtc(value)
  return parsed ? formatIsoDateUtc(mondayUtcMs(parsed)) : null
}

/** Normalize a date to a Monday whose `weeks`-long exclusive end also fits in 4-digit ISO years. */
export function toWindowMondayIso(value: string, weeks = 8): string | null {
  if (!Number.isInteger(weeks) || weeks <= 0) return null
  const monday = toMondayIso(value)
  if (!monday) return null
  return addDaysIso(monday, weeks * 7) ? monday : null
}

/** True when `week` falls inside the `weeks`-long window beginning at `start`. */
export function isWeekInWindow(
  start: string,
  week: string,
  weeks = 8,
): boolean {
  if (!Number.isInteger(weeks) || weeks <= 0) return false
  const startDate = parseIsoDateUtc(start)
  const weekDate = parseIsoDateUtc(week)
  if (!startDate || !weekDate) return false
  const endMs = startDate.getTime() + weeks * WEEK_MS
  if (!formatIsoDateUtc(endMs)) return false
  const weekMs = weekDate.getTime()
  return weekMs >= startDate.getTime() && weekMs < endMs
}

export function weekRange(start: string): DateRange {
  return {
    start_date: start,
    end_date: addDaysIso(start, 6) ?? start,
  }
}

export function overlaps(a: DateRange, b: DateRange): boolean {
  return a.start_date <= b.end_date && b.start_date <= a.end_date
}

export function countWeeks(startDate: string, endDate: string): number | null {
  const start = parseIsoDateUtc(startDate)
  const end = parseIsoDateUtc(endDate)
  if (!start || !end || start.getTime() > end.getTime()) return null
  return Math.round((mondayUtcMs(end) - mondayUtcMs(start)) / WEEK_MS) + 1
}

export function currentMondayIso(now = new Date()): string {
  const day = now.getDay()
  const diff = day === 0 ? -6 : 1 - day
  const monday = new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate() + diff,
  )
  const y = monday.getFullYear()
  const m = String(monday.getMonth() + 1).padStart(2, "0")
  const d = String(monday.getDate()).padStart(2, "0")
  return `${y}-${m}-${d}`
}

export function isMondayIso(iso: string): boolean {
  const parsed = parseIsoDateUtc(iso)
  return parsed !== null && parsed.getUTCDay() === 1
}

export function weekdaysIso(mondayIso: string): string[] {
  if (!parseIsoDateUtc(mondayIso)) return []
  const days: string[] = []
  for (let index = 0; index < 5; index += 1) {
    const day = addDaysIso(mondayIso, index)
    if (!day) return []
    days.push(day)
  }
  return days
}

export function areConsecutiveWeeks(sortedWeeks: string[]): boolean {
  for (let i = 1; i < sortedWeeks.length; i += 1) {
    const prev = parseIsoDateUtc(sortedWeeks[i - 1])
    const curr = parseIsoDateUtc(sortedWeeks[i])
    if (!prev || !curr || curr.getTime() - prev.getTime() !== WEEK_MS) {
      return false
    }
  }
  return true
}
