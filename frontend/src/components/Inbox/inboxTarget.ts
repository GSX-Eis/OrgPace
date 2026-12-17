import type { InboxPublic, InboxTargetType } from "@/client"

const demandLink =
  /\n\/capacity\?tab=(incoming|outgoing)&demand=([0-9a-f-]{36})(&plans=1)?$/
const borrowLink = /\n\/capacity\?tab=borrows$/
const rtFeedbackLink =
  /\n\/assistant\?collab_goal=([0-9a-f-]{36})&rt_event=([A-Za-z0-9_-]{1,64})$/

export type InboxTargetLink =
  | {
      to: "/capacity"
      search: { tab?: "team" }
      labelKey: "inbox.capacityLinks.viewDetails"
    }
  | {
      to: "/plan/schedule"
      search?: {
        goal?: string
        tab?: "approvals"
        patch?: string
        audit?: string
      }
      labelKey:
        | "inbox.capacityLinks.viewDetails"
        | "inbox.capacityLinks.viewReviews"
        | "inbox.capacityLinks.viewDispatchAudit"
    }
  | {
      to: "/reviews"
      search: { type: "workload" }
      labelKey: "inbox.capacityLinks.viewReviews"
    }
  | {
      to: "/assistant"
      search: { mode?: "admin"; collab_goal?: string; rt_event?: string }
      labelKey:
        | "inbox.capacityLinks.openAdminAssistant"
        | "inbox.capacityLinks.rescheduleInAssistant"
    }

const COLLAB_TARGET: InboxTargetLink = {
  to: "/plan/schedule",
  labelKey: "inbox.capacityLinks.viewDetails",
}

const STATIC_TARGETS: Partial<Record<InboxTargetType, InboxTargetLink>> = {
  capacity_plans: COLLAB_TARGET,
  capacity_incoming: COLLAB_TARGET,
  capacity_outgoing: COLLAB_TARGET,
  capacity_borrows: COLLAB_TARGET,
  reviews_borrow: COLLAB_TARGET,
  reviews_demand: COLLAB_TARGET,
  capacity_team: {
    to: "/capacity",
    search: { tab: "team" },
    labelKey: "inbox.capacityLinks.viewDetails",
  },
  capacity: {
    to: "/capacity",
    search: {},
    labelKey: "inbox.capacityLinks.viewDetails",
  },
  reviews_workload: {
    to: "/reviews",
    search: { type: "workload" },
    labelKey: "inbox.capacityLinks.viewReviews",
  },
  assistant_admin: {
    to: "/assistant",
    search: { mode: "admin" },
    labelKey: "inbox.capacityLinks.openAdminAssistant",
  },
}

export function messageText(
  item: Pick<InboxPublic, "kind" | "message">,
): string {
  return item.kind === "capacity"
    ? item.message
        .replace(demandLink, "")
        .replace(borrowLink, "")
        .replace(rtFeedbackLink, "")
    : item.message
}

export function resolveInboxTarget(
  item: Pick<
    InboxPublic,
    "kind" | "target_type" | "target_id" | "workload_request_id"
  > & { goal_id?: string | null; message?: string },
): InboxTargetLink | null {
  const rt =
    item.kind === "capacity" ? item.message?.match(rtFeedbackLink) : null
  if (rt)
    return {
      to: "/assistant",
      search: { collab_goal: rt[1], rt_event: rt[2] },
      labelKey: "inbox.capacityLinks.rescheduleInAssistant",
    }
  if (item.target_type === "collab_dispatch") {
    return {
      to: "/plan/schedule",
      search: item.target_id ? { audit: item.target_id } : {},
      labelKey: "inbox.capacityLinks.viewDispatchAudit",
    }
  }
  if (
    item.target_type === "collab_patch" ||
    item.target_type === "collab_patch_adjust"
  ) {
    return {
      to: "/plan/schedule",
      search: {
        ...(item.goal_id ? { goal: item.goal_id } : {}),
        tab: "approvals",
        ...(item.target_id ? { patch: item.target_id } : {}),
      },
      labelKey: "inbox.capacityLinks.viewReviews",
    }
  }
  if (item.target_type && STATIC_TARGETS[item.target_type])
    return STATIC_TARGETS[item.target_type]!
  if (item.kind === "capacity" || item.workload_request_id)
    return STATIC_TARGETS.capacity!
  if (item.kind === "admin_todos") return STATIC_TARGETS.assistant_admin!
  return null
}

export type InboxSelection = { item: InboxPublic; answered?: boolean } | null

/**
 * The row the detail pane follows: the selected row as the list now has it, or
 * the first row when nothing is selected. A row that left the list (decided,
 * answered, filtered) resolves to nothing, so the caller decides what to keep.
 */
export const resolveInboxSelection = (
  rows: readonly InboxPublic[],
  selected: InboxSelection,
) => (selected ? rows.find((row) => row.id === selected.item.id) : rows[0])

/** A late decision callback only clears the selection it was made for. */
export const clearDecidedInboxSelection = (
  selection: InboxSelection,
  decidedId: string,
) => (selection?.item.id === decidedId ? null : selection)

export type InboxTrack = "approval" | "self_consent" | "collab" | "notice"

/**
 * Splits workflow items from read-only notices. Collaboration items follow the
 * server's viewer-role projection: the same patch is "mine to confirm" for the
 * invited employee and "to approve" for the manager. Open workload approvals
 * count only when linked to their request, which is what the server tracks.
 */
export function inboxTrack(
  item: Pick<
    InboxPublic,
    | "kind"
    | "target_type"
    | "done_at"
    | "workload_request_id"
    | "is_self_consent"
    | "is_manager_approval"
  >,
): InboxTrack {
  if (item.done_at) return "notice"
  if (item.kind === "review_requested") return "approval"
  if (item.kind === "capacity" && item.target_type === "reviews_workload")
    return item.workload_request_id ? "approval" : "notice"
  if (item.kind === "initial_review" || item.kind === "question")
    return "self_consent"
  if (item.kind === "capacity" && item.target_type === "collab_patch")
    return item.is_self_consent
      ? "self_consent"
      : item.is_manager_approval
        ? "approval"
        : "collab"
  return "notice"
}
