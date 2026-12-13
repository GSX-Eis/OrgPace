import {
  type QueryClient,
  type UseMutationResult,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query"
import { AxiosError } from "axios"
import { CheckSquare, Plus, Search, X, Zap } from "lucide-react"
import { type ComponentProps, type ReactNode, useId, useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  CollabService,
  type DispatchAuditOut,
  type DispatchOverviewOut,
  type DispatchSuggestionOut,
  type DraftCardOut,
  type GoalCreateInput,
  type GoalDetail,
  type PatchProposeInput,
  type PlanGoalNodeOut,
  type ProjectLoadSummaryOut,
  type WorkKind,
} from "@/client"
import {
  AgentSuggestionsPanel,
  partitionSuggestions,
} from "@/components/CommandCenter/AgentSuggestionsPanel"
import { ArchiveDecisionModal } from "@/components/CommandCenter/ArchiveDecisionModal"
import {
  BlockerDetailDrawer,
  type BlockerDrawerMode,
} from "@/components/CommandCenter/BlockerDetailDrawer"
import {
  buildHref,
  COLLAB_TABS,
  type CollabSearchParams,
  type CollabTab,
  type CommandCenterDestination,
  clearContextTarget,
  describeActiveContext,
  filterProjectsByContext,
  type ProjectRouteRef,
  resolveCollabContext,
} from "@/components/CommandCenter/contextRouting"
import { DispatchAuditDrawer } from "@/components/CommandCenter/DispatchAuditDrawer"
import {
  deriveQuarterOptions,
  planKeys,
} from "@/components/CommandCenter/planUtils"
import { WeeklyGantt } from "@/components/CommandCenter/WeeklyGantt.tsx"
import { buildWeeklyGanttModel } from "@/components/CommandCenter/weeklyGantt.ts"
import { TopbarActions } from "@/components/Common/TopbarSlot"
import {
  SectionCard,
  SideDrawer,
  WorkspacePage,
} from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { cn } from "@/lib/utils"
import { CollabApprovalPanel } from "./CollabApprovalPanel"
import {
  collabLabel,
  patchSummaryLines,
  patchWorkTitles,
  roleInWorkLabel,
} from "./plainLabels"

export type { CollabTab }
export type CollabSearch = CollabSearchParams
export const INVITE_ROLES = [
  "execution",
  "co_design",
  "review_mentoring",
] as const
export type InviteRole = (typeof INVITE_ROLES)[number]
export const collabKeys = {
  all: (orgId: string) => ["collab", orgId] as const,
  goals: (orgId: string) => ["collab", orgId, "goals"] as const,
  goal: (orgId: string, id: string) => ["collab", orgId, "goal", id] as const,
}

const ALL_QUARTERS = "__all__"
const DRAWER_WIDTH = 440
const WORK_KINDS: WorkKind[] = [
  "execution",
  "co_design",
  "review_mentoring",
  "verification",
]
const ERR_ORDER: readonly [string, string][] = [
  ["insufficient_data", "collab.errInsufficientData"],
  ["over_capacity", "collab.errOverCapacity"],
  ["over_regular_cap", "collab.errOverload"],
  ["overload", "collab.errOverload"],
  ["expired", "collab.errExpired"],
  ["patch_invalid", "collab.errInvalid"],
  ["patch_error", "collab.errInvalid"],
  ["patch_apply_failed", "collab.errInvalid"],
]
const muted = "text-xs text-muted-foreground"
const TOOL_BTN =
  "inline-flex h-7 max-w-[160px] items-center gap-1 rounded-md border border-surface-border bg-background px-1.5 text-xs font-medium whitespace-nowrap hover:bg-muted min-[1400px]:gap-1.5 min-[1400px]:px-2.5"

export const localIsoDate = (daysOffset = 0, now = new Date()): string => {
  const dt = new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate() + daysOffset,
  )
  const pad = (n: number) => String(n).padStart(2, "0")
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}`
}
const dayIn = (d: number, v?: string) => ({
  type: "date" as const,
  required: true,
  defaultValue: v ?? localIsoDate(d),
})
const numIn = (defaultValue: number, min?: number, max?: number) => ({
  type: "number" as const,
  min,
  max,
  defaultValue,
})
const val = (fd: FormData, k: string) => String(fd.get(k) ?? "").trim()
const num = (fd: FormData, k: string, d: number) =>
  val(fd, k) ? Number(val(fd, k)) : d
const newWorkId = () =>
  typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : Array.from(crypto.getRandomValues(new Uint8Array(16)), (b, i) =>
        (i === 6 ? (b & 15) | 64 : i === 8 ? (b & 63) | 128 : b)
          .toString(16)
          .padStart(2, "0"),
      )
        .join("")
        .replace(/^(.{8})(.{4})(.{4})(.{4})/, "$1-$2-$3-$4-")

export const resolveGoalId = (
  goals: readonly { id: string }[],
  selected?: string,
) =>
  selected && goals.some((g) => g.id === selected) ? selected : goals[0]?.id
export const resolveTab = (tab?: CollabTab, patch?: string): CollabTab =>
  tab && COLLAB_TABS.has(tab) ? tab : patch ? "approvals" : "schedule"
export const autoExecutedAuditSignature = (
  overview?: DispatchOverviewOut | null,
): string =>
  (overview?.suggestions ?? [])
    .filter((s) => s.status === "auto_executed")
    .map((s) => `${s.id}:${s.audit_event_id ?? ""}`)
    .sort()
    .join("|")
export async function reconcileDispatchOverviewCache(
  qc: QueryClient,
  orgId: string,
  prev?: DispatchOverviewOut | null,
  next?: DispatchOverviewOut | null,
): Promise<boolean> {
  const nextSig = autoExecutedAuditSignature(next)
  if (!nextSig || nextSig === autoExecutedAuditSignature(prev)) return false
  const predicate = ({ queryKey: k }: { queryKey: readonly unknown[] }) =>
    Array.isArray(k) &&
    ((k[0] === "inbox" && k[1] === orgId) ||
      (k[0] === "collab" && k[1] === orgId && k[2] !== "dispatch-overview"))
  await qc.cancelQueries({ predicate })
  await qc.invalidateQueries({ predicate })
  return true
}
export const buildGoalInput = (fd: FormData): GoalCreateInput => ({
  title: val(fd, "title"),
  description: val(fd, "description"),
  target_start: String(fd.get("target_start") ?? ""),
  target_end: String(fd.get("target_end") ?? ""),
  priority: num(fd, "priority", 0),
  context_department_id: null,
  origin: "web",
})
export const buildAddWorkInput = (
  goalId: string,
  fd: FormData,
  workKind: WorkKind,
  workId: string = newWorkId(),
): PatchProposeInput => ({
  goal_id: goalId,
  kind: "propose",
  note: val(fd, "note"),
  ops: [
    {
      op: "add_work",
      work: {
        work_id: workId,
        goal_id: goalId,
        title: val(fd, "title"),
        deliverable: val(fd, "deliverable"),
        window_start: String(fd.get("window_start") ?? ""),
        window_end: String(fd.get("window_end") ?? ""),
        work_kind: workKind,
        headcount: num(fd, "headcount", 1),
        allocation_percent: num(fd, "allocation_percent", 50),
      },
    },
  ],
})
export const buildInviteInput = (
  goalId: string,
  workId: string,
  personId: string,
  roleInWork: InviteRole,
  fd: FormData,
  allowElastic = false,
  commitmentId: string = newWorkId(),
): PatchProposeInput => ({
  goal_id: goalId,
  kind: "propose",
  note: val(fd, "note"),
  ...(allowElastic ? { allow_elastic: true } : {}),
  ops: [
    {
      op: "upsert_commitment",
      commitment: {
        commitment_id: commitmentId,
        person_id: personId,
        work_id: workId,
        allocation_percent: num(fd, "allocation_percent", 50),
        start_date: String(fd.get("start_date") ?? ""),
        end_date: String(fd.get("end_date") ?? ""),
        role_in_work: roleInWork,
      },
    },
  ],
})

export function collabErrorMessage(
  err: unknown,
  t: (k: string) => string,
): string | null {
  if (!err) return null
  if (!(err instanceof AxiosError)) return t("common.errors.fallback")
  if (!err.response) return t("common.errors.network")
  const codes = err.response.data?.detail?.codes
  const hit = Array.isArray(codes)
    ? ERR_ORDER.find(([code]) => codes.includes(code))?.[1]
    : undefined
  if (hit) return t(hit)
  const st = err.response.status
  if (st === 422) return t("common.errors.validation")
  return [400, 403, 404, 409].includes(st)
    ? t(`common.errors.http${st}`)
    : t("common.errors.fallback")
}

export function submitCollabForm(
  fd: FormData,
  [s, e]: [string, string],
  t: (k: string) => string,
  m: { reset: () => void; mutate: (fd: FormData) => void },
  setErr: (msg: string | null) => void,
  validate?: (fd: FormData) => string | null,
) {
  const start = String(fd.get(s) ?? "")
  const end = String(fd.get(e) ?? "")
  const err =
    validate?.(fd) ??
    (start && end && start > end ? t("collab.errDateOrder") : null)
  setErr(err)
  if (err) return m.reset()
  m.mutate(fd)
}

function Field({
  label,
  area,
  ...p
}: ComponentProps<typeof Input> & { label: string; area?: boolean }) {
  const id = useId()
  return (
    <div className="space-y-1 text-xs">
      <label htmlFor={id} className="block">
        {label}
      </label>
      {area ? (
        <textarea
          id={id}
          name={p.name}
          className="block min-h-20 w-full rounded-md border bg-background p-2 text-sm"
        />
      ) : (
        <Input id={id} {...p} />
      )}
    </div>
  )
}

function FormDrawer(p: {
  title: string
  open: boolean
  onOpenChange: (o: boolean) => void
  mutation: UseMutationResult<unknown, unknown, FormData>
  submit: string
  dateKeys: [string, string]
  validate?: (fd: FormData) => string | null
  children: ReactNode
}) {
  const { t } = useTranslation()
  const [formErr, setFormErr] = useState<string | null>(null)
  const errMsg = formErr ?? collabErrorMessage(p.mutation.error, t)
  return (
    <SideDrawer
      title={p.title}
      open={p.open}
      onOpenChange={(n) => {
        if (p.mutation.isPending) return
        if (!n) {
          setFormErr(null)
          p.mutation.reset()
        }
        p.onOpenChange(n)
      }}
    >
      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault()
          const fd = new FormData(e.currentTarget)
          submitCollabForm(
            fd,
            p.dateKeys,
            t,
            p.mutation,
            setFormErr,
            p.validate,
          )
        }}
      >
        {p.children}
        {errMsg && (
          <p
            role="alert"
            className="rounded-lg border border-destructive/40 p-3 text-sm text-destructive"
          >
            {errMsg}
          </p>
        )}
        <Button type="submit" disabled={p.mutation.isPending}>
          {p.submit}
        </Button>
      </form>
    </SideDrawer>
  )
}

function DraftCardBanner(p: {
  orgId: string
  draftCardId: string
  works: { id: string; title: string }[]
  onDone: (g?: string, id?: string) => Promise<void> | void
}) {
  const { t } = useTranslation()
  const S = CollabService
  const path = { org_id: p.orgId }
  const dq = useQuery({
    queryKey: ["collab", p.orgId, "draft-card", p.draftCardId] as const,
    queryFn: () =>
      S.getCollabDraftCard({ path: { ...path, card_id: p.draftCardId } }).then(
        (r) => r.data,
      ),
    retry: false,
  })
  const card = dq.data
  const ops = card?.ops ?? []
  const submittable = card?.submittable !== false
  const pq = useQuery({
    queryKey: ["collab", p.orgId, "draft-preview", p.draftCardId] as const,
    queryFn: () =>
      S.previewCollabDraftCard({
        path: { ...path, card_id: p.draftCardId },
      }).then((r) => r.data),
    enabled: Boolean(card && submittable),
    retry: false,
  })
  const sub = useMutation({
    mutationFn: (c: DraftCardOut) =>
      S.submitCollabDraftCard({ path: { ...path, card_id: c.card_id } }),
    onSuccess: async ({ data }, c) => {
      toast.success(t("collab.draftSubmitted"))
      const patch = "patches" in data ? data.patches[0] : data
      const nextGoal =
        c.goal_id ??
        patch?.goal_id ??
        ("patches" in data
          ? data.patches.find((x) => x.goal_id)?.goal_id
          : undefined) ??
        undefined
      await p.onDone(nextGoal, patch?.id)
    },
  })
  if (dq.isPending)
    return (
      <SectionCard>
        <ProfileLoading />
      </SectionCard>
    )
  if (dq.isError || !card) {
    const err = dq.error
    const miss =
      err instanceof AxiosError &&
      [403, 404].includes(err.response?.status ?? 0)
    return (
      <SectionCard className="space-y-2 border-destructive/40">
        <p role="alert" className="text-sm text-destructive">
          {miss ? t("collab.draftNotFound") : collabErrorMessage(err, t)}
        </p>
        <Button size="sm" variant="ghost" onClick={() => void p.onDone()}>
          {t("common.actions.cancel")}
        </Button>
      </SectionCard>
    )
  }
  const pv = pq.data
  const unsubmittable = Boolean(card && !submittable)
  const pvPend = submittable && pq.isPending
  const bad = Boolean(
    pv && (!pv.committable || !pv.is_feasible || pv.hard_findings?.length),
  )
  const held =
    unsubmittable ||
    Boolean(pv && (pv.verdict === "withheld" || pv.feasibility.withheld))
  const pvErr = unsubmittable || pq.isError || bad || held
  const errCls = "text-xs text-destructive"
  const [pvMsg, pvCls] = (() => {
    if (pvPend) return [t("collab.draftPreviewLoading"), muted]
    if (held) return [t("collab.draftPreviewWithheld"), muted]
    if (pq.isError) return [collabErrorMessage(pq.error, t), errCls]
    if (!pv) return [null, muted]
    if (bad) return [t("collab.draftPreviewBlocked"), errCls]
    const k = pv.soft_risks?.length
      ? "collab.draftPreviewSoftRisk"
      : "collab.draftPreviewFeasible"
    return [t(k), "text-xs text-emerald-700 dark:text-emerald-300"]
  })()
  const wt = Object.fromEntries(p.works.map((w) => [w.id, w.title]))
  const members = card.is_group ? (card.members ?? []) : []
  const hasMemberOps = members.some((m) => Boolean(m.ops?.length))
  const lines = ops.length
    ? patchSummaryLines(ops, { workTitles: patchWorkTitles(ops, wt) })
    : hasMemberOps
      ? []
      : (card.summary_lines ?? [])
  const subErr = collabErrorMessage(sub.error, t)
  return (
    <SectionCard
      aria-label={t("collab.draftRegionAria")}
      data-draft-card-id={card.card_id}
      className="space-y-2 border-primary/40 bg-primary/5"
    >
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold">{card.title}</h2>
        <Badge variant="outline">{t("collab.draftBadge")}</Badge>
        {card.new_goal && (
          <Badge variant="secondary">{t("collab.newGoalDraftBadge")}</Badge>
        )}
        {card.is_group && (
          <Badge variant="secondary">
            {t("collab.groupBadge", { count: members.length })}
          </Badge>
        )}
        {card.allow_elastic && (
          <Badge variant="secondary">{t("collab.elasticBadge")}</Badge>
        )}
        <span className={`ml-auto ${muted}`}>{card.goal_title}</span>
      </div>
      {!card.is_group && card.new_goal && (
        <p className={muted}>
          {t("collab.goalWindow", {
            start: card.new_goal.target_start,
            end: card.new_goal.target_end,
          })}
          {card.new_goal.description ? ` · ${card.new_goal.description}` : ""}
        </p>
      )}
      {card.is_group && (
        <div className="space-y-2">
          <p className={muted}>{t("collab.groupAtomicNotice")}</p>
          {members.map((m, idx) => {
            const mLines = m.ops?.length
              ? patchSummaryLines(m.ops, {
                  workTitles: patchWorkTitles(m.ops, wt),
                })
              : m.note
                ? [m.note]
                : []
            return (
              <div
                key={m.goal_id ?? `new-${idx}`}
                className="space-y-1 rounded-md border border-surface-border bg-background/80 p-2"
              >
                <div className="flex flex-wrap items-center gap-2 text-xs font-medium">
                  <span>{m.goal_title}</span>
                  {m.new_goal && (
                    <Badge variant="secondary">
                      {t("collab.newGoalDraftBadge")}
                    </Badge>
                  )}
                  {m.new_goal && (
                    <span className={muted}>
                      {t("collab.goalWindow", {
                        start: m.new_goal.target_start,
                        end: m.new_goal.target_end,
                      })}
                    </span>
                  )}
                </div>
                {mLines.length > 0 && (
                  <ul className={`list-disc space-y-0.5 pl-4 ${muted}`}>
                    {mLines.map((l, i) => (
                      <li key={i}>{l}</li>
                    ))}
                  </ul>
                )}
              </div>
            )
          })}
        </div>
      )}
      {lines.length > 0 ? (
        <ul className={`list-disc space-y-0.5 pl-4 ${muted}`}>
          {lines.map((l, i) => (
            <li key={i}>{l}</li>
          ))}
        </ul>
      ) : (
        !card.is_group && card.note && <p className={muted}>{card.note}</p>
      )}
      {pvMsg && (
        <p role={pvErr && !held ? "alert" : "status"} className={pvCls}>
          {pvMsg}
        </p>
      )}
      {subErr && (
        <p role="alert" className="text-xs text-destructive">
          {subErr}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          disabled={sub.isPending || pvPend || pvErr}
          onClick={() => sub.mutate(card)}
        >
          {t("collab.draftSubmitBtn")}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          disabled={sub.isPending}
          onClick={() => void p.onDone()}
        >
          {t("common.actions.cancel")}
        </Button>
      </div>
    </SectionCard>
  )
}

export function CollabWorkbench({
  orgId,
  selectedGoalId,
  focusedProjectId,
  activeTab,
  selectedPatchId,
  draftCardId,
  quarter,
  searchQuery,
  highlightedAuditId,
  workId,
  onSearchChange,
  onNavigateCommandCenter,
}: {
  orgId: string
  selectedGoalId?: string
  focusedProjectId?: string
  activeTab?: CollabTab
  selectedPatchId?: string
  draftCardId?: string
  quarter?: string
  searchQuery?: string
  highlightedAuditId?: string
  workId?: string
  onSearchChange: (next: CollabSearch) => void
  onNavigateCommandCenter?: (dest: CommandCenterDestination) => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [goalOpen, setGoalOpen] = useState(false)
  const [workOpen, setWorkOpen] = useState(false)
  const [inviteOpen, setInviteOpen] = useState(false)
  const [archiveOpen, setArchiveOpen] = useState(false)
  const [auditOpen, setAuditOpen] = useState(false)
  const [workKind, setWorkKind] = useState<WorkKind>("execution")
  const [inv, setInv] = useState({ w: "", p: "", r: "execution" as InviteRole })
  const [el, setEl] = useState(false)
  const [workProjectId, setWorkProjectId] = useState("")
  const [inviteProjectId, setInviteProjectId] = useState("")
  const [archiveTarget, setArchiveTarget] = useState<{
    projectId: string
    planGoalId: string
    title: string
  } | null>(null)
  const routeSyncKey = `${focusedProjectId ?? ""}|${selectedGoalId ?? ""}|${activeTab ?? ""}|${selectedPatchId ?? ""}|${workId ?? ""}`
  const [nav, setNav] = useState<{
    key: string
    nextKey?: string
    drawer: "blocker" | "approvals" | "dispatch" | "closed" | null
    mode: BlockerDrawerMode
    rowId: string | null
  }>({ key: routeSyncKey, drawer: null, mode: "detail", rowId: null })
  const navKept = nav?.key === routeSyncKey || nav?.nextKey === routeSyncKey
  const localDrawer = navKept ? nav.drawer : null
  const blockerMode: BlockerDrawerMode = navKept ? nav.mode : "detail"
  const rawSelectedRowId = navKept ? nav.rowId : null
  if (!navKept) {
    setNav({ key: routeSyncKey, drawer: null, mode: "detail", rowId: null })
  } else if (nav.nextKey === routeSyncKey) {
    setNav({
      key: routeSyncKey,
      drawer: nav.drawer === "closed" ? null : nav.drawer,
      mode: nav.mode,
      rowId: nav.rowId,
    })
  }
  const setBlockerMode = (mode: BlockerDrawerMode) =>
    setNav((s) => ({ ...s, key: routeSyncKey, nextKey: undefined, mode }))
  const path = { org_id: orgId }

  const goalsQuery = useQuery({
    queryKey: collabKeys.goals(orgId),
    queryFn: async () => (await CollabService.listCollabGoals({ path })).data,
  })
  const planScopeGoalsQ = useQuery({
    queryKey: [...collabKeys.goals(orgId), "plan-scope"] as const,
    queryFn: async () =>
      (
        await CollabService.listCollabGoals({
          path,
          query: { plan_scope: true },
        })
      ).data,
  })
  const visibleCanvasProjectIds =
    planScopeGoalsQ.status === "success" && !planScopeGoalsQ.isFetching
      ? new Set((planScopeGoalsQ.data ?? []).map((g) => g.id))
      : new Set<string>()
  const planGoalsQuery = useQuery({
    queryKey: planKeys.tree(orgId),
    queryFn: async () => (await CollabService.listPlanGoals({ path })).data,
  })
  const dispatchQuery = useQuery({
    queryKey: ["collab", orgId, "dispatch-overview"] as const,
    queryFn: async () => {
      const prev = client.getQueryData<DispatchOverviewOut>([
        "collab",
        orgId,
        "dispatch-overview",
      ])
      const data = (await CollabService.getDispatchOverview({ path })).data
      await reconcileDispatchOverviewCache(client, orgId, prev, data)
      return data
    },
  })
  const auditsQuery = useQuery({
    queryKey: ["collab", orgId, "dispatch-audits"] as const,
    queryFn: async () =>
      (await CollabService.listDispatchAudits({ path, query: { limit: 50 } }))
        .data,
  })
  const validAuditId = Boolean(
    highlightedAuditId &&
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(
        highlightedAuditId,
      ),
  )
  const targetAuditQuery = useQuery({
    queryKey: [
      "collab",
      orgId,
      "dispatch-audit",
      highlightedAuditId ?? "",
    ] as const,
    queryFn: async () =>
      (
        await CollabService.listDispatchAudits({
          path,
          query: { audit_id: highlightedAuditId!, limit: 1 },
        })
      ).data,
    enabled: validAuditId,
    retry: false,
  })

  const allGoals = (
    (goalsQuery.data ?? []) as (NonNullable<typeof goalsQuery.data>[number] &
      ProjectRouteRef & { is_bot_draft?: boolean })[]
  ).filter((g) => !g.is_bot_draft)
  const resolvedCtx = resolveCollabContext({
    routeProjectId: focusedProjectId,
    goalParam: selectedGoalId,
    projects: allGoals,
  })
  const baseGoals = filterProjectsByContext(
    allGoals,
    resolvedCtx,
    undefined,
    quarter,
  )
  const baseGoalIds = baseGoals.map((g) => g.id)
  const detailGoalIds = resolvedCtx.focusedProjectId
    ? baseGoals.some((g) => g.id === resolvedCtx.focusedProjectId)
      ? [resolvedCtx.focusedProjectId]
      : []
    : baseGoalIds
  const ganttDetailsQ = useQuery({
    queryKey: ["collab", orgId, "gantt", "details", ...detailGoalIds] as const,
    queryFn: () =>
      Promise.all(
        detailGoalIds.map(
          async (gid) =>
            (
              await CollabService.getCollabGoalDetail({
                path: { ...path, goal_id: gid },
              })
            ).data,
        ),
      ),
    enabled: detailGoalIds.length > 0,
  })
  const allDetailsById = new Map<string, GoalDetail>()
  for (const gd of ganttDetailsQ.data ?? []) {
    if (gd) allDetailsById.set(gd.id, gd)
  }
  const qNorm =
    typeof searchQuery === "string" ? searchQuery.trim().toLowerCase() : ""
  const matchedWorkProjectIds = qNorm
    ? baseGoals
        .filter((p) =>
          (allDetailsById.get(p.id)?.works ?? []).some((w) =>
            (w.title ?? "").toLowerCase().includes(qNorm),
          ),
        )
        .map((p) => p.id)
    : undefined
  const goals = qNorm
    ? baseGoals.filter(
        (p) =>
          (p.title ?? "").toLowerCase().includes(qNorm) ||
          (matchedWorkProjectIds?.includes(p.id) ?? false),
      )
    : baseGoals
  const currentGoalId = resolvedCtx.focusedProjectId
    ? goals.some((g) => g.id === resolvedCtx.focusedProjectId)
      ? resolvedCtx.focusedProjectId
      : undefined
    : resolveGoalId(goals)
  const visibleProjects = resolvedCtx.focusedProjectId
    ? goals.filter((g) => g.id === resolvedCtx.focusedProjectId)
    : goals
  const laneIds = resolvedCtx.focusedProjectId
    ? currentGoalId
      ? [currentGoalId]
      : []
    : visibleProjects.map((p) => p.id)

  const ganttSchedQ = useQuery({
    queryKey: ["collab", orgId, "gantt", "schedule", ...laneIds] as const,
    queryFn: async () =>
      (
        await CollabService.readScheduleOutput({
          path,
          query: { goal_ids: [...laneIds] },
        })
      ).data,
    enabled: laneIds.length > 0,
  })
  const ganttDepQ = useQuery({
    queryKey: ["collab", orgId, "gantt", "dependency", ...laneIds] as const,
    queryFn: async () =>
      (
        await CollabService.readDependencyOutput({
          path,
          query: { goal_ids: [...laneIds] },
        })
      ).data,
    enabled: laneIds.length > 0,
  })
  const approvalsGoalId = resolvedCtx.focusedProjectId
    ? currentGoalId
    : undefined
  const pendingPatchesQ = useQuery({
    queryKey: [
      "collab",
      orgId,
      "patches",
      approvalsGoalId ?? "all",
      true,
    ] as const,
    queryFn: async () =>
      (
        await CollabService.listCollabPatches({
          path,
          query: { goal_id: approvalsGoalId ?? null, pending_for_me: true },
        })
      ).data,
  })
  const urlWantsApprovals =
    activeTab === "approvals" || Boolean(selectedPatchId)
  const urlWantsDetail = activeTab === "workload" || activeTab === "dependency"
  const urlWantsBlocker = urlWantsDetail || Boolean(workId)
  const approvalsOpen =
    localDrawer === "approvals" || (localDrawer === null && urlWantsApprovals)
  const blockerOpen =
    localDrawer === "blocker" ||
    (localDrawer === null && !urlWantsApprovals && urlWantsBlocker)
  const dispatchOpen = localDrawer === "dispatch"
  const anyRightDrawerOpen = approvalsOpen || blockerOpen || dispatchOpen

  const visibleDetailsById = new Map<string, GoalDetail>()
  for (const id of laneIds) {
    const gd = allDetailsById.get(id)
    if (gd) visibleDetailsById.set(id, gd)
  }
  const summaryById = new Map(allGoals.map((g) => [g.id, g] as const))
  const planGoalByProjectId = new Map(
    allGoals.map((g) => [g.id, g.plan_goal_id] as const),
  )
  const canManageProject = (pid: string, det?: GoalDetail) => {
    const g = det ?? summaryById.get(pid)
    return Boolean(
      g && g.status !== "completed" && g.status !== "cancelled" && g.can_manage,
    )
  }
  const projectLoads: readonly ProjectLoadSummaryOut[] = Array.isArray(
    dispatchQuery.data?.project_loads,
  )
    ? dispatchQuery.data.project_loads
    : []
  const scheduleOutput = laneIds.length > 0 ? ganttSchedQ.data : undefined
  const dependencyOutput = laneIds.length > 0 ? ganttDepQ.data : undefined
  const weeklyModel = buildWeeklyGanttModel({
    scheduleOutput,
    dependencyOutput,
    goalDetailsById: visibleDetailsById,
    projectLoads,
    planGoalByProjectId,
    canManageProject,
    redactedPersonLabel: t("collab.redactedPerson"),
    redactedWorkLabel: t("collab.redactedWork"),
  })
  const defaultDetailRowId = (() => {
    if (workId) {
      return weeklyModel.rows.find((r) => r.workId === workId)?.id ?? null
    }
    const pid =
      currentGoalId ??
      weeklyModel.rows.find((r) => r.kind === "project")?.projectId
    if (!pid) return null
    return (
      weeklyModel.rows.find((r) => r.projectId === pid && r.kind !== "project")
        ?.id ?? `proj:${pid}`
    )
  })()
  const rawRowProjectId = rawSelectedRowId
    ? (weeklyModel.rows.find((r) => r.id === rawSelectedRowId)?.projectId ??
      (rawSelectedRowId.startsWith("proj:")
        ? rawSelectedRowId.slice(5)
        : Array.from(allDetailsById.values()).find((gd) =>
            (gd.works ?? []).some((w) => `work:${w.id}` === rawSelectedRowId),
          )?.id))
    : undefined
  const activeSelectedRowProjectId =
    blockerOpen &&
    rawSelectedRowId &&
    rawRowProjectId &&
    laneIds.includes(rawRowProjectId) &&
    (!resolvedCtx.focusedProjectId ||
      rawRowProjectId === resolvedCtx.focusedProjectId)
      ? rawRowProjectId
      : undefined
  const activeSelectedRowId = activeSelectedRowProjectId
    ? rawSelectedRowId
    : null
  const effectiveRowId =
    activeSelectedRowId ?? (blockerOpen ? defaultDetailRowId : null)
  const effectiveRowProjectId = effectiveRowId
    ? (weeklyModel.rows.find((r) => r.id === effectiveRowId)?.projectId ??
      (effectiveRowId.startsWith("proj:")
        ? effectiveRowId.slice(5)
        : undefined))
    : undefined
  const actionGoalId = effectiveRowProjectId ?? currentGoalId
  const effWorkProjectId =
    workProjectId && allGoals.some((g) => g.id === workProjectId)
      ? workProjectId
      : actionGoalId
  const effInviteProjectId =
    inviteProjectId && allGoals.some((g) => g.id === inviteProjectId)
      ? inviteProjectId
      : actionGoalId
  const employeesQ = useQuery({
    queryKey: ["collab", orgId, "collaborator-candidates"] as const,
    queryFn: async () =>
      (await CollabService.listCollaboratorCandidates({ path })).data,
    enabled: Boolean(effInviteProjectId && inviteOpen),
  })
  const missingInviteDetail = Boolean(
    effInviteProjectId && !allDetailsById.has(effInviteProjectId),
  )
  const inviteDetailQ = useQuery({
    queryKey: [
      "collab",
      orgId,
      "gantt",
      "details",
      effInviteProjectId ?? "",
    ] as const,
    queryFn: async () => {
      const res = await CollabService.getCollabGoalDetail({
        path: { ...path, goal_id: effInviteProjectId! },
      })
      return res.data ? [res.data] : []
    },
    enabled: inviteOpen && missingInviteDetail,
  })

  const inviteWorks =
    (effInviteProjectId
      ? (allDetailsById.get(effInviteProjectId) ?? inviteDetailQ.data?.[0])
          ?.works
      : undefined) ?? []
  const allWorks = Array.from(allDetailsById.values()).flatMap(
    (gd) => gd.works ?? [],
  )
  const emps = employeesQ.data ?? []
  const pick = (xs: readonly { id: string }[], id: string) =>
    xs.some((x) => x.id === id) ? id : (xs[0]?.id ?? "")
  const effWorkId = pick(inviteWorks, inv.w)
  const selWork = inviteWorks.find((w) => w.id === effWorkId)
  const effPersonId = pick(emps, inv.p)
  const refresh = () =>
    client.invalidateQueries({ queryKey: collabKeys.all(orgId) })

  const createGoal = useMutation({
    mutationFn: (fd: FormData) =>
      CollabService.createCollabGoal({ path, body: buildGoalInput(fd) }),
    onSuccess: async ({ data }) => {
      setGoalOpen(false)
      toast.success(t("collab.goalCreated"))
      await refresh()
      onSearchChange({ goal: data.id })
    },
  })
  const addWork = useMutation({
    mutationFn: (fd: FormData) =>
      CollabService.proposeCollabPatch({
        path,
        body: buildAddWorkInput(effWorkProjectId!, fd, workKind),
      }),
    onSuccess: async () => {
      setWorkOpen(false)
      toast.success(t("collab.workSubmitted"))
      await refresh()
    },
  })
  const inviteCollaborator = useMutation({
    mutationFn: (fd: FormData) =>
      CollabService.proposeCollabPatch({
        path,
        body: buildInviteInput(
          effInviteProjectId!,
          effWorkId,
          effPersonId,
          inv.r,
          fd,
          el,
        ),
      }),
    onSuccess: async () => {
      setInviteOpen(false)
      setEl(false)
      toast.success(t("collab.inviteSubmitted"))
      await refresh()
    },
  })

  const grid = (specs: [string, string, ComponentProps<typeof Input>][]) => (
    <div className="grid grid-cols-2 gap-2">
      {specs.map(([k, n, p]) => (
        <Field key={n} label={t(k)} name={n} {...p} />
      ))}
    </div>
  )
  const wrap = (node: ReactNode) => (
    <WorkspacePage
      aria-label={t("collab.workbenchAria")}
      className="space-y-4"
      data-collab-goal={selectedGoalId ?? ""}
      data-collab-tab={activeTab ?? ""}
      data-collab-patch={selectedPatchId ?? ""}
    >
      <h1 className="sr-only">{t("collab.shellTitle")}</h1>
      {node}
    </WorkspacePage>
  )
  if (goalsQuery.isPending) return wrap(<ProfileLoading />)
  if (goalsQuery.isError)
    return wrap(<ProfileError retry={() => goalsQuery.refetch()} />)

  const planGoalsRaw: readonly PlanGoalNodeOut[] = Array.isArray(
    planGoalsQuery.data?.items,
  )
    ? planGoalsQuery.data.items
    : []
  const flattenPlanGoals = (
    nodes: readonly PlanGoalNodeOut[],
  ): PlanGoalNodeOut[] =>
    nodes.flatMap((n) => [n, ...flattenPlanGoals(n.children ?? [])])
  const flatPlanGoals = flattenPlanGoals(planGoalsRaw)
  const loadByProjectId = new Map(
    projectLoads.map((l) => [l.project_id, l] as const),
  )
  const dispatchSuggestions: readonly DispatchSuggestionOut[] = Array.isArray(
    dispatchQuery.data?.suggestions,
  )
    ? dispatchQuery.data.suggestions
    : []
  const is403 = (e: unknown) =>
    e instanceof AxiosError && e.response?.status === 403
  const isAuditForbidden =
    (auditsQuery.isError && is403(auditsQuery.error)) ||
    (validAuditId && targetAuditQuery.isError && is403(targetAuditQuery.error))
  const listAudits: readonly DispatchAuditOut[] =
    !isAuditForbidden &&
    !auditsQuery.isError &&
    Array.isArray(auditsQuery.data?.items)
      ? auditsQuery.data.items
      : []
  const targetAudits: readonly DispatchAuditOut[] =
    !isAuditForbidden &&
    validAuditId &&
    !targetAuditQuery.isError &&
    Array.isArray(targetAuditQuery.data?.items)
      ? targetAuditQuery.data.items
      : []
  const listAuditIds = new Set(listAudits.map((a) => a.id))
  const inListAudits = Boolean(
    highlightedAuditId && listAuditIds.has(highlightedAuditId),
  )
  const dispatchAudits: readonly DispatchAuditOut[] = isAuditForbidden
    ? []
    : [...listAudits, ...targetAudits.filter((a) => !listAuditIds.has(a.id))]
  const auditDrawerPending =
    auditsQuery.isPending ||
    (validAuditId && !inListAudits && targetAuditQuery.isPending)
  const auditDrawerError =
    !isAuditForbidden &&
    (auditsQuery.isError ||
      (validAuditId && !inListAudits && targetAuditQuery.isError))
  const { pendingCount } = partitionSuggestions(
    dispatchSuggestions,
    new Set(allGoals.map((g) => g.id)),
  )
  const pendingApprovalsCount = pendingPatchesQ.data?.length ?? 0

  const quarterOptions = deriveQuarterOptions({
    availableQuarters: planGoalsQuery.data?.available_quarters,
    projects: allGoals,
  })
  const opts =
    quarter && !quarterOptions.includes(quarter)
      ? [quarter, ...quarterOptions]
      : quarterOptions
  const sharedSearch = {
    ...(quarter ? { quarter } : {}),
    ...(searchQuery ? { q: searchQuery } : {}),
  }
  const buildSearch = (
    overrides: Partial<CollabSearch> = {},
    omit: (keyof CollabSearch)[] = [],
  ): CollabSearch => {
    const next: CollabSearch = {
      ...(focusedProjectId ? { project: focusedProjectId } : {}),
      ...(selectedGoalId ? { goal: selectedGoalId } : {}),
      ...(activeTab ? { tab: activeTab } : {}),
      ...(selectedPatchId ? { patch: selectedPatchId } : {}),
      ...(draftCardId ? { draft: draftCardId } : {}),
      ...(highlightedAuditId ? { audit: highlightedAuditId } : {}),
      ...(workId ? { work: workId } : {}),
      ...sharedSearch,
      ...overrides,
    }
    for (const k of omit) delete next[k]
    return next
  }
  const goCC = (dest: CommandCenterDestination) =>
    onNavigateCommandCenter
      ? onNavigateCommandCenter(dest)
      : dest.to === "/plan/schedule"
        ? onSearchChange(dest.search ?? {})
        : undefined
  const openAuditDrawer = () => {
    setAuditOpen(true)
    const queryKey = ["collab", orgId, "dispatch-audits"] as const
    void (async () => {
      await client.cancelQueries({ queryKey })
      await client.invalidateQueries({ queryKey })
    })()
  }

  const searchSyncKey = (s: CollabSearch) =>
    `${s.project ?? ""}|${s.goal ?? ""}|${s.tab ?? ""}|${s.patch ?? ""}|${s.work ?? ""}`
  const closeApprovals = () => {
    const next = urlWantsApprovals ? buildSearch({}, ["tab", "patch"]) : null
    setNav({
      key: routeSyncKey,
      nextKey: next ? searchSyncKey(next) : undefined,
      drawer: "closed",
      mode: "detail",
      rowId: null,
    })
    if (next) onSearchChange(next)
  }
  const closeBlocker = () => {
    const next = urlWantsBlocker ? buildSearch({}, ["tab", "work"]) : null
    setNav({
      key: routeSyncKey,
      nextKey: next ? searchSyncKey(next) : undefined,
      drawer: "closed",
      mode: "detail",
      rowId: null,
    })
    if (next) onSearchChange(next)
  }
  const openDrawer = (
    kind: "blocker" | "approvals" | "dispatch",
    opt?: { mode?: BlockerDrawerMode; rowId?: string | null },
  ) => {
    const next =
      kind !== "approvals" && urlWantsApprovals
        ? buildSearch({}, ["tab", "patch"])
        : kind !== "blocker" && urlWantsBlocker
          ? buildSearch({}, ["tab", "work"])
          : null
    if (next) onSearchChange(next)
    setNav((s) => ({
      key: routeSyncKey,
      nextKey: next ? searchSyncKey(next) : undefined,
      drawer: kind,
      mode: opt?.mode ?? "detail",
      rowId:
        opt?.rowId !== undefined
          ? opt.rowId
          : kind === "blocker"
            ? s.rowId
            : null,
    }))
  }

  const currentProject = allGoals.find((g) => g.id === currentGoalId)
  const approvalsGoalDetail: GoalDetail | undefined = approvalsGoalId
    ? allDetailsById.get(approvalsGoalId)
    : visibleDetailsById.size > 0
      ? ({
          works: Array.from(visibleDetailsById.values()).flatMap(
            (gd) => gd.works ?? [],
          ),
          commitments: Array.from(visibleDetailsById.values()).flatMap(
            (gd) => gd.commitments ?? [],
          ),
        } as GoalDetail)
      : undefined

  const contextChip = describeActiveContext(
    resolvedCtx,
    allGoals,
    flatPlanGoals,
  )
  const [ws, we] = [selWork?.window_start, selWork?.window_end]
  const emptyP = employeesQ.isPending
    ? "collab.invitePeopleLoading"
    : "collab.inviteNoPeople"
  const sel = (k: "w" | "p" | "r", lk: string) => {
    const selOpts: [string, string][] =
      k === "w"
        ? inviteWorks.map((w) => [w.id, w.title])
        : k === "p"
          ? emps.map((e) => [e.id, e.display_name])
          : INVITE_ROLES.map((r) => [r, roleInWorkLabel(r)])
    return (
      <label className="block space-y-1 text-xs">
        <span className="block">{t(lk)}</span>
        <select
          aria-label={t(lk)}
          value={k === "w" ? effWorkId : k === "p" ? effPersonId : inv.r}
          disabled={k === "p" && (employeesQ.isPending || !emps.length)}
          onChange={(e) => setInv((s) => ({ ...s, [k]: e.target.value }))}
          className="block h-8 w-full rounded-md border bg-background px-2 text-xs"
        >
          {!selOpts.length && k === "p" && (
            <option value="">{t(emptyP)}</option>
          )}
          {selOpts.map(([ov, ol]) => (
            <option key={ov} value={ov}>
              {ol}
            </option>
          ))}
        </select>
      </label>
    )
  }
  const projectSelect = (
    valId: string | undefined,
    onChange: (id: string) => void,
  ) =>
    allGoals.length > 1 ? (
      <label className="block space-y-1 text-xs">
        <span className="block">{t("collab.goalTitle")}</span>
        <select
          aria-label={t("collab.goalTitle")}
          value={valId ?? ""}
          onChange={(e) => onChange(e.target.value)}
          className="block h-8 w-full rounded-md border bg-background px-2 text-xs"
        >
          {allGoals.map((g) => (
            <option key={g.id} value={g.id}>
              {g.title}
            </option>
          ))}
        </select>
      </label>
    ) : null

  const invFields: [string, string, ComponentProps<typeof Input>][] = [
    ["collab.workStart", "start_date", dayIn(0, ws)],
    ["collab.workEnd", "end_date", dayIn(7, we)],
    ["collab.workAllocation", "allocation_percent", numIn(50, 1, 100)],
  ]
  const doneDraft = async (goal?: string, patch?: string) => {
    if (patch) await refresh()
    onSearchChange(
      patch ? { goal, tab: "approvals", patch } : buildSearch({}, ["draft"]),
    )
  }

  const ganttLoading =
    (detailGoalIds.length > 0 && ganttDetailsQ.isPending) ||
    (laneIds.length > 0 && (ganttSchedQ.isPending || ganttDepQ.isPending))
  const ganttError =
    (detailGoalIds.length > 0 && ganttDetailsQ.isError) ||
    (laneIds.length > 0 && (ganttSchedQ.isError || ganttDepQ.isError))
  const missingWorkId =
    workId &&
    !ganttLoading &&
    !ganttError &&
    !activeSelectedRowId &&
    !weeklyModel.rows.some((r) => r.workId === workId)
      ? workId
      : null

  const filterSlot = (
    <>
      <Select
        value={quarter || ALL_QUARTERS}
        onValueChange={(v) =>
          onSearchChange(
            buildSearch({ quarter: v === ALL_QUARTERS ? undefined : v }),
          )
        }
      >
        <SelectTrigger
          size="sm"
          aria-label={t("collab.commandCenter.quarterLabel")}
          data-testid="command-center-quarter-select"
          className="h-7 w-auto min-w-[82px] px-2 text-xs"
        >
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={ALL_QUARTERS}>
            {t("collab.commandCenter.allQuarters")}
          </SelectItem>
          {opts.map((qOpt) => (
            <SelectItem key={qOpt} value={qOpt}>
              {qOpt}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <div className="relative w-24 min-[1400px]:w-40">
        <Search
          aria-hidden="true"
          className="pointer-events-none absolute top-1.5 left-2 size-3.5 text-muted-foreground"
        />
        <Input
          type="search"
          value={searchQuery ?? ""}
          onChange={(e) =>
            onSearchChange(buildSearch({ q: e.target.value || undefined }))
          }
          placeholder={t("collab.commandCenter.scheduleSearchPlaceholder")}
          aria-label={t("collab.commandCenter.scheduleSearchAria")}
          className="h-7 pl-7 text-xs"
        />
      </div>
      {contextChip && (
        <Badge
          variant="secondary"
          data-testid="command-center-context-chip"
          className="max-w-28 gap-1 border border-primary/30 bg-primary/10 px-1.5 py-0.5 text-xs text-primary min-[1400px]:max-w-52 min-[1400px]:px-2"
        >
          <span className="truncate" title={contextChip.label}>
            {t(
              contextChip.kind === "goal"
                ? "collab.commandCenter.filterGoalChip"
                : "collab.commandCenter.focusProjectChip",
              { label: contextChip.label },
            )}
          </span>
          <button
            type="button"
            aria-label={t("collab.commandCenter.clearContext")}
            className="inline-flex size-4 shrink-0 items-center justify-center rounded-full hover:bg-primary/20"
            onClick={() => goCC(clearContextTarget(sharedSearch))}
          >
            <X aria-hidden="true" className="size-3" />
          </button>
        </Badge>
      )}
    </>
  )

  const actionsSlot = (
    <>
      <button
        type="button"
        data-testid="collab-open-approvals-btn"
        aria-pressed={approvalsOpen}
        className={cn(
          TOOL_BTN,
          approvalsOpen && "border-primary/40 bg-primary/10 text-primary",
        )}
        onClick={() =>
          approvalsOpen ? closeApprovals() : openDrawer("approvals")
        }
      >
        <CheckSquare aria-hidden="true" className="size-3.5 shrink-0" />
        <span className="truncate">{t("collab.tabApprovals")}</span>
        <span className="rounded bg-muted px-1 text-[10px] font-semibold tabular-nums text-foreground">
          {pendingApprovalsCount}
        </span>
      </button>
      <button
        type="button"
        data-testid="collab-open-dispatch-btn"
        aria-pressed={dispatchOpen}
        className={cn(
          TOOL_BTN,
          dispatchOpen && "border-primary/40 bg-primary/10 text-primary",
        )}
        onClick={() =>
          dispatchOpen
            ? setNav((s) => ({ ...s, key: routeSyncKey, drawer: null }))
            : openDrawer("dispatch")
        }
      >
        <Zap aria-hidden="true" className="size-3.5 shrink-0 text-primary" />
        <span className="truncate">{t("collab.commandCenter.agentEntry")}</span>
        <span className="rounded bg-primary/15 px-1 text-[10px] font-semibold tabular-nums text-primary">
          {pendingCount}
        </span>
      </button>
    </>
  )

  const archivePlanGoalId =
    archiveTarget?.planGoalId ??
    currentProject?.plan_goal_id ??
    resolvedCtx.filterPlanGoalId
  const actionDetail = actionGoalId
    ? allDetailsById.get(actionGoalId)
    : undefined

  return wrap(
    <>
      <TopbarActions>
        <Button size="sm" onClick={() => setGoalOpen(true)}>
          <Plus aria-hidden="true" />
          {t("collab.newGoalBtn")}
        </Button>
        {actionGoalId && (
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              setWorkProjectId(actionGoalId)
              setWorkOpen(true)
            }}
          >
            <Plus aria-hidden="true" />
            {t("collab.addWorkBtn")}
          </Button>
        )}
        {actionGoalId && (actionDetail?.works?.length ?? 0) > 0 && (
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              setInviteProjectId(actionGoalId)
              setInviteOpen(true)
            }}
          >
            <Plus aria-hidden="true" />
            {t("collab.inviteBtn")}
          </Button>
        )}
      </TopbarActions>
      {draftCardId && (
        <DraftCardBanner
          key={draftCardId}
          orgId={orgId}
          draftCardId={draftCardId}
          works={actionDetail?.works ?? allWorks}
          onDone={doneDraft}
        />
      )}
      {allGoals.length === 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-dashed border-surface-border bg-surface px-4 py-3 text-xs text-muted-foreground">
          <span>{t("collab.emptyGoals")}</span>
          <Button
            type="button"
            size="sm"
            variant="outline"
            data-testid="collab-open-global-workload-btn"
            onClick={() =>
              openDrawer("blocker", { mode: "detail", rowId: null })
            }
          >
            {t("collab.tabWorkload")}
          </Button>
        </div>
      )}
      {resolvedCtx.focusedProjectId && !currentGoalId && (
        <p className="rounded-lg border border-surface-border bg-surface px-4 py-3 text-sm text-muted-foreground">
          {t("collab.commandCenter.projectNotFoundOrFiltered")}
        </p>
      )}
      {ganttError ? (
        <ProfileError
          retry={() =>
            void Promise.all([
              ganttDetailsQ.refetch(),
              ganttSchedQ.refetch(),
              ganttDepQ.refetch(),
            ])
          }
        />
      ) : ganttLoading ? (
        <ProfileLoading />
      ) : (
        <WeeklyGantt
          scheduleOutput={scheduleOutput}
          dependencyOutput={dependencyOutput}
          goalDetailsById={visibleDetailsById}
          projectLoads={projectLoads}
          planGoalByProjectId={planGoalByProjectId}
          canManageProject={canManageProject}
          focusedProjectId={resolvedCtx.focusedProjectId}
          autoExpandProjectIds={matchedWorkProjectIds}
          selectedRowId={effectiveRowId}
          drawerOpenWidth={anyRightDrawerOpen ? DRAWER_WIDTH : 0}
          toolbarFilterSlot={filterSlot}
          toolbarActionsSlot={actionsSlot}
          onSelectRow={(row) =>
            openDrawer("blocker", { mode: "detail", rowId: row.id })
          }
          onOpenBlockers={() => openDrawer("blocker", { mode: "list" })}
        />
      )}
      <BlockerDetailDrawer
        open={blockerOpen}
        onOpenChange={(next) => {
          if (!next) closeBlocker()
        }}
        mode={blockerMode}
        onModeChange={setBlockerMode}
        requestedSubpanel={
          activeTab === "dependency"
            ? "delay"
            : activeTab === "workload"
              ? "workload"
              : null
        }
        requestedSubpanelKey={routeSyncKey}
        orgId={orgId}
        model={weeklyModel}
        selectedRowId={effectiveRowId}
        missingWorkId={missingWorkId}
        onSelectBlockerRow={(item) =>
          openDrawer("blocker", { mode: "detail", rowId: item.rowId })
        }
        goalDetailsById={visibleDetailsById}
        scheduleOutput={scheduleOutput}
        dependencyOutput={dependencyOutput}
        projectLoads={projectLoads}
        suggestions={dispatchSuggestions}
        visibleCanvasProjectIds={visibleCanvasProjectIds}
        onGoToPlanGoal={(_planGoalId, projectId) =>
          goCC({
            to: "/plan/goal/$goalId",
            params: { goalId: projectId },
            href: buildHref(`/plan/goal/${encodeURIComponent(projectId)}`),
          })
        }
        onAddWork={(projectId) => {
          setWorkProjectId(projectId)
          setWorkOpen(true)
        }}
        onInviteMember={(projectId, wid) => {
          setInviteProjectId(projectId)
          if (wid) setInv((s) => ({ ...s, w: wid }))
          setInviteOpen(true)
        }}
        onArchiveDecision={(projectId, planGoalId, title) => {
          setArchiveTarget({ projectId, planGoalId, title })
          setArchiveOpen(true)
        }}
        onOpenAudit={openAuditDrawer}
      />
      <SideDrawer
        title={t("collab.tabApprovals")}
        open={approvalsOpen}
        onOpenChange={(next) => {
          if (!next) closeApprovals()
        }}
        modal={false}
        showOverlay={false}
        className="sm:max-w-[440px]"
      >
        <div data-testid="collab-approvals-drawer">
          <CollabApprovalPanel
            orgId={orgId}
            goalId={approvalsGoalId}
            goalDetail={approvalsGoalDetail}
            highlightPatchId={selectedPatchId}
            formatError={(e) => collabErrorMessage(e, t)}
            onLocateGoal={
              !selectedGoalId
                ? (gid) =>
                    onSearchChange(
                      buildSearch({
                        goal: gid,
                        tab: "approvals",
                        patch: selectedPatchId,
                      }),
                    )
                : undefined
            }
            onRefresh={refresh}
          />
        </div>
      </SideDrawer>
      <SideDrawer
        title={t("collab.dispatch.panelTitle")}
        open={dispatchOpen}
        onOpenChange={(next) => {
          if (!next) setNav((s) => ({ ...s, key: routeSyncKey, drawer: null }))
        }}
        modal={false}
        showOverlay={false}
        className="sm:max-w-[440px]"
      >
        <div data-testid="collab-dispatch-drawer">
          <AgentSuggestionsPanel
            orgId={orgId}
            visibleProjects={allGoals}
            loadByProjectId={loadByProjectId}
            suggestions={dispatchSuggestions}
            auditCount={auditsQuery.data?.count ?? dispatchAudits.length}
            isPending={dispatchQuery.isPending}
            isError={dispatchQuery.isError}
            onRetry={() => void dispatchQuery.refetch()}
            onOpenAudit={openAuditDrawer}
          />
        </div>
      </SideDrawer>
      <DispatchAuditDrawer
        open={auditOpen || Boolean(highlightedAuditId)}
        onOpenChange={(nextOpen) => {
          setAuditOpen(nextOpen)
          if (!nextOpen && highlightedAuditId) {
            onSearchChange(buildSearch({}, ["audit"]))
          }
        }}
        items={dispatchAudits}
        highlightedAuditId={highlightedAuditId}
        isPending={auditDrawerPending}
        isError={auditDrawerError}
        isForbidden={isAuditForbidden}
        onRetry={() => {
          void auditsQuery.refetch()
          if (validAuditId) void targetAuditQuery.refetch()
        }}
      />
      {archivePlanGoalId && (
        <ArchiveDecisionModal
          open={archiveOpen}
          onOpenChange={(next) => {
            setArchiveOpen(next)
            if (!next) setArchiveTarget(null)
          }}
          orgId={orgId}
          planGoalId={archivePlanGoalId}
          defaultDocKind="decision"
          sourceProjectId={
            archiveTarget?.projectId ?? currentProject?.id ?? null
          }
          sourceProjectTitle={
            archiveTarget?.title ?? currentProject?.title ?? null
          }
        />
      )}
      <FormDrawer
        title={t("collab.newGoalBtn")}
        open={goalOpen}
        onOpenChange={setGoalOpen}
        mutation={createGoal}
        submit={t("collab.goalSubmit")}
        dateKeys={["target_start", "target_end"]}
      >
        <Field label={t("collab.goalTitle")} name="title" required />
        <Field area label={t("collab.goalDesc")} name="description" />
        {grid([
          ["collab.goalStart", "target_start", dayIn(0)],
          ["collab.goalEnd", "target_end", dayIn(14)],
        ])}
        <Field label={t("collab.goalPriority")} name="priority" {...numIn(0)} />
      </FormDrawer>
      {effWorkProjectId && (
        <FormDrawer
          title={t("collab.addWorkBtn")}
          open={workOpen}
          onOpenChange={setWorkOpen}
          mutation={addWork}
          submit={t("collab.workSubmit")}
          dateKeys={["window_start", "window_end"]}
        >
          {projectSelect(effWorkProjectId, setWorkProjectId)}
          <Field label={t("collab.workTitle")} name="title" required />
          <Field label={t("collab.workDeliverable")} name="deliverable" />
          <div className="space-y-1 text-xs">
            <span className="block">{t("collab.workKind")}</span>
            <Select
              value={workKind}
              onValueChange={(v) => setWorkKind(v as WorkKind)}
            >
              <SelectTrigger aria-label={t("collab.workKind")} size="sm">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {WORK_KINDS.map((k) => (
                  <SelectItem key={k} value={k}>
                    {collabLabel(k)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          {grid([
            ["collab.workStart", "window_start", dayIn(0)],
            ["collab.workEnd", "window_end", dayIn(7)],
            ["collab.workHeadcount", "headcount", numIn(1, 1)],
            ["collab.workAllocation", "allocation_percent", numIn(50, 1, 100)],
          ])}
          <Field label={t("collab.workNote")} name="note" />
        </FormDrawer>
      )}
      {effInviteProjectId && (inviteOpen || inviteWorks.length > 0) && (
        <FormDrawer
          title={t("collab.inviteBtn")}
          open={inviteOpen}
          onOpenChange={(n) => {
            if (!n) setEl(false)
            setInviteOpen(n)
          }}
          mutation={inviteCollaborator}
          submit={t("collab.inviteSubmit")}
          dateKeys={["start_date", "end_date"]}
          validate={() =>
            effWorkId && effPersonId
              ? null
              : t("collab.inviteSelectionRequired")
          }
        >
          {projectSelect(effInviteProjectId, (id) => {
            setInviteProjectId(id)
            setInv((s) => ({ ...s, w: "" }))
          })}
          {sel("w", "collab.inviteWork")}
          {sel("p", "collab.invitePerson")}
          {sel("r", "collab.inviteRole")}
          <div key={effWorkId}>{grid(invFields)}</div>
          <label className="flex items-center gap-2 text-xs font-medium">
            <input
              type="checkbox"
              checked={el}
              onChange={(e) => setEl(e.target.checked)}
            />
            {t("collab.inviteElasticLabel")}
          </label>
          <Field label={t("collab.workNote")} name="note" />
        </FormDrawer>
      )}
    </>,
  )
}
