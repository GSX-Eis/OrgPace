import type {
  ApprovalRole,
  CollaborationKind,
  CommitmentStatus,
  CommitmentTrackingState,
  DependencyKind,
  GoalRelationOut,
  GoalSchedule,
  GoalStatus,
  PatchApprovalOut,
  PatchKind,
  PatchStatus,
  PersonWeekLoad,
  WorkKind,
  WorkStatus,
} from "@/client"
import { DAY_MS, parseIsoDateUtc } from "@/components/Capacity/dateUtils"
import i18n from "@/i18n"

export function visibleRejectionReason(
  a: Pick<PatchApprovalOut, "decision" | "is_redacted" | "reason">,
): string | null {
  return a.is_redacted || a.decision === "not_reached"
    ? null
    : a.reason?.trim() || null
}

export function rejectionReasonEntry(
  a: Pick<
    PatchApprovalOut,
    "decision" | "is_redacted" | "reason" | "approver_user_id"
  >,
  uid?: string | null,
) {
  const reason = visibleRejectionReason(a)
  if (!reason) return null
  const mine = Boolean(uid && a.approver_user_id === uid)
  return {
    key: mine ? "collab.myRejectionReason" : "collab.otherRejectionReason",
    reason,
  } as const
}

export function patchFailReasonText(
  failReason: string | null | undefined,
  t: (k: string) => string,
): string | null {
  if (!failReason) return null
  if (failReason === "not_reached") return collabLabel("not_reached")
  return failReason === "expired"
    ? t("collab.failExpired")
    : collabLabel("failed")
}

export type CollabLabelKey =
  | PatchKind
  | PatchStatus
  | ApprovalRole
  | GoalStatus
  | WorkKind
  | WorkStatus
  | CommitmentStatus
  | CommitmentTrackingState
  | DependencyKind
  | CollaborationKind
  | "approved"
  | "rejected"
  | "not_reached"

const tr = (key: string, params?: Record<string, unknown>) =>
  params ? i18n.t(key, params) : i18n.t(key)
const asObj = (v: unknown): Record<string, unknown> =>
  v && typeof v === "object" && !Array.isArray(v)
    ? (v as Record<string, unknown>)
    : {}

export const collabLabel = (key: CollabLabelKey): string =>
  tr(`collab.labels.${key}`)

export function approvalDecisionLabel(
  decision: string,
  isRedacted = false,
): string {
  if (isRedacted || decision === "not_reached")
    return collabLabel("not_reached")
  return decision === "approved" || decision === "rejected"
    ? collabLabel(decision)
    : collabLabel("pending")
}

export function relationLabel(rel: GoalRelationOut): string {
  if (rel.relation_kind === "work_dependency") {
    return tr("collab.labels.workDependency", {
      kind: collabLabel(rel.dependency_kind ?? "finish_to_start"),
    })
  }
  return tr("collab.labels.personCollab", {
    kind: collabLabel(rel.collaboration_kind ?? "parallel"),
  })
}

const RT_KEYS: Record<string, string> = {
  leave: "collab.labels.opRtLeave",
  load_change: "collab.labels.opRtLoad",
  offboard: "collab.labels.opRtOffboard",
  person_offboard: "collab.labels.opRtOffboard",
}

/** Map a backend proposal operation object into non-technical plain language. */
export function safePersonName(
  personId: string | null | undefined,
  names: Record<string, string> | undefined,
  redactedText = tr("collab.redactedPerson"),
): string {
  return !personId || personId === "redacted" || !names?.[personId]
    ? redactedText
    : names[personId]
}

export function safeTitle(
  id: string | null | undefined,
  titles: Record<string, string> | undefined,
  fallback: string,
): string {
  return (id && titles?.[id]) || fallback
}

const ROLE_KEYS: Record<string, string> = {
  execution: "collab.s.roleSolo",
  solo: "collab.s.roleSolo",
  independent: "collab.s.roleSolo",
  co_design: "collab.s.roleCoCreate",
  co_create: "collab.s.roleCoCreate",
  review_mentoring: "collab.s.roleMentor",
  mentor_review: "collab.s.roleMentor",
  mentor: "collab.s.roleMentor",
  verification: "collab.labels.verification",
}

export const roleInWorkLabel = (role: string): string =>
  tr(ROLE_KEYS[role] ?? "collab.s.roleSolo")

export function scheduleSpan(goal?: GoalSchedule) {
  const works = goal?.works ?? []
  const ms = [
    ...(goal
      ? [
          goal.target_start,
          goal.target_end,
          goal.milestone_start,
          goal.milestone_end,
        ]
      : []),
    ...works.flatMap((w) => [
      w.milestone_start,
      w.milestone_end,
      ...w.people.flatMap((p) =>
        p.segments.flatMap((s) => [s.start_date, s.end_date]),
      ),
    ]),
  ]
    .map((x) => parseIsoDateUtc(x)?.getTime())
    .filter((n): n is number => typeof n === "number")
  const minMs = ms.length ? Math.min(...ms) : Date.now()
  const maxMs = ms.length ? Math.max(...ms) + DAY_MS : minMs + DAY_MS
  return { minMs, spanMs: Math.max(DAY_MS, maxMs - minMs) }
}

export function weekQuotaMetrics(w: PersonWeekLoad) {
  const elCap = Math.max(0, w.elastic_cap_percent - w.regular_cap_percent)
  const elUsed =
    w.elastic_used_percent > 0
      ? w.elastic_used_percent
      : Math.max(0, w.total_load_percent - w.regular_cap_percent)
  const pct = (used: number, cap: number) =>
    cap ? Math.min(100, (used / cap) * 100) : 0
  return {
    elCap,
    elUsed,
    regPct: pct(w.regular_used_percent, w.regular_cap_percent),
    elPct: pct(elUsed, elCap),
  }
}

export function spanOffsets(
  start: string,
  end: string,
  spanStartMs: number,
  spanTotalMs: number,
): { leftPct: number; widthPct: number } {
  const s = Date.parse(start)
  const e = Date.parse(end) + 86_400_000
  if (!Number.isFinite(s) || !Number.isFinite(e) || spanTotalMs <= 0)
    return { leftPct: 0, widthPct: 100 }
  const left = Math.max(
    0,
    Math.min(100, ((s - spanStartMs) / spanTotalMs) * 100),
  )
  const right = Math.max(
    left,
    Math.min(100, ((e - spanStartMs) / spanTotalMs) * 100),
  )
  return { leftPct: left, widthPct: Math.max(4, right - left) }
}

export function patchOpSummary(raw: Record<string, unknown>): string {
  if (raw.redacted === true) return tr("collab.labels.opRedacted")
  const op = String(raw.op ?? "")
  if (op === "patch_meta") {
    if (raw.note_redacted === true) return tr("collab.labels.opRedacted")
    const note = String(raw.note ?? "").trim()
    return note
      ? tr("collab.labels.opNotePrefix", { note })
      : tr("collab.labels.opFallback")
  }
  if (op === "add_work") {
    const w = asObj(raw.work)
    return tr("collab.labels.opAddWork", {
      title: String(w.title ?? ""),
      start: String(w.window_start ?? ""),
      end: String(w.window_end ?? ""),
    })
  }
  if (op === "remove_work") return tr("collab.labels.opRemoveWork")
  if (op === "split_work") {
    const n = Array.isArray(raw.new_works) ? raw.new_works.length : 0
    return tr("collab.labels.opSplitWork", { count: n })
  }
  if (op === "merge_works") {
    const n = Array.isArray(raw.source_work_ids)
      ? raw.source_work_ids.length
      : 0
    return tr("collab.labels.opMergeWorks", {
      count: n,
      title: String(asObj(raw.merged_work).title ?? ""),
    })
  }
  if (op === "shift_work_window")
    return tr("collab.labels.opShiftWork", {
      days: Number(raw.delta_days ?? 0),
    })
  if (op === "add_relation") {
    const r = asObj(raw.relation)
    if (r.relation_type === "person_collaboration") {
      return tr("collab.labels.opAddCollab", {
        kind: collabLabel((r.kind as CollaborationKind) ?? "parallel"),
      })
    }
    return tr("collab.labels.opAddDependency")
  }
  if (op === "remove_relation") return tr("collab.labels.opRemoveRelation")
  if (op === "upsert_commitment") {
    const c = asObj(raw.commitment)
    return c.person_redacted === true
      ? tr("collab.labels.opUpsertCommitmentRedacted")
      : tr("collab.labels.opUpsertCommitment", {
          percent: Number(c.allocation_percent ?? 0),
        })
  }
  if (op === "remove_commitment") return tr("collab.labels.opRemoveCommitment")
  if (op === "inject_rt_feedback") {
    const k = String(raw.kind ?? "")
    if (k === "work_delay")
      return tr("collab.labels.opRtDelay", {
        days: Number(raw.delay_days ?? 0),
      })
    return tr(RT_KEYS[k] ?? "collab.labels.opRtLoad")
  }
  return tr("collab.labels.opFallback")
}
