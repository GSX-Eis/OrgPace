import { useMutation, useQueryClient } from "@tanstack/react-query"
import type { TFunction } from "i18next"
import {
  AlertTriangle,
  Archive,
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ClipboardList,
  ExternalLink,
  ListFilter,
  type LucideIcon,
  Plus,
  RotateCcw,
  UserPlus,
} from "lucide-react"
import { type ReactNode, useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  CollabService,
  type DependencyOutput,
  type DispatchSuggestionOut,
  type GoalDetail,
  type ScheduleOutput,
} from "@/client"
import {
  collabErrorMessage,
  collabKeys,
} from "@/components/Collab/CollabWorkbench"
import { formatDispatchRole } from "@/components/CommandCenter/DispatchAuditDrawer"
import { SideDrawer } from "@/components/Common/WorkbenchPrimitives"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import {
  BlockerDelayPanel,
  BlockerWorkloadPanel,
} from "./BlockerDrawerSubpanels"
import {
  type BlockerDetailContext,
  type BlockerListItem,
  type DependencyChainNode,
  deriveBlockerDetail,
  deriveBlockerList,
  isRedactedToken,
  type MemberLoadChip,
} from "./blockerDetail"
import type { WeeklyBlockerReason, WeeklyGanttModel } from "./weeklyGantt"

export type BlockerDrawerMode = "detail" | "list"
export type BlockerDetailDrawerProps = {
  open: boolean
  onOpenChange: (open: boolean) => void
  mode: BlockerDrawerMode
  onModeChange: (mode: BlockerDrawerMode) => void
  orgId: string
  model?: WeeklyGanttModel | null
  selectedRowId?: string | null
  missingWorkId?: string | null
  onSelectBlockerRow?: (item: BlockerListItem) => void
  goalDetailsById?: ReadonlyMap<string, GoalDetail>
  scheduleOutput?: ScheduleOutput | null
  dependencyOutput?: DependencyOutput | null
  projectLoads?: Parameters<typeof deriveBlockerDetail>[0]["projectLoads"]
  suggestions?: readonly DispatchSuggestionOut[]
  canManageOverride?: boolean
  visibleCanvasProjectIds?: ReadonlySet<string>
  requestedSubpanel?: "delay" | "workload" | null
  requestedSubpanelKey?: string
  onMarkComplete?: (workId: string, projectId: string) => void
  completingWorkId?: string | null
  onGoToPlanGoal?: (planGoalId: string, projectId: string) => void
  onAddWork?: (projectId: string) => void
  onInviteMember?: (projectId: string, workId?: string) => void
  onArchiveDecision?: (pId: string, gId: string, title: string) => void
  onOpenAudit: () => void
}

type Tr = (k: string, o?: Record<string, unknown>) => string
type Trs = { t: TFunction; c: Tr; b: Tr; d: Tr }
type BV = "default" | "secondary" | "destructive" | "outline"
type R = Record<string, string>
type SugAct = "adopt" | "ignore" | "restore"
type BOpt = {
  v?: "default" | "outline" | "ghost"
  c?: string
  dis?: boolean
  tip?: string
  exp?: boolean
}

const M = "text-xs text-muted-foreground"
const OK =
  "rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300"
const RED =
  "rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive"
const MUTE =
  "rounded-md border border-surface-border bg-muted/30 px-3 py-2 text-xs text-muted-foreground"
const CHIP =
  "inline-flex items-center gap-1.5 rounded-full border border-surface-border bg-muted/30 px-2 py-0.5 text-xs"
const FOOT =
  "sticky bottom-0 z-10 flex flex-wrap items-center gap-1.5 border-t border-surface-border bg-surface px-4 py-2.5"
const NODE =
  "min-w-[116px] max-w-[164px] shrink-0 rounded-md border px-2.5 py-1.5 text-xs"
const ROW =
  "w-full space-y-1.5 rounded-lg border border-surface-border bg-background p-3 text-left transition-colors hover:bg-muted/40"
const AV =
  "inline-flex size-4 items-center justify-center rounded-full text-[10px] font-semibold text-white"
const AFF =
  "rounded-full border border-surface-border bg-muted/40 px-2 py-0.5 text-[11px]"
const SW_O: BOpt = { c: "h-6 shrink-0 px-2 text-[11px]" }
const GOAL_O: BOpt = { c: "max-w-48" }
const AUD_O: BOpt = { v: "ghost", c: "ml-auto" }
const ARR = (
  <ArrowRight
    aria-hidden="true"
    className="size-3.5 shrink-0 text-muted-foreground"
  />
)
const WARN = (
  <AlertTriangle aria-hidden="true" className="mt-0.5 size-3.5 shrink-0" />
)
const DOT: R = { full: "bg-red-500", blocked: "bg-amber-500" }
const ST: R = { auto_executed: "statusAuto", adopted: "statusAdopted" }
const API = {
  adopt: CollabService.adoptDispatchSuggestion,
  ignore: CollabService.ignoreDispatchSuggestion,
  restore: CollabService.restoreDispatchSuggestion,
} as const
const sIso = (s: string) => (s.length >= 10 ? s.slice(5) : s)
const isEnd = (s?: string) =>
  s === "done" || s === "completed" || s === "cancelled"
const trNs =
  (t: TFunction, ns: string): Tr =>
  (k, o) =>
    String(o ? t(`${ns}.${k}`, o) : t(`${ns}.${k}`))
const bdg = (t: ReactNode, v: BV = "outline", c?: string, tid?: string) => (
  <Badge variant={v} data-testid={tid} className={c}>
    {t}
  </Badge>
)
const sb = (id: string, txt: string, v: BV) =>
  bdg(txt, v, "", `blocker-${id}-badge`)
const btn = (
  tid: string,
  l: ReactNode,
  fn?: () => void,
  I?: LucideIcon,
  o: BOpt = {},
) => (
  <Button
    type="button"
    size="sm"
    variant={o.v ?? "outline"}
    data-testid={tid}
    disabled={o.dis}
    title={o.tip}
    aria-expanded={o.exp}
    className={cn("h-7 gap-1 text-xs", o.c)}
    onClick={fn}
  >
    {I && <I aria-hidden="true" className="size-3.5 shrink-0" />}
    {l}
  </Button>
)
const fb = (
  ...[id, ...r]: [string, ReactNode, (() => void)?, LucideIcon?, BOpt?]
) => btn(`blocker-${id}-btn`, ...r)

function fmtReason(r: WeeklyBlockerReason, tc: Tr): string {
  const rd = (v: string | undefined, k: string) =>
    isRedactedToken(v) ? tc(k) : v
  if (r.kind === "overdue")
    return tc("gantt.blockerOverdue", { targetEnd: r.targetEnd })
  if (r.kind === "dependency")
    return tc("gantt.blockerDependency", {
      source: rd(r.sourceTitle, "redactedWork"),
    })
  return tc("gantt.blockerConflict", {
    person: rd(r.personName, "redactedPerson"),
    week: r.weekStart,
  })
}

function fmtImpact(d: BlockerDetailContext, tb: Tr): string {
  const i = d.projectImpact
  const v = {
    project: i.projectTitle,
    projected: i.projectedDeliveryDate ?? "—",
    target: i.targetEnd ?? "—",
    days: i.lateDays,
  }
  const k = !i.projectedDeliveryDate
    ? "impactUnknown"
    : i.lateDays > 0
      ? "impactLate"
      : i.statusKind === "atRisk" || d.isBlocker
        ? "impactRisk"
        : "impactOnTrack"
  return tb(k, v)
}

function chainNode(n: DependencyChainNode, cur?: string) {
  const c = cur
    ? "border-primary bg-primary/5 ring-1 ring-primary/40"
    : n.isCritical
      ? "border-red-400/60 bg-muted/20"
      : "border-surface-border bg-muted/20"
  return (
    <div
      key={n.workId}
      data-testid={cur ? "blocker-chain-current" : `blocker-chain-${n.workId}`}
      className={cn(NODE, c)}
    >
      <div className="flex items-center justify-between gap-1">
        <span className="truncate font-medium" title={n.title}>
          {n.title}
        </span>
        {cur && bdg(cur, "default", "h-4 px-1 text-[10px]")}
      </div>
      {(n.startIso || n.endIso) && (
        <div className="mt-0.5 truncate text-[11px] text-muted-foreground tabular-nums">
          {sIso(n.startIso)} ~ {sIso(n.endIso)}
        </div>
      )}
    </div>
  )
}

function sugCard(
  s: DispatchSuggestionOut,
  dis: boolean,
  tr: Trs,
  onAct: (k: SugAct, id: string) => void,
  onAudit: () => void,
) {
  const ab = (k: SugAct, l: string, v: BOpt["v"] = "outline", I?: LucideIcon) =>
    btn(`blocker-${k}-${s.id}`, l, () => onAct(k, s.id), I, {
      v,
      c: k === "restore" ? "h-6 px-2 text-[11px]" : "px-2.5",
      dis,
    })
  const aff = s.affected_people ?? []
  const liCls = cn(
    "space-y-2 rounded-md border border-surface-border bg-background p-2.5 text-xs",
    s.status !== "pending" && "opacity-80",
  )
  const kb = (t: string, v: BV) => bdg(t, v, "text-[10px]")
  const stTxt = tr.d(ST[s.status] ?? "statusIgnored")
  const [kd, kv, audL] = [
    tr.d(`kinds.${s.suggestion_kind}`),
    (s.is_critical ? "destructive" : "secondary") as BV,
    tr.d("viewAudit"),
  ]
  return (
    <li key={s.id} data-testid={`blocker-suggestion-${s.id}`} className={liCls}>
      <div className="flex flex-wrap items-center gap-1.5">
        {kb(kd, kv)}
        {!s.auto_executable && kb(tr.d("manualOnlyBadge"), "outline")}
      </div>
      <p className="font-semibold">{s.action_summary}</p>
      {s.reason && (
        <p className={M}>
          <b>{tr.d("reasonLabel")}：</b>
          {s.reason}
        </p>
      )}
      {s.expected_benefit && (
        <p className={OK}>
          {tr.d("benefitLabel", { benefit: s.expected_benefit })}
        </p>
      )}
      {aff.length > 0 && (
        <div className="flex flex-wrap items-center gap-1">
          <span className={M}>{tr.d("affectedLabel")}：</span>
          {aff.map((p, i) => {
            const red =
              isRedactedToken(p.employee_id) || isRedactedToken(p.display_name)
            const nm = red ? tr.c("redactedPerson") : p.display_name
            const rl = !red && formatDispatchRole(p.role, tr.t)
            return (
              <span key={`${i}-${red ? "r" : p.employee_id}`} className={AFF}>
                {rl ? `${nm} (${rl})` : nm}
              </span>
            )
          })}
        </div>
      )}
      {s.status === "pending" ? (
        <div className="flex flex-wrap items-center gap-2 pt-0.5">
          {ab("adopt", tr.d("adoptBtn"), "default")}
          {ab("ignore", tr.d("ignoreBtn"))}
          <span className="text-[11px] text-muted-foreground">
            {tr.b("adoptNotice")}
          </span>
        </div>
      ) : (
        <div className="flex items-center justify-between gap-2 border-t border-surface-border pt-1.5 text-[11px]">
          <span className="text-muted-foreground">{stTxt}</span>
          {s.status === "ignored" ? (
            ab("restore", tr.d("restoreBtn"), "ghost", RotateCcw)
          ) : (
            <button
              type="button"
              className="text-primary underline"
              onClick={onAudit}
            >
              {audL}
            </button>
          )}
        </div>
      )}
    </li>
  )
}

function listView(
  items: readonly BlockerListItem[],
  hasDet: boolean,
  tr: Trs,
  onSel: (x: BlockerListItem) => void,
  onBack: () => void,
) {
  const b5 = (t: string, v: BV) => bdg(t, v, "h-5 px-1.5 text-[10px]")
  return (
    <div className="space-y-3" data-testid="blocker-list-view">
      {hasDet && (
        <div className="flex justify-end">
          {btn("blocker-back-to-detail-btn", tr.b("backToDetail"), onBack)}
        </div>
      )}
      {!items.length ? (
        <p
          data-testid="blocker-list-empty"
          className={cn(M, "py-8 text-center")}
        >
          {tr.b("emptyList")}
        </p>
      ) : (
        <ul className="space-y-2" data-testid="blocker-list">
          {items.map((it) => {
            const late = it.lateDays > 0
            const imp = late
              ? tr.c("ganttWeekly.lateDays", { days: it.lateDays })
              : it.statusKind === "atRisk"
                ? tr.c("ganttWeekly.atRisk")
                : null
            const sC = tr.b("listReasonCount", { count: it.suggestionCount })
            const rs = it.reasons.map((r) => fmtReason(r, tr.c)).join(" · ")
            return (
              <li key={it.rowId}>
                <button
                  type="button"
                  data-testid={`blocker-list-item-${it.workId}`}
                  onClick={() => onSel(it)}
                  className={ROW}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate text-[11px] text-muted-foreground">
                      {it.projectTitle}
                    </span>
                    <div className="flex shrink-0 items-center gap-1">
                      {imp && b5(imp, late ? "destructive" : "secondary")}
                      {it.suggestionCount > 0 && b5(sC, "outline")}
                    </div>
                  </div>
                  <div className="text-sm font-semibold">{it.workTitle}</div>
                  {rs && <p className="text-xs text-destructive">{rs}</p>}
                </button>
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}

const memChip = (m: MemberLoadChip, i: number) => (
  <span
    key={`${i}-${m.displayName}`}
    data-testid="blocker-member-chip"
    className={CHIP}
  >
    <span
      aria-hidden="true"
      className={cn(AV, DOT[m.status] ?? "bg-emerald-500")}
    >
      {m.initial}
    </span>
    <span>{m.displayName}</span>
    <span className="tabular-nums text-muted-foreground">{m.loadPercent}%</span>
  </span>
)

/** Schedule & blocker detail drawer combining 3A pure derivation and 3B subpanels. */
export function BlockerDetailDrawer(props: BlockerDetailDrawerProps) {
  const { open, onOpenChange, mode, onModeChange, orgId, onOpenAudit } = props
  const { t } = useTranslation()
  const tr: Trs = {
    t,
    c: trNs(t, "collab"),
    b: trNs(t, "collab.blockerDrawer"),
    d: trNs(t, "collab.dispatch"),
  }
  const qc = useQueryClient()
  const [exp, setExp] = useState<{
    d?: string | null
    l?: string | null
    sync?: string
  }>({})

  const inv = async () => {
    const ks = [collabKeys.all(orgId), ["inbox", orgId]] as const
    await Promise.all(ks.map((k) => qc.cancelQueries({ queryKey: k })))
    await Promise.all(ks.map((k) => qc.invalidateQueries({ queryKey: k })))
  }
  const onError = (e: unknown) =>
    toast.error(collabErrorMessage(e, t) ?? t("common.errors.fallback"))
  const completeMut = useMutation({
    mutationFn: (workId: string) =>
      CollabService.completeCollabWork({
        path: { org_id: orgId, work_id: workId },
      }),
    onSuccess: async () => {
      await inv()
      toast.success(tr.c("gantt.workCompletedToast"))
    },
    onError,
  })
  const suggestMut = useMutation({
    mutationFn: ({ kind, id }: { kind: SugAct; id: string }) =>
      API[kind]({ path: { org_id: orgId, suggestion_id: id } }).then(
        (r) => r.data,
      ),
    onSuccess: async (_r, { kind }) => {
      await inv()
      const tk =
        kind === "adopt"
          ? "adoptedToast"
          : kind === "ignore"
            ? "ignoredToast"
            : "restoredToast"
      toast.success(
        tr.d(tk),
        kind === "adopt"
          ? { action: { label: tr.d("viewAudit"), onClick: onOpenAudit } }
          : undefined,
      )
    },
    onError,
  })

  const suggestions = props.suggestions ?? []
  const blockerItems = deriveBlockerList(props.model?.rows ?? [], suggestions)
  const ctx = deriveBlockerDetail({
    ...props,
    suggestions,
    untitledWorkLabel: tr.c("s.untitled"),
    redactedWorkLabel: tr.c("redactedWork"),
  })
  const title =
    mode === "list"
      ? tr.b("titleList", { count: blockerItems.length })
      : (ctx?.title ?? tr.b("titleDetail"))
  const onSel = (it: BlockerListItem) => {
    props.onSelectBlockerRow?.(it)
    onModeChange("detail")
  }

  const reqSub = props.requestedSubpanel ?? null
  const reqSig = reqSub
    ? `${props.requestedSubpanelKey ?? ""}|${reqSub}|${ctx?.rowId ?? ""}`
    : ""
  let effExp = exp
  if (ctx && reqSig && exp.sync !== reqSig) {
    effExp = {
      d: reqSub === "delay" ? ctx.rowId : null,
      l: reqSub === "workload" ? ctx.rowId : null,
      sync: reqSig,
    }
    setExp(effExp)
  } else if (!reqSig && exp.sync) {
    setExp({ d: exp.d, l: exp.l })
  }

  const showMissingWork = Boolean(
    !ctx &&
      (props.missingWorkId ||
        (props.selectedRowId?.startsWith("work:") &&
          props.model &&
          !props.model.isEmpty)),
  )

  let body: ReactNode
  if (!ctx) {
    body = (
      <div className="space-y-4">
        {showMissingWork && (
          <p
            role="status"
            data-testid="blocker-missing-work-notice"
            className={RED}
          >
            {tr.b("workNotFound")}
          </p>
        )}
        {listView(blockerItems, false, tr, onSel, () => onModeChange("detail"))}
        <BlockerWorkloadPanel orgId={orgId} />
      </div>
    )
  } else if (mode === "list") {
    body = listView(blockerItems, true, tr, onSel, () => onModeChange("detail"))
  } else {
    const { projectId, workId, planGoalId, dependencyChain: ch } = ctx
    const owner = ctx.kind === "project" ? ctx.ownerName : ctx.assigneeName
    const terminal = isEnd(ctx.status)
    const hasChain = ch.upstream.length > 0 || ch.downstream.length > 0
    const [dOpen, lOpen] = [effExp.d === ctx.rowId, effExp.l === ctx.rowId]
    const busy =
      Boolean(workId) &&
      (props.completingWorkId === workId ||
        (completeMut.isPending && completeMut.variables === workId))
    const rng =
      ctx.startIso && ctx.endIso
        ? `${sIso(ctx.startIso)} ~ ${sIso(ctx.endIso)}`
        : null
    const dur =
      ctx.durationDays > 0
        ? tr.c("gantt.daysSpan", { days: ctx.durationDays })
        : null
    const unk = tr.c("labels.status_unknown")
    const stL = ctx.status
      ? t(`collab.labels.${ctx.status}`, { defaultValue: unk })
      : null
    const sub = [ctx.kind !== "project" && ctx.projectTitle, rng, dur, stL]
      .filter(Boolean)
      .join(" · ")
    const tog = (k: "d" | "l") =>
      setExp((s) => ({ ...s, [k]: s[k] === ctx.rowId ? null : ctx.rowId }))
    const tBtn = (tid: string, l: string, on: boolean, k: "d" | "l") =>
      btn(tid, l, () => tog(k), on ? ChevronDown : ChevronRight, {
        v: "ghost",
        c: "px-2 text-primary",
        exp: on,
      })
    const whyTid = terminal ? "blocker-why-terminal" : "blocker-why-normal"
    const whyTxt = tr.b(terminal ? "terminalHint" : "noBlockerHint")
    const whyEl =
      !terminal && ctx.isBlocker && ctx.blockerReasons.length > 0 ? (
        <div
          role="status"
          data-testid="blocker-why-alert"
          className={cn(RED, "space-y-1")}
        >
          {ctx.blockerReasons.map((r, i) => (
            <p key={i} className="flex items-start gap-1.5">
              {WARN}
              <span>{fmtReason(r, tr.c)}</span>
            </p>
          ))}
        </div>
      ) : (
        <p data-testid={whyTid} className={terminal ? MUTE : OK}>
          {whyTxt}
        </p>
      )
    const redNotice = tr.c("redactedNotice")
    const chainEl = (
      <>
        {ch.hasCycle && (
          <p role="alert" className={RED}>
            {tr.c("d.cycle")}
          </p>
        )}
        {ch.hasRedactedCrossDepartment && <p className={MUTE}>{redNotice}</p>}
        {!hasChain ? (
          <p className={M}>{tr.b("noChain")}</p>
        ) : (
          <div
            data-testid="blocker-dep-chain"
            className="flex items-center gap-1.5 overflow-x-auto pb-1"
          >
            {ch.upstream.map((n) => chainNode(n))}
            {ch.upstream.length > 0 && ch.current && ARR}
            {ch.current && chainNode(ch.current, tr.b("chainCurrent"))}
            {ch.downstream.length > 0 && ch.current && ARR}
            {ch.downstream.map((n) => chainNode(n))}
          </div>
        )}
        {tBtn("toggle-delay-subpanel", tr.b("toggleSimPanel"), dOpen, "d")}
        {dOpen && (
          <BlockerDelayPanel
            orgId={orgId}
            projectId={projectId}
            workId={workId}
            goalDetail={props.goalDetailsById?.get(projectId)}
          />
        )}
      </>
    )
    const lateCls =
      ctx.projectImpact.lateDays > 0
        ? "border-destructive/30 bg-destructive/5 text-destructive"
        : "border-surface-border bg-muted/20 text-foreground"
    const impEl = (
      <p className={cn("rounded-md border px-3 py-2 text-xs", lateCls)}>
        {fmtImpact(ctx, tr.b)}
      </p>
    )
    const onAct = (kind: SugAct, id: string) => suggestMut.mutate({ kind, id })
    const sugs = ctx.relatedSuggestions
    const sugEl = !sugs.length ? (
      <p className={M}>{tr.b("noSuggestions")}</p>
    ) : (
      <ul className="space-y-2">
        {sugs.map((s) =>
          sugCard(s, suggestMut.isPending, tr, onAct, onOpenAudit),
        )}
      </ul>
    )
    const pplEl = (
      <>
        {!ctx.memberLoads.length && !ctx.hasRedactedMembers ? (
          <p className={M}>{tr.b("noPeople")}</p>
        ) : (
          <div className="flex flex-wrap gap-1.5">
            {ctx.memberLoads.map(memChip)}
            {ctx.hasRedactedMembers && (
              <span
                data-testid="blocker-redacted-member-chip"
                className={cn(CHIP, "text-muted-foreground")}
              >
                {tr.c("redactedPerson")}
              </span>
            )}
          </div>
        )}
        {tBtn("toggle-workload-subpanel", tr.b("toggleLoadPanel"), lOpen, "l")}
        {lOpen && <BlockerWorkloadPanel orgId={orgId} projectId={projectId} />}
      </>
    )
    const gTxt = (
      <span className="truncate">
        {ctx.planGoalTitle
          ? tr.b("goPlanGoal", { title: ctx.planGoalTitle })
          : tr.b("goPlanDefault")}
      </span>
    )
    const [swTxt, cmpL, arcL, sugH] = [
      tr.b("switchToList", { count: blockerItems.length }),
      tr.c("markCompleteBtn"),
      tr.d("archiveDecisionBtn"),
      tr.b("sectionSuggestions", { count: sugs.length }),
    ]
    const [bSt, bCr, bOw] = [
      tr.b("badgeBlocker"),
      tr.c("gantt.legendCritical"),
      owner ? tr.b("badgeOwner", { name: owner }) : "",
    ]
    const tip = ctx.canArchiveDecision
      ? undefined
      : tr.d("archiveRequiresBindingHint")
    const arcO: BOpt = { dis: !ctx.canArchiveDecision || !planGoalId, tip }
    const cmpO: BOpt = { v: "default", dis: busy }
    const onSw = () => onModeChange("list")
    const onAdd = () => props.onAddWork?.(projectId)
    const onInv = () => props.onInviteMember?.(projectId, workId)
    const onGoal = () => props.onGoToPlanGoal?.(planGoalId ?? "", projectId)
    const onArc = () =>
      planGoalId &&
      props.onArchiveDecision?.(projectId, planGoalId, ctx.projectTitle)
    const onCmp = () =>
      workId &&
      (props.onMarkComplete
        ? props.onMarkComplete(workId, projectId)
        : completeMut.mutate(workId))
    const secs: [string, string, ReactNode][] = [
      ["why", tr.b("sectionWhy"), whyEl],
      ["chain", tr.b("sectionChain"), chainEl],
      ["impact", tr.b("sectionImpact"), impEl],
      ["suggestions", sugH, sugEl],
      ["people", tr.b("sectionPeople"), pplEl],
    ]
    body = (
      <div
        className="-m-4 flex min-h-full flex-col"
        data-testid="blocker-detail-view"
      >
        <div className="flex-1 space-y-4 p-4">
          <div className="space-y-2 border-b border-surface-border pb-3">
            <div className="flex items-start justify-between gap-2">
              <p className={M}>{sub}</p>
              {fb("switch-list", swTxt, onSw, ListFilter, SW_O)}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              {ctx.isBlocker && sb("status", bSt, "destructive")}
              {ctx.isCritical && sb("critical", bCr, "secondary")}
              {owner && sb("owner", bOw, "outline")}
            </div>
          </div>
          {secs.map(([id, h, sec]) => (
            <section
              key={id}
              className="space-y-1.5"
              data-testid={`blocker-section-${id}`}
            >
              <h3 className="text-xs font-semibold">{h}</h3>
              {sec}
            </section>
          ))}
        </div>
        <footer data-testid="blocker-drawer-footer" className={FOOT}>
          {ctx.canMarkComplete &&
            workId &&
            fb("mark-complete", cmpL, onCmp, CheckCircle2, cmpO)}
          {ctx.canGoToPlanGoal &&
            fb("go-plan-goal", gTxt, onGoal, ExternalLink, GOAL_O)}
          {fb("add-work", tr.c("addWorkBtn"), onAdd, Plus)}
          {fb("invite-member", tr.c("inviteBtn"), onInv, UserPlus)}
          {fb("archive-decision", arcL, onArc, Archive, arcO)}
          {fb("audit", tr.b("auditAction"), onOpenAudit, ClipboardList, AUD_O)}
        </footer>
      </div>
    )
  }

  return (
    <SideDrawer
      title={title}
      open={open}
      onOpenChange={onOpenChange}
      modal={false}
      showOverlay={false}
      className="sm:max-w-[440px]"
    >
      {body}
    </SideDrawer>
  )
}
