import type {
  GoalCommitmentOut,
  GoalDetail,
  GoalPatchInput,
  GoalStageOut,
  GoalSummary,
  GoalWorkOut,
  MentorRecommendationOut,
  WorkDraftAssessmentOut,
  WorkUpsertInput,
} from "@/client"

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
  if (!trimmed) return { title: "", description: "" }
  return {
    title: (trimmed.split(/[\n。；;]+/)[0] ?? "").trim().slice(0, 40),
    description: trimmed,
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
export const newLocalNodeId = () =>
  typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `${Date.now().toString(16).padStart(8, "0")}-0000-4000-8000-${Math.random().toString(16).slice(2, 14).padEnd(12, "0")}`

export const toWorkUpsert = (
  w: GoalWorkOut,
  over: Partial<WorkUpsertInput> = {},
): WorkUpsertInput => ({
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
  draft_spec: w.draft_spec ?? null,
  ...over,
})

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
  },
): Record<string, unknown> {
  const next = stripKeys(prevSpec, [
    ...MENTOR_FIELDS,
    "mentor_checked",
    "person_redacted",
    "sprint_quota_confirmed",
  ])
  next.candidate_id = c.employee_id
  next.candidate_name = c.display_name
  if (c.sprint_quota_confirmed) next.sprint_quota_confirmed = true
  if (c.default_mentor)
    Object.assign(next, mentorPatch(c.default_mentor), {
      mentor_checked: c.default_mentor.mentor_checked ?? true,
    })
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

export function buildGoalUndoPatch(
  cur: GoalDetail,
  snap: GoalDetail,
): GoalPatchInput {
  const sIds = new Set((snap.stages ?? []).map((s) => s.id).filter(Boolean))
  const wIds = new Set(
    (snap.works ?? []).filter((w) => !w.is_stage).map((w) => w.id),
  )
  return {
    title: snap.title,
    description: snap.description,
    target_start: snap.target_start,
    target_end: snap.target_end,
    extend_project_dates: true,
    delete_stage_ids: (cur.stages ?? [])
      .map((s) => s.id)
      .filter((id): id is string => Boolean(id) && !sIds.has(id)),
    delete_work_ids: (cur.works ?? [])
      .filter((w) => !w.is_stage && !wIds.has(w.id))
      .map((w) => w.id),
    upsert_stages: (snap.stages ?? [])
      .filter((s): s is GoalStageOut & { id: string } => Boolean(s.id))
      .map((s, idx) => ({
        id: s.id,
        title: s.title,
        stage_goal: s.stage_goal ?? "",
        window_start: s.window_start,
        window_end: s.window_end,
        sort_order: s.sort_order ?? idx,
      })),
    upsert_works: (snap.works ?? [])
      .filter((w) => !w.is_stage)
      .map((w) => toWorkUpsert(w)),
  }
}

export function validateDraftSendReadiness(
  works: readonly GoalWorkOut[],
  assessments: Record<string, WorkDraftAssessmentOut>,
) {
  const blockedWorks: GoalWorkOut[] = [],
    unconfirmedSprintWorks: GoalWorkOut[] = [],
    unassignedWorks: GoalWorkOut[] = []
  for (const w of works.filter((x) => !x.is_stage)) {
    const a = assessments[w.id],
      sp = (w.draft_spec ?? {}) as Record<string, unknown>
    if (
      !sp.candidate_id &&
      !(Array.isArray(sp.assignments) && sp.assignments.length > 0)
    )
      unassignedWorks.push(w)
    if (a?.blocked_over_100) blockedWorks.push(w)
    else if (a?.needs_sprint_quota && sp.sprint_quota_confirmed !== true)
      unconfirmedSprintWorks.push(w)
  }
  return { blockedWorks, unconfirmedSprintWorks, unassignedWorks }
}
