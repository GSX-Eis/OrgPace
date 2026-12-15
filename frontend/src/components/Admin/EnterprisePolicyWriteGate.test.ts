import { equal } from "node:assert/strict"
import { test } from "node:test"
import {
  isPolicyWriteBlocked,
  isRollbackEligible,
  ROLLBACK_WINDOW_MS,
  ROLLBACKABLE_POLICY_ACTIONS,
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
