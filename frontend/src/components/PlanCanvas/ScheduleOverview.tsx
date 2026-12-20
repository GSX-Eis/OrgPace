import { useQuery, useQueryClient } from "@tanstack/react-query"
import { Link } from "@tanstack/react-router"
import { ChevronDown, ChevronRight, Lock, ShieldAlert } from "lucide-react"
import { Fragment, useMemo, useState } from "react"
import { useTranslation } from "react-i18next"
import {
  CollabService,
  type PatchOut,
  type PersonWeekLoad,
  type PlanChangeCard,
  type RedactedDepartmentSummaryOut,
  type SafeAlternativeOut,
  type ScheduleStageOut,
  type SessionMessage,
} from "@/client"
import { effectiveWeekCap } from "@/components/Capacity/shared"
import {
  WorkloadRingBadge,
  type WorkloadRingState,
} from "@/components/Capacity/WorkloadRingBadge"
import { resolveCappedRingState } from "@/components/Capacity/workloadMatrixHelpers"
import { CollabApprovalPanel } from "@/components/Collab/CollabApprovalPanel"
import {
  collabErrorMessage,
  collabKeys,
  localIsoDate,
} from "@/components/Collab/collabShared"
import {
  buildHref,
  type CollabSearchParams,
  type CommandCenterDestination,
} from "@/components/CommandCenter/contextRouting"
import {
  SideDrawer,
  WorkspacePage,
} from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { cn } from "@/lib/utils"
import {
  msgKey,
  OVERVIEW_SCOPE,
  PlanSideChat,
  sessionKey,
} from "./PlanSideChat"
import {
  AltPreviewPanel,
  type AltSource,
  CriticalPathRiskSection,
  DispatchRecordDrawer,
  DraftGroupDrawer,
  draftAltSource,
  draftSourceLabel,
  mergeDisplaced,
  proposalFromIds,
} from "./ScheduleRouteDrawers"

type OverviewView = "all" | "projects" | "people"
type MatrixFilter = "all" | "over_limit" | "elastic"

const DAY_MS = 86_400_000
const toMs = (iso: string) => new Date(`${iso}T00:00:00Z`).getTime()

const STAGE_CLS: Record<ScheduleStageOut["status"], string> = {
  completed: "bg-slate-200 text-slate-700",
  in_progress: "bg-blue-600 text-white font-medium",
  stuck: "bg-red-600 text-white font-medium",
  not_started: "border border-blue-200 bg-blue-100 text-blue-800",
}

function assignStageLanes(stages: readonly ScheduleStageOut[]) {
  const sorted = [...stages].sort(
    (a, b) =>
      a.window_start.localeCompare(b.window_start) ||
      a.window_end.localeCompare(b.window_end),
  )
  const laneEnds: string[] = []
  const placed = sorted.map((st) => {
    let lane = laneEnds.findIndex((end) => end < st.window_start)
    if (lane === -1) {
      lane = laneEnds.length
      laneEnds.push(st.window_end)
    } else {
      laneEnds[lane] = st.window_end
    }
    return { st, lane }
  })
  return { placed, laneCount: Math.max(1, laneEnds.length) }
}

const OP_REQUIRED = [
  "commitment_id",
  "person_id",
  "work_id",
  "allocation_percent",
  "start_date",
  "end_date",
]
const hasRedaction = (o: unknown): boolean =>
  Array.isArray(o)
    ? o.some(hasRedaction)
    : o !== null &&
      typeof o === "object" &&
      Object.entries(o).some(
        ([k, v]) =>
          (k === "person_redacted" && v === true) ||
          (["person_id", "source_id", "target_id"].includes(k) &&
            v === "redacted") ||
          hasRedaction(v),
      )
// Pending patches whose display ops were redacted or trimmed cannot be re-previewed.
const hasExecutableOps = (p: PatchOut) =>
  !p.has_redacted_cross_department &&
  Boolean(p.ops?.length) &&
  !hasRedaction(p.ops) &&
  (p.ops ?? []).every((op) => {
    const c = op.commitment as Record<string, unknown> | undefined
    return (
      op.op !== "upsert_commitment" ||
      (c && typeof c === "object" && OP_REQUIRED.every((k) => c[k] != null))
    )
  })

function resolveCellLoadState(cell: PersonWeekLoad): WorkloadRingState {
  // The backend tier already judges against the person's effective cap (leave
  // shrinks it below 100) and the org regular quota. >100% stays an absolute
  // lock; without a backend tier the same caps are applied here.
  if (cell.load_state === "unconfirmed" || cell.is_insufficient_data)
    return "unconfirmed"
  const total = cell.total_load_percent
  if (total > 100 || cell.load_state === "over_limit") return "over_limit"
  return (
    cell.load_state ??
    resolveCappedRingState(
      total,
      cell.regular_cap_percent,
      effectiveWeekCap(cell.elastic_cap_percent),
    )
  )
}

export function ScheduleOverview({
  orgId,
  selectedGoalId = "",
  activeTab = "",
  selectedPatchId = "",
  draftCardId = "",
  highlightedAuditId = "",
  onSearchChange,
  onNavigateCommandCenter,
}: {
  orgId: string
  selectedGoalId?: string
  activeTab?: string
  selectedPatchId?: string
  draftCardId?: string
  highlightedAuditId?: string
  onSearchChange: (next: CollabSearchParams) => void
  onNavigateCommandCenter: (dest: CommandCenterDestination) => void
}) {
  const { t } = useTranslation()
  const tt = (k: string, p?: Record<string, unknown>) =>
    p ? t(`collab.planCanvas.${k}`, p) : t(`collab.planCanvas.${k}`)
  const qc = useQueryClient()
  const [view, setView] = useState<OverviewView>(
    activeTab === "workload" ? "people" : "all",
  )
  const [matrixFilter, setMatrixFilter] = useState<MatrixFilter>("all")
  const [collapsedDepts, setCollapsedDepts] = useState<Record<string, boolean>>(
    {},
  )
  const [redactedNoticeDept, setRedactedNoticeDept] = useState<string | null>(
    null,
  )
  const [borrowDept, setBorrowDept] =
    useState<RedactedDepartmentSummaryOut | null>(null)
  const [criticalModalOpen, setCriticalModalOpen] = useState(false)
  const [overCell, setOverCell] = useState<{
    name: string
    week: string
    cap: number
  } | null>(null)
  const [pickedAlt, setPickedAlt] = useState<{
    alt: SafeAlternativeOut
    src: AltSource | null
  } | null>(null)

  const goalsQ = useQuery({
    queryKey: collabKeys.goals(orgId),
    queryFn: () =>
      CollabService.listCollabGoals({
        path: { org_id: orgId },
        query: { plan_scope: true },
      }).then((r) => r.data),
  })

  const { windowStart, windowEnd } = useMemo(() => {
    const defaultStart = localIsoDate(-7)
    const defaultEnd = localIsoDate(49)
    const activeGoals = (goalsQ.data ?? []).filter(
      (g) => g.status !== "cancelled",
    )
    if (!activeGoals.length)
      return { windowStart: defaultStart, windowEnd: defaultEnd }
    const sortedStarts = [
      defaultStart,
      ...activeGoals.map((g) => g.target_start),
    ].sort()
    const sortedEnds = [
      defaultEnd,
      ...activeGoals.map((g) => g.target_end),
    ].sort()
    return {
      windowStart: sortedStarts[0],
      windowEnd: sortedEnds[sortedEnds.length - 1],
    }
  }, [goalsQ.data])

  const scheduleQ = useQuery({
    queryKey: ["collab", orgId, "schedule-overview", windowStart, windowEnd],
    enabled: !goalsQ.isPending,
    queryFn: () =>
      CollabService.readScheduleOutput({
        path: { org_id: orgId },
        query: { window_start: windowStart, window_end: windowEnd },
      }).then((r) => r.data),
  })

  const workloadStart = useMemo(() => localIsoDate(-7), [])
  const workloadEnd = useMemo(() => localIsoDate(56), [])
  // The server builds department summaries for the Monday of the window's first week.
  const workloadWeek = useMemo(() => {
    const d = new Date(`${workloadStart}T00:00:00Z`)
    d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7))
    return d.toISOString().slice(0, 10)
  }, [workloadStart])
  const workloadQ = useQuery({
    queryKey: [
      "collab",
      orgId,
      "workload-overview",
      workloadStart,
      workloadEnd,
    ],
    queryFn: () =>
      CollabService.readWorkloadOutput({
        path: { org_id: orgId },
        query: { window_start: workloadStart, window_end: workloadEnd },
      }).then((r) => r.data),
  })

  const pendingPatchesQ = useQuery({
    queryKey: ["collab", orgId, "patches", "pending"],
    queryFn: () =>
      CollabService.listCollabPatches({
        path: { org_id: orgId },
        query: { status: "pending" },
      }).then((r) => r.data),
  })

  const draftPreviewQ = useQuery({
    queryKey: ["collab", orgId, "draft-preview", draftCardId] as const,
    queryFn: () =>
      CollabService.previewCollabDraftCard({
        path: { org_id: orgId, card_id: draftCardId },
      }).then((r) => r.data),
    enabled: Boolean(draftCardId),
    retry: false,
  })
  const draftPreview = draftCardId ? draftPreviewQ.data : undefined
  const draftCardQ = useQuery({
    queryKey: ["collab", orgId, "draft-card", draftCardId] as const,
    queryFn: () =>
      CollabService.getCollabDraftCard({
        path: { org_id: orgId, card_id: draftCardId },
      }).then((r) => r.data),
    enabled: Boolean(draftCardId),
    retry: false,
  })
  // Read-only view of the side chat's own cache (no extra request).
  const sideSessionQ = useQuery<string>({
    queryKey: sessionKey(orgId, OVERVIEW_SCOPE),
    enabled: false,
  })
  const sideMsgsQ = useQuery<Pick<SessionMessage, "role" | "payload">[]>({
    queryKey: msgKey(orgId, OVERVIEW_SCOPE, sideSessionQ.data ?? ""),
    enabled: false,
  })

  const approvalsOpen = activeTab === "approvals" || Boolean(selectedPatchId)
  const detailQ = useQuery({
    queryKey: collabKeys.goal(orgId, selectedGoalId),
    enabled: approvalsOpen && Boolean(selectedGoalId),
    queryFn: () =>
      CollabService.getCollabGoalDetail({
        path: { org_id: orgId, goal_id: selectedGoalId },
      }).then((r) => r.data),
  })

  const invalidateOverview = async () => {
    await qc.invalidateQueries({ queryKey: collabKeys.all(orgId) })
  }

  const projects = useMemo(() => {
    const stageMap = scheduleQ.data?.goal_stages ?? {}
    return (goalsQ.data ?? [])
      .filter((g) => g.status !== "cancelled")
      .map((g) => ({
        goalId: g.id,
        title: g.title,
        start: g.target_start,
        end: g.target_end,
        status: g.status,
        stages: stageMap[g.id] ?? [],
      }))
  }, [goalsQ.data, scheduleQ.data])

  const axis = useMemo(() => {
    if (!projects.length) return null
    const minMs = Math.min(
      ...projects
        .flatMap((p) => [p.start, ...p.stages.map((s) => s.window_start)])
        .map(toMs),
    )
    const maxMs = Math.max(
      ...projects
        .flatMap((p) => [p.end, ...p.stages.map((s) => s.window_end)])
        .map(toMs),
    )
    const spanDays = Math.max(1, Math.round((maxMs - minMs) / DAY_MS) + 1)
    const ticks = Array.from({ length: 5 }, (_, i) =>
      new Date(minMs + Math.round((i * (spanDays - 1)) / 4) * DAY_MS)
        .toISOString()
        .slice(5, 10),
    )
    return { minMs, spanDays, ticks }
  }, [projects])

  const heatmap = useMemo(() => {
    const weeks = workloadQ.data?.person_weeks ?? []
    const names = workloadQ.data?.person_names ?? {}
    const deptPaths = workloadQ.data?.person_department_paths ?? {}
    const deptIds = workloadQ.data?.person_department_ids ?? {}
    const weekCols = Array.from(new Set(weeks.map((w) => w.week_start)))
      .sort()
      .slice(0, 8)
    const peopleIds = Array.from(new Set(weeks.map((w) => w.person_id))).sort(
      (a, b) => (names[a] ?? a).localeCompare(names[b] ?? b),
    )
    const cellMap = new Map<string, PersonWeekLoad>()
    for (const w of weeks) cellMap.set(`${w.person_id}:${w.week_start}`, w)
    const fallbackDept = t("collab.planCanvas.scheduleDeptUnassigned")
    const groupMap = new Map<string, { label: string; people: string[] }>()
    const pStates = new Map<string, Set<WorkloadRingState>>()
    let totalOverloadPeople = 0
    let totalElasticPeople = 0
    for (const pid of peopleIds) {
      const st = new Set<WorkloadRingState>()
      for (const wk of weekCols) {
        const c = cellMap.get(`${pid}:${wk}`)
        if (c) st.add(resolveCellLoadState(c))
      }
      pStates.set(pid, st)
      if (st.has("over_limit")) totalOverloadPeople += 1
      if (st.has("elastic")) totalElasticPeople += 1
      const label = deptPaths[pid]?.length
        ? deptPaths[pid].join(" › ")
        : (deptIds[pid] ?? fallbackDept)
      const g = groupMap.get(label) ?? { label, people: [] }
      g.people.push(pid)
      groupMap.set(label, g)
    }
    const groups = Array.from(groupMap.values())
      .sort((a, b) => a.label.localeCompare(b.label))
      .map((g) => {
        const visiblePeople =
          matrixFilter === "all"
            ? g.people
            : g.people.filter((pid) => pStates.get(pid)?.has(matrixFilter))
        let pctSum = 0,
          pctCount = 0,
          overloadCount = 0,
          elasticCount = 0,
          holdCount = 0
        for (const pid of g.people) {
          const st = pStates.get(pid)
          if (st?.has("over_limit")) overloadCount += 1
          else if (st?.has("elastic")) elasticCount += 1
          for (const wk of weekCols) {
            const c = cellMap.get(`${pid}:${wk}`)
            if (!c) continue
            if (!c.is_insufficient_data) {
              pctSum += c.total_load_percent
              pctCount += 1
            }
            if ((c.hold_percent ?? 0) > 0) holdCount += 1
          }
        }
        return {
          ...g,
          visiblePeople,
          avgPct: pctCount ? Math.round(pctSum / pctCount) : 0,
          overloadCount,
          elasticCount,
          holdCount,
        }
      })
      .filter((g) => g.visiblePeople.length > 0)
    return {
      weekCols,
      peopleIds,
      names,
      cellMap,
      groups,
      totalOverloadPeople,
      totalElasticPeople,
      redactedSummaries: workloadQ.data?.redacted_department_summaries ?? [],
    }
  }, [workloadQ.data, matrixFilter, t])

  const criticalLock = useMemo(() => {
    const patches = pendingPatchesQ.data ?? []
    // Pending cards in the shared side-chat cache (incl. plain AI replies).
    const cards = (sideMsgsQ.data ?? [])
      .flatMap((e) => ("messages" in e.payload ? e.payload.messages : []))
      .filter(
        (m): m is PlanChangeCard & { type: "plan_change_card" } =>
          m.type === "plan_change_card" &&
          (m.status ?? "pending") === "pending",
      )
    const displaced = mergeDisplaced([
      ...patches.map((p) => p.displaced_projects),
      draftPreview?.displaced_projects,
      ...cards.map((c) => c.displaced_projects),
    ])
    const alts = new Map<
      string,
      { alt: SafeAlternativeOut; src: AltSource | null; sourceLabel?: string }
    >()
    const uniq = (xs: readonly (string | undefined)[]) => [
      ...new Set(xs.filter((x): x is string => Boolean(x))),
    ]
    const patchLabel = (p: PatchOut) =>
      p.goal_title?.trim() || p.new_goal?.title?.trim() || p.goal_id || p.id
    const addAlts = (
      list: readonly SafeAlternativeOut[] | undefined,
      src: AltSource | null,
      scope: string,
      sourceLabel?: string,
    ) => {
      for (const alt of list ?? []) {
        // A candidate belongs to the proposal that recommends it: the same
        // person under two proposals stays two entries, each with its own source.
        const k = `${scope}|${alt.kind}:${alt.employee_id ?? ""}:${alt.department_id ?? ""}`
        if (!alts.has(k)) alts.set(k, { alt, src, sourceLabel })
      }
    }
    // Linked patches preview as one group, standalone ones as a single patch.
    const groups = new Map<string, PatchOut[]>()
    for (const p of patches) {
      const gid = p.patch_group_id
      if (gid) groups.set(gid, [...(groups.get(gid) ?? []), p])
      else
        addAlts(
          p.safe_alternatives,
          hasExecutableOps(p)
            ? {
                goalId: p.goal_id,
                newGoal: p.new_goal,
                ops: p.ops,
                allowElastic: p.allow_elastic,
                fromIds: proposalFromIds([p]),
              }
            : null,
          `patch:${p.id}`,
          patchLabel(p),
        )
    }
    for (const [gid, g] of groups) {
      const src: AltSource | null = g.every(
        (p) =>
          hasExecutableOps(p) && (p.group_members?.length ?? 0) <= g.length,
      )
        ? {
            members: g.map((p) => ({
              goal_id: p.goal_id,
              new_goal: p.new_goal,
              ops: p.ops ?? [],
            })),
            allowElastic: g.some((p) => p.allow_elastic),
            sourcePatchGroupId: gid,
            fromIds: proposalFromIds(g),
          }
        : null
      const label =
        uniq([
          ...g.map((p) => p.goal_title?.trim() || p.new_goal?.title?.trim()),
          ...g.flatMap((p) =>
            (p.group_members ?? []).map((m) => m.goal_title?.trim()),
          ),
        ]).join(" / ") ||
        uniq(g.map(patchLabel)).join(" / ") ||
        gid
      for (const p of g)
        addAlts(p.safe_alternatives, src, `group:${gid}`, label)
    }
    addAlts(
      draftPreview?.safe_alternatives,
      draftCardQ.data && draftPreview
        ? draftAltSource(draftCardQ.data, draftPreview)
        : null,
      "draft",
      draftSourceLabel(draftCardQ.data),
    )
    for (const [i, c] of cards.entries())
      addAlts(
        c.safe_alternatives,
        null,
        `card:${c.card_id ?? i}`,
        c.title?.trim() || c.goal_id || undefined,
      )
    return {
      displaced,
      alternatives: [...alts.values()],
      peopleNames: new Set(
        displaced.flatMap((d) => d.affected_employee_names ?? []),
      ),
      missingGoalOwner: displaced.some(
        (d) => d.goal_owner_approval_missing !== false,
      ),
    }
  }, [pendingPatchesQ.data, draftPreview, draftCardQ.data, sideMsgsQ.data])

  const borrowableDepts = heatmap.redactedSummaries.filter(
    (d) => (d.available_borrow_count ?? 0) > 0,
  )

  const gotoBorrow = (departmentId?: string | null) => {
    if (!departmentId) return
    const search = {
      tab: "workload",
      borrowFrom: departmentId,
      borrowWeek: workloadWeek,
      draft: draftCardId || undefined,
    }
    onNavigateCommandCenter({
      to: "/plan/schedule",
      search: search as CollabSearchParams,
      href: buildHref("/plan/schedule", search),
    })
  }

  const allCollapsed =
    heatmap.groups.length > 0 &&
    heatmap.groups.every((g) => Boolean(collapsedDepts[g.label]))
  const toggleAllGroups = () => {
    const next: Record<string, boolean> = {}
    for (const g of heatmap.groups) next[g.label] = !allCollapsed
    setCollapsedDepts(next)
  }

  const posStyle = (start: string, end: string) => {
    if (!axis) return { left: "0%", width: "100%" }
    const l = Math.max(0, Math.round((toMs(start) - axis.minMs) / DAY_MS))
    const d = Math.max(1, Math.round((toMs(end) - toMs(start)) / DAY_MS) + 1)
    const leftPct = (l / axis.spanDays) * 100
    const widthPct = Math.min(100 - leftPct, (d / axis.spanDays) * 100)
    return { left: `${leftPct}%`, width: `${Math.max(widthPct, 4)}%` }
  }

  return (
    <WorkspacePage
      className="p-3 md:p-4"
      data-collab-goal={selectedGoalId || undefined}
      data-collab-tab={activeTab || undefined}
      data-collab-patch={selectedPatchId || undefined}
    >
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0 space-y-4">
          <header className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h1 className="font-semibold text-base text-foreground">
                {t("collab.planCanvas.scheduleTitle")}
              </h1>
              <p className="text-muted-foreground text-xs">
                {t("collab.planCanvas.scheduleSubtitle")}
              </p>
            </div>
            <div className="flex items-center gap-1 rounded-md border border-surface-border bg-surface p-0.5">
              {(
                [
                  ["all", "collab.planCanvas.scheduleTabAll"],
                  ["projects", "collab.planCanvas.scheduleTabByProject"],
                  ["people", "collab.planCanvas.scheduleTabByPerson"],
                ] as const
              ).map(([key, labelKey]) => (
                <Button
                  key={key}
                  type="button"
                  size="sm"
                  variant={view === key ? "default" : "ghost"}
                  className="h-7 px-2.5 text-xs"
                  onClick={() => setView(key)}
                >
                  {t(labelKey)}
                </Button>
              ))}
            </div>
          </header>

          {(goalsQ.isPending || scheduleQ.isPending || workloadQ.isPending) && (
            <ProfileLoading />
          )}
          {(goalsQ.isError || scheduleQ.isError || workloadQ.isError) && (
            <ProfileError
              retry={() => {
                void goalsQ.refetch()
                void scheduleQ.refetch()
                void workloadQ.refetch()
              }}
            />
          )}

          {criticalLock.displaced.length > 0 && (
            <div
              role="alert"
              data-testid="schedule-critical-path-banner"
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border-2 border-red-500/70 bg-red-50 px-3 py-2.5 text-xs text-red-900 dark:bg-red-950/40 dark:text-red-100"
            >
              <div className="flex min-w-0 items-start gap-2">
                <ShieldAlert className="mt-0.5 size-4 shrink-0 text-red-600" />
                <div className="space-y-1.5">
                  {criticalLock.displaced.map((d) => (
                    <div key={d.goal_id} className="space-y-0.5">
                      <p className="font-semibold">
                        {tt("scheduleCriticalBannerTitle", {
                          people:
                            (d.affected_employee_names ?? []).join("、") ||
                            t("collab.unknownProposer"),
                          project: d.project_name,
                        })}
                      </p>
                      <p className="text-[11px]">
                        {tt("scheduleCriticalDelay", {
                          days: d.delay_workdays ?? 0,
                        })}
                        {d.goal_owner_approval_missing !== false
                          ? ` · ${tt("scheduleCriticalMissingOwner", { owner: d.goal_owner_name ?? t("collab.labels.goal_owner") })}`
                          : ""}
                      </p>
                    </div>
                  ))}
                </div>
              </div>
              <Button
                type="button"
                size="sm"
                variant="destructive"
                data-testid="schedule-critical-path-open-btn"
                className="h-7 px-2.5 text-xs"
                onClick={() => setCriticalModalOpen(true)}
              >
                {tt("scheduleCriticalOpenBtn")}
              </Button>
            </div>
          )}

          {view !== "people" && !goalsQ.isPending && !scheduleQ.isPending && (
            <section
              data-testid="schedule-project-timeline"
              className="space-y-2 rounded-lg border border-surface-border bg-surface p-3 text-xs"
            >
              {projects.length === 0 || !axis ? (
                <p className="py-4 text-center text-muted-foreground">
                  {t("collab.planCanvas.scheduleEmptyProjects")}
                </p>
              ) : (
                <>
                  <div className="flex items-center border-b pb-1.5 text-[11px] text-muted-foreground">
                    <span className="w-36 shrink-0 font-medium">
                      {t("collab.planCanvas.colProject")}
                    </span>
                    <div className="flex flex-1 justify-between">
                      {axis.ticks.map((tk, i) => (
                        <span key={`${tk}-${i}`}>{tk}</span>
                      ))}
                    </div>
                  </div>
                  {projects.map((p) => {
                    const fallback: ScheduleStageOut = {
                      id: null,
                      title: p.title,
                      window_start: p.start,
                      window_end: p.end,
                      status:
                        p.status === "completed" ? "completed" : "not_started",
                    }
                    const { placed, laneCount } = assignStageLanes(
                      p.stages.length ? p.stages : [fallback],
                    )
                    return (
                      <div
                        key={p.goalId}
                        className="flex items-center gap-2 py-1"
                      >
                        <Link
                          to="/plan/goal/$goalId"
                          params={{ goalId: p.goalId }}
                          className="w-36 shrink-0 truncate font-medium text-foreground hover:underline"
                        >
                          {p.title}
                        </Link>
                        <div
                          style={{
                            height: `${Math.max(28, laneCount * 24 + 4)}px`,
                          }}
                          className="relative flex-1 rounded bg-muted/40"
                        >
                          {placed.map(({ st, lane }, idx) => (
                            <button
                              key={st.id ?? `${p.goalId}-${idx}`}
                              type="button"
                              data-stage-status={st.status}
                              title={`${st.title} (${st.window_start} ~ ${st.window_end})`}
                              onClick={() =>
                                onNavigateCommandCenter({
                                  to: "/plan/goal/$goalId",
                                  params: { goalId: p.goalId },
                                  href: buildHref(
                                    `/plan/goal/${encodeURIComponent(p.goalId)}`,
                                  ),
                                })
                              }
                              style={{
                                ...posStyle(st.window_start, st.window_end),
                                top: `${lane * 24 + 4}px`,
                              }}
                              className={cn(
                                "absolute h-5 truncate rounded px-1.5 text-left text-[11px] leading-5",
                                STAGE_CLS[st.status],
                              )}
                            >
                              {st.title}
                            </button>
                          ))}
                        </div>
                      </div>
                    )
                  })}
                </>
              )}
            </section>
          )}

          {view !== "projects" && !workloadQ.isPending && (
            <section
              data-testid="schedule-person-heatmap"
              className="space-y-2.5 rounded-lg border border-surface-border bg-surface p-3 text-xs"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="font-semibold text-foreground text-xs">
                  {tt("scheduleByPersonHeading")}
                </h2>
                <div className="flex flex-wrap items-center gap-1.5">
                  {(
                    [
                      ["all", tt("scheduleFilterAll")],
                      [
                        "over_limit",
                        tt("scheduleFilterOverload", {
                          count: heatmap.totalOverloadPeople,
                        }),
                      ],
                      [
                        "elastic",
                        tt("scheduleFilterElastic", {
                          count: heatmap.totalElasticPeople,
                        }),
                      ],
                    ] as const
                  ).map(([key, label]) => (
                    <Button
                      key={key}
                      type="button"
                      size="sm"
                      variant={matrixFilter === key ? "default" : "outline"}
                      data-testid={`schedule-filter-${key}`}
                      className="h-6 px-2 text-[11px]"
                      onClick={() => setMatrixFilter(key)}
                    >
                      {label}
                    </Button>
                  ))}
                  {heatmap.groups.length > 0 && (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      data-testid="schedule-toggle-collapse-all"
                      className="h-6 px-2 text-[11px]"
                      onClick={toggleAllGroups}
                    >
                      {allCollapsed
                        ? tt("scheduleExpandAll")
                        : tt("scheduleCollapseAll")}
                    </Button>
                  )}
                </div>
              </div>
              {heatmap.peopleIds.length === 0 &&
              heatmap.redactedSummaries.length === 0 ? (
                <p className="py-4 text-center text-muted-foreground">
                  {tt("scheduleEmptyPeople")}
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-xs">
                    <thead>
                      <tr className="border-b text-muted-foreground">
                        <th className="py-1.5 pr-3 text-left font-medium">
                          {tt("scheduleTabByPerson")}
                        </th>
                        {heatmap.weekCols.map((wk) => (
                          <th
                            key={wk}
                            className="px-1.5 py-1.5 text-center font-medium tabular-nums"
                          >
                            {wk.slice(5)}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {heatmap.groups.map((grp) => {
                        const isCollapsed = Boolean(collapsedDepts[grp.label])
                        return (
                          <Fragment key={grp.label}>
                            <tr
                              data-testid={`schedule-dept-group-${grp.label}`}
                              className="border-b bg-muted/40"
                            >
                              <td
                                colSpan={heatmap.weekCols.length + 1}
                                className="px-2 py-1.5"
                              >
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <button
                                    type="button"
                                    data-testid={`schedule-dept-toggle-${grp.label}`}
                                    className="inline-flex items-center gap-1 font-semibold text-foreground"
                                    onClick={() =>
                                      setCollapsedDepts((p) => ({
                                        ...p,
                                        [grp.label]: !p[grp.label],
                                      }))
                                    }
                                  >
                                    {isCollapsed ? (
                                      <ChevronRight className="size-3.5" />
                                    ) : (
                                      <ChevronDown className="size-3.5" />
                                    )}
                                    <span>{grp.label}</span>
                                    <span className="font-normal text-[11px] text-muted-foreground">
                                      (
                                      {tt("scheduleDeptEmployees", {
                                        count: grp.people.length,
                                      })}
                                      )
                                    </span>
                                  </button>
                                  <div className="flex flex-wrap items-center gap-1 text-[11px] tabular-nums">
                                    <Badge variant="secondary">
                                      {tt("scheduleDeptAvg", {
                                        pct: grp.avgPct,
                                      })}
                                    </Badge>
                                    {grp.overloadCount > 0 && (
                                      <Badge variant="destructive">
                                        {tt("scheduleDeptOverload", {
                                          count: grp.overloadCount,
                                        })}
                                      </Badge>
                                    )}
                                    {grp.elasticCount > 0 && (
                                      <Badge className="bg-amber-100 text-amber-800 hover:bg-amber-100">
                                        {tt("scheduleDeptElastic", {
                                          count: grp.elasticCount,
                                        })}
                                      </Badge>
                                    )}
                                    {grp.holdCount > 0 && (
                                      <Badge className="bg-sky-100 text-sky-800 hover:bg-sky-100">
                                        {tt("scheduleDeptHold", {
                                          count: grp.holdCount,
                                        })}
                                      </Badge>
                                    )}
                                  </div>
                                </div>
                              </td>
                            </tr>
                            {!isCollapsed &&
                              grp.visiblePeople.map((pid) => {
                                const displayName = heatmap.names[pid] ?? pid
                                return (
                                  <tr
                                    key={pid}
                                    className="border-b last:border-b-0"
                                  >
                                    <td className="whitespace-nowrap py-1.5 pr-3 font-medium text-foreground">
                                      <div className="inline-flex items-center gap-1.5">
                                        <span>{displayName}</span>
                                        {criticalLock.peopleNames.has(
                                          displayName,
                                        ) && (
                                          <button
                                            type="button"
                                            data-testid={`schedule-critical-path-badge-${pid}`}
                                            className="rounded border border-red-300 bg-red-50 px-1.5 py-0.5 font-medium text-[10px] text-red-700 hover:bg-red-100"
                                            onClick={() =>
                                              setCriticalModalOpen(true)
                                            }
                                          >
                                            {tt("scheduleCriticalTag")}
                                          </button>
                                        )}
                                      </div>
                                    </td>
                                    {heatmap.weekCols.map((wk) => {
                                      const cell = heatmap.cellMap.get(
                                        `${pid}:${wk}`,
                                      )
                                      return (
                                        <td
                                          key={wk}
                                          className="p-1 text-center"
                                          title={
                                            cell?.is_overloaded &&
                                            cell.total_load_percent <= 100
                                              ? tt("scheduleOverCapHint")
                                              : undefined
                                          }
                                        >
                                          {cell ? (
                                            <button
                                              type="button"
                                              data-testid={`schedule-cell-${pid}-${wk}`}
                                              disabled={
                                                resolveCellLoadState(cell) !==
                                                "over_limit"
                                              }
                                              className="disabled:cursor-default"
                                              onClick={() =>
                                                setOverCell({
                                                  name: displayName,
                                                  week: wk,
                                                  cap: effectiveWeekCap(
                                                    cell.elastic_cap_percent,
                                                  ),
                                                })
                                              }
                                            >
                                              <WorkloadRingBadge
                                                percent={
                                                  cell.is_insufficient_data
                                                    ? null
                                                    : cell.total_load_percent
                                                }
                                                holdPercent={
                                                  cell.hold_percent ?? 0
                                                }
                                                loadState={resolveCellLoadState(
                                                  cell,
                                                )}
                                                size={38}
                                              />
                                            </button>
                                          ) : (
                                            <span className="text-muted-foreground">
                                              —
                                            </span>
                                          )}
                                        </td>
                                      )
                                    })}
                                  </tr>
                                )
                              })}
                          </Fragment>
                        )
                      })}
                      {heatmap.redactedSummaries.map((s) => (
                        <tr
                          key={s.department_id}
                          data-testid={`schedule-redacted-dept-row-${s.department_id}`}
                          className="border-b bg-slate-50/80 dark:bg-slate-900/40"
                        >
                          <td
                            colSpan={heatmap.weekCols.length + 1}
                            className="px-2 py-2"
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <button
                                type="button"
                                data-testid={`schedule-redacted-lock-${s.department_id}`}
                                className="inline-flex items-center gap-1.5 text-left text-muted-foreground hover:text-foreground"
                                onClick={() =>
                                  setRedactedNoticeDept((p) =>
                                    p === s.department_id
                                      ? null
                                      : s.department_id,
                                  )
                                }
                              >
                                <Lock className="size-3.5 shrink-0" />
                                <span className="font-medium text-foreground">
                                  {tt("scheduleRedactedDeptPrefix")} ›{" "}
                                  {s.department_path?.length
                                    ? s.department_path.join(" › ")
                                    : s.department_name}
                                </span>
                                <span className="text-[11px]">
                                  (
                                  {tt("scheduleDeptEmployees", {
                                    count: s.employee_count ?? 0,
                                  })}{" "}
                                  · {tt("scheduleRedactedDeptSuffix")})
                                </span>
                              </button>
                              <div className="flex flex-wrap items-center gap-1.5 text-[11px] tabular-nums">
                                {s.load_min_percent != null &&
                                  s.load_max_percent != null && (
                                    <Badge variant="outline">
                                      {tt("scheduleRedactedRange", {
                                        min: s.load_min_percent,
                                        max: s.load_max_percent,
                                      })}
                                    </Badge>
                                  )}
                                <Badge variant="secondary">
                                  {tt("scheduleRedactedBorrowCount", {
                                    count: s.available_borrow_count ?? 0,
                                  })}
                                </Badge>
                                <Button
                                  type="button"
                                  size="sm"
                                  variant="outline"
                                  data-testid={`schedule-borrow-btn-${s.department_id}`}
                                  className="h-6 px-2 text-[11px]"
                                  onClick={() => setBorrowDept(s)}
                                >
                                  {tt("scheduleBorrowBtn")}
                                </Button>
                              </div>
                            </div>
                            {redactedNoticeDept === s.department_id && (
                              <p
                                role="status"
                                data-testid="schedule-redacted-notice"
                                className="mt-1 text-[11px] text-muted-foreground"
                              >
                                {tt("scheduleRedactedLockedNotice")}
                              </p>
                            )}
                          </td>
                        </tr>
                      ))}
                      {workloadQ.data?.has_redacted_cross_department &&
                        heatmap.redactedSummaries.length === 0 && (
                          <tr
                            data-testid="schedule-redacted-fallback-row"
                            className="border-b bg-slate-50/80 dark:bg-slate-900/40"
                          >
                            <td
                              colSpan={heatmap.weekCols.length + 1}
                              className="px-2 py-2 text-[11px] text-muted-foreground"
                            >
                              <span className="inline-flex items-center gap-1.5">
                                <Lock className="size-3.5 shrink-0" />
                                {t("collab.redactedPerson")}
                              </span>
                            </td>
                          </tr>
                        )}
                    </tbody>
                  </table>
                </div>
              )}
              <p className="text-[11px] text-muted-foreground">
                {tt("scheduleHeatmapLegend")}
              </p>
            </section>
          )}
        </div>

        <PlanSideChat
          orgId={orgId}
          conflictAlerts={scheduleQ.data?.conflict_alerts ?? []}
          onScheduleMutated={invalidateOverview}
        />
      </div>

      {draftCardId ? (
        <DraftGroupDrawer
          orgId={orgId}
          draftCardId={draftCardId}
          onClose={() => onSearchChange({})}
          onBorrowDepartment={gotoBorrow}
          onSubmitted={async (goal, patch) => {
            await invalidateOverview()
            onSearchChange(
              goal || patch
                ? {
                    ...(goal ? { goal } : {}),
                    tab: "approvals",
                    ...(patch ? { patch } : {}),
                  }
                : {},
            )
          }}
        />
      ) : highlightedAuditId ? (
        <DispatchRecordDrawer
          orgId={orgId}
          highlightedAuditId={highlightedAuditId}
          onClose={() => onSearchChange({})}
        />
      ) : approvalsOpen ? (
        <SideDrawer
          open
          modal={false}
          showOverlay={false}
          onOpenChange={(o) => !o && onSearchChange({})}
          title={t("inbox.heading")}
        >
          <CollabApprovalPanel
            orgId={orgId}
            goalId={selectedGoalId || undefined}
            highlightPatchId={selectedPatchId}
            goalDetail={detailQ.data}
            formatError={(err) =>
              collabErrorMessage(err, t) ?? t("common.errors.fallback")
            }
            onRefresh={invalidateOverview}
          />
        </SideDrawer>
      ) : null}

      <Dialog
        open={Boolean(borrowDept)}
        onOpenChange={(o) => !o && setBorrowDept(null)}
      >
        <DialogContent data-testid="schedule-borrow-dialog" className="text-xs">
          <DialogHeader>
            <DialogTitle className="text-sm">
              {tt("scheduleBorrowDialogTitle", {
                dept: borrowDept?.department_name ?? "",
              })}
            </DialogTitle>
          </DialogHeader>
          {borrowDept && (
            <div className="space-y-2.5">
              {borrowableDepts.length > 1 &&
                borrowableDepts.some(
                  (d) => d.department_id === borrowDept.department_id,
                ) && (
                  <select
                    data-testid="schedule-borrow-dept-select"
                    aria-label={tt("scheduleBorrowPick")}
                    value={borrowDept.department_id}
                    className="w-full rounded-md border bg-background px-2 py-1"
                    onChange={(e) =>
                      setBorrowDept(
                        borrowableDepts.find(
                          (d) => d.department_id === e.target.value,
                        ) ?? borrowDept,
                      )
                    }
                  >
                    {borrowableDepts.map((d) => (
                      <option key={d.department_id} value={d.department_id}>
                        {d.department_name} ·{" "}
                        {tt("scheduleRedactedBorrowCount", {
                          count: d.available_borrow_count ?? 0,
                        })}
                      </option>
                    ))}
                  </select>
                )}
              <div className="flex flex-wrap gap-1.5 tabular-nums">
                {borrowDept.load_min_percent != null &&
                  borrowDept.load_max_percent != null && (
                    <Badge variant="outline">
                      {tt("scheduleRedactedRange", {
                        min: borrowDept.load_min_percent,
                        max: borrowDept.load_max_percent,
                      })}
                    </Badge>
                  )}
                <Badge variant="secondary">
                  {tt("scheduleRedactedBorrowCount", {
                    count: borrowDept.available_borrow_count ?? 0,
                  })}
                </Badge>
              </div>
              <p className="rounded-md border border-amber-200 bg-amber-50 p-2.5 text-amber-900">
                {tt("scheduleBorrowDualSign")}
              </p>
              <p className="text-muted-foreground">
                {tt("scheduleRedactedLockedNotice")}
              </p>
            </div>
          )}
          <DialogFooter>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => setBorrowDept(null)}
            >
              {t("common.actions.cancel")}
            </Button>
            <Button
              type="button"
              size="sm"
              onClick={() => {
                gotoBorrow(borrowDept?.department_id)
                setBorrowDept(null)
              }}
            >
              {tt("scheduleBorrowGotoPlan")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={Boolean(overCell)}
        onOpenChange={(o) => !o && setOverCell(null)}
      >
        <DialogContent
          data-testid="schedule-over-limit-dialog"
          className="text-xs"
        >
          <DialogHeader>
            <DialogTitle className="text-sm text-red-700">
              {tt("scheduleOverLimitTitle", {
                name: overCell?.name ?? "",
                week: overCell?.week ?? "",
              })}
            </DialogTitle>
          </DialogHeader>
          <p>{tt("scheduleOverLimitBody", { cap: overCell?.cap ?? 100 })}</p>
          <DialogFooter>
            <Button
              type="button"
              size="sm"
              variant="outline"
              data-testid="schedule-over-limit-adjust-btn"
              onClick={() => {
                setOverCell(null)
                onNavigateCommandCenter({
                  to: "/plan",
                  href: buildHref("/plan"),
                })
              }}
            >
              {tt("scheduleOverLimitAdjust")}
            </Button>
            <Button
              type="button"
              size="sm"
              data-testid="schedule-over-limit-borrow-btn"
              disabled={borrowableDepts.length === 0}
              onClick={() => {
                setOverCell(null)
                setBorrowDept(borrowableDepts[0] ?? null)
              }}
            >
              {tt("scheduleBorrowBtn")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={criticalModalOpen} onOpenChange={setCriticalModalOpen}>
        <DialogContent
          data-testid="schedule-critical-path-modal"
          className="max-w-lg text-xs"
        >
          <DialogHeader>
            <DialogTitle className="flex items-center gap-1.5 text-sm text-red-700">
              <ShieldAlert className="size-4" />
              {tt("scheduleCriticalModalTitle")}
            </DialogTitle>
          </DialogHeader>
          <CriticalPathRiskSection
            displaced={criticalLock.displaced}
            alternatives={criticalLock.alternatives.map((a) => a.alt)}
            alternativeLabels={criticalLock.alternatives.map(
              (a) => a.sourceLabel,
            )}
            testIdPrefix="schedule-critical"
            onSelectAlternative={(alt, idx) => {
              if (alt.kind === "redacted_department_borrow") {
                setCriticalModalOpen(false)
                gotoBorrow(alt.department_id)
                return
              }
              setPickedAlt({ alt, src: criticalLock.alternatives[idx].src })
            }}
          />
          {pickedAlt && (
            <AltPreviewPanel
              orgId={orgId}
              alt={pickedAlt.alt}
              source={pickedAlt.src}
              testId="schedule-critical-alt-preview"
            />
          )}
          <DialogFooter className="flex flex-wrap items-center justify-between gap-2">
            <Button
              type="button"
              size="sm"
              variant="destructive"
              data-testid="schedule-critical-hard-lock-btn"
              disabled
            >
              {tt("scheduleCriticalHardLockBtn")}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              data-testid="schedule-keep-status-quo-btn"
              onClick={() => setCriticalModalOpen(false)}
            >
              {tt("scheduleKeepStatusQuo")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </WorkspacePage>
  )
}
