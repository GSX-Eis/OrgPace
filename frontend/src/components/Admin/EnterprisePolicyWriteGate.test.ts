import { equal, notEqual } from "node:assert/strict"
import { test } from "node:test"
import {
  impactSignature,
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

const impact = {
  active_employees_count: 500,
  department_count: 18,
  department_depth: 4,
  active_projects_count: 40,
}

test("NERE-2742 CB4: cached impact never survives a failed or running refresh", () => {
  for (const [data, isError, isFetching, expected] of [
    [impact, false, false, true],
    [impact, true, false, false], // stale cache + failed refresh
    [impact, false, true, false], // refresh in flight
    [undefined, false, false, false],
    [undefined, true, false, false],
  ] as const) {
    equal(isImpactReady({ data, isError, isFetching }), expected)
  }
})

test("NERE-2742 CB4: any live impact number change alters the confirmation signature", () => {
  const base = impactSignature(impact)
  equal(impactSignature({ ...impact }), base)
  equal(impactSignature(undefined), "")
  for (const key of Object.keys(impact) as Array<keyof typeof impact>) {
    notEqual(impactSignature({ ...impact, [key]: impact[key] + 1 }), base)
  }
})

test("NERE-2742 CB5: assistant drafts of the four enterprise rules need the gate", () => {
  for (const fn of [
    "update_approval_policy",
    "update_capacity_settings",
    "update_collab_settings",
    "update_update_settings",
  ])
    equal(
      requiresPolicyGate({ status: "draft", items: [{ function: fn }] }),
      true,
    )
  for (const [status, fn] of [
    ["applied", "update_update_settings"],
    ["draft", "update_model_setting"],
  ] as const)
    equal(requiresPolicyGate({ status, items: [{ function: fn }] }), false)
  equal(
    requiresPolicyGate({
      status: "draft",
      items: [
        { function: "grant_role" },
        { function: "update_update_settings" },
      ],
    }),
    true,
  )
})
