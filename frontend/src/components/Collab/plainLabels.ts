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
  const elUsed = Math.max(0, w.elastic_used_percent)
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
  const e = Date.parse(end) + DAY_MS
  if (!Number.isFinite(s) || !Number.isFinite(e) || spanTotalMs <= 0 || e <= s)
    return { leftPct: 0, widthPct: 0 }
  const rawLeft = ((s - spanStartMs) / spanTotalMs) * 100
  const rawRight = ((e - spanStartMs) / spanTotalMs) * 100
  if (rawRight <= 0 || rawLeft >= 100) return { leftPct: 0, widthPct: 0 }
  const leftPct = Math.max(0, rawLeft)
  const rightPct = Math.min(100, rawRight)
  return { leftPct, widthPct: Math.max(0, rightPct - leftPct) }
}

export type PatchOpSummaryContext = {
  workTitles?: Record<string, string>
  personNames?: Record<string, string>
}

const asS = (v: unknown) => (typeof v === "string" ? v.trim() : "")
const look = (t: unknown, id: unknown, m?: Record<string, string>) =>
  asS(t) || (asS(id) && asS(id) !== "redacted" && m?.[asS(id)]) || ""
const L = (k: string, p?: Record<string, unknown>) =>
  tr(`collab.labels.${k}`, p)

const arr = (v: unknown) => (Array.isArray(v) ? v : [])

export const hasRedactedOp = (raw: Record<string, unknown>): boolean =>
  raw.redacted === true ||
  raw.note_redacted === true ||
  raw.person_redacted === true ||
  [
    raw.commitment,
    raw.relation,
    ...arr(raw.new_commitments),
    ...arr(raw.new_relations),
  ].some((x) => asObj(x).person_redacted === true)

export function patchSummaryLines(
  ops?: Record<string, unknown>[],
  ctx?: PatchOpSummaryContext,
): string[] {
  const sub = (xs: unknown, op: string, fk: string) =>
    arr(xs).map((v) => patchOpSummary({ op, [fk]: v }, ctx))
  return (ops ?? []).flatMap((op) => {
    const head = patchOpSummary(op, ctx)
    if (
      op.redacted === true ||
      (op.op !== "split_work" && op.op !== "merge_works")
    )
      return [head]
    const nw =
      op.op === "split_work"
        ? arr(op.new_works).filter((w) => asS(asObj(w).title))
        : []
    return [
      head,
      ...sub(nw, "add_work", "work"),
      ...sub(op.new_relations, "add_relation", "relation"),
      ...sub(op.new_commitments, "upsert_commitment", "commitment"),
    ]
  })
}

export function patchWorkTitles(
  ops?: Record<string, unknown>[],
  base?: Record<string, string>,
): Record<string, string> {
  const out = { ...base }
  for (const op of ops ?? []) {
    if (op.redacted === true) continue
    const w =
      op.op === "add_work"
        ? op.work
        : op.op === "merge_works"
          ? op.merged_work
          : 0
    for (const x of (op.op === "split_work" && Array.isArray(op.new_works)
      ? op.new_works
      : [w]
    ).map(asObj))
      if (asS(x.work_id) && asS(x.title)) out[asS(x.work_id)] = asS(x.title)
  }
  return out
}

export function patchOpSummary(
  raw: Record<string, unknown>,
  ctx?: PatchOpSummaryContext,
): string {
  if (raw.redacted === true) return tr("collab.labels.opRedacted")
  const op = String(raw.op ?? "")
  const [wts, pns] = [ctx?.workTitles, ctx?.personNames]
  const wt = look(raw.work_title, raw.work_id ?? raw.source_work_id, wts)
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
  if (op === "remove_work")
    return L(wt ? "opRemoveWorkNamed" : "opRemoveWork", { title: wt })
  if (op === "split_work") {
    const count = Array.isArray(raw.new_works) ? raw.new_works.length : 0
    return L(wt ? "opSplitWorkNamed" : "opSplitWork", { title: wt, count })
  }
  if (op === "merge_works") {
    const sw = arr(raw.source_work_ids)
    const rt = arr(raw.source_work_titles).map(asS)
    const src = (rt.some(Boolean) ? rt : sw.map((id) => look(0, id, wts)))
      .filter(Boolean)
      .join(" + ")
    const title = String(asObj(raw.merged_work).title ?? "")
    return src
      ? L("opMergeWorksNamed", { sources: src, title })
      : L("opMergeWorks", { count: sw.length, title })
  }
  if (op === "shift_work_window")
    return L(wt ? "opShiftWorkNamed" : "opShiftWork", {
      title: wt,
      days: Number(raw.delta_days ?? 0),
    })
  if (op === "add_relation") {
    const r = asObj(raw.relation)
    if (r.relation_type === "person_collaboration") {
      const kind = collabLabel((r.kind as CollaborationKind) ?? "parallel")
      const redP = tr("collab.redactedPerson")
      const pf = (k: string) => {
        const [n, i] = [r[`${k}_person_name`], r[`${k}_id`]]
        return r.person_redacted === true && !n && asS(i) === "redacted"
          ? redP
          : look(n, i, pns)
      }
      const [s, t_] = [pf("source"), pf("target")]
      if (!s && !t_) return L("opAddCollab", { kind })
      const w = look(r.work_title, r.work_id, wts)
      const base = `${s || redP} → ${t_ || redP}`
      return L("opAddCollabNamed", { kind, pair: w ? `${base} (${w})` : base })
    }
    const [s, t_] = [
      look(r.source_work_title, r.source_id, wts),
      look(r.target_work_title, r.target_id, wts),
    ]
    return s && t_
      ? L("opAddDependencyNamed", { source: s, target: t_ })
      : L("opAddDependency")
  }
  if (op === "remove_relation") return tr("collab.labels.opRemoveRelation")
  if (op === "upsert_commitment") {
    const c = asObj(raw.commitment)
    const work = look(c.work_title, c.work_id, wts)
    if (c.person_redacted === true)
      return [L("opUpsertCommitmentRedacted"), work].filter(Boolean).join(" · ")
    const person = look(c.person_name, c.person_id, pns)
    const [start, end] = [asS(c.start_date), asS(c.end_date)]
    const role = asS(c.role_in_work) ? roleInWorkLabel(asS(c.role_in_work)) : ""
    const pct =
      c.allocation_percent == null ? null : Number(c.allocation_percent)
    if (!person && !work && !(start && end) && !role)
      return tr("collab.labels.opUpsertCommitment", { percent: pct ?? 0 })
    const alloc = (p: number) => L("opAllocationPart", { percent: p })
    const win = start && end ? L("opWindowPart", { start, end }) : ""
    const details = [role, pct == null ? "" : alloc(pct), win]
      .filter(Boolean)
      .join(" · ")
    return L("opUpsertCommitmentFull", {
      person: person || tr("collab.unknownProposer"),
      work: work || tr("collab.s.untitled"),
      details: details || alloc(0),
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
