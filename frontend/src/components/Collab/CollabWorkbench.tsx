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
import { type CollabLabelKey, collabLabel, relationLabel } from "./plainLabels"
import { ScheduleTab } from "./ScheduleTab"

export type CollabTab = "schedule" | "workload" | "dependency" | "approvals"
export type CollabSearch = { goal?: string; tab?: CollabTab; patch?: string }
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
const rowCls =
  "flex flex-wrap items-center justify-between gap-2 rounded-md border border-surface-border p-2.5 text-sm"
const dayIn = (d: number) => ({
  type: "date" as const,
  required: true,
  defaultValue: new Date(Date.now() + d * 86_400_000)
    .toISOString()
    .slice(0, 10),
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
) {
  const start = String(fd.get(s) ?? "")
  const end = String(fd.get(e) ?? "")
  const err = start && end && start > end ? t("collab.errDateOrder") : null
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
          submitCollabForm(fd, p.dateKeys, t, p.mutation, setFormErr)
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

export function CollabWorkbench({
  orgId,
  selectedGoalId,
  activeTab,
  selectedPatchId,
  onSearchChange,
}: {
  orgId: string
  selectedGoalId?: string
  activeTab?: CollabTab
  selectedPatchId?: string
  onSearchChange: (next: CollabSearch) => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [goalOpen, setGoalOpen] = useState(false)
  const [workOpen, setWorkOpen] = useState(false)
  const [workKind, setWorkKind] = useState<WorkKind>("execution")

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
  const tab = resolveTab(activeTab, selectedPatchId)
  const d = detailQuery.data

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

  const red = t("collab.redactedPerson")
  type Row = [
    string | number,
    string,
    string | null,
    ...(CollabLabelKey | null | undefined)[],
  ]
  const panels: [
    Exclude<CollabTab, "schedule" | "approvals">,
    string,
    string,
    Row[],
  ][] = [
    [
      "workload",
      "collab.workloadHint",
      "collab.emptyCommitments",
      (d?.commitments ?? []).map((c, i) => [
        c.id ?? `${c.work_id}-${i}`,
        c.person_redacted || !c.employee_name ? red : c.employee_name,
        !c.person_redacted && c.allocation_percent != null
          ? t("collab.allocationSummary", {
              percent: c.allocation_percent,
              start: c.start_date ?? "",
              end: c.end_date ?? "",
            })
          : null,
        c.status,
        c.tracking_state,
      ]),
    ],
    [
      "dependency",
      "collab.dependencyHint",
      "collab.emptyRelations",
      (d?.relations ?? []).map((r, i) => [
        r.id ?? i,
        relationLabel(r),
        r.source_employee_name || r.target_employee_name
          ? `${r.source_employee_name ?? red} → ${r.target_employee_name ?? red}`
          : null,
      ]),
    ],
  ]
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
      </TopbarActions>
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
              {currentGoalId ? (
                <ScheduleTab
                  key={currentGoalId}
                  orgId={orgId}
                  goalId={currentGoalId}
                  goalDetail={d}
                />
              ) : (
                <SectionCard>
                  <p className="text-sm text-muted-foreground">
                    {t("collab.selectGoalPrompt")}
                  </p>
                </SectionCard>
              )}
            </TabsContent>
            {panels.map(([k, hk, ek, items]) => (
              <TabsContent key={k} value={k}>
                <SectionCard className="space-y-3">
                  <p className={muted}>{t(hk)}</p>
                  {items.length ? (
                    <ul className="space-y-2">
                      {items.map(([id, title, sub, b1, b2]) => (
                        <li key={id} className={rowCls}>
                          <div>
                            <p className="font-medium">{title}</p>
                            {sub && <p className={muted}>{sub}</p>}
                          </div>
                          {(b1 || b2) && (
                            <div className="flex gap-1.5">
                              {badge(b1)}
                              {badge(b2, true)}
                            </div>
                          )}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="text-sm text-muted-foreground">{t(ek)}</p>
                  )}
                </SectionCard>
              </TabsContent>
            ))}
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
    </>,
  )
}
