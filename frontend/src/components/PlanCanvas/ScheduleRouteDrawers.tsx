import { useMutation, useQuery } from "@tanstack/react-query"
import { AxiosError } from "axios"
import type { TFunction } from "i18next"
import { ShieldAlert, Sparkles } from "lucide-react"
import { type ReactNode, useMemo, useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  CollabService,
  type DisplacedProjectOut,
  type DraftCardOut,
  type JsonValue,
  type PatchGroupInput,
  type PatchGroupMemberInput,
  type PatchGroupPreviewOut,
  type PatchLoadImpactOut,
  type PatchPreviewInput,
  type PatchPreviewOut,
  type PreviewFinding,
  type SafeAlternativeOut,
} from "@/client"
import {
  resolveWorkloadRingState,
  type WorkloadRingState,
} from "@/components/Capacity/WorkloadRingBadge"
import { collabErrorMessage } from "@/components/Collab/collabShared"
import {
  patchSummaryLines,
  patchWorkTitles,
} from "@/components/Collab/plainLabels"
import { SideDrawer } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { getLocale } from "@/i18n"

const UUID_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const ACTION_KEYS: Record<string, string> = {
  collab_dispatch_adopted: "audit.actions.collab_dispatch_adopted",
  collab_dispatch_auto_executed: "audit.actions.collab_dispatch_auto_executed",
  collab_dispatch_auto_toggled: "audit.actions.collab_dispatch_auto_toggled",
}

function DrawerShell({
  title,
  testId,
  onClose,
  children,
}: {
  title: string
  testId: string
  onClose: () => void
  children: ReactNode
}) {
  return (
    <SideDrawer
      open
      modal={false}
      showOverlay={false}
      onOpenChange={(o) => !o && onClose()}
      title={title}
    >
      <div data-testid={testId} className="space-y-3 text-xs">
        {children}
      </div>
    </SideDrawer>
  )
}

type DraftLoadRow = {
  key: string
  person: string
  week: string
  change: string
  state: WorkloadRingState
}

const STATE_RANK: Record<WorkloadRingState, number> = {
  unconfirmed: 0,
  regular: 1,
  elastic: 2,
  over_limit: 3,
}

function extractLoadRows(
  pv: PatchPreviewOut | PatchGroupPreviewOut | undefined,
  unknownPerson: string,
  redactedPerson: string,
): DraftLoadRow[] {
  if (!pv) return []
  const rows: DraftLoadRow[] = []
  const seen = new Set<string>()
  for (const li of pv.load_impact ?? []) {
    const person = li.is_redacted
      ? redactedPerson
      : (li.employee_name ?? li.employee_id ?? unknownPerson)
    const key = `${li.is_redacted ? "redacted" : (li.employee_id ?? person)}:${li.week_start}`
    const state: WorkloadRingState = li.exceeds_hard_cap
      ? "over_limit"
      : (li.load_state ?? "regular")
    const prev = rows.find((r) => r.key === key)
    if (prev) {
      // Redacted rows merge per week and keep the highest risk tier.
      if (STATE_RANK[state] > STATE_RANK[prev.state]) prev.state = state
      continue
    }
    seen.add(key)
    rows.push({
      key,
      person,
      week: li.week_start,
      change:
        li.before_percent != null && li.after_percent != null
          ? `${li.before_percent}% → ${li.after_percent}%`
          : "—",
      state,
    })
  }
  const pushFinding = (f: PreviewFinding, fallbackState: WorkloadRingState) => {
    const d = (f.details ?? {}) as Record<string, unknown>
    const pid =
      f.person_id ?? (typeof d.person_id === "string" ? d.person_id : null)
    const week =
      f.week_start ?? (typeof d.week_start === "string" ? d.week_start : "—")
    const before =
      typeof d.before_percent === "number" ? d.before_percent : null
    const after =
      typeof d.after_percent === "number"
        ? d.after_percent
        : typeof d.total_load_percent === "number"
          ? d.total_load_percent
          : null
    if (
      !pid &&
      after == null &&
      !f.code.includes("capacity") &&
      !f.code.includes("overload")
    )
      return
    const key = `${pid ?? f.code}:${week}`
    if (seen.has(key)) return
    seen.add(key)
    const rawState = d.load_state
    const state: WorkloadRingState =
      rawState === "regular" ||
      rawState === "elastic" ||
      rawState === "over_limit" ||
      rawState === "unconfirmed"
        ? rawState
        : after != null
          ? resolveWorkloadRingState(after)
          : fallbackState
    const person =
      typeof d.person_name === "string" ? d.person_name : (pid ?? unknownPerson)
    const change =
      before != null && after != null
        ? `${before}% → ${after}%`
        : after != null
          ? `${after}%`
          : f.message
    rows.push({ key, person, week, change, state })
  }
  for (const f of pv.hard_findings ?? []) pushFinding(f, "over_limit")
  for (const f of pv.soft_risks ?? []) pushFinding(f, "elastic")
  for (const [pid, wk] of pv.diff_impact?.new_overloaded_weeks ?? []) {
    const key = `${pid}:${wk}`
    if (seen.has(key)) continue
    seen.add(key)
    rows.push({
      key,
      person: pid,
      week: wk,
      change: ">100%",
      state: "over_limit",
    })
  }
  return rows
}

const STATE_RING_KEY: Record<WorkloadRingState, string> = {
  regular: "capacity.ring.regular",
  elastic: "capacity.ring.elastic",
  over_limit: "capacity.ring.overLimit",
  unconfirmed: "capacity.ring.unconfirmed",
}

export function mergeDisplaced(
  lists: ReadonlyArray<readonly DisplacedProjectOut[] | undefined>,
): DisplacedProjectOut[] {
  const by = new Map<string, DisplacedProjectOut>()
  for (const d of lists.flatMap((l) => l ?? [])) {
    if (!d.is_critical_path && (d.delay_workdays ?? 0) <= 0) continue
    const p = by.get(d.goal_id)
    by.set(
      d.goal_id,
      p
        ? {
            ...p,
            is_critical_path: p.is_critical_path || d.is_critical_path,
            delay_workdays: Math.max(
              p.delay_workdays ?? 0,
              d.delay_workdays ?? 0,
            ),
            goal_owner_name: p.goal_owner_name ?? d.goal_owner_name,
            goal_owner_approval_missing:
              p.goal_owner_approval_missing !== false ||
              d.goal_owner_approval_missing !== false,
            affected_employee_names: [
              ...new Set([
                ...(p.affected_employee_names ?? []),
                ...(d.affected_employee_names ?? []),
              ]),
            ],
          }
        : d,
    )
  }
  return [...by.values()]
}

/** Original proposal an alternative can be previewed against (read-only). */
export type AltSource = {
  goalId?: string | null
  newGoal?: PatchPreviewInput["new_goal"]
  ops?: readonly JsonValue[]
  members?: readonly PatchGroupMemberInput[]
  allowElastic?: boolean
  /** Persisted PENDING group being re-simulated; lets the server accept a repeated goal. */
  sourcePatchGroupId?: string
  fromIds: readonly string[]
}

/** Visible proposal name for a draft card; groups list every member. */
export function draftSourceLabel(
  card: DraftCardOut | undefined,
): string | undefined {
  if (!card) return undefined
  const title = (
    m: DraftCardOut | NonNullable<DraftCardOut["members"]>[number],
  ) => m.goal_title?.trim() || m.new_goal?.title?.trim()
  if (card.is_group && card.members?.length) {
    const names = [
      ...new Set(
        card.members.map((m) => title(m) || m.goal_id || "").filter(Boolean),
      ),
    ]
    return names.join(" / ") || card.title?.trim() || undefined
  }
  return title(card) || card.title?.trim() || card.goal_id || undefined
}

/** Full draft (single or linked group) a candidate can be previewed against. */
export function draftAltSource(
  card: DraftCardOut,
  pv: PatchPreviewOut | PatchGroupPreviewOut | undefined,
): AltSource {
  return {
    goalId: card.goal_id,
    newGoal: card.new_goal,
    ops: card.ops,
    members: card.members?.length
      ? card.members.map((m) => ({
          goal_id: m.goal_id,
          new_goal: m.new_goal,
          ops: m.ops ?? [],
          note: m.note,
        }))
      : undefined,
    allowElastic: card.allow_elastic,
    fromIds: overloadedIds(pv?.load_impact, pv?.displaced_projects ?? []),
  }
}

/** Swap targets of ONE proposal: only its own load impact and displaced projects count. */
export const proposalFromIds = (
  members: readonly {
    load_impact?: readonly PatchLoadImpactOut[]
    displaced_projects?: readonly DisplacedProjectOut[]
  }[],
): string[] =>
  overloadedIds(
    members.flatMap((m) => m.load_impact ?? []),
    members.flatMap((m) => m.displaced_projects ?? []),
  )

/** Employees whose load breaks the cap, or who the displaced projects name. */
export function overloadedIds(
  impact: readonly PatchLoadImpactOut[] | undefined,
  displaced: readonly DisplacedProjectOut[],
): string[] {
  const names = new Set(
    displaced.flatMap((d) => d.affected_employee_names ?? []),
  )
  return (impact ?? [])
    .filter(
      (r) =>
        r.employee_id &&
        (r.exceeds_effective_cap ||
          r.exceeds_hard_cap ||
          (r.employee_name && names.has(r.employee_name))),
    )
    .map((r) => r.employee_id as string)
}

export function swapAssignee(
  ops: readonly JsonValue[],
  from: ReadonlySet<string>,
  alt: SafeAlternativeOut,
) {
  let swapped = 0
  const next = ops.map((op) => {
    const o = op as { op?: string; commitment?: Record<string, JsonValue> }
    const c = o?.commitment
    if (
      o?.op !== "upsert_commitment" ||
      !c ||
      typeof c.person_id !== "string" ||
      !from.has(c.person_id)
    )
      return op
    swapped += 1
    return {
      ...o,
      commitment: {
        ...c,
        person_id: alt.employee_id as string,
        ...("person_name" in c
          ? { person_name: alt.employee_name ?? null }
          : {}),
      },
    } as JsonValue
  })
  return { next, swapped }
}

/** Read-only preview of the original proposal with the overloaded employee swapped. */
export function AltPreviewPanel({
  orgId,
  alt,
  source,
  testId,
}: {
  orgId: string
  alt: SafeAlternativeOut
  source: AltSource | null
  testId: string
}) {
  const { t } = useTranslation()
  const tt = (k: string, p?: Record<string, unknown>) =>
    p ? t(`collab.planCanvas.${k}`, p) : t(`collab.planCanvas.${k}`)
  const req = useMemo<
    | { group: PatchGroupInput; single?: undefined }
    | { single: PatchPreviewInput; group?: undefined }
    | null
  >(() => {
    if (!source || !alt.employee_id) return null
    const from = new Set(source.fromIds)
    if (source.members) {
      const mem = source.members.map((m) => swapAssignee(m.ops, from, alt))
      return mem.some((m) => m.swapped)
        ? {
            group: {
              members: source.members.map((m, i) => ({
                ...m,
                ops: mem[i].next,
              })),
              allow_elastic: source.allowElastic,
              source_patch_group_id: source.sourcePatchGroupId,
            },
          }
        : null
    }
    const sw = swapAssignee(source.ops ?? [], from, alt)
    return sw.swapped
      ? {
          single: {
            goal_id: source.goalId,
            new_goal: source.newGoal,
            ops: sw.next,
            allow_elastic: source.allowElastic,
          },
        }
      : null
  }, [alt, source])
  const q = useQuery({
    queryKey: ["collab", orgId, "alt-preview", alt.employee_id, req] as const,
    queryFn: async () =>
      req?.group
        ? (
            await CollabService.previewCollabPatchGroup({
              path: { org_id: orgId },
              body: req.group,
            })
          ).data
        : (
            await CollabService.previewCollabPatch({
              path: { org_id: orgId },
              body: req?.single as PatchPreviewInput,
            })
          ).data,
    enabled: Boolean(req),
    retry: false,
  })
  // Only a feasible preview with no remaining critical-path delay may claim zero impact.
  const altFeasible = Boolean(q.data?.committable && q.data?.is_feasible)
  const remaining = (q.data?.displaced_projects ?? []).filter(
    (d) => d.is_critical_path || (d.delay_workdays ?? 0) > 0,
  )
  const zeroImpact = altFeasible && remaining.length === 0
  const rows = extractLoadRows(
    q.data,
    t("collab.unknownProposer"),
    t("collab.redactedPerson"),
  )
  return (
    <div
      data-testid={testId}
      className="space-y-1 rounded-md border border-emerald-300 bg-emerald-50/60 p-2 text-[11px] text-emerald-900"
    >
      <p className="font-semibold">
        {tt("scheduleAltPreviewTitle")} · {alt.employee_name}
      </p>
      <p>{tt("scheduleAltPreviewNote")}</p>
      {!source ? (
        <p role="status">{tt("scheduleAltPreviewChatOnly")}</p>
      ) : !req ? (
        <p role="status">{tt("scheduleAltPreviewNoop")}</p>
      ) : q.isPending ? (
        <p>...</p>
      ) : q.isError ? (
        <p role="alert">{collabErrorMessage(q.error, t)}</p>
      ) : (
        <>
          <p role="status">
            {t(
              zeroImpact
                ? "collab.planCanvas.scheduleSafeAltSwitched"
                : "collab.planCanvas.scheduleAltPreviewReady",
              { label: altLabel(alt, t) },
            )}
          </p>
          {zeroImpact ? (
            <p>{tt("draftPreviewFeasible")}</p>
          ) : !altFeasible ? (
            <p>{tt("draftPreviewBlocked")}</p>
          ) : null}
          {remaining.map((d) => (
            <p
              key={d.goal_id}
              role="alert"
              className="font-medium text-red-800"
            >
              {tt("scheduleCriticalProjectLine", {
                project: d.project_name,
                days: d.delay_workdays ?? 0,
              })}
              {d.goal_owner_approval_missing !== false
                ? ` · ${tt("scheduleCriticalMissingOwner", { owner: d.goal_owner_name ?? "" })}`
                : ""}
            </p>
          ))}
          <ul className="tabular-nums">
            {rows.map((r) => (
              <li key={r.key} data-load-state={r.state}>
                {r.person} · {r.week} · {r.change} ·{" "}
                {t(STATE_RING_KEY[r.state])}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  )
}

export function altLabel(alt: SafeAlternativeOut, t: TFunction) {
  return alt.kind === "redacted_department_borrow"
    ? t("collab.planCanvas.scheduleSafeAltBorrow", {
        dept:
          alt.department_name ??
          t("collab.planCanvas.scheduleRedactedDeptPrefix"),
        count: alt.available_borrow_count ?? 1,
      })
    : t("collab.planCanvas.scheduleSafeAltVisible", {
        name: alt.employee_name ?? t("collab.unknownProposer"),
        pct: alt.available_percent ?? 0,
      })
}

export function CriticalPathRiskSection({
  displaced,
  alternatives,
  alternativeLabels,
  testIdPrefix,
  onSelectAlternative,
}: {
  displaced: readonly DisplacedProjectOut[]
  alternatives: readonly SafeAlternativeOut[]
  /** Proposal each candidate belongs to, index-aligned with `alternatives`. */
  alternativeLabels?: readonly (string | undefined)[]
  testIdPrefix: string
  onSelectAlternative: (alt: SafeAlternativeOut, index: number) => void
}) {
  const { t } = useTranslation()
  const tt = (k: string, p?: Record<string, unknown>) =>
    p ? t(`collab.planCanvas.${k}`, p) : t(`collab.planCanvas.${k}`)
  return (
    <div
      data-testid={`${testIdPrefix}-risk-box`}
      className="space-y-2 rounded-md border border-red-300 bg-red-50 p-2.5 text-red-900"
    >
      <p className="flex items-center gap-1 font-semibold">
        <ShieldAlert className="size-3.5 shrink-0 text-red-600" />
        {tt("scheduleCriticalRiskHeading")}
      </p>
      {displaced.map((d) => (
        <p key={`${d.goal_id}:${d.project_name}`}>
          {tt("scheduleCriticalProjectLine", {
            project: d.project_name,
            days: d.delay_workdays ?? 0,
          })}
          {d.goal_owner_approval_missing !== false
            ? ` · ${tt("scheduleCriticalMissingOwner", {
                owner: d.goal_owner_name ?? t("collab.labels.goal_owner"),
              })}`
            : ""}
        </p>
      ))}
      <p className="font-medium text-[11px]">{tt("scheduleCriticalChain")}</p>
      {alternatives.length > 0 && (
        <div
          data-testid={`${testIdPrefix}-safe-alternatives`}
          className="space-y-1.5 pt-1"
        >
          <p className="flex items-center gap-1 font-semibold text-emerald-800">
            <Sparkles className="size-3" />
            {tt("scheduleSafeAltHeading")}
          </p>
          {alternatives.map((alt, idx) => (
            <div
              key={`${alt.kind}-${idx}`}
              data-testid={`${testIdPrefix}-safe-alt-card-${idx}`}
              className="flex flex-wrap items-center justify-between gap-1.5 rounded border border-emerald-300 bg-emerald-50 p-2 text-emerald-900"
            >
              <span>
                {altLabel(alt, t)}
                {alternativeLabels?.[idx]?.trim() && (
                  <span
                    data-testid={`${testIdPrefix}-safe-alt-source-${idx}`}
                    className="ml-1.5 rounded bg-emerald-100 px-1 py-0.5 text-[10px]"
                  >
                    {alternativeLabels[idx]?.trim()}
                  </span>
                )}
              </span>
              <Button
                type="button"
                size="sm"
                variant="outline"
                data-testid={`${testIdPrefix}-safe-alt-select-${idx}`}
                className="h-6 border-emerald-400 bg-white px-2 text-[11px] text-emerald-800"
                onClick={() => onSelectAlternative(alt, idx)}
              >
                {tt("scheduleSafeAltSwitch")}
              </Button>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

export function DraftGroupDrawer({
  orgId,
  draftCardId,
  onClose,
  onSubmitted,
  onBorrowDepartment,
}: {
  orgId: string
  draftCardId: string
  onClose: () => void
  onSubmitted: (goalId?: string, patchId?: string) => Promise<void> | void
  onBorrowDepartment?: (departmentId: string) => void
}) {
  const { t } = useTranslation()
  const tt = (k: string, p?: Record<string, unknown>) =>
    p ? t(`collab.planCanvas.${k}`, p) : t(`collab.planCanvas.${k}`)
  const [confirmedKey, setConfirmedKey] = useState<string | null>(null)
  const [selectedAlt, setSelectedAlt] = useState<{
    cardId: string
    alt: SafeAlternativeOut
  } | null>(null)
  const path = { org_id: orgId, card_id: draftCardId }
  const dq = useQuery({
    queryKey: ["collab", orgId, "draft-card", draftCardId] as const,
    queryFn: () =>
      CollabService.getCollabDraftCard({ path }).then((r) => r.data),
    retry: false,
  })
  const card = dq.data
  const submittable = card?.submittable !== false
  const pq = useQuery({
    queryKey: ["collab", orgId, "draft-preview", draftCardId] as const,
    queryFn: () =>
      CollabService.previewCollabDraftCard({ path }).then((r) => r.data),
    enabled: Boolean(card && submittable),
    retry: false,
  })
  const sub = useMutation({
    mutationFn: (c: DraftCardOut) =>
      CollabService.submitCollabDraftCard({
        path: { org_id: orgId, card_id: c.card_id },
      }),
    onSuccess: async ({ data }, c) => {
      toast.success(t("collab.planCanvas.draftSubmitted"))
      const p = "patches" in data ? data.patches[0] : data
      const gid =
        c.goal_id ??
        p?.goal_id ??
        ("patches" in data
          ? data.patches.find((x) => x.goal_id)?.goal_id
          : undefined)
      await onSubmitted(gid ?? undefined, p?.id)
    },
  })
  const pv = pq.data
  // Bind the confirmation to this exact preview so a refreshed preview must be re-reviewed.
  const confirmKey = `${draftCardId}:${pv?.graph_fingerprint ?? ""}`
  const confirmed = confirmedKey === confirmKey
  const displacedCritical = useMemo(
    () =>
      (pv?.displaced_projects ?? []).filter(
        (d) => d.is_critical_path || (d.delay_workdays ?? 0) > 0,
      ),
    [pv?.displaced_projects],
  )
  const altSource = useMemo(
    () => (card ? draftAltSource(card, pv) : null),
    [card, pv],
  )
  const loadRows = useMemo(
    () =>
      extractLoadRows(
        pv,
        t("collab.unknownProposer"),
        t("collab.redactedPerson"),
      ),
    [pv, t],
  )
  const missingGoalOwner = displacedCritical.some(
    (d) => d.goal_owner_approval_missing !== false,
  )
  const hasOverLimit =
    loadRows.some((r) => r.state === "over_limit") ||
    Boolean(pv?.hard_findings?.some((f) => f.code === "over_capacity")) ||
    Boolean(
      pv?.load_impact?.some(
        (r) => r.exceeds_hard_cap || r.load_state === "over_limit",
      ),
    )
  const bad = Boolean(
    pv &&
      (!pv.committable ||
        !pv.is_feasible ||
        pv.hard_findings?.length ||
        missingGoalOwner ||
        hasOverLimit),
  )
  const held =
    !submittable ||
    Boolean(pv && (pv.verdict === "withheld" || pv.feasibility?.withheld))
  const pvErr = !submittable || pq.isError || bad || held
  const notFound =
    dq.error instanceof AxiosError &&
    [403, 404].includes(dq.error.response?.status ?? 0)
  const ops = card?.ops ?? []
  const members = card?.is_group ? (card.members ?? []) : []
  const opLines = (list: typeof ops, fb?: string | null) =>
    (list.length
      ? patchSummaryLines(list, { workTitles: patchWorkTitles(list, {}) })
      : fb
        ? [fb]
        : []
    ).map((l, i) => (
      <div key={i} className="text-muted-foreground">
        · {l}
      </div>
    ))
  const alertEl = (msg: string | null | undefined) => (
    <p role="alert" className="text-destructive">
      {msg}
    </p>
  )
  const previewKey = bad
    ? "draftPreviewBlocked"
    : pv?.soft_risks?.length
      ? "draftPreviewSoftRisk"
      : "draftPreviewFeasible"
  return (
    <DrawerShell
      title={t("collab.planCanvas.draftGroupTitle")}
      testId="schedule-draft-drawer"
      onClose={onClose}
    >
      {dq.isPending ? (
        <ProfileLoading />
      ) : dq.isError || !card ? (
        alertEl(
          notFound
            ? t("collab.planCanvas.draftNotFound")
            : collabErrorMessage(dq.error, t),
        )
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="font-semibold text-sm">{card.title}</h2>
            {card.is_group && (
              <Badge variant="secondary">
                {t("collab.groupBadge", { count: members.length })}
              </Badge>
            )}
            {card.allow_elastic && (
              <Badge variant="secondary">{t("collab.elasticBadge")}</Badge>
            )}
          </div>
          {card.goal_title && (
            <p className="text-muted-foreground">{card.goal_title}</p>
          )}
          {card.is_group
            ? members.map((m, idx) => (
                <div
                  key={m.goal_id ?? `new-${idx}`}
                  className="space-y-1 rounded-md border border-surface-border bg-background/80 p-2"
                >
                  <div className="font-medium">{m.goal_title}</div>
                  {opLines(m.ops ?? [], m.note)}
                </div>
              ))
            : opLines(ops, card.summary_lines?.join("；") ?? card.note)}
          {pq.isPending ? (
            <p className="text-muted-foreground">...</p>
          ) : pq.isError ? (
            alertEl(collabErrorMessage(pq.error, t))
          ) : (
            pv && (
              <div className="space-y-2.5">
                <p
                  role={pvErr && !held ? "alert" : "status"}
                  className={
                    bad
                      ? "font-medium text-destructive"
                      : "font-medium text-emerald-700"
                  }
                >
                  {tt(previewKey)}
                </p>

                {displacedCritical.length > 0 && (
                  <div data-testid="draft-critical-path-card">
                    <CriticalPathRiskSection
                      displaced={displacedCritical}
                      alternatives={pv.safe_alternatives ?? []}
                      testIdPrefix="draft"
                      onSelectAlternative={(alt) => {
                        if (alt.kind === "redacted_department_borrow") {
                          if (alt.department_id)
                            onBorrowDepartment?.(alt.department_id)
                          return
                        }
                        setSelectedAlt({ cardId: draftCardId, alt })
                      }}
                    />
                    {selectedAlt?.cardId === draftCardId && (
                      <AltPreviewPanel
                        orgId={orgId}
                        alt={selectedAlt.alt}
                        testId="draft-alt-preview"
                        source={altSource}
                      />
                    )}
                  </div>
                )}

                <div
                  data-testid="draft-load-impact-table"
                  className="space-y-1 rounded-md border border-surface-border bg-background/80 p-2"
                >
                  <p className="font-medium text-foreground">
                    {tt("draftLoadTableTitle")}
                  </p>
                  {loadRows.length === 0 ? (
                    <p className="text-[11px] text-muted-foreground">
                      {tt("draftLoadNoChange")}
                    </p>
                  ) : (
                    <table className="w-full border-collapse text-[11px] tabular-nums">
                      <thead>
                        <tr className="border-b text-left text-muted-foreground">
                          <th className="py-1 pr-2 font-medium">
                            {tt("draftLoadColPerson")}
                          </th>
                          <th className="py-1 pr-2 font-medium">
                            {tt("draftLoadColWeek")}
                          </th>
                          <th className="py-1 pr-2 font-medium">
                            {tt("draftLoadColChange")}
                          </th>
                          <th className="py-1 font-medium">
                            {tt("draftLoadColState")}
                          </th>
                        </tr>
                      </thead>
                      <tbody>
                        {loadRows.map((r) => (
                          <tr key={r.key} className="border-b last:border-b-0">
                            <td className="py-1 pr-2 font-medium">
                              {r.person}
                            </td>
                            <td className="py-1 pr-2 text-muted-foreground">
                              {r.week}
                            </td>
                            <td className="py-1 pr-2">{r.change}</td>
                            <td className="py-1">
                              <Badge
                                variant={
                                  r.state === "over_limit"
                                    ? "destructive"
                                    : "secondary"
                                }
                                data-load-state={r.state}
                                className="px-1.5 py-0 text-[10px]"
                              >
                                {t(STATE_RING_KEY[r.state])}
                              </Badge>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>

                <p
                  data-testid="draft-withdraw-notice"
                  className="rounded-md border border-surface-border bg-muted/40 p-2 text-[11px] text-muted-foreground"
                >
                  {tt("draftWithdrawNotice")}
                </p>

                {(hasOverLimit || missingGoalOwner) && (
                  <p
                    role="alert"
                    className="text-[11px] font-medium text-destructive"
                  >
                    {tt("draftHardLockHint")}
                  </p>
                )}

                <label className="flex cursor-pointer items-start gap-2 rounded-md border border-surface-border p-2 text-[11px]">
                  <input
                    type="checkbox"
                    data-testid="draft-confirm-checkbox"
                    checked={confirmed}
                    onChange={(e) =>
                      setConfirmedKey(e.target.checked ? confirmKey : null)
                    }
                    className="mt-0.5"
                  />
                  <span>{tt("draftConfirmCheckbox")}</span>
                </label>
              </div>
            )
          )}
          {sub.isError && alertEl(collabErrorMessage(sub.error, t))}
          <div className="flex gap-2">
            <Button
              size="sm"
              data-testid="schedule-draft-submit-btn"
              disabled={sub.isPending || pq.isPending || pvErr || !confirmed}
              onClick={() => sub.mutate(card)}
            >
              {tt("draftSubmitBtn")}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              disabled={sub.isPending}
              onClick={onClose}
            >
              {t("common.actions.cancel")}
            </Button>
          </div>
        </>
      )}
    </DrawerShell>
  )
}

export function DispatchRecordDrawer({
  orgId,
  highlightedAuditId,
  onClose,
}: {
  orgId: string
  highlightedAuditId: string
  onClose: () => void
}) {
  const { t } = useTranslation()
  const q = useQuery({
    queryKey: ["collab", orgId, "dispatch-audit", highlightedAuditId] as const,
    queryFn: () =>
      CollabService.listDispatchAudits({
        path: { org_id: orgId },
        query: UUID_RE.test(highlightedAuditId)
          ? { audit_id: highlightedAuditId, limit: 20 }
          : { limit: 20 },
      }).then((r) => r.data),
    retry: false,
  })
  const forbidden =
    q.error instanceof AxiosError && q.error.response?.status === 403
  const items = q.data?.items ?? []
  const hit = items.find((i) => i.id === highlightedAuditId)
  const fmt = (iso: string) =>
    Number.isNaN(Date.parse(iso))
      ? iso
      : new Intl.DateTimeFormat(getLocale(), {
          dateStyle: "short",
          timeStyle: "medium",
        }).format(new Date(iso))
  const statusMsg = (msg: string) => (
    <p role="status" className="text-muted-foreground">
      {msg}
    </p>
  )
  return (
    <DrawerShell
      title={t("collab.planCanvas.auditDrawerTitle")}
      testId="schedule-audit-drawer"
      onClose={onClose}
    >
      {forbidden ? (
        statusMsg(t("collab.planCanvas.auditForbidden"))
      ) : q.isPending ? (
        <ProfileLoading />
      ) : q.isError ? (
        <ProfileError retry={() => void q.refetch()} />
      ) : !hit ? (
        statusMsg(t("collab.planCanvas.auditNotFound"))
      ) : (
        <ul className="space-y-2">
          {items.map((item) => {
            const hl = item.id === highlightedAuditId
            const meta = [
              item.affected_projects?.map((p) => p.title).join("、"),
              item.affected_people?.map((p) => p.display_name).join("、"),
            ].filter(Boolean)
            return (
              <li
                key={item.id}
                data-audit-highlighted={hl ? "true" : undefined}
                className={`space-y-1 rounded-md border p-2.5 ${hl ? "border-primary bg-primary/5" : "border-surface-border"}`}
              >
                <div className="flex items-center justify-between gap-2 font-medium">
                  <span>
                    {ACTION_KEYS[item.action]
                      ? t(ACTION_KEYS[item.action])
                      : item.action}
                  </span>
                  <span className="text-[11px] text-muted-foreground">
                    {fmt(item.timestamp)}
                  </span>
                </div>
                {meta.map((line, i) => (
                  <p key={i} className="text-muted-foreground">
                    {line}
                  </p>
                ))}
              </li>
            )
          })}
        </ul>
      )}
    </DrawerShell>
  )
}
