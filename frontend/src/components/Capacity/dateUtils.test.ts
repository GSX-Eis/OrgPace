import { deepEqual, equal } from "node:assert/strict"
import { test } from "node:test"
import {
  addDaysIso,
  addWeeks,
  areConsecutiveWeeks,
  countWeeks,
  currentMondayIso,
  isMondayIso,
  isWeekInWindow,
  MAX_WINDOW_DATE,
  MIN_WINDOW_DATE,
  overlaps,
  parseIsoDateUtc,
  toMondayIso,
  toWindowMondayIso,
  weekdaysIso,
  weekRange,
} from "./dateUtils"

test("parseIsoDateUtc validates strict calendar dates", () => {
  equal(parseIsoDateUtc("2024-02-29")?.toISOString().slice(0, 10), "2024-02-29")
  equal(parseIsoDateUtc("2026-02-29"), null)
  equal(parseIsoDateUtc("2026-02-31"), null)
  equal(parseIsoDateUtc("2026-13-01"), null)
  equal(parseIsoDateUtc("not-a-date"), null)
})

test("addDaysIso, addWeeks, weekRange, and overlaps handle week math", () => {
  equal(addDaysIso("2027-01-04", 6), "2027-01-10")
  equal(addDaysIso("bad", 6), null)
  equal(addWeeks("2027-01-04", 2), "2027-01-18")
  equal(addWeeks("2027-01-18", -1), "2027-01-11")
  deepEqual(weekRange("2027-01-04"), {
    start_date: "2027-01-04",
    end_date: "2027-01-10",
  })
  equal(
    overlaps(
      { start_date: "2027-01-04", end_date: "2027-01-10" },
      { start_date: "2027-01-10", end_date: "2027-01-17" },
    ),
    true,
  )
  equal(
    overlaps(
      { start_date: "2027-01-04", end_date: "2027-01-10" },
      { start_date: "2027-01-11", end_date: "2027-01-17" },
    ),
    false,
  )
})

test("currentMondayIso, isMondayIso, weekdaysIso, and areConsecutiveWeeks", () => {
  // Sunday rolls back 6 days to Monday; Wednesday rolls back 2 days.
  equal(currentMondayIso(new Date(2027, 0, 10, 12)), "2027-01-04")
  equal(currentMondayIso(new Date(2027, 0, 6, 12)), "2027-01-04")
  equal(isMondayIso("2027-01-04"), true)
  equal(isMondayIso("2027-01-05"), false)
  equal(isMondayIso("2026-02-30"), false)
  deepEqual(weekdaysIso("2027-01-04"), [
    "2027-01-04",
    "2027-01-05",
    "2027-01-06",
    "2027-01-07",
    "2027-01-08",
  ])
  deepEqual(weekdaysIso("invalid"), [])
  equal(areConsecutiveWeeks(["2027-01-04", "2027-01-11", "2027-01-18"]), true)
  equal(areConsecutiveWeeks(["2027-01-04", "2027-01-18"]), false)
  equal(countWeeks("2027-01-04", "2027-02-26"), 8)
})

test("NERE-2883 C10 toMondayIso snaps to Monday and rejects invalid dates; window bounds are half-open", () => {
  equal(toMondayIso("2027-01-13"), "2027-01-11") // Wednesday
  equal(toMondayIso("2027-01-18"), "2027-01-18") // Monday stays
  equal(toMondayIso("2027-01-17"), "2027-01-11") // Sunday belongs to the week before
  equal(toMondayIso("2026-02-30"), null)
  equal(toMondayIso("not-a-date"), null)
  equal(isWeekInWindow("2027-01-11", "2027-01-11"), true)
  equal(isWeekInWindow("2027-01-11", "2027-03-01"), true) // 8th column
  equal(isWeekInWindow("2027-01-11", "2027-03-08"), false) // 9th week
  equal(isWeekInWindow("2027-01-11", "2027-01-04"), false)
})

test("NERE-2910 CB1 4-digit year window bounds and timestamp comparison", () => {
  equal(MIN_WINDOW_DATE, "0001-01-01")
  equal(MAX_WINDOW_DATE, "9999-11-07")
  // F1: last valid 8-week window start
  equal(toWindowMondayIso("9999-11-05", 8), "9999-11-01")
  equal(toWindowMondayIso("9999-11-07", 8), "9999-11-01")
  equal(addWeeks("9999-11-01", 8), "9999-12-27")
  equal(isWeekInWindow("9999-11-01", "9999-11-01", 8), true)
  equal(isWeekInWindow("9999-11-01", "9999-12-26", 8), true)
  equal(isWeekInWindow("9999-11-01", "9999-12-27", 8), false)
  // F2: 8-week endpoint overflows year 9999
  equal(addDaysIso("9999-11-08", 56), null)
  equal(toWindowMondayIso("9999-11-08", 8), null)
  equal(toWindowMondayIso("9999-12-31", 8), null)
  equal(isWeekInWindow("9999-11-08", "9999-11-08", 8), false)
  equal(isWeekInWindow("9999-12-27", "9999-12-27", 8), false)
  // F4: lower bound rejects year < 1 without negative truncated strings
  equal(parseIsoDateUtc("0001-01-01")?.toISOString().slice(0, 10), "0001-01-01")
  equal(parseIsoDateUtc("0000-01-01"), null)
  equal(addDaysIso("0001-01-01", -7), null)
  equal(toMondayIso("0001-01-01"), "0001-01-01")
  equal(toWindowMondayIso("0001-01-01", 8), "0001-01-01")
  equal(isWeekInWindow("0001-01-01", "0001-01-01", 8), true)
  equal(addDaysIso("0001-01-01", 56), "0001-02-26")
})

test("adjustment weekdays stay within the ISO year range", () => {
  equal(
    weekdaysIso("9999-12-27").join(","),
    ["9999-12-27", "9999-12-28", "9999-12-29", "9999-12-30", "9999-12-31"].join(
      ",",
    ),
  )
  equal(weekdaysIso("9999-12-31").length, 0)
})

test("date helpers reject spans outside the calendar range", () => {
  const start = "2027-01-11"
  equal(addDaysIso(start, 100_000_001), null)
  equal(toWindowMondayIso(start, 15_000_000), null)
  equal(isWeekInWindow(start, start, 15_000_000), false)
})
