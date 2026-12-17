import { equal } from "node:assert/strict"
import { test } from "node:test"
import {
  onlineManager,
  QueryClient,
  QueryObserver,
} from "@tanstack/react-query"
import {
  hasRollbackSnapshot,
  isImpactReady,
  isPolicyWriteBlocked,
  isRollbackEligible,
  ROLLBACK_WINDOW_MS,
  ROLLBACKABLE_POLICY_ACTIONS,
  requiresPolicyGate,
} from "./EnterprisePolicyWriteGate"

test("blocks policy submit until dirty, impact-ready, and explicitly confirmed", () => {
  for (const [dirty, confirmed, disabled, impactReady, expected] of [
    [false, false, false, true, true],
    [false, true, false, true, true],
    [true, false, false, true, true],
    [true, true, false, false, true],
    [true, true, false, true, false],
    [true, true, true, true, true],
  ] as const) {
    equal(
      isPolicyWriteBlocked(dirty, confirmed, disabled, impactReady),
      expected,
    )
  }
})

test("enforces 24h window, before snapshot, allowlist, and single-use rollback", () => {
  const now = Date.parse("2026-12-15T12:00:00Z")
  const recent = new Date(now - 60_000).toISOString()
  const expired = new Date(now - ROLLBACK_WINDOW_MS - 1_000).toISOString()
  for (const action of ROLLBACKABLE_POLICY_ACTIONS) {
    equal(
      isRollbackEligible(
        {
          action,
          created_at: recent,
          details: { before: {} },
          rolled_back: false,
        },
        now,
      ),
      true,
    )
  }
  for (const event of [
    {
      action: "collab.settings_updated",
      created_at: expired,
      details: { before: {} },
      rolled_back: false,
    },
    {
      action: "collab.settings_updated",
      created_at: recent,
      details: { before: {} },
      rolled_back: true,
    },
    {
      action: "account.issued",
      created_at: recent,
      details: { before: {} },
      rolled_back: false,
    },
    {
      action: "collab.settings_updated",
      created_at: recent,
      details: {},
      rolled_back: false,
    },
  ]) {
    equal(isRollbackEligible(event, now), false)
  }
})

test("NERE-2781: decision events are rollbackable only with the full restore payload", () => {
  const now = Date.parse("2026-12-15T12:00:00Z")
  const ev = (action: string, details: object, ago = 60_000) => ({
    action,
    created_at: new Date(now - ago).toISOString(),
    details: details as Record<string, unknown>,
    rolled_back: false,
  })
  const profile = {
    published_version_id: "v1",
    restorable_claims: [],
    subject_employee_id: "e1",
  }
  const load = { before_weeks: {}, written_weeks: {}, employee_id: "e1" }
  for (const [event, expected] of [
    [ev("change_request.decided", profile), true],
    [ev("change_request.decided", profile, ROLLBACK_WINDOW_MS + 1), false],
    [
      ev("change_request.decided", { ...profile, published_version_id: null }),
      false,
    ],
    [ev("change_request.decided", { published_version_id: "v1" }), false],
    [ev("capacity.workload_request_approved", load), true],
    [
      ev("capacity.workload_request_approved", load, ROLLBACK_WINDOW_MS + 1),
      false,
    ],
    [
      ev("capacity.workload_request_approved", { before_weeks: { w: null } }),
      false,
    ],
    [ev("capacity.workload_request_approved", { before_percent: 50 }), false],
  ] as const) {
    equal(isRollbackEligible(event, now), expected)
    if (expected) equal(hasRollbackSnapshot(event), true)
  }
})

const impact = {
  active_employees_count: 500,
  department_count: 18,
  department_depth: 4,
  active_projects_count: 40,
}

test("NERE-2742 CB4: cached impact never survives a failed or running refresh", () => {
  for (const [data, isError, isFetching, fetchStatus, expected] of [
    [impact, false, false, "idle", true],
    [impact, true, false, "idle", false], // stale cache + failed refresh
    [impact, false, true, "fetching", false], // refresh in flight
    [impact, false, false, "paused", false], // stale cache + offline refresh
    [undefined, false, false, "idle", false],
    [undefined, true, false, "idle", false],
  ] as const)
    equal(isImpactReady({ data, isError, isFetching, fetchStatus }), expected)
})

test("NERE-2760 CB4: blocks an offline refresh with cached impact", () => {
  const client = new QueryClient()
  const queryKey = ["policy-impact", "test"]
  client.setQueryData(queryKey, impact, { updatedAt: Date.now() - 120_000 })
  onlineManager.setOnline(false)
  const observer = new QueryObserver(client, {
    queryKey,
    staleTime: 60_000,
    queryFn: async () => impact,
  })
  const unsubscribe = observer.subscribe(() => {})
  try {
    const result = observer.getCurrentResult()
    equal(result.fetchStatus, "paused")
    equal(isImpactReady(result), false)
  } finally {
    unsubscribe()
    client.clear()
    onlineManager.setOnline(true)
  }
})

test("NERE-2742 CB5: assistant drafts of the four enterprise rules need the gate", () => {
  const gated = (status: string, ...fns: string[]) =>
    requiresPolicyGate({ status, items: fns.map((f) => ({ function: f })) })
  for (const fn of [
    "update_approval_policy",
    "update_capacity_settings",
    "update_collab_settings",
    "update_update_settings",
  ])
    equal(gated("draft", fn), true)
  equal(gated("applied", "update_update_settings"), false)
  equal(gated("draft", "update_model_setting"), false)
})
