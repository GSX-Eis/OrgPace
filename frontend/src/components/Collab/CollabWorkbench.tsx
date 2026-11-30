import {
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
  type DraftCardOut,
  EmployeesService,
  type GoalCreateInput,
  type PatchProposeInput,
  type WorkKind,
} from "@/client"
import { TopbarActions } from "@/components/Common/TopbarSlot"
import {
  SectionCard,
  SideDrawer,
  WorkspacePage,
} from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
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
  patchOpSummary,
  roleInWorkLabel,
} from "./plainLabels"
import { ScheduleTab } from "./ScheduleTab"
import { WorkloadTab } from "./WorkloadTab"

export type CollabTab = "schedule" | "workload" | "dependency" | "approvals"
export type CollabSearch = {
  goal?: string
  tab?: CollabTab
  patch?: string
  draft?: string
}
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
const ERR: Record<string, string> = {
  patch_invalid: "collab.errInvalid",
  patch_error: "collab.errInvalid",
  patch_apply_failed: "collab.errInvalid",
  expired: "collab.errExpired",
  over_regular_cap: "collab.errOverload",
  overload: "collab.errOverload",
}
const muted = "text-xs text-muted-foreground"
const dayIn = (d: number, v?: string) => ({
  type: "date" as const,
  required: true,
  defaultValue:
    v ?? new Date(Date.now() + d * 86_400_000).toISOString().slice(0, 10),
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

function SelectField(p: {
  label: string
  value: string
  onChange: (v: string) => void
  options: [string, string][]
  disabled?: boolean
  placeholder?: string
}) {
  return (
    <div className="space-y-1 text-xs">
      <span className="block">{p.label}</span>
      <Select value={p.value} onValueChange={p.onChange} disabled={p.disabled}>
        <SelectTrigger aria-label={p.label} size="sm">
          <SelectValue placeholder={p.placeholder} />
        </SelectTrigger>
        <SelectContent>
          {p.options.map(([v, label]) => (
            <SelectItem key={v} value={v}>
              {label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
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
  const body = (c: DraftCardOut) => ({
    goal_id: c.goal_id,
    ops: c.ops ?? [],
    note: c.note ?? "",
    allow_elastic: Boolean(c.allow_elastic),
  })
  const dq = useQuery({
    queryKey: ["collab", p.orgId, "draft-card", p.draftCardId] as const,
    queryFn: async () =>
      (
        await S.getCollabDraftCard({
          path: { ...path, card_id: p.draftCardId },
        })
      ).data,
    retry: false,
  })
  const card = dq.data
  const pq = useQuery({
    queryKey: ["collab", p.orgId, "draft-preview", p.draftCardId] as const,
    queryFn: async () =>
      (await S.previewCollabPatch({ path, body: body(card!) })).data,
    enabled: Boolean(card),
    retry: false,
  })
  const sub = useMutation({
    mutationFn: (c: DraftCardOut) =>
      S.proposeCollabPatch({ path, body: { ...body(c), kind: "propose" } }),
    onSuccess: async ({ data }, c) => {
      toast.success(t("collab.draftSubmitted"))
      await p.onDone(c.goal_id, data.id)
    },
  })
  if (dq.isPending)
    return (
      <SectionCard>
        <ProfileLoading />
      </SectionCard>
    )
  if (dq.isError || !card) {
    const miss =
      dq.error instanceof AxiosError &&
      [403, 404].includes(dq.error.response?.status ?? 0)
    return (
      <SectionCard className="space-y-2 border-destructive/40">
        <p role="alert" className="text-sm text-destructive">
          {miss ? t("collab.draftNotFound") : collabErrorMessage(dq.error, t)}
        </p>
        <Button size="sm" variant="ghost" onClick={() => void p.onDone()}>
          {t("common.actions.cancel")}
        </Button>
      </SectionCard>
    )
  }
  const pv = pq.data
  const bad = Boolean(
    pv &&
      (pv.committable === false || !pv.is_feasible || pv.hard_findings?.length),
  )
  const held = Boolean(
    pv && (pv.verdict === "withheld" || pv.feasibility.withheld),
  )
  const errCls = "text-xs text-destructive"
  const pvErr = pq.isError || bad
  const pvKey = held
    ? "collab.draftPreviewWithheld"
    : bad
      ? "collab.draftPreviewBlocked"
      : pv?.soft_risks?.length
        ? "collab.draftPreviewSoftRisk"
        : "collab.draftPreviewFeasible"
  const pvMsg = pq.isPending
    ? t("collab.draftPreviewLoading")
    : pq.isError
      ? collabErrorMessage(pq.error, t)
      : pv && t(pvKey)
  const pvCls = pvErr
    ? errCls
    : held || pq.isPending
      ? muted
      : "text-xs text-emerald-700 dark:text-emerald-300"
  const workTitles = Object.fromEntries(p.works.map((w) => [w.id, w.title]))
  const lines = card.summary_lines?.length
    ? card.summary_lines
    : (card.ops ?? []).map((op) => patchOpSummary(op, { workTitles }))
  const subErr = collabErrorMessage(sub.error, t)
  const busy = sub.isPending
  const submitDraft = () => sub.mutate(card)
  return (
    <SectionCard
      aria-label={t("collab.draftRegionAria")}
      data-draft-card-id={card.card_id}
      className="space-y-2 border-primary/40 bg-primary/5"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-sm font-semibold">{card.title}</h2>
          <Badge variant="outline">{t("collab.draftBadge")}</Badge>
          {card.allow_elastic && (
            <Badge variant="secondary">{t("collab.elasticBadge")}</Badge>
          )}
        </div>
        <span className={muted}>{card.goal_title}</span>
      </div>
      {lines.length > 0 ? (
        <ul className={`list-disc space-y-0.5 pl-4 ${muted}`}>
          {lines.map((l, i) => (
            <li key={i}>{l}</li>
          ))}
        </ul>
      ) : (
        card.note && <p className={muted}>{card.note}</p>
      )}
      {pvMsg && (
        <p role={pvErr ? "alert" : "status"} className={pvCls}>
          {pvMsg}
        </p>
      )}
      {subErr && (
        <p role="alert" className={errCls}>
          {subErr}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          disabled={busy || pq.isPending || pvErr}
          onClick={submitDraft}
        >
          {t("collab.draftSubmitBtn")}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          disabled={busy}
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
  activeTab,
  selectedPatchId,
  draftCardId,
  onSearchChange,
}: {
  orgId: string
  selectedGoalId?: string
  activeTab?: CollabTab
  selectedPatchId?: string
  draftCardId?: string
  onSearchChange: (next: CollabSearch) => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const elasticId = useId()
  const [goalOpen, setGoalOpen] = useState(false)
  const [workOpen, setWorkOpen] = useState(false)
  const [inviteOpen, setInviteOpen] = useState(false)
  const [workKind, setWorkKind] = useState<WorkKind>("execution")
  const [inv, setInv] = useState<{
    w: string
    p: string
    r: InviteRole
    el: boolean
  }>({ w: "", p: "", r: "execution", el: false })

  const path = { org_id: orgId }
  const goalsQuery = useQuery({
    queryKey: collabKeys.goals(orgId),
    queryFn: async () => (await CollabService.listCollabGoals({ path })).data,
  })
  const goals = goalsQuery.data ?? []
  const currentGoalId = resolveGoalId(goals, selectedGoalId)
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
    queryKey: ["collab", orgId, "visible-employees"] as const,
    queryFn: async () =>
      (
        await EmployeesService.readEmployees({
          path,
          query: { employment_status: "active", limit: 100 },
        })
      ).data.data,
    enabled: Boolean(currentGoalId && inviteOpen),
  })
  const tab = resolveTab(activeTab, selectedPatchId)
  const d = detailQuery.data
  const works = d?.works ?? []
  const effWorkId = works.some((w) => w.id === inv.w)
    ? inv.w
    : (works[0]?.id ?? "")
  const selWork = works.find((w) => w.id === effWorkId)
  const emps = employeesQ.data ?? []
  const effPersonId = emps.some((e) => e.id === inv.p)
    ? inv.p
    : (emps[0]?.id ?? "")
  const createGoal = useMutation({
    mutationFn: (fd: FormData) =>
      CollabService.createCollabGoal({ path, body: buildGoalInput(fd) }),
    onSuccess: async ({ data }) => {
      setGoalOpen(false)
      toast.success(t("collab.goalCreated"))
      await client.invalidateQueries({ queryKey: collabKeys.goals(orgId) })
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
      await client.invalidateQueries({ queryKey: collabKeys.all(orgId) })
    },
  })
  const inviteCollaborator = useMutation({
    mutationFn: (fd: FormData) =>
      CollabService.proposeCollabPatch({
        path,
        body: buildInviteInput(
          currentGoalId!,
          effWorkId,
          effPersonId,
          inv.r,
          fd,
          inv.el,
        ),
      }),
    onSuccess: async () => {
      setInviteOpen(false)
      setInv((s) => ({ ...s, el: false }))
      toast.success(t("collab.inviteSubmitted"))
      await client.invalidateQueries({ queryKey: collabKeys.all(orgId) })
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

  const detailBody = !currentGoalId ? (
    <p className="text-sm text-muted-foreground">
      {t("collab.selectGoalPrompt")}
    </p>
  ) : detailQuery.isPending ? (
    <ProfileLoading />
  ) : detailQuery.isError ? (
    <ProfileError retry={() => detailQuery.refetch()} />
  ) : d ? (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-semibold">{d.title}</h2>
        <div className="flex gap-2">
          {badge(d.status)}
          <Badge variant="secondary">
            {t("collab.worksCount", { count: d.works?.length ?? 0 })}
          </Badge>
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

  return wrap(
    <>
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
          onDone={async (gid, pid) => {
            if (pid)
              await client.invalidateQueries({
                queryKey: collabKeys.all(orgId),
              })
            onSearchChange(
              pid
                ? { goal: gid, tab: "approvals", patch: pid }
                : {
                    goal: currentGoalId,
                    tab: activeTab,
                    patch: selectedPatchId,
                  },
            )
          }}
        />
      )}
      <div className="grid gap-4 lg:grid-cols-[280px_1fr]">
        <SectionCard className="space-y-2 p-3">
          <h2 className="text-sm font-semibold">
            {t("collab.goalsListTitle")}
          </h2>
          {goals.length === 0 ? (
            <p className={muted}>{t("collab.emptyGoals")}</p>
          ) : (
            <ul className="space-y-1.5">
              {goals.map((g) => (
                <li key={g.id}>
                  <button
                    type="button"
                    onClick={() => onSearchChange({ goal: g.id, tab })}
                    aria-current={g.id === currentGoalId ? "true" : undefined}
                    className={`w-full rounded-md border p-2.5 text-left transition-colors ${g.id === currentGoalId ? "border-primary bg-primary/5" : "border-surface-border hover:bg-muted/50"}`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-medium text-sm">
                        {g.title}
                      </span>
                      {badge(g.status)}
                    </div>
                    <p className={`mt-1 ${muted}`}>
                      {g.target_start} – {g.target_end}
                    </p>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </SectionCard>
        <div className="min-w-0 space-y-4">
          <SectionCard className="space-y-2">{detailBody}</SectionCard>
          <Tabs
            value={tab}
            onValueChange={(next) =>
              onSearchChange({
                goal: currentGoalId,
                tab: next as CollabTab,
                patch: next === "approvals" ? selectedPatchId : undefined,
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
                />,
              )}
            </TabsContent>
            <TabsContent value="workload">
              {outWrap(
                <WorkloadTab
                  key={currentGoalId ?? "none"}
                  orgId={orgId}
                  goalId={currentGoalId!}
                />,
              )}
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
                onRefresh={() =>
                  client.invalidateQueries({ queryKey: collabKeys.all(orgId) })
                }
              />
            </TabsContent>
          </Tabs>
        </div>
      </div>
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
            if (!n) setInv((s) => ({ ...s, el: false }))
            setInviteOpen(n)
          }}
          mutation={inviteCollaborator}
          submit={t("collab.inviteSubmit")}
          dateKeys={["start_date", "end_date"]}
          validate={() =>
            !effWorkId || !effPersonId
              ? t("collab.inviteSelectionRequired")
              : null
          }
        >
          <SelectField
            label={t("collab.inviteWork")}
            value={effWorkId}
            onChange={(w) => setInv((s) => ({ ...s, w }))}
            options={works.map((w) => [w.id, w.title])}
          />
          <SelectField
            label={t("collab.invitePerson")}
            value={effPersonId}
            onChange={(p) => setInv((s) => ({ ...s, p }))}
            options={emps.map((e) => [e.id, e.display_name])}
            disabled={employeesQ.isPending || !emps.length}
            placeholder={t(
              employeesQ.isPending
                ? "collab.invitePeopleLoading"
                : "collab.inviteNoPeople",
            )}
          />
          <SelectField
            label={t("collab.inviteRole")}
            value={inv.r}
            onChange={(r) => setInv((s) => ({ ...s, r: r as InviteRole }))}
            options={INVITE_ROLES.map((r) => [r, roleInWorkLabel(r)])}
          />
          <div key={effWorkId}>
            {grid([
              [
                "collab.workStart",
                "start_date",
                dayIn(0, selWork?.window_start),
              ],
              ["collab.workEnd", "end_date", dayIn(7, selWork?.window_end)],
              [
                "collab.workAllocation",
                "allocation_percent",
                numIn(50, 1, 100),
              ],
            ])}
          </div>
          <label
            htmlFor={elasticId}
            className="flex items-center gap-2 text-xs font-medium"
          >
            <Checkbox
              id={elasticId}
              checked={inv.el}
              onCheckedChange={(v) => setInv((s) => ({ ...s, el: v === true }))}
            />
            {t("collab.inviteElasticLabel")}
          </label>
          <Field label={t("collab.workNote")} name="note" />
        </FormDrawer>
      )}
    </>,
  )
}
