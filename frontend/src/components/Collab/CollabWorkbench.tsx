import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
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
import { SetupError } from "@/components/Setup/SetupError"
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
import { collabLabel, relationLabel } from "./plainLabels"

export type CollabTab = "schedule" | "workload" | "dependency" | "approvals"
export type CollabSearch = { goal?: string; tab?: CollabTab; patch?: string }
export const collabKeys = {
  all: (orgId: string) => ["collab", orgId] as const,
  goals: (orgId: string) => ["collab", orgId, "goals"] as const,
  goal: (orgId: string, id: string) => ["collab", orgId, "goal", id] as const,
  patches: (orgId: string, goalId?: string, pending = false) =>
    ["collab", orgId, "patches", goalId ?? "all", pending] as const,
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
const muted = "text-xs text-muted-foreground"
const rowCls =
  "flex flex-wrap items-center justify-between gap-2 rounded-md border border-surface-border p-2.5 text-sm"
const isoDay = (d = 0) =>
  new Date(Date.now() + d * 86_400_000).toISOString().slice(0, 10)
const dayIn = (d: number) => ({
  type: "date" as const,
  required: true,
  defaultValue: isoDay(d),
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
  workId: string = crypto.randomUUID(),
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

function Field({
  label,
  ...p
}: ComponentProps<typeof Input> & { label: string }) {
  const id = useId()
  return (
    <div className="space-y-1 text-xs">
      <label htmlFor={id} className="block">
        {label}
      </label>
      <Input id={id} {...p} />
    </div>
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

  const goalsQuery = useQuery({
    queryKey: collabKeys.goals(orgId),
    queryFn: async () =>
      (await CollabService.listCollabGoals({ path: { org_id: orgId } })).data,
  })
  const goals = goalsQuery.data ?? []
  const currentGoalId = resolveGoalId(goals, selectedGoalId)
  const detailQuery = useQuery({
    queryKey: collabKeys.goal(orgId, currentGoalId ?? ""),
    queryFn: async () =>
      (
        await CollabService.getCollabGoalDetail({
          path: { org_id: orgId, goal_id: currentGoalId! },
        })
      ).data,
    enabled: !!currentGoalId,
  })
  const tab = resolveTab(activeTab, selectedPatchId)
  const detail = detailQuery.data

  const tabBody = (
    key: CollabTab,
    hint: string,
    empty: string,
    items: ReactNode[],
  ) => (
    <TabsContent key={key} value={key}>
      <SectionCard className="space-y-3">
        <p className={muted}>{hint}</p>
        {items.length ? (
          <ul className="space-y-2">{items}</ul>
        ) : (
          <p className="text-sm text-muted-foreground">{empty}</p>
        )}
      </SectionCard>
    </TabsContent>
  )

  return (
    <WorkspacePage
      aria-label={t("collab.workbenchAria")}
      className="space-y-4"
      data-collab-goal={selectedGoalId ?? ""}
      data-collab-tab={activeTab ?? ""}
      data-collab-patch={selectedPatchId ?? ""}
    >
      <h1 className="sr-only">{t("collab.shellTitle")}</h1>
      {goalsQuery.isPending ? (
        <ProfileLoading />
      ) : goalsQuery.isError ? (
        <ProfileError retry={() => goalsQuery.refetch()} />
      ) : (
        <>
          <TopbarActions>
            <Button size="sm" onClick={() => setGoalOpen(true)}>
              <Plus aria-hidden="true" />
              <span>{t("collab.newGoalBtn")}</span>
            </Button>
            {currentGoalId && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => setWorkOpen(true)}
              >
                <Plus aria-hidden="true" />
                <span>{t("collab.addWorkBtn")}</span>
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
                  {goals.map((g) => {
                    const active = g.id === currentGoalId
                    return (
                      <li key={g.id}>
                        <button
                          type="button"
                          onClick={() => onSearchChange({ goal: g.id, tab })}
                          aria-current={active ? "true" : undefined}
                          className={`w-full rounded-md border p-2.5 text-left transition-colors ${active ? "border-primary bg-primary/5" : "border-surface-border hover:bg-muted/50"}`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="truncate font-medium text-sm">
                              {g.title}
                            </span>
                            <Badge variant="outline">
                              {collabLabel(g.status)}
                            </Badge>
                          </div>
                          <p className={`mt-1 ${muted}`}>
                            {g.target_start} – {g.target_end}
                          </p>
                        </button>
                      </li>
                    )
                  })}
                </ul>
              )}
            </SectionCard>
            <div className="min-w-0 space-y-4">
              <SectionCard className="space-y-2">
                {!currentGoalId ? (
                  <p className="text-sm text-muted-foreground">
                    {t("collab.selectGoalPrompt")}
                  </p>
                ) : detailQuery.isPending ? (
                  <ProfileLoading />
                ) : detailQuery.isError ? (
                  <ProfileError retry={() => detailQuery.refetch()} />
                ) : detail ? (
                  <>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h2 className="text-base font-semibold">
                        {detail.title}
                      </h2>
                      <div className="flex flex-wrap gap-2">
                        <Badge variant="outline">
                          {collabLabel(detail.status)}
                        </Badge>
                        <Badge variant="secondary">
                          {t("collab.worksCount", {
                            count: detail.works?.length ?? 0,
                          })}
                        </Badge>
                      </div>
                    </div>
                    {detail.description && (
                      <p className="text-sm text-muted-foreground">
                        {detail.description}
                      </p>
                    )}
                    <div className={`flex flex-wrap gap-4 ${muted}`}>
                      <span>
                        {t("collab.goalWindow", {
                          start: detail.target_start,
                          end: detail.target_end,
                        })}
                      </span>
                      <span>
                        {detail.owner_name
                          ? t("collab.goalOwner", { name: detail.owner_name })
                          : t("collab.goalOwnerHidden")}
                      </span>
                    </div>
                    {detail.has_redacted_cross_department && (
                      <p
                        className={`rounded bg-muted/60 px-2.5 py-1.5 ${muted}`}
                      >
                        {t("collab.redactedNotice")}
                      </p>
                    )}
                  </>
                ) : null}
              </SectionCard>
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
                {tabBody(
                  "schedule",
                  t("collab.scheduleHint"),
                  t("collab.emptyWorks"),
                  (detail?.works ?? []).map((w) => (
                    <li key={w.id} className={rowCls}>
                      <div>
                        <p className="font-medium">{w.title}</p>
                        <p className={muted}>
                          {collabLabel(w.work_kind)} · {w.window_start} –{" "}
                          {w.window_end}
                        </p>
                      </div>
                      <Badge variant="outline">{collabLabel(w.status)}</Badge>
                    </li>
                  )),
                )}
                {tabBody(
                  "workload",
                  t("collab.workloadHint"),
                  t("collab.emptyCommitments"),
                  (detail?.commitments ?? []).map((c, i) => (
                    <li key={c.id ?? `${c.work_id}-${i}`} className={rowCls}>
                      <div>
                        <p className="font-medium">
                          {c.person_redacted || !c.employee_name
                            ? t("collab.redactedPerson")
                            : c.employee_name}
                        </p>
                        {!c.person_redacted && c.allocation_percent != null && (
                          <p className={muted}>
                            {t("collab.allocationSummary", {
                              percent: c.allocation_percent,
                              start: c.start_date ?? "",
                              end: c.end_date ?? "",
                            })}
                          </p>
                        )}
                      </div>
                      <div className="flex gap-1.5">
                        {c.status && (
                          <Badge variant="outline">
                            {collabLabel(c.status)}
                          </Badge>
                        )}
                        {c.tracking_state && (
                          <Badge variant="secondary">
                            {collabLabel(c.tracking_state)}
                          </Badge>
                        )}
                      </div>
                    </li>
                  )),
                )}
                {tabBody(
                  "dependency",
                  t("collab.dependencyHint"),
                  t("collab.emptyRelations"),
                  (detail?.relations ?? []).map((r, i) => (
                    <li
                      key={r.id ?? i}
                      className="rounded-md border border-surface-border p-2.5 text-sm"
                    >
                      <p className="font-medium">{relationLabel(r)}</p>
                      {(r.source_employee_name || r.target_employee_name) && (
                        <p className={muted}>
                          {r.source_employee_name ?? t("collab.redactedPerson")}{" "}
                          →{" "}
                          {r.target_employee_name ?? t("collab.redactedPerson")}
                        </p>
                      )}
                    </li>
                  )),
                )}
                <TabsContent value="approvals">
                  <SectionCard
                    className="space-y-2"
                    data-selected-patch={selectedPatchId ?? ""}
                  >
                    <p className={muted}>{t("collab.approvalsHint")}</p>
                    {selectedPatchId && (
                      <p className={muted}>
                        {t("collab.selectedPatchHint", { id: selectedPatchId })}
                      </p>
                    )}
                  </SectionCard>
                </TabsContent>
              </Tabs>
            </div>
          </div>
          <CreateGoalDrawer
            orgId={orgId}
            open={goalOpen}
            onOpenChange={setGoalOpen}
            onCreated={async (id) => {
              await client.invalidateQueries({
                queryKey: collabKeys.goals(orgId),
              })
              onSearchChange({ goal: id, tab })
            }}
          />
          {currentGoalId && (
            <AddWorkDrawer
              orgId={orgId}
              goalId={currentGoalId}
              open={workOpen}
              onOpenChange={setWorkOpen}
              onSubmitted={() =>
                client.invalidateQueries({ queryKey: collabKeys.all(orgId) })
              }
            />
          )}
        </>
      )}
    </WorkspacePage>
  )
}

function CreateGoalDrawer({
  orgId,
  open,
  onOpenChange,
  onCreated,
}: {
  orgId: string
  open: boolean
  onOpenChange: (o: boolean) => void
  onCreated: (id: string) => Promise<void>
}) {
  const { t } = useTranslation()
  const create = useMutation({
    mutationFn: (fd: FormData) =>
      CollabService.createCollabGoal({
        path: { org_id: orgId },
        body: buildGoalInput(fd),
      }),
    onSuccess: async ({ data }) => {
      onOpenChange(false)
      toast.success(t("collab.goalCreated"))
      await onCreated(data.id)
    },
  })
  return (
    <SideDrawer
      title={t("collab.newGoalBtn")}
      open={open}
      onOpenChange={(n) => !create.isPending && onOpenChange(n)}
    >
      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault()
          create.mutate(new FormData(e.currentTarget))
        }}
      >
        <Field label={t("collab.goalTitle")} name="title" required />
        <label className="block space-y-1 text-xs">
          <span className="block">{t("collab.goalDesc")}</span>
          <textarea
            name="description"
            className="block min-h-20 w-full rounded-md border bg-background p-2 text-sm"
          />
        </label>
        <div className="grid grid-cols-2 gap-2">
          <Field
            label={t("collab.goalStart")}
            name="target_start"
            {...dayIn(0)}
          />
          <Field label={t("collab.goalEnd")} name="target_end" {...dayIn(14)} />
        </div>
        <Field label={t("collab.goalPriority")} name="priority" {...numIn(0)} />
        <SetupError error={create.error} />
        <Button type="submit" disabled={create.isPending}>
          {t("collab.goalSubmit")}
        </Button>
      </form>
    </SideDrawer>
  )
}

function AddWorkDrawer({
  orgId,
  goalId,
  open,
  onOpenChange,
  onSubmitted,
}: {
  orgId: string
  goalId: string
  open: boolean
  onOpenChange: (o: boolean) => void
  onSubmitted: () => Promise<void>
}) {
  const { t } = useTranslation()
  const [workKind, setWorkKind] = useState<WorkKind>("execution")
  const addWork = useMutation({
    mutationFn: (fd: FormData) =>
      CollabService.proposeCollabPatch({
        path: { org_id: orgId },
        body: buildAddWorkInput(goalId, fd, workKind),
      }),
    onSuccess: async () => {
      onOpenChange(false)
      toast.success(t("collab.workSubmitted"))
      await onSubmitted()
    },
  })
  return (
    <SideDrawer
      title={t("collab.addWorkBtn")}
      open={open}
      onOpenChange={(n) => !addWork.isPending && onOpenChange(n)}
    >
      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault()
          addWork.mutate(new FormData(e.currentTarget))
        }}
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
        <div className="grid grid-cols-2 gap-2">
          <Field
            label={t("collab.workStart")}
            name="window_start"
            {...dayIn(0)}
          />
          <Field label={t("collab.workEnd")} name="window_end" {...dayIn(7)} />
          <Field
            label={t("collab.workHeadcount")}
            name="headcount"
            {...numIn(1, 1)}
          />
          <Field
            label={t("collab.workAllocation")}
            name="allocation_percent"
            {...numIn(50, 1, 100)}
          />
        </div>
        <Field label={t("collab.workNote")} name="note" />
        <SetupError error={addWork.error} />
        <Button type="submit" disabled={addWork.isPending}>
          {t("collab.workSubmit")}
        </Button>
      </form>
    </SideDrawer>
  )
}
