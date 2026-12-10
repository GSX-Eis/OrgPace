import {
  type QueryClient,
  type UseMutationResult,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query"
import { AxiosError } from "axios"
import { Plus } from "lucide-react"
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
import { CommandCenterTopbar } from "@/components/CommandCenter/CommandCenterTopbar"
import {
  type CollabSearchParams,
  type CollabTab,
  type CommandCenterDestination,
  clearContextTarget,
  collabBackToPlanTarget,
  describeActiveContext,
  filterProjectsByContext,
  type ProjectRouteRef,
  projectChipToCollabTarget,
  resolveCollabContext,
  switchViewTarget,
} from "@/components/CommandCenter/contextRouting"
import { DispatchAuditDrawer } from "@/components/CommandCenter/DispatchAuditDrawer"
import { ProjectLoadListPanel } from "@/components/CommandCenter/ProjectLoadListPanel"
import {
  deriveQuarterOptions,
  planKeys,
} from "@/components/CommandCenter/planUtils"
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { CollabApprovalPanel } from "./CollabApprovalPanel"
import { DependencyTab } from "./DependencyTab"
import {
  type CollabLabelKey,
  collabLabel,
  patchSummaryLines,
  patchWorkTitles,
  roleInWorkLabel,
} from "./plainLabels"
import { ScheduleTab } from "./ScheduleTab"
import { WorkloadTab } from "./WorkloadTab"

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

const TABS: [CollabTab, string][] = [
  ["schedule", "collab.tabSchedule"],
  ["workload", "collab.tabWorkload"],
  ["dependency", "collab.tabDependency"],
  ["approvals", "collab.tabApprovals"],
]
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
const badge = (v?: CollabLabelKey | null, sec?: boolean) =>
  v ? (
    <Badge variant={sec ? "secondary" : "outline"}>{collabLabel(v)}</Badge>
  ) : null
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
  tab ?? (patch ? "approvals" : "schedule")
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
  const path = { org_id: orgId }
  const goalsQuery = useQuery({
    queryKey: collabKeys.goals(orgId),
    queryFn: async () => (await CollabService.listCollabGoals({ path })).data,
  })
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
  const allGoals = (goalsQuery.data ?? []) as (NonNullable<
    typeof goalsQuery.data
  >[number] &
    ProjectRouteRef)[]
  const resolvedCtx = resolveCollabContext({
    routeProjectId: focusedProjectId,
    goalParam: selectedGoalId,
    projects: allGoals,
  })
  const goals = filterProjectsByContext(
    allGoals,
    resolvedCtx,
    searchQuery,
    quarter,
  )
  const currentGoalId = resolvedCtx.focusedProjectId
    ? goals.some((g) => g.id === resolvedCtx.focusedProjectId)
      ? resolvedCtx.focusedProjectId
      : undefined
    : resolveGoalId(goals)
  const detailQuery = useQuery({
    queryKey: collabKeys.goal(orgId, currentGoalId ?? ""),
    queryFn: async () =>
      (
        await CollabService.getCollabGoalDetail({
          path: { ...path, goal_id: currentGoalId! },
        })
      ).data,
    enabled: !!currentGoalId,
  })
  const employeesQ = useQuery({
    queryKey: ["collab", orgId, "collaborator-candidates"] as const,
    queryFn: async () =>
      (await CollabService.listCollaboratorCandidates({ path })).data,
    enabled: Boolean(currentGoalId && inviteOpen),
  })
  const tab = resolveTab(activeTab, selectedPatchId)
  const d = detailQuery.data
  const works = d?.works ?? []
  const emps = employeesQ.data ?? []
  const pick = (xs: readonly { id: string }[], id: string) =>
    xs.some((x) => x.id === id) ? id : (xs[0]?.id ?? "")
  const effWorkId = pick(works, inv.w)
  const selWork = works.find((w) => w.id === effWorkId)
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
      onSearchChange({ goal: data.id, tab })
    },
  })
  const addWork = useMutation({
    mutationFn: (fd: FormData) =>
      CollabService.proposeCollabPatch({
        path,
        body: buildAddWorkInput(currentGoalId!, fd, workKind),
      }),
    onSuccess: async () => {
      setWorkOpen(false)
      toast.success(t("collab.workSubmitted"))
      await refresh()
    },
  })
  const inviteCollaborator = useMutation({
    mutationFn: (fd: FormData) => {
      const body = buildInviteInput(
        currentGoalId!,
        effWorkId,
        effPersonId,
        inv.r,
        fd,
        el,
      )
      return CollabService.proposeCollabPatch({ path, body })
    },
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
  const projectLoads: readonly ProjectLoadSummaryOut[] = Array.isArray(
    dispatchQuery.data?.project_loads,
  )
    ? dispatchQuery.data.project_loads
    : []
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
  const visibleProjects = resolvedCtx.focusedProjectId
    ? goals.filter((g) => g.id === resolvedCtx.focusedProjectId)
    : goals
  const sidebarGoals = quarter
    ? filterProjectsByContext(
        allGoals,
        { source: "overview" },
        undefined,
        quarter,
      )
    : allGoals
  const quarterOptions = deriveQuarterOptions({
    availableQuarters: planGoalsQuery.data?.available_quarters,
    projects: allGoals,
  })
  const currentProject = allGoals.find((g) => g.id === currentGoalId)
  const currentPlanGoalId =
    currentProject?.plan_goal_id ?? resolvedCtx.filterPlanGoalId
  const archivePlanGoalId = currentPlanGoalId
  const planGoalByProjectId = new Map(
    allGoals.map((g) => [g.id, g.plan_goal_id] as const),
  )
  const ganttGoalIds = resolvedCtx.focusedProjectId
    ? currentGoalId
      ? [currentGoalId]
      : []
    : visibleProjects.map((p) => p.id)
  const openAuditDrawer = () => {
    setAuditOpen(true)
    const queryKey = ["collab", orgId, "dispatch-audits"] as const
    void (async () => {
      await client.cancelQueries({ queryKey })
      await client.invalidateQueries({ queryKey })
    })()
  }
  const sharedSearch = {
    ...(quarter ? { quarter } : {}),
    ...(searchQuery ? { q: searchQuery } : {}),
  }
  const goCC = (dest: CommandCenterDestination) =>
    onNavigateCommandCenter
      ? onNavigateCommandCenter(dest)
      : dest.to === "/collab"
        ? onSearchChange(dest.search ?? {})
        : undefined

  const detailBody = !currentGoalId ? (
    <p className="text-sm text-muted-foreground">
      {t(
        resolvedCtx.focusedProjectId
          ? "collab.commandCenter.projectNotFoundOrFiltered"
          : "collab.selectGoalPrompt",
      )}
    </p>
  ) : detailQuery.isPending ? (
    <ProfileLoading />
  ) : detailQuery.isError ? (
    <ProfileError retry={() => detailQuery.refetch()} />
  ) : d ? (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-semibold">{d.title}</h2>
        <div className="flex flex-wrap items-center gap-2">
          {badge(d.status)}
          <Badge variant="secondary">
            {t("collab.worksCount", { count: d.works?.length ?? 0 })}
          </Badge>
          {currentPlanGoalId && onNavigateCommandCenter && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() =>
                goCC(
                  collabBackToPlanTarget({
                    focusedProjectId: currentGoalId,
                    filterPlanGoalId: resolvedCtx.filterPlanGoalId,
                    projects: allGoals,
                    search: sharedSearch,
                  }),
                )
              }
            >
              {t("collab.commandCenter.backToPlan")}
            </Button>
          )}
        </div>
      </div>
      {d.description && (
        <p className="text-sm text-muted-foreground">{d.description}</p>
      )}
      <div className={`flex flex-wrap gap-4 ${muted}`}>
        <span>
          {t("collab.goalWindow", { start: d.target_start, end: d.target_end })}
        </span>
        <span>
          {d.owner_name
            ? t("collab.goalOwner", { name: d.owner_name })
            : t("collab.goalOwnerHidden")}
        </span>
      </div>
      {d.has_redacted_cross_department && (
        <p className={`rounded bg-muted/60 px-2.5 py-1.5 ${muted}`}>
          {t("collab.redactedNotice")}
        </p>
      )}
    </>
  ) : null

  const outWrap = (node: ReactNode) =>
    currentGoalId ? (
      node
    ) : (
      <SectionCard>
        <p className="text-sm text-muted-foreground">
          {t("collab.selectGoalPrompt")}
        </p>
      </SectionCard>
    )

  const [ws, we] = [selWork?.window_start, selWork?.window_end]
  const emptyP = employeesQ.isPending
    ? "collab.invitePeopleLoading"
    : "collab.inviteNoPeople"
  const sel = (k: "w" | "p" | "r", lk: string) => {
    const opts: [string, string][] =
      k === "w"
        ? works.map((w) => [w.id, w.title])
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
          {!opts.length && k === "p" && <option value="">{t(emptyP)}</option>}
          {opts.map(([ov, ol]) => (
            <option key={ov} value={ov}>
              {ol}
            </option>
          ))}
        </select>
      </label>
    )
  }
  const invFields: [string, string, ComponentProps<typeof Input>][] = [
    ["collab.workStart", "start_date", dayIn(0, ws)],
    ["collab.workEnd", "end_date", dayIn(7, we)],
    ["collab.workAllocation", "allocation_percent", numIn(50, 1, 100)],
  ]
  const doneDraft = async (goal?: string, patch?: string) => {
    if (patch) await refresh()
    const keep = {
      goal: selectedGoalId,
      tab: activeTab,
      patch: selectedPatchId,
      ...sharedSearch,
    }
    onSearchChange(patch ? { goal, tab: "approvals", patch } : keep)
  }

  return wrap(
    <>
      <CommandCenterTopbar
        activeView="collab"
        quarter={quarter}
        quarters={quarterOptions}
        searchQuery={searchQuery}
        onQuarterChange={(next) =>
          onSearchChange({
            goal: selectedGoalId,
            tab: activeTab,
            patch: selectedPatchId,
            draft: draftCardId,
            ...(highlightedAuditId ? { audit: highlightedAuditId } : {}),
            quarter: next,
            q: searchQuery,
          })
        }
        onSearchQueryChange={(next) =>
          onSearchChange({
            goal: selectedGoalId,
            tab: activeTab,
            patch: selectedPatchId,
            draft: draftCardId,
            ...(highlightedAuditId ? { audit: highlightedAuditId } : {}),
            quarter,
            q: next || undefined,
          })
        }
        contextChip={describeActiveContext(
          resolvedCtx,
          allGoals,
          flatPlanGoals,
        )}
        onClearContext={() => goCC(clearContextTarget(sharedSearch))}
        pendingSuggestionCount={pendingCount}
        onAgentClick={() =>
          document
            .getElementById("collab-agent-panel")
            ?.scrollIntoView({ behavior: "smooth", block: "nearest" })
        }
        onSwitchView={(view) =>
          goCC(
            switchViewTarget(
              view,
              {
                view: "collab",
                source: resolvedCtx.source,
                focusedProjectId: resolvedCtx.focusedProjectId,
                filterPlanGoalId: resolvedCtx.filterPlanGoalId,
                quarter,
                q: searchQuery,
                tab: activeTab,
                patch: selectedPatchId,
                draft: draftCardId,
              },
              allGoals,
            ),
          )
        }
      />
      <TopbarActions>
        <Button size="sm" onClick={() => setGoalOpen(true)}>
          <Plus aria-hidden="true" />
          {t("collab.newGoalBtn")}
        </Button>
        {currentGoalId && (
          <Button size="sm" variant="outline" onClick={() => setWorkOpen(true)}>
            <Plus aria-hidden="true" />
            {t("collab.addWorkBtn")}
          </Button>
        )}
        {currentGoalId && works.length > 0 && (
          <Button
            size="sm"
            variant="outline"
            onClick={() => setInviteOpen(true)}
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
          works={works}
          onDone={doneDraft}
        />
      )}
      <div className="grid gap-4 lg:grid-cols-[260px_minmax(0,1fr)] xl:grid-cols-[260px_minmax(0,1fr)_320px]">
        <ProjectLoadListPanel
          goals={sidebarGoals}
          loadByProjectId={loadByProjectId}
          currentGoalId={currentGoalId}
          focusedProjectId={resolvedCtx.focusedProjectId}
          filterPlanGoalId={resolvedCtx.filterPlanGoalId}
          canArchiveDecision={Boolean(archivePlanGoalId)}
          onSelectProject={(projectId) =>
            goCC(
              projectChipToCollabTarget(projectId, {
                tab,
                ...sharedSearch,
                q: goals.some((g) => g.id === projectId)
                  ? searchQuery
                  : undefined,
              }),
            )
          }
          onOpenArchiveDecision={() => setArchiveOpen(true)}
        />
        <div className="min-w-0 space-y-4">
          <SectionCard className="space-y-2">{detailBody}</SectionCard>
          <Tabs
            value={tab}
            onValueChange={(next) =>
              onSearchChange({
                goal: selectedGoalId,
                tab: next as CollabTab,
                patch: next === "approvals" ? selectedPatchId : undefined,
                ...sharedSearch,
              })
            }
          >
            <TabsList aria-label={t("collab.tabsAria")}>
              {TABS.map(([id, key]) => (
                <TabsTrigger key={id} value={id}>
                  {t(key)}
                </TabsTrigger>
              ))}
            </TabsList>
            <TabsContent value="schedule">
              {outWrap(
                <ScheduleTab
                  key={currentGoalId ?? "none"}
                  orgId={orgId}
                  goalId={currentGoalId!}
                  goalDetail={d}
                  goalSummaries={allGoals}
                  planGoalId={currentPlanGoalId}
                  ganttGoalIds={ganttGoalIds}
                  planGoalByProjectId={planGoalByProjectId}
                  focusedProjectId={resolvedCtx.focusedProjectId}
                  onBackToPlan={
                    onNavigateCommandCenter
                      ? (pid, pgid) =>
                          goCC(
                            collabBackToPlanTarget({
                              focusedProjectId: pid,
                              filterPlanGoalId:
                                pgid ?? resolvedCtx.filterPlanGoalId,
                              projects: allGoals,
                              search: sharedSearch,
                            }),
                          )
                      : undefined
                  }
                />,
              )}
            </TabsContent>
            <TabsContent value="workload">
              <WorkloadTab
                key={currentGoalId ?? "none"}
                orgId={orgId}
                goalId={currentGoalId}
              />
            </TabsContent>
            <TabsContent value="dependency">
              {outWrap(
                <DependencyTab
                  key={currentGoalId ?? "none"}
                  orgId={orgId}
                  goalId={currentGoalId!}
                  goalDetail={d}
                />,
              )}
            </TabsContent>
            <TabsContent value="approvals">
              <CollabApprovalPanel
                orgId={orgId}
                goalId={currentGoalId}
                goalDetail={d}
                highlightPatchId={selectedPatchId}
                formatError={(e) => collabErrorMessage(e, t)}
                onLocateGoal={
                  !selectedGoalId
                    ? (gid) =>
                        onSearchChange({
                          goal: gid,
                          tab: "approvals",
                          patch: selectedPatchId,
                        })
                    : undefined
                }
                onRefresh={refresh}
              />
            </TabsContent>
          </Tabs>
        </div>
        <div
          id="collab-agent-panel"
          className="min-w-0 lg:col-span-2 xl:col-span-1"
        >
          <AgentSuggestionsPanel
            orgId={orgId}
            visibleProjects={visibleProjects}
            loadByProjectId={loadByProjectId}
            suggestions={dispatchSuggestions}
            auditCount={auditsQuery.data?.count ?? dispatchAudits.length}
            isPending={dispatchQuery.isPending}
            isError={dispatchQuery.isError}
            onRetry={() => void dispatchQuery.refetch()}
            onOpenAudit={openAuditDrawer}
          />
        </div>
      </div>
      <DispatchAuditDrawer
        open={auditOpen || Boolean(highlightedAuditId)}
        onOpenChange={(nextOpen) => {
          setAuditOpen(nextOpen)
          if (!nextOpen && highlightedAuditId) {
            onSearchChange({
              goal: selectedGoalId,
              tab: activeTab,
              patch: selectedPatchId,
              draft: draftCardId,
              ...sharedSearch,
            })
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
          onOpenChange={setArchiveOpen}
          orgId={orgId}
          planGoalId={archivePlanGoalId}
          defaultDocKind="decision"
          sourceProjectId={currentProject?.id ?? null}
          sourceProjectTitle={d?.title ?? currentProject?.title ?? null}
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
      {currentGoalId && (
        <FormDrawer
          title={t("collab.addWorkBtn")}
          open={workOpen}
          onOpenChange={setWorkOpen}
          mutation={addWork}
          submit={t("collab.workSubmit")}
          dateKeys={["window_start", "window_end"]}
        >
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
      {currentGoalId && works.length > 0 && (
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
