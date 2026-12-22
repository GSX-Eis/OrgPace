import { deepEqual, equal } from "node:assert/strict"
import { test } from "node:test"
import type { InboxPublic, InboxTargetType } from "@/client"
import {
  clearDecidedInboxSelection,
  inboxTrack,
  messageText,
  resolveInboxSelection,
  resolveInboxTarget,
} from "./inboxTarget"

const SAMPLE_ID = "00000000-0000-0000-0000-000000000123"
const COLLAB_FALLBACK = {
  to: "/plan/schedule" as const,
  labelKey: "inbox.capacityLinks.viewDetails" as const,
}

test("resolveInboxTarget maps all structured target types deterministically", () => {
  const cases: Array<
    [InboxTargetType, string | null, ReturnType<typeof resolveInboxTarget>]
  > = [
    ["capacity_plans", SAMPLE_ID, COLLAB_FALLBACK],
    ["capacity_incoming", SAMPLE_ID, COLLAB_FALLBACK],
    ["capacity_incoming", null, COLLAB_FALLBACK],
    ["capacity_outgoing", SAMPLE_ID, COLLAB_FALLBACK],
    ["capacity_outgoing", null, COLLAB_FALLBACK],
    ["capacity_borrows", null, COLLAB_FALLBACK],
    [
      "capacity_team",
      null,
      {
        to: "/capacity",
        search: { tab: "team" },
        labelKey: "inbox.capacityLinks.viewDetails",
      },
    ],
    [
      "capacity",
      null,
      {
        to: "/capacity",
        search: {},
        labelKey: "inbox.capacityLinks.viewDetails",
      },
    ],
    ["reviews_borrow", null, COLLAB_FALLBACK],
    [
      "reviews_workload",
      null,
      {
        to: "/reviews",
        search: { type: "workload" },
        labelKey: "inbox.capacityLinks.viewReviews",
      },
    ],
    ["reviews_demand", null, COLLAB_FALLBACK],
    [
      "assistant_admin",
      null,
      {
        to: "/assistant",
        search: { mode: "admin" },
        labelKey: "inbox.capacityLinks.openAdminAssistant",
      },
    ],
    [
      "collab_patch",
      SAMPLE_ID,
      {
        to: "/plan/schedule",
        search: { tab: "approvals", patch: SAMPLE_ID },
        labelKey: "inbox.capacityLinks.viewReviews",
      },
    ],
    [
      "collab_dispatch",
      SAMPLE_ID,
      {
        to: "/plan/schedule",
        search: { audit: SAMPLE_ID },
        labelKey: "inbox.capacityLinks.viewDispatchAudit",
      },
    ],
    [
      "collab_dispatch",
      null,
      {
        to: "/plan/schedule",
        search: {},
        labelKey: "inbox.capacityLinks.viewDispatchAudit",
      },
    ],
  ]

  for (const [target_type, target_id, expected] of cases) {
    deepEqual(
      resolveInboxTarget({ kind: "capacity", target_type, target_id }),
      expected,
    )
  }
})

test("resolveInboxTarget falls back safely when target_type is absent", () => {
  deepEqual(resolveInboxTarget({ kind: "capacity" }), {
    to: "/capacity",
    search: {},
    labelKey: "inbox.capacityLinks.viewDetails",
  })
  deepEqual(resolveInboxTarget({ kind: "admin_todos" }), {
    to: "/assistant",
    search: { mode: "admin" },
    labelKey: "inbox.capacityLinks.openAdminAssistant",
  })
  equal(resolveInboxTarget({ kind: "profile_edited" }), null)
  const GOAL_ID = "00000000-0000-0000-0000-000000000456"
  deepEqual(
    resolveInboxTarget({
      kind: "capacity",
      target_type: "collab_patch_adjust",
      target_id: SAMPLE_ID,
      goal_id: GOAL_ID,
    }),
    {
      to: "/plan/schedule",
      search: { goal: GOAL_ID, tab: "approvals", patch: SAMPLE_ID },
      labelKey: "inbox.capacityLinks.viewReviews",
    },
  )
  deepEqual(
    resolveInboxTarget({
      kind: "capacity",
      target_type: "collab_patch",
      target_id: SAMPLE_ID,
      goal_id: GOAL_ID,
    }),
    {
      to: "/plan/schedule",
      search: { goal: GOAL_ID, tab: "approvals", patch: SAMPLE_ID },
      labelKey: "inbox.capacityLinks.viewReviews",
    },
  )
  deepEqual(
    resolveInboxTarget({
      kind: "capacity",
      target_type: "collab_patch_adjust",
      target_id: SAMPLE_ID,
      goal_id: GOAL_ID,
    }),
    {
      to: "/plan/schedule",
      search: { goal: GOAL_ID, tab: "approvals", patch: SAMPLE_ID },
      labelKey: "inbox.capacityLinks.viewReviews",
    },
  )
  deepEqual(
    resolveInboxTarget({
      kind: "capacity",
      target_type: "collab_patch",
      target_id: SAMPLE_ID,
      goal_id: null,
    }),
    {
      to: "/plan/schedule",
      search: { tab: "approvals", patch: SAMPLE_ID },
      labelKey: "inbox.capacityLinks.viewReviews",
    },
  )
})

test("resolveInboxTarget routes RT feedback links to assistant and falls back when redacted", () => {
  deepEqual(
    resolveInboxTarget({
      kind: "capacity",
      target_type: "capacity",
      target_id: SAMPLE_ID,
      message: `协作目标存在变动影响，请前往助手重排。\n/assistant?collab_goal=${SAMPLE_ID}&rt_event=abc123def456`,
    }),
    {
      to: "/assistant",
      search: { collab_goal: SAMPLE_ID, rt_event: "abc123def456" },
      labelKey: "inbox.capacityLinks.rescheduleInAssistant",
    },
  )
  deepEqual(
    resolveInboxTarget({
      kind: "capacity",
      target_type: "capacity",
      target_id: null,
      message: "受协作可见性限制，详情已脱敏。",
    }),
    {
      to: "/capacity",
      search: {},
      labelKey: "inbox.capacityLinks.viewDetails",
    },
  )
})

test("messageText strips trailing capacity and RT feedback URLs without altering non-capacity items", () => {
  equal(
    messageText({
      kind: "capacity",
      message: `Reply received.\n/capacity?tab=outgoing&demand=${SAMPLE_ID}`,
    }),
    "Reply received.",
  )
  equal(
    messageText({
      kind: "capacity",
      message: "Tracking update.\n/capacity?tab=borrows",
    }),
    "Tracking update.",
  )
  equal(
    messageText({
      kind: "capacity",
      message: `Goal alert.\n/assistant?collab_goal=${SAMPLE_ID}&rt_event=evt99`,
    }),
    "Goal alert.",
  )
  equal(
    messageText({
      kind: "admin_todos",
      message: "You have 3 admin to-dos.",
    }),
    "You have 3 admin to-dos.",
  )
})

test("inboxTrack keeps approvals, self consent and collaboration apart from notices", () => {
  const done = "2026-12-17T00:00:00Z"
  const collab = {
    kind: "capacity",
    target_type: "collab_patch",
    done_at: null,
  } as const
  const cases: Array<
    [Parameters<typeof inboxTrack>[0], ReturnType<typeof inboxTrack>]
  > = [
    [{ kind: "review_requested", done_at: null }, "approval"],
    [
      {
        kind: "capacity",
        target_type: "reviews_workload",
        workload_request_id: "w1",
        done_at: null,
      },
      "approval",
    ],
    [
      { kind: "capacity", target_type: "reviews_workload", done_at: null },
      "notice",
    ],
    [{ kind: "initial_review", done_at: null }, "self_consent"],
    [{ kind: "question", done_at: null }, "self_consent"],
    [{ ...collab, is_self_consent: true }, "self_consent"],
    [{ ...collab, is_manager_approval: true }, "approval"],
    [
      { ...collab, is_self_consent: true, is_manager_approval: true },
      "self_consent",
    ],
    [collab, "collab"],
    [{ ...collab, done_at: done, is_self_consent: true }, "notice"],
    [{ kind: "review_requested", done_at: done }, "notice"],
    [{ kind: "initial_review", done_at: done }, "notice"],
    [{ kind: "decided", done_at: null }, "notice"],
    [
      { kind: "capacity", target_type: "reviews_demand", done_at: null },
      "notice",
    ],
    [{ kind: "capacity", target_type: null, done_at: null }, "notice"],
  ]
  for (const [item, track] of cases) equal(inboxTrack(item), track)
})

test("pending detail never falls back to a finished approval snapshot", () => {
  const row = (id: string) => ({ id }) as InboxPublic
  const [profile, workload] = [row("r1"), row("w1")]
  equal(resolveInboxSelection([workload], null)?.id, "w1")
  equal(resolveInboxSelection([], null), undefined)
  equal(resolveInboxSelection([workload], { item: profile }), undefined)
  equal(
    resolveInboxSelection([profile, workload], { item: workload })?.id,
    "w1",
  )
})

test("a late approval cannot replace a newer inbox selection", () => {
  const rows = ["r1", "w1", "w2"].map((id) => ({ id }) as InboxPublic)
  const [approved, first, next] = rows
  const current = { item: next }
  const kept = clearDecidedInboxSelection(current, approved.id)
  equal(kept, current)
  equal(resolveInboxSelection([first, next], kept)?.id, "w2")
  equal(clearDecidedInboxSelection({ item: approved }, approved.id), null)
})
