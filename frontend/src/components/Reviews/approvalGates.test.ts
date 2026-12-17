import { deepEqual, equal } from "node:assert/strict"
import { test } from "node:test"
import { AxiosError, type AxiosResponse } from "axios"
import {
  approveHardLock,
  canConfirmApprove,
  classifyReviewError,
  freshGate,
  gateFor,
  invitationWeeks,
  isBlankReason,
  needsDefaultCap,
  signableGoalIds,
  weeksBetween,
  workloadImpact,
} from "./approvalGates"

const err = (status: number, headers = {}, data = {}) =>
  new AxiosError("x", "E", undefined, undefined, {
    status,
    headers,
    data,
  } as AxiosResponse)

test("NERE-2781: blank rejection reasons are rejected, real text is not", () => {
  for (const [value, blank] of [
    ["", true],
    ["   \n\t ", true],
    [null, true],
    [undefined, true],
    [" 当周已排满 ", false],
  ] as const)
    equal(isBlankReason(value), blank)
})

test("NERE-2781: >100% or missing goal_owner hard-locks approval even when confirmed", () => {
  for (const [impacts, displaced, lock] of [
    [[{ after_percent: 101 }], [], "overCap"],
    [[{ after_percent: 85, exceeds_hard_cap: true }], [], "overCap"],
    [
      [{ after_percent: 100 }],
      [{ goal_owner_approval_missing: true }],
      "goalOwnerMissing",
    ],
    [[{ after_percent: 100 }], [{ goal_owner_approval_missing: false }], null],
  ] as const) {
    equal(approveHardLock(impacts, displaced), lock)
    equal(canConfirmApprove(true, lock), lock === null)
  }
  equal(canConfirmApprove(false, null), false)
})

test("NERE-2781: self-approval 403 is split from plain 403 and 404", () => {
  const self = { "x-error-code": "self_approval_forbidden" }
  equal(classifyReviewError(err(403, self)), "self")
  equal(classifyReviewError(err(403, {}, { detail: "forbidden" })), "forbidden")
  equal(classifyReviewError(err(404, self)), "notFound")
  equal(classifyReviewError(err(500)), "other")
  equal(classifyReviewError(new Error("net")), "other")
})

test("NERE-2781: the viewer's own pending owner sign is not a hard lock, outside projects stay locked", () => {
  const missing = (goal_id: string) => [
    { goal_id, goal_owner_approval_missing: true },
  ]
  equal(approveHardLock([], missing("g1"), "g1"), null)
  equal(approveHardLock([], missing("g2"), "g1"), "goalOwnerMissing")
  equal(approveHardLock([], missing("g1"), null), "goalOwnerMissing")
  equal(
    approveHardLock([{ after_percent: 101 }], missing("g1"), "g1"),
    "overCap",
  )
})

test("NERE-2781: switching the reviewed object resets confirmation and draft", () => {
  const ticked = { ...freshGate("a"), confirmed: true, reason: "x" }
  equal(gateFor(ticked, "a"), ticked)
  equal(gateFor(ticked, "b").confirmed, false)
  equal(gateFor(ticked, "b").reason, "")
})

test("NERE-2803: a changed confirm key clears only the confirmation, not the reject draft", () => {
  const open = {
    ...freshGate("a", "v1"),
    confirmed: true,
    rejecting: true,
    reason: "x",
  }
  equal(gateFor(open, "a", "v1"), open)
  const next = gateFor(open, "a", "v2")
  equal(next.confirmed, false)
  equal(next.rejecting, true)
  equal(next.reason, "x")
  equal(next.confirmKey, "v2")
})

test("NERE-2781: workload impact takes the worst week inside the request range", () => {
  const weeks = [
    { week_start: "2026-12-14", other_percent: 20, platform_percent: 10 },
    { week_start: "2026-12-21", other_percent: 40, platform_percent: 30 },
    { week_start: "2026-12-28", other_percent: 90, platform_percent: 5 },
  ]
  const request = {
    requested_percent: 55,
    start_week: "2026-12-14",
    end_week: "2026-12-21",
  }
  deepEqual(workloadImpact(weeks, request), {
    before_percent: 70,
    after_percent: 85,
  })
  equal(workloadImpact([], request), undefined)
})

test("NERE-2781: legacy approval uses the current week and preserves unknown load", () => {
  const weeks = [
    { week_start: "2026-12-14", other_percent: 20, platform_percent: 5 },
    { week_start: "2026-12-21", other_percent: 20, platform_percent: 60 },
  ]
  const request = { requested_percent: 70, start_week: null, end_week: null }
  const impact = workloadImpact(weeks, request)
  deepEqual(impact, { before_percent: 25, after_percent: 75 })
  equal(approveHardLock(impact ? [impact] : []), null)
  deepEqual(
    workloadImpact([{ ...weeks[0], other_percent: null }], {
      ...request,
      start_week: "2026-12-14",
      end_week: "2026-12-14",
    }),
    { before_percent: null, after_percent: 75 },
  )
  equal(
    workloadImpact(weeks, { ...request, start_week: "2027-01-04" }),
    undefined,
  )
})

test("NERE-2790: group goals are signable together, outside goals and over-cap stay locked", () => {
  const patch = {
    goal_id: "g1",
    group_members: [{ goal_id: "g1" }, { goal_id: "g2" }],
    my_pending_roles: ["goal_owner"],
  }
  const missing = (...ids: string[]) =>
    ids.map((goal_id) => ({ goal_id, goal_owner_approval_missing: true }))
  equal(
    approveHardLock(
      [{ after_percent: 60 }],
      missing("g1", "g2"),
      signableGoalIds(patch),
    ),
    null,
  )
  equal(
    approveHardLock([], missing("g1", "g2", "g3"), signableGoalIds(patch)),
    "goalOwnerMissing",
  )
  equal(
    approveHardLock(
      [{ after_percent: 101 }],
      missing("g1"),
      signableGoalIds(patch),
    ),
    "overCap",
  )
  deepEqual(
    signableGoalIds({ ...patch, my_pending_roles: ["self_consent"] }),
    [],
  )
})

test("NERE-2796: only server-flagged own items stack on the self-reported load", () => {
  const it = (pct: number, own: boolean, start = "2026-12-21", extra = {}) => ({
    allocation_percent: pct,
    window_start: start,
    window_end: start,
    is_own: own,
    ...extra,
  })
  const after = (rows: { after_percent?: number | null }[]) =>
    rows.map((r) => r.after_percent)
  // Exact 41% is kept (no day rounding); the colleague's 40% is never charged: 60 + 41.
  deepEqual(
    after(invitationWeeks([it(41, true), it(40, false)], [], 60, "me")),
    [101],
  )
  // Own rows add up per week; a colleague with the same name is only told apart by is_own.
  deepEqual(
    after(invitationWeeks([it(30, true), it(20, true), it(40, false)], [], 60)),
    [110],
  )
  // Redacted own rows and rows without a window are skipped; with no own row nothing is added.
  deepEqual(
    invitationWeeks(
      [it(9, true, "2026-12-21", { person_redacted: true })],
      [],
      60,
    ),
    [],
  )
  deepEqual(invitationWeeks([it(40, false)], [], 75), [])
  deepEqual(
    invitationWeeks([{ allocation_percent: 9, is_own: true }], [], 75),
    [],
  )
  // A known week keeps the server's own row; an unknown week gets the self-reported base.
  const known = [
    {
      employee_id: "me",
      week_start: "2026-12-21",
      before_percent: 20,
      after_percent: 80,
    },
  ]
  deepEqual(
    invitationWeeks(
      [it(60, true), it(10, true, "2026-12-28")],
      known,
      45,
      "me",
    ).map((r) => [r.week_start, r.before_percent, r.after_percent]),
    [
      ["2026-12-21", 20, 80],
      ["2026-12-28", 45, 55],
    ],
  )
  // Another employee's known load is not the viewer's base, and same-week rows stay apart.
  const other = {
    employee_id: "e-b",
    week_start: "2026-12-21",
    before_percent: 20,
    after_percent: 60,
  }
  const rows = invitationWeeks([it(40, true)], [other], 75, "me")
  deepEqual(
    rows.map((r) => [r.employee_id, r.after_percent]),
    [
      ["e-b", 60],
      ["me", 115],
    ],
  )
  equal(approveHardLock(rows), "overCap")
  deepEqual(weeksBetween("2026-12-23", "2027-01-05"), [
    "2026-12-21",
    "2026-12-28",
    "2027-01-04",
  ])
})

test("NERE-2796: weeks past the first 53 still add up and lock like the server", () => {
  const long = {
    is_own: true,
    allocation_percent: 25,
    window_start: "2026-12-21",
    window_end: "2027-12-28",
  }
  const tail = { ...long, window_start: "2027-12-27" }
  const rows = invitationWeeks([long, tail], [], 60, "me")
  equal(rows.find((r) => r.week_start === "2027-12-27")?.after_percent, 110)
  equal(approveHardLock(rows), "overCap")
  equal(weeksBetween("2026-12-21", "2027-12-28").length, 54)
})

test("NERE-2820: self-reported load uses the owner's cap in either projection order", () => {
  const week_start = "2026-12-21"
  const own = { is_own: true, allocation_percent: 40, window_start: week_start }
  const peer = {
    week_start,
    is_redacted: true,
    regular_cap: 70,
    elastic_cap: 100,
  }
  const self = {
    week_start,
    employee_id: "me",
    regular_cap: 60,
    elastic_cap: 60,
    before_percent: null,
    after_percent: null,
  }
  for (const rows of [
    [peer, self],
    [self, peer],
  ])
    equal(
      approveHardLock(invitationWeeks([own], rows, 25, "me", false)),
      "overCap",
    )
  // A named viewer never borrows the cap or the load of a row without an owner id.
  const anon = { week_start, regular_cap: 70, before_percent: 10 }
  equal(
    approveHardLock(invitationWeeks([own], [anon, self], 25, "me", false)),
    "overCap",
  )
  equal(
    approveHardLock(invitationWeeks([own], [anon], 30, "me", false, 60)),
    "overCap",
  )
})

test("NERE-2820: with no own row the organization cap decides and an unknown cap locks", () => {
  const own = {
    is_own: true,
    allocation_percent: 40,
    window_start: "2026-12-21",
  }
  const lock = (self: number, cap: number | null, elastic = false) =>
    approveHardLock(invitationWeeks([own], [], self, "me", elastic, cap))
  equal(lock(25, 60), "overCap")
  equal(lock(20, 60), null)
  equal(lock(25, 70), null)
  equal(lock(1, null), "overCap")
  equal(lock(45, null, true), null)
  equal(lock(65, null, true), "overCap")
  // The owner's own row wins over the default, with and without elastic load.
  const row = {
    week_start: "2026-12-21",
    employee_id: "me",
    before_percent: null,
    regular_cap: 60,
    elastic_cap: 80,
  }
  const own60 = (self: number, elastic: boolean) =>
    approveHardLock(invitationWeeks([own], [row], self, "me", elastic, 70))
  equal(own60(30, false), "overCap")
  equal(own60(45, true), "overCap")
  equal(own60(35, true), null)
})

test("NERE-2824: the effective week cap of an unconfirmed week decides the invitation gate", () => {
  const own = {
    is_own: true,
    allocation_percent: 40,
    window_start: "2026-12-21",
  }
  // The server reports the viewer's week with an unknown load and the 60% cap.
  const week = {
    week_start: "2026-12-21",
    employee_id: "me",
    before_percent: null,
    after_percent: null,
    regular_cap: 60,
    elastic_cap: 60,
  }
  for (const elastic of [false, true]) {
    const lock = (self: number, rows: (typeof week)[]) =>
      approveHardLock(invitationWeeks([own], rows, self, "me", elastic, 70))
    // 25% + 40% = 65% passes the 70% default but not this week's 60%.
    equal(lock(25, [week]), "overCap")
    equal(canConfirmApprove(true, lock(25, [week])), false)
    equal(lock(20, [week]), null)
    // Without any availability record the organization default decides.
    equal(lock(25, []), null)
    equal(lock(35, []), elastic ? null : "overCap")
  }
})

test("NERE-2824: the known load of an unconfirmed week stacks like the write gate", () => {
  const own = {
    is_own: true,
    allocation_percent: 40,
    window_start: "2026-12-21",
  }
  const week = {
    week_start: "2026-12-21",
    employee_id: "me",
    before_percent: null,
    after_percent: null,
    regular_cap: 60,
    elastic_cap: 60,
    self_report_base_percent: 10,
  }
  const lock = (self: number) =>
    approveHardLock(invitationWeeks([own], [week], self, "me", false, 70))
  equal(lock(10), null)
  equal(lock(11), "overCap")
  // An own week row means no organization cap is needed; no row means it is.
  equal(needsDefaultCap([own], [week], "me"), false)
  equal(needsDefaultCap([own], [], "me"), true)
  equal(needsDefaultCap([own], [{ ...week, employee_id: "e-b" }], "me"), true)
  equal(needsDefaultCap([{ ...own, is_own: false }], [], "me"), false)
})

test("NERE-2824: a pure shift adds no self-reported stack, an upsert does", () => {
  const item = {
    is_own: true,
    allocation_percent: 40,
    window_start: "2026-12-22",
    previous_window_start: "2026-12-21",
  }
  const week = {
    week_start: "2026-12-21",
    employee_id: "me",
    before_percent: null,
    after_percent: null,
    regular_cap: 60,
    elastic_cap: 60,
    self_report_base_percent: 40,
  }
  const lock = (it: object) =>
    approveHardLock(invitationWeeks([it], [week], 0, "me", false, 70))
  equal(lock(item), null)
  equal(lock({ ...item, is_shift: true }), null)
  equal(lock({ ...item, is_shift: false }), "overCap")
  equal(needsDefaultCap([item], [], "me"), false)
})
