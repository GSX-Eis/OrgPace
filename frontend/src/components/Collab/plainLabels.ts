import { AxiosError } from "axios"
import type {
  ApprovalRole,
  CollaborationKind,
  CommitmentStatus,
  CommitmentTrackingState,
  DependencyKind,
  GoalRelationOut,
  GoalStatus,
  PatchApprovalOut,
  PatchKind,
  PatchStatus,
  WorkKind,
  WorkStatus,
} from "@/client"
import i18n from "@/i18n"

export const collabKeys = {
  all: (orgId: string) => ["collab", orgId] as const,
  goals: (orgId: string) => ["collab", orgId, "goals"] as const,
  goal: (orgId: string, id: string) => ["collab", orgId, "goal", id] as const,
  patches: (orgId: string, goalId?: string, pendingForMe = false) =>
    ["collab", orgId, "patches", goalId ?? "all", pendingForMe] as const,
  patch: (orgId: string, id: string) => ["collab", orgId, "patch", id] as const,
}

const ERR: Record<string, string> = {
  patch_invalid: "collab.errInvalid",
  patch_error: "collab.errInvalid",
  patch_apply_failed: "collab.errInvalid",
  expired: "collab.errExpired",
  over_regular_cap: "collab.errOverload",
  overload: "collab.errOverload",
}

export function collabErrorMessage(
  err: unknown,
  t: (k: string) => string,
): string | null {
  if (!err) return null
  if (!(err instanceof AxiosError)) return t("common.errors.fallback")
  if (!err.response) return t("common.errors.network")
  const hit = ((err.response.data?.detail?.codes ?? []) as string[]).find(
    (c) => ERR[c],
  )
  if (hit) return t(ERR[hit])
  const st = err.response.status
  if (st === 422) return t("common.errors.validation")
  return [400, 403, 404, 409].includes(st)
    ? t(`common.errors.http${st}`)
    : t("common.errors.fallback")
}

export function visibleRejectionReason(
  approval: Pick<PatchApprovalOut, "decision" | "is_redacted" | "reason">,
): string | null {
  if (approval.is_redacted || approval.decision === "not_reached") return null
  const reason = approval.reason?.trim()
  return reason || null
}

export function patchFailReasonText(
  failReason: string | null | undefined,
  t: (k: string) => string,
): string | null {
  if (!failReason) return null
  if (failReason === "not_reached") return collabLabel("not_reached")
  if (failReason === "expired") return t("collab.failExpired")
  return collabLabel("failed")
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
