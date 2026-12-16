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
  ownInvitationAllocations,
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

test("NERE-2790: invitation weeks add overlapping allocations per week on the right base", () => {
  const item = {
    allocation_percent: 30,
    window_start: "2026-12-21",
    window_end: "2026-12-25",
  }
  const items = [item, { ...item, allocation_percent: 20 }]
  // Two same-week allocations stack (30 + 20) on the self-reported 60.
  deepEqual(
    invitationWeeks(items, [], 60).map((w) => w.after_percent),
    [110],
  )
  // A week with a known server load ignores the self-report and stays visible per week.
  const known = [
    { week_start: "2026-12-14", before_percent: 20, after_percent: 60 },
    { week_start: "2026-12-21", before_percent: 30, after_percent: 70 },
  ]
  deepEqual(
    invitationWeeks(items, known, 75).map((w) => [
      w.week_start,
      w.after_percent,
    ]),
    [
      ["2026-12-14", 60],
      ["2026-12-21", 70],
    ],
  )
  // Redacted rows are never listed; a window spanning weeks covers each Monday.
  equal(
    invitationWeeks([], [{ week_start: "2026-12-21", is_redacted: true }], null)
      .length,
    0,
  )
  deepEqual(weeksBetween("2026-12-23", "2027-01-05"), [
    "2026-12-21",
    "2026-12-28",
    "2027-01-04",
  ])
})

test("NERE-2790: invitation weeks keep one row per employee and week", () => {
  const item = {
    allocation_percent: 40,
    window_start: "2026-12-21",
    window_end: "2026-12-25",
  }
  const other = {
    employee_id: "e-b",
    week_start: "2026-12-21",
    before_percent: 20,
    after_percent: 60,
  }
  // Another employee's known load is not the viewer's base: the self-reported 75 still adds up to 115.
  const rows = invitationWeeks([item], [other], 75, "e-a")
  deepEqual(
    rows.map((r) => [r.employee_id, r.after_percent]),
    [
      ["e-a", 115],
      ["e-b", 60],
    ],
  )
  equal(approveHardLock(rows), "overCap")
  // The viewer's own known base wins over the self-report.
  const own = { ...other, employee_id: "e-a", after_percent: 70 }
  deepEqual(
    invitationWeeks([item], [own], 75, "e-a").map((r) => r.after_percent),
    [70],
  )
  // Two employees in the same week both stay, and either one can lock approval.
  const pair = [
    { ...other, before_percent: 30, after_percent: 105 },
    { ...other, employee_id: "e-c" },
  ]
  deepEqual(
    invitationWeeks([], pair, null).map((r) => r.after_percent),
    [105, 60],
  )
  equal(approveHardLock(invitationWeeks([], pair, null)), "overCap")
})

test("NERE-2790: own invitation allocations come from structured commitment owners", () => {
  const cm = (person_id: string, allocation_percent: number, extra = {}) => ({
    op: "upsert_commitment",
    commitment: {
      person_id,
      allocation_percent,
      start_date: "2026-12-21",
      end_date: "2026-12-25",
      ...extra,
    },
  })
  const items = [
    { allocation_percent: 20 },
    { allocation_percent: 40 },
    { allocation_percent: 5, person_redacted: true },
  ]
  const pct = (r: { allocation_percent?: number | null }[]) =>
    r.map((a) => a.allocation_percent)
  deepEqual(
    pct(
      ownInvitationAllocations(
        [cm("me", 20), cm("e-b", 40), cm("me", 30)],
        items,
        "me",
      ),
    ),
    [20, 30],
  )
  // Split/merge commitments count too; redacted ones and a missing viewer id never match.
  const split = {
    op: "split_work",
    new_commitments: [
      cm("me", 10).commitment,
      { person_id: "me", person_redacted: true, allocation_percent: 90 },
    ],
  }
  deepEqual(pct(ownInvitationAllocations([split], items, "me")), [10])
  deepEqual(ownInvitationAllocations([cm("e-b", 40)], items, "me"), [])
  deepEqual(ownInvitationAllocations([cm("e-b", 40)], items, null), [])
  // No commitments: items minus redacted ones, or the server's own added load for multi-role viewers.
  deepEqual(pct(ownInvitationAllocations([], items, "me")), [20, 40])
  const shift = [{ op: "shift_work_window" }]
  deepEqual(pct(ownInvitationAllocations(shift, items, "me")), [20, 40])
  deepEqual(
    pct(
      ownInvitationAllocations(shift, items, "me", {
        isMultiRoleViewer: true,
        addedDaysPerWeek: 1,
      }),
    ),
    [20],
  )
  deepEqual(
    ownInvitationAllocations(shift, items, "me", {
      isMultiRoleViewer: true,
      addedDaysPerWeek: null,
    }),
    [],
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
