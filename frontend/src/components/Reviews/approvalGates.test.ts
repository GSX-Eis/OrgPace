import { equal } from "node:assert/strict"
import { test } from "node:test"
import { AxiosError, type AxiosResponse } from "axios"
import {
  approveHardLock,
  canConfirmApprove,
  classifyReviewError,
  isBlankReason,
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
  equal(
    classifyReviewError(
      err(403, { "x-error-code": "self_approval_forbidden" }),
    ),
    "self",
  )
  equal(
    classifyReviewError(
      err(403, {}, { detail: "不能审批本人的请求，请由汇报线上级处理" }),
    ),
    "self",
  )
  equal(
    classifyReviewError(err(403, {}, { detail: "你不是当前审批人" })),
    "forbidden",
  )
  equal(classifyReviewError(err(404)), "notFound")
  equal(classifyReviewError(err(500)), "other")
  equal(classifyReviewError(new Error("net")), "other")
})
