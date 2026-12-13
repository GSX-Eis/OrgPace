import type {
  GoalCommitmentOut,
  GoalDetail,
  GoalStageOut,
  GoalSummary,
  GoalWorkOut,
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
