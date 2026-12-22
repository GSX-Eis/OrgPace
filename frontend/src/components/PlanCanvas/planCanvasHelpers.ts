import type {
  GoalCommitmentOut,
  GoalDetail,
  GoalPatchInput,
  GoalStageOut,
  GoalSummary,
  GoalWorkOut,
  MentorRecommendationOut,
  TurnInput,
  TurnResponse,
  WorkDraftAssessmentOut,
  WorkUpsertInput,
} from "@/client"
import { buildClientRequest } from "@/lib/clientRequest"

export type PlanStatusBadge = {
  tone: "neutral" | "amber" | "green" | "red"
  key: string
  count?: number
}

export type StagedMaterialFile = {
  name: string
  size: number
  type: string
  file: File
}

const stagedByUserOrg = new Map<string, StagedMaterialFile[]>()
const stagedKey = (orgId: string, userId?: string | null) =>
  `${orgId}:${userId ?? ""}`
export const getStagedMaterials = (orgId: string, userId?: string | null) =>
  stagedByUserOrg.get(stagedKey(orgId, userId)) ?? []
export const setStagedMaterials = (
  orgId: string,
  files: StagedMaterialFile[],
  userId?: string | null,
) => {
  const key = stagedKey(orgId, userId)
  if (files.length === 0) stagedByUserOrg.delete(key)
  else stagedByUserOrg.set(key, files)
}
export const clearStagedMaterials = () => stagedByUserOrg.clear()

export const canManagePlans = (
  roles?: readonly string[],
  deptIds?: readonly string[],
) =>
  !roles && !deptIds
    ? true
    : Boolean(
        roles?.includes("org_admin") ||
          roles?.includes("dept_manager") ||
          (deptIds?.length ?? 0) > 0,
      )

export function formatPlanDateRange(
  start?: string | null,
  end?: string | null,
  currentYear = String(new Date().getFullYear()),
): string {
  if (!start && !end) return "—"
  const [s, e] = [start ?? end ?? "", end ?? start ?? ""]
  const sameYear =
    s.slice(0, 4) === currentYear && e.slice(0, 4) === currentYear
  const fmt = (d: string) => (sameYear && d.length >= 10 ? d.slice(5) : d)
  return `${fmt(s)} → ${fmt(e)}`
}

export const formatDaysPerWeek = (pct?: number | null): string | null =>
  typeof pct === "number" && pct > 0
    ? String(Number((pct / 20).toFixed(1)))
    : null

export function deriveGoalStatusBadge(g: GoalSummary): PlanStatusBadge {
  if (g.is_bot_draft)
    return { tone: "neutral", key: "collab.planCanvas.statusBotDraft" }
  if (g.status === "draft") {
    const c = g.pending_approver_count ?? g.pending_approval_count ?? 0
    if (c > 0)
      return {
        tone: "amber",
        key: "collab.planCanvas.statusPendingConfirm",
        count: c,
      }
    return {
      tone: "neutral",
      key:
        g.origin === "bot"
          ? "collab.planCanvas.statusBotDraft"
          : "collab.planCanvas.statusDraft",
    }
  }
  if (g.status === "active") {
    const b = g.blocked_count ?? 0
    return b > 0
      ? { tone: "red", key: "collab.planCanvas.statusBlocked", count: b }
      : { tone: "green", key: "collab.planCanvas.statusActive" }
  }
  return g.status === "completed"
    ? { tone: "green", key: "collab.planCanvas.statusCompleted" }
    : { tone: "neutral", key: "collab.planCanvas.statusCancelled" }
}

export function formatGoalStageSummary(
  g: GoalSummary,
  t: (k: string, p?: Record<string, unknown>) => string,
): string {
  if (g.is_bot_draft || g.status === "cancelled") return "—"
  if (g.status === "draft")
    return (g.pending_approver_count ?? g.pending_approval_count ?? 0) > 0
      ? t("collab.planCanvas.stageNotStarted")
      : "—"
  if (g.status === "completed") return t("collab.planCanvas.stageCompleted")
  if (g.current_stage_index == null)
    return t("collab.planCanvas.stageNotStarted")
  const frac = t("collab.planCanvas.stageFraction", {
    index: g.current_stage_index,
    total: Math.max(1, g.stage_count ?? 1),
  })
  return g.current_stage_title ? `${frac} ${g.current_stage_title}` : frac
}

export function buildPromptFallbackDraft(promptText: string) {
  const trimmed = promptText.trim()
  if (!trimmed) return { title: "", description: promptText }
  return {
    title: (trimmed.split(/[\n。；;]+/)[0] ?? "").trim().slice(0, 40),
    description: promptText,
  }
}

export const validateManualPlanInput = (i: {
  title: string
  targetStart: string
  targetEnd: string
}) =>
  !i.title.trim()
    ? "collab.plan.errTitleRequired"
    : !i.targetStart || !i.targetEnd
      ? "collab.errInvalid"
      : i.targetEnd < i.targetStart
        ? "collab.errDateOrder"
        : null

/** Synthesize 1 implicit stage for legacy single-stage projects and map commitments. */
export function resolveCanvasStages(detail: GoalDetail) {
  const leaf = (detail.works ?? []).filter((w) => !w.is_stage)
  const byId = new Map(leaf.map((w) => [w.id, w]))
  const commitmentsByWorkId = new Map<string, GoalCommitmentOut[]>()
  for (const c of detail.commitments ?? []) {
    const arr = commitmentsByWorkId.get(c.work_id) ?? []
    arr.push(c)
    commitmentsByWorkId.set(c.work_id, arr)
  }
  const rawStages: GoalStageOut[] =
    (detail.stages ?? []).length > 0
      ? (detail.stages ?? [])
      : leaf.length > 0
        ? [
            {
              id: null,
              title: detail.title,
              stage_goal: detail.description,
              window_start: detail.target_start,
              window_end: detail.target_end,
              sort_order: 0,
              is_implicit: true,
              work_ids: leaf.map((w) => w.id),
            },
          ]
        : []
  const seen = new Set<string>()
  const stages = rawStages.map((stage) => {
    const works: GoalWorkOut[] = []
    for (const wid of stage.work_ids ?? []) {
      const w = byId.get(wid)
      if (w && !seen.has(w.id)) {
        seen.add(w.id)
        works.push(w)
      }
    }
    return { stage, works }
  })
  if (stages.length > 0) {
    for (const w of leaf) if (!seen.has(w.id)) stages[0]!.works.push(w)
  }
  return { stages, commitmentsByWorkId }
}

export const DAYS_PER_WEEK_OPTIONS = [0.5, 1, 2, 3, 4, 5] as const
export const daysToPercent = (d: number) =>
  Math.max(1, Math.min(100, Math.round(d * 20)))
export const isStageOutOfBounds = (
  s: Pick<GoalStageOut, "window_start" | "window_end">,
  ps: string,
  pe: string,
) => s.window_start < ps || s.window_end > pe
export function newLocalNodeId(): string {
  if (typeof crypto !== "undefined") {
    if (typeof crypto.randomUUID === "function") return crypto.randomUUID()
    if (typeof crypto.getRandomValues === "function") {
      const b = crypto.getRandomValues(new Uint8Array(16))
      b[6] = (b[6]! & 0x0f) | 0x40
      b[8] = (b[8]! & 0x3f) | 0x80
      const h = Array.from(b, (v) => v.toString(16).padStart(2, "0")).join("")
      return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`
    }
  }
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0
    return (c === "x" ? r : (r & 0x3) | 0x8).toString(16)
  })
}

export function addDaysIso(iso: string, days: number): string {
  const dt = new Date(`${iso}T00:00:00Z`)
  dt.setUTCDate(dt.getUTCDate() + days)
  return dt.toISOString().slice(0, 10)
}

export function nextStageDefaultDates(
  stages: readonly { stage: GoalStageOut }[],
  projectStart: string,
  projectEnd: string,
) {
  if (!stages.length)
    return { window_start: projectStart, window_end: projectEnd }
  const start = addDaysIso(stages[stages.length - 1]!.stage.window_end, 1)
  return {
    window_start: start,
    window_end: projectEnd >= start ? projectEnd : start,
  }
}

export function workFollowsStage(w: GoalWorkOut, stage: GoalStageOut): boolean {
  const sp = (w.draft_spec ?? {}) as Record<string, unknown>
  if (typeof sp.follow_stage === "boolean") return sp.follow_stage
  return (
    w.window_start === stage.window_start && w.window_end === stage.window_end
  )
}

export function resolveDraftAssignees(
  w: GoalWorkOut,
  assessment?: WorkDraftAssessmentOut,
) {
  const sp = (w.draft_spec ?? {}) as Record<string, unknown>
  const out: {
    employee_id?: string
    display_name?: string
    redacted?: boolean
  }[] = []
  const seen = new Set<string>()
  const cid = typeof sp.candidate_id === "string" ? sp.candidate_id : null
  const cname =
    assessment?.candidate_name ??
    (typeof sp.candidate_name === "string" ? sp.candidate_name : undefined)
  if (cid && cname) {
    out.push({ employee_id: cid, display_name: cname })
    seen.add(cid)
  }
  for (const raw of Array.isArray(sp.assignments) ? sp.assignments : []) {
    if (!raw || typeof raw !== "object") continue
    const r = raw as Record<string, unknown>
    const eid = typeof r.employee_id === "string" ? r.employee_id : undefined
    if (eid && seen.has(eid)) continue
    if (eid) seen.add(eid)
    const fnm =
      assessment?.candidate_id === eid ? assessment?.candidate_name : undefined
    out.push({
      employee_id: eid,
      display_name:
        (typeof r.employee_name === "string" ? r.employee_name : fnm) ??
        eid?.slice(0, 6),
      redacted: r.person_redacted === true,
    })
  }
  if (!out.length && sp.person_redacted === true) out.push({ redacted: true })
  return out
}

export const toWorkUpsert = (
  w: GoalWorkOut,
  over: Partial<WorkUpsertInput> = {},
  options?: { omitDraftSpec?: boolean },
): WorkUpsertInput => {
  const base: WorkUpsertInput = {
    id: w.id,
    parent_work_id: w.parent_work_id ?? null,
    title: w.title,
    deliverable: w.deliverable ?? "",
    window_start: w.window_start,
    window_end: w.window_end,
    sort_order: w.sort_order ?? 0,
    work_kind: w.work_kind,
    headcount: w.headcount ?? null,
    allocation_percent: w.allocation_percent ?? null,
    required_capabilities: w.required_capabilities ?? [],
  }
  if (!options?.omitDraftSpec) {
    base.draft_spec = w.draft_spec ?? null
  }
  return { ...base, ...over }
}

const MENTOR_FIELDS = [
  "mentor_employee_id",
  "mentor_name",
  "mentor_days_per_week",
] as const
const stripKeys = (
  src: Record<string, unknown> | null | undefined,
  keys: readonly string[],
) => {
  const next: Record<string, unknown> = { ...(src ?? {}) }
  for (const k of keys) delete next[k]
  return next
}
const mentorPatch = (m?: MentorRecommendationOut | null) =>
  m
    ? {
        mentor_employee_id: m.mentor_employee_id,
        mentor_name: m.mentor_name,
        mentor_days_per_week: m.mentor_days_per_week ?? 0.5,
      }
    : {}

export function buildAssigneeDraftSpec(
  prevSpec: Record<string, unknown> | null | undefined,
  c: {
    employee_id: string
    display_name: string
    default_mentor?: MentorRecommendationOut | null
    sprint_quota_confirmed?: boolean
    follow_stage?: boolean
  },
): Record<string, unknown> {
  const next = stripKeys(prevSpec, [
    ...MENTOR_FIELDS,
    "mentor_checked",
    "person_redacted",
    "sprint_quota_confirmed",
  ])
  if (Array.isArray(next.assignments)) {
    const kept = next.assignments.filter(
      (r) =>
        r &&
        typeof r === "object" &&
        typeof (r as Record<string, unknown>).role_in_work === "string" &&
        (r as Record<string, unknown>).role_in_work !== "execution",
    )
    if (kept.length) next.assignments = kept
    else delete next.assignments
  }
  next.candidate_id = c.employee_id
  next.candidate_name = c.display_name
  if (c.sprint_quota_confirmed) next.sprint_quota_confirmed = true
  if (typeof c.follow_stage === "boolean") next.follow_stage = c.follow_stage
  if (c.default_mentor)
    Object.assign(next, mentorPatch(c.default_mentor), {
      mentor_checked: c.default_mentor.mentor_checked ?? true,
    })
  return next
}

export function buildScheduleDraftSpec(
  prevSpec: Record<string, unknown> | null | undefined,
  followStage: boolean,
  sched?: {
    allocationPercent?: number
    windowStart?: string
    windowEnd?: string
  },
): Record<string, unknown> {
  const next = stripKeys(prevSpec, ["sprint_quota_confirmed"])
  next.follow_stage = followStage
  if (Array.isArray(next.assignments) && sched) {
    next.assignments = next.assignments.map((raw) => {
      if (!raw || typeof raw !== "object") return raw
      const r = raw as Record<string, unknown>
      if (r.role_in_work && r.role_in_work !== "execution") return raw
      return {
        ...r,
        ...(sched.allocationPercent != null
          ? { allocation_percent: sched.allocationPercent }
          : {}),
        ...(sched.windowStart ? { start_date: sched.windowStart } : {}),
        ...(sched.windowEnd ? { end_date: sched.windowEnd } : {}),
      }
    })
  }
  return next
}

export function buildMentorToggleDraftSpec(
  prevSpec: Record<string, unknown> | null | undefined,
  checked: boolean,
  mentor?: MentorRecommendationOut | null,
): Record<string, unknown> {
  if (!checked)
    return { ...stripKeys(prevSpec, MENTOR_FIELDS), mentor_checked: false }
  return { ...(prevSpec ?? {}), ...mentorPatch(mentor), mentor_checked: true }
}

export type GoalScalarKey =
  | "title"
  | "description"
  | "target_start"
  | "target_end"

export interface UndoEntry {
  prev: GoalDetail
  afterRevision?: number
  goalKeys: GoalScalarKey[]
  createdS: string[]
  createdW: string[]
  sIds: string[]
  wIds: string[]
}

const idList = (arr: readonly { id?: string | null }[] | undefined) =>
  (arr ?? []).map((x) => x.id).filter((i): i is string => Boolean(i))

export function buildUndoEntry(
  prev: GoalDetail,
  body: GoalPatchInput,
): UndoEntry {
  const ps = new Set(idList(prev.stages))
  const pw = new Set(
    (prev.works ?? []).filter((w) => !w.is_stage).map((w) => w.id),
  )
  const us = idList(body.upsert_stages)
  const uw = idList(body.upsert_works)
  const goalKeys = (
    ["title", "description", "target_start", "target_end"] as const
  ).filter((k) => body[k] !== undefined)
  return {
    prev,
    goalKeys,
    createdS: us.filter((i) => !ps.has(i)),
    createdW: uw.filter((i) => !pw.has(i)),
    sIds: us.filter((i) => ps.has(i)),
    wIds: uw.filter((i) => pw.has(i)),
  }
}

export function buildGoalUndoPatch(
  cur: GoalDetail,
  raw: GoalDetail | UndoEntry,
): GoalPatchInput | null {
  const e = "prev" in raw ? raw : null
  if (e && e.afterRevision !== undefined && cur.revision !== e.afterRevision)
    return null
  const snap = e ? e.prev : (raw as GoalDetail)
  const curS = new Set(idList(cur.stages))
  const curWList = (cur.works ?? []).filter((w) => !w.is_stage)
  const curW = new Set(curWList.map((w) => w.id))
  const createdWSet = new Set(e ? e.createdW : [])
  const sAllow = e ? new Set(e.sIds) : null
  const wAllow = e ? new Set(e.wIds) : null
  const hasK = (k: GoalScalarKey) => !e || e.goalKeys.includes(k)
  const snapParentById = new Map(
    (snap.works ?? [])
      .filter((w) => !w.is_stage)
      .map((w) => [w.id, w.parent_work_id ?? null]),
  )
  const delete_stage_ids = e
    ? e.createdS.filter(
        (sid) =>
          curS.has(sid) &&
          !curWList.some(
            (w) =>
              w.parent_work_id === sid &&
              !createdWSet.has(w.id) &&
              !(wAllow?.has(w.id) && snapParentById.get(w.id) !== sid),
          ),
      )
    : []
  const delete_work_ids = e ? e.createdW.filter((i) => curW.has(i)) : []
  const curWById = new Map(curWList.map((w) => [w.id, w]))
  const upsert_stages = (snap.stages ?? [])
    .filter(
      (s): s is GoalStageOut & { id: string } =>
        Boolean(s.id) &&
        (!sAllow || sAllow.has(s.id ?? "") || !curS.has(s.id ?? "")),
    )
    .map((s, idx) => ({
      id: s.id,
      title: s.title,
      stage_goal: s.stage_goal ?? "",
      window_start: s.window_start,
      window_end: s.window_end,
      sort_order: s.sort_order ?? idx,
    }))
  const upsert_works = (snap.works ?? [])
    .filter(
      (w) => !w.is_stage && (!wAllow || wAllow.has(w.id) || !curW.has(w.id)),
    )
    .map((w) => {
      const cw = curWById.get(w.id)
      const specSame =
        Boolean(cw) &&
        JSON.stringify(w.draft_spec ?? null) ===
          JSON.stringify(cw?.draft_spec ?? null)
      return toWorkUpsert(w, {}, { omitDraftSpec: specSame })
    })
  const curRIds = new Set((cur.relations ?? []).map((r) => r.id))
  const restoredIds = new Set([
    ...upsert_stages.map((s) => s.id),
    ...upsert_works.map((w) => w.id).filter((i): i is string => Boolean(i)),
  ])
  const upsert_relations = (snap.relations ?? [])
    .filter(
      (r): r is NonNullable<GoalDetail["relations"]>[number] & { id: string } =>
        Boolean(r.id) &&
        !curRIds.has(r.id ?? "") &&
        [r.source_work_id, r.target_work_id, r.work_id].some(
          (wid) => wid && restoredIds.has(wid),
        ),
    )
    .map((r) => ({
      id: r.id,
      relation_kind: r.relation_kind,
      source_work_id: r.source_work_id ?? null,
      target_work_id: r.target_work_id ?? null,
      dependency_kind: r.dependency_kind ?? null,
      work_id: r.work_id ?? null,
      source_employee_id: r.source_employee_id ?? null,
      target_employee_id: r.target_employee_id ?? null,
      collaboration_kind: r.collaboration_kind ?? null,
    }))
  const scalars: Partial<GoalPatchInput> = {
    ...(hasK("title") ? { title: snap.title } : {}),
    ...(hasK("description") ? { description: snap.description } : {}),
    ...(hasK("target_start") ? { target_start: snap.target_start } : {}),
    ...(hasK("target_end") ? { target_end: snap.target_end } : {}),
  }
  const hasChange =
    Object.keys(scalars).length > 0 ||
    delete_stage_ids.length > 0 ||
    delete_work_ids.length > 0 ||
    upsert_stages.length > 0 ||
    upsert_works.length > 0 ||
    upsert_relations.length > 0
  if (e && !hasChange) return null
  return {
    ...scalars,
    expected_revision: e?.afterRevision ?? cur.revision,
    extend_project_dates: true,
    delete_stage_ids,
    delete_work_ids,
    upsert_stages,
    upsert_works,
    ...(upsert_relations.length > 0 ? { upsert_relations } : {}),
  }
}

export function buildUndoEntryFromDiff(
  prev: GoalDetail,
  next: GoalDetail,
): UndoEntry {
  const ps = new Set(idList(prev.stages))
  const pw = new Set(
    (prev.works ?? []).filter((w) => !w.is_stage).map((w) => w.id),
  )
  const ns = new Set(idList(next.stages))
  const nw = new Set(
    (next.works ?? []).filter((w) => !w.is_stage).map((w) => w.id),
  )
  const prevSById = new Map(
    (prev.stages ?? []).filter((s) => s.id).map((s) => [s.id!, s]),
  )
  const prevWById = new Map(
    (prev.works ?? []).filter((w) => !w.is_stage).map((w) => [w.id, w]),
  )
  const goalKeys = (
    ["title", "description", "target_start", "target_end"] as const
  ).filter((k) => prev[k] !== next[k])
  return {
    prev,
    afterRevision: next.revision,
    goalKeys,
    createdS: idList(next.stages).filter((i) => !ps.has(i)),
    createdW: (next.works ?? [])
      .filter((w) => !w.is_stage && !pw.has(w.id))
      .map((w) => w.id),
    sIds: idList(prev.stages).filter(
      (i) =>
        !ns.has(i) ||
        JSON.stringify(prevSById.get(i)) !==
          JSON.stringify((next.stages ?? []).find((x) => x.id === i)),
    ),
    wIds: (prev.works ?? [])
      .filter(
        (w) =>
          !w.is_stage &&
          (!nw.has(w.id) ||
            JSON.stringify(prevWById.get(w.id)) !==
              JSON.stringify((next.works ?? []).find((x) => x.id === w.id))),
      )
      .map((w) => w.id),
  }
}

export function extractDraftGoalIdFromTurn(resp: TurnResponse): string | null {
  for (const m of resp.messages ?? []) {
    const href =
      m.type === "plan_card"
        ? m.link
        : m.type === "capacity_card"
          ? m.detail_link?.href
          : undefined
    const hit = href?.match(/\/plan\/goal\/([0-9a-f-]+)/i)?.[1]
    if (hit) return hit
  }
  return null
}

export async function runOneShotBotTurn(
  orgId: string,
  sessionId: string,
  body: TurnInput,
  signal?: AbortSignal,
): Promise<TurnResponse> {
  const req = await buildClientRequest(
    `/api/v1/bot/sessions/${encodeURIComponent(sessionId)}/turns?org_id=${encodeURIComponent(orgId)}`,
    { "Content-Type": "application/json" },
  )
  const res = await fetch(req.url, {
    method: "POST",
    headers: req.headers,
    body: JSON.stringify(body),
    signal,
  })
  if (!res.ok || !res.body) throw new Error(`Turn failed: ${res.status}`)
  const reader = res.body.getReader()
  const dec = new TextDecoder()
  let buf = ""
  let final: TurnResponse | undefined
  try {
    while (true) {
      const { value, done } = await reader.read()
      buf += dec.decode(value, { stream: !done })
      const lines = buf.split("\n")
      buf = lines.pop() ?? ""
      for (const ln of lines) {
        if (!ln.trim()) continue
        const ev = JSON.parse(ln) as {
          type: string
          message?: string
          response?: TurnResponse
        }
        if (ev.type === "error") throw new Error(ev.message || "Turn error")
        if (ev.type === "final") final = ev.response
      }
      if (done) break
    }
  } finally {
    await reader.cancel().catch(() => {})
  }
  if (!final) throw new Error("Missing final turn response")
  return final
}

export function validateDraftSendReadiness(
  works: readonly GoalWorkOut[],
  assessments: Record<string, WorkDraftAssessmentOut> | undefined,
  availReady = true,
) {
  const blockedWorks: GoalWorkOut[] = []
  const unconfirmedSprintWorks: GoalWorkOut[] = []
  const unassignedWorks: GoalWorkOut[] = []
  const missingAssessments: GoalWorkOut[] = []
  const map = assessments ?? {}
  for (const w of works.filter((x) => !x.is_stage)) {
    const a = map[w.id]
    const sp = (w.draft_spec ?? {}) as Record<string, unknown>
    const assigned =
      Boolean(sp.candidate_id) ||
      (Array.isArray(sp.assignments) && sp.assignments.length > 0)
    if (!assigned) unassignedWorks.push(w)
    else if (!availReady || !a) missingAssessments.push(w)
    if (a?.blocked_over_100) blockedWorks.push(w)
    else if (a?.needs_sprint_quota && sp.sprint_quota_confirmed !== true)
      unconfirmedSprintWorks.push(w)
  }
  return {
    blockedWorks,
    unconfirmedSprintWorks,
    unassignedWorks,
    missingAssessments,
  }
}
