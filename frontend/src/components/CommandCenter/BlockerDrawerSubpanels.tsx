import { useQuery } from "@tanstack/react-query"
import type { TFunction } from "i18next"
import { type ReactNode, useId, useState } from "react"
import { useTranslation } from "react-i18next"
import {
  CapabilitiesService,
  type CapabilityBottleneckOut,
  CollabService,
  type DependencyOutput,
  type GoalDetail,
  type ImpactDiffOut,
  type PersonWeekLoad,
  type WorkloadOutput,
} from "@/client"
import { forecastSurface, loadColors } from "@/components/Capacity/shared"
import { collabLabel, weekQuotaMetrics } from "@/components/Collab/plainLabels"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { cn } from "@/lib/utils"
import { isRedactedToken as isR, validateDelayDays } from "./blockerDetail"

export type SubpanelScope = "goal" | "global"
export type BlockerDelayPanelProps = {
  orgId: string
  projectId: string
  workId?: string
  goalDetail?: GoalDetail
}
export type BlockerWorkloadPanelProps = { orgId: string; projectId?: string }

type Tr = (k: string, p?: Record<string, unknown>) => string
type IdMap = Record<string, string> | undefined
type Lookup = (id?: string | null) => string
type BVar = "default" | "secondary" | "destructive" | "outline"
type Q = {
  isPending: boolean
  isError: boolean
  data?: unknown
  refetch: () => unknown
}
type Rel = { k: string; m: string; s?: string; b: string; d?: boolean }

const M = "text-xs text-muted-foreground"
const C = "rounded-md border border-surface-border bg-background p-2.5 text-xs"
const P =
  "space-y-3 rounded-md border border-surface-border bg-muted/20 p-3 text-xs"
const FB = "flex flex-wrap items-center justify-between gap-2"
const FW = "flex flex-wrap items-center gap-2"
const RED = `rounded bg-muted/60 px-2.5 py-1.5 ${M}`
const CYC =
  "rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2 text-destructive"
const SEL =
  "h-8 w-full rounded-md border border-input bg-background px-2 text-xs"
const BAR = "h-1.5 w-full overflow-hidden rounded-full bg-muted"
const CHK = "inline-flex cursor-pointer items-center gap-1.5 font-medium"
const TENT = "border-amber-500/50 text-amber-700 dark:text-amber-300"

const trNs =
  (t: TFunction, ns: string): Tr =>
  (k, p) =>
    String(p ? t(`${ns}.${k}` as never, p as never) : t(`${ns}.${k}` as never))
const safe = (id: string | null | undefined, m: IdMap, fb = "") => {
  const v = isR(id) ? "" : m?.[id!]?.trim()
  return v && !isR(v) ? v : fb
}
const qErr = (q: Q) =>
  q.isPending ? (
    <ProfileLoading />
  ) : q.isError || !q.data ? (
    <ProfileError retry={() => void q.refetch()} />
  ) : null
const bdg = (
  txt: ReactNode,
  v: BVar = "outline",
  key?: string,
  cls?: string,
) => (
  <Badge key={key} variant={v} className={cls}>
    {txt}
  </Badge>
)
const secHdr = (title: string, tag: string) => (
  <div className={FW}>
    <h4 className="font-semibold">{title}</h4>
    {bdg(tag)}
  </div>
)
const redBody = (t: TFunction, tw: Tr) => (
  <>
    <span className="font-medium">{t("collab.redactedPerson")}</span>
    {bdg(tw("withheld"))}
  </>
)

function scopeRow(
  aria: string,
  sc: SubpanelScope,
  set: (n: SubpanelScope) => void,
  tr: Tr,
  noGoal = false,
) {
  return (
    <fieldset aria-label={aria} className="m-0 inline-flex gap-1 border-0 p-0">
      {(["global", "goal"] as const).map((v) => (
        <Button
          key={v}
          type="button"
          size="sm"
          variant={sc === v ? "default" : "outline"}
          aria-pressed={sc === v}
          disabled={v === "goal" && noGoal}
          onClick={() => set(v)}
        >
          {tr(v === "global" ? "scopeGlobal" : "scopeGoal")}
        </Button>
      ))}
    </fieldset>
  )
}

function isCrossGoal(
  wa: string,
  wb: string,
  wg: Record<string, string>,
  gIds: Set<string>,
  sc: SubpanelScope,
) {
  if (isR(wa) && isR(wb)) return false
  if (isR(wa) || isR(wb)) return Boolean(wg[isR(wa) ? wb : wa])
  if (wg[wa] && wg[wb]) return wg[wa] !== wg[wb]
  return sc === "goal" && gIds.size > 0 && gIds.has(wa) !== gIds.has(wb)
}

function relCol(title: string, empty: string, items: Rel[]) {
  return (
    <div className="space-y-1.5">
      <h4 className="font-semibold">{title}</h4>
      {!items.length ? (
        <p className={M}>{empty}</p>
      ) : (
        <ul className="space-y-1">
          {items.map((x) => (
            <li key={x.k} className={cn(C, FB)}>
              <div>
                <div className="font-medium">{x.m}</div>
                {x.s && <div className={M}>{x.s}</div>}
              </div>
              {bdg(x.b, x.d ? "destructive" : "outline")}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function depAnalysisNode(
  d: DependencyOutput,
  wt: Lookup,
  pFn: Lookup,
  td: Tr,
  t: TFunction,
  wg: Record<string, string>,
  gIds: Set<string>,
  sc: SubpanelScope,
) {
  const paths = [
    [
      "logicPath",
      d.logic_critical_path ?? [],
      d.logic_critical_path_days ?? 0,
      "secondary",
      "border-primary/40 bg-primary/5",
    ],
    [
      "resPath",
      d.resource_constrained_critical_path ?? [],
      d.resource_constrained_critical_path_days ?? 0,
      "outline",
      "border-amber-500/40 bg-amber-500/5",
    ],
  ] as const
  const emp = t("collab.emptyRelations")
  const deps: Rel[] = (d.work_dependencies ?? []).map((e) => ({
    k: e.relation_id,
    m: `${wt(e.source_id)} → ${wt(e.target_id)}`,
    b: collabLabel(e.kind),
  }))
  const collabs: Rel[] = (d.person_collaborations ?? []).map((e) => ({
    k: e.relation_id,
    m: `${pFn(e.source_id)} → ${pFn(e.target_id)}`,
    s: e.work_id ? wt(e.work_id) : undefined,
    b: collabLabel(e.kind),
  }))
  const confs: Rel[] = (d.resource_conflicts ?? []).map((r, i) => ({
    k: `${r.work_a}-${r.work_b}-${r.week_start}-${i}`,
    m: `${wt(r.work_a)} × ${wt(r.work_b)}`,
    s: `${pFn(r.person_id)} · ${r.week_start}${isCrossGoal(r.work_a, r.work_b, wg, gIds, sc) ? ` · ${td("crossGoalTag")}` : ""}`,
    b:
      r.combined_load_percent != null && r.cap_percent != null
        ? td("load", { used: r.combined_load_percent, cap: r.cap_percent })
        : td("redactedLoad"),
    d: r.overloaded,
  }))
  return (
    <>
      <div className="grid gap-2 md:grid-cols-2">
        {paths.map(([tk, path, days, v, hi]) => (
          <div key={tk} className={cn(C, "space-y-1", path.length > 0 && hi)}>
            <div className={FB}>
              <span className="font-semibold">{td(tk)}</span>
              {bdg(td("days", { days }), v)}
            </div>
            <p className={M}>
              {path.length ? path.map(wt).join(" → ") : td("noPath")}
            </p>
          </div>
        ))}
      </div>
      <div className="grid gap-2.5 lg:grid-cols-3">
        {relCol(td("workDeps"), emp, deps)}
        {relCol(td("personCollab"), emp, collabs)}
        {relCol(td("conflicts"), td("noConflicts"), confs)}
      </div>
    </>
  )
}

function simDiffNode(
  diff: ImpactDiffOut,
  wt: Lookup,
  pFn: Lookup,
  gT: IdMap,
  td: Tr,
) {
  const ch = (xs: readonly string[]) => xs.map(wt).join(" → ")
  const risks = [
    ...diff.new_resource_conflict_chains.map((c) =>
      td("rConflict", {
        person: pFn(c.person_id),
        week: c.week_start,
        works: c.work_ids.map(wt).join(" × "),
      }),
    ),
    ...diff.new_overloaded_weeks.map(([id, w]) =>
      td("rOver", { person: pFn(id), week: w }),
    ),
    ...(diff.new_insufficient_data_weeks ?? []).map(([id, w]) =>
      td("rInsuff", { person: pFn(id), week: w }),
    ),
    ...(diff.new_dependency_cycles ?? []).map((xs) =>
      td("rCycle", { chain: ch(xs) }),
    ),
    ...diff.new_logic_blocking_chains.map((xs) =>
      td("rLogic", { chain: ch(xs) }),
    ),
  ]
  const sorted = [...diff.work_impacts].sort(
    (a, b) =>
      b.cascade_delay_days - a.cascade_delay_days ||
      b.direct_delay_days - a.direct_delay_days,
  )
  const gLen = diff.goal_impacts.length
  return (
    <div className="space-y-2 rounded border border-surface-border bg-muted/20 p-2.5">
      <div className={FW}>
        {bdg(
          td("simMax", { days: diff.max_cascade_delay_days }),
          diff.max_cascade_delay_days > 0 ? "destructive" : "secondary",
        )}
        {diff.goal_impacts.map((gi, i) => {
          const gl = !isR(gi.goal_id) ? gT?.[gi.goal_id]?.trim() : ""
          const pfx = gLen > 1 && gl && !isR(gl) ? `${gl} · ` : ""
          return (
            <span
              key={isR(gi.goal_id) ? `gi-${i}` : gi.goal_id}
              className={M}
            >{`${pfx}${td("simGoal", { before: gi.before_delivery_date, after: gi.after_effective_delivery_date, days: gi.delay_days })}`}</span>
          )
        })}
      </div>
      <ul className="space-y-1">
        {sorted.map((wi, i) => {
          const blk = wi.blocked_by_work_ids.map(wt).join("、")
          return (
            <li
              key={isR(wi.work_id) ? `wi-${i}` : wi.work_id}
              className="rounded border border-surface-border bg-background px-2 py-1.5"
            >
              <div>
                {td(wi.direct_delay_days > 0 ? "simRowDirect" : "simRow", {
                  title: wt(wi.work_id),
                  direct: wi.direct_delay_days,
                  cascade: wi.cascade_delay_days,
                  end: wi.after_effective_end,
                })}
              </div>
              {blk && (
                <div className={M}>{td("simBlocked", { works: blk })}</div>
              )}
            </li>
          )
        })}
      </ul>
      {!risks.length ? (
        <p className={M}>{td("simOk")}</p>
      ) : (
        <ul className="space-y-1 text-destructive">
          {risks.map((m, i) => (
            <li key={i}>{m}</li>
          ))}
        </ul>
      )}
    </div>
  )
}

/** Read-only dependency analysis, delay impact simulation, and scope panel. */
export function BlockerDelayPanel(props: BlockerDelayPanelProps) {
  const { orgId, projectId, workId, goalDetail } = props
  const { t } = useTranslation()
  const td = trNs(t, "collab.d")
  const daysId = useId()
  const [selWork, setSelWork] = useState("")
  const [delayDays, setDelayDays] = useState("3")
  const [sim, setSim] = useState<{ workId: string; days: number } | null>(null)
  const [scope, setScope] = useState<SubpanelScope>("goal")
  const [badDays, setBadDays] = useState(false)

  const swScope = (n: SubpanelScope) => {
    if (n !== scope) {
      setScope(n)
      setSim(null)
      setSelWork("")
      setBadDays(false)
    }
  }
  const qDep = (ex: Record<string, unknown>) =>
    CollabService.readDependencyOutput({
      path: { org_id: orgId },
      query: { ...(scope === "goal" ? { goal_ids: [projectId] } : {}), ...ex },
    }).then((r) => r.data)
  const qk = ["collab", orgId, "goal", projectId] as const
  const baseQ = useQuery({
    queryKey: [...qk, "dependency", scope],
    queryFn: () => qDep({}),
  })
  const [sw, sDays] = [sim?.workId ?? "", sim?.days ?? 0]
  const simQ = useQuery({
    queryKey: [...qk, "dependency-sim", sw, sDays, scope],
    queryFn: () => qDep({ delay_work_id: sw, delay_days: sDays }),
    enabled:
      Boolean(sim) &&
      (scope !== "goal" ||
        !goalDetail?.works?.length ||
        goalDetail.works.some((w) => w.id === sim!.workId)),
  })
  const baseErr = qErr(baseQ)
  if (baseErr || !baseQ.data) return baseErr

  const [d, sd] = [baseQ.data, simQ.data]
  const wEntries = (goalDetail?.works ?? []).map(
    (w) => [w.id, w.title] as const,
  )
  const gIds = new Set(wEntries.map(([id]) => id))
  const wT: Record<string, string> = { ...d.work_titles, ...sd?.work_titles }
  for (const [id, tl] of wEntries) if (!isR(id) && !isR(tl)) wT[id] ??= tl
  const wgMap: Record<string, string> = {
    ...d.work_goal_ids,
    ...sd?.work_goal_ids,
    ...Object.fromEntries([...gIds].map((id) => [id, projectId])),
  }
  const pNames = { ...d.person_names, ...sd?.person_names }
  const wt: Lookup = (id) =>
    isR(id) ? t("collab.redactedWork") : safe(id, wT, t("collab.s.untitled"))
  const pFn: Lookup = (id) => safe(id, pNames, t("collab.redactedPerson"))
  const simSrc =
    scope === "goal" && wEntries.length
      ? wEntries
      : Object.entries(scope === "global" ? wT : (d.work_titles ?? {}))
  const simWorks = simSrc.filter(([id, tl]) => !isR(id) && !isR(tl))
  const pref = selWork || (!isR(workId) ? (workId ?? "") : "")
  const effW = simWorks.some(([id]) => id === pref)
    ? pref
    : (simWorks[0]?.[0] ?? "")
  const hasRed = Boolean(
    d.has_redacted_cross_department ||
      sd?.has_redacted_cross_department ||
      [...(d.work_dependencies ?? []), ...(d.person_collaborations ?? [])].some(
        (e) => isR(e.source_id) || isR(e.target_id),
      ) ||
      (d.resource_conflicts ?? []).some((r) =>
        [r.person_id, r.work_a, r.work_b].some(isR),
      ),
  )
  const onSim = (e: { preventDefault: () => void }) => {
    e.preventDefault()
    const days = validateDelayDays(delayDays)
    if (days === null) return setBadDays(true)
    setBadDays(false)
    if (effW) setSim({ workId: effW, days })
  }
  const [workLbl, daysLbl] = [td("simWork"), td("simDays")]

  return (
    <div className={P} data-testid="blocker-delay-panel">
      <div className={FB}>
        {bdg(td(scope === "goal" ? "scopeGoalTag" : "scopeGlobalTag"))}
        {scopeRow(td("scopeAria"), scope, swScope, td)}
      </div>
      {hasRed && <p className={RED}>{t("collab.redactedNotice")}</p>}
      {d.has_cycle && (
        <p role="alert" className={CYC}>
          {td("cycle")}
        </p>
      )}
      {depAnalysisNode(d, wt, pFn, td, t, wgMap, gIds, scope)}
      <section className={cn(C, "space-y-2.5")}>
        <div className={FB}>
          <h4 className="font-semibold">{td("simTitle")}</h4>
          {bdg(td("simRO"), "secondary")}
        </div>
        {!simWorks.length ? (
          <p className={M}>{td("simEmpty")}</p>
        ) : (
          <form
            noValidate
            className="flex flex-wrap items-end gap-2"
            onSubmit={onSim}
          >
            <div className="min-w-40 flex-1 space-y-1">
              <span className="block">{workLbl}</span>
              <select
                aria-label={workLbl}
                className={SEL}
                value={effW}
                onChange={(e) => setSelWork(e.target.value)}
              >
                {simWorks.map(([id, tl]) => (
                  <option key={id} value={id}>
                    {tl}
                  </option>
                ))}
              </select>
            </div>
            <div className="w-24 space-y-1">
              <label htmlFor={daysId} className="block">
                {daysLbl}
              </label>
              <Input
                id={daysId}
                type="number"
                min={1}
                max={180}
                aria-invalid={badDays || undefined}
                value={delayDays}
                onChange={(e) => {
                  setDelayDays(e.target.value)
                  if (badDays) setBadDays(false)
                }}
              />
            </div>
            <Button type="submit" size="sm">
              {td("simBtn")}
            </Button>
            {sim && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => {
                  setSim(null)
                  setBadDays(false)
                }}
              >
                {td("simClear")}
              </Button>
            )}
          </form>
        )}
        {badDays && (
          <p role="alert" className="text-destructive">
            {t("collab.blockerDrawer.simInvalidDays")}
          </p>
        )}
        {sim && qErr(simQ)}
        {sd?.diff_impact &&
          simDiffNode(
            sd.diff_impact,
            wt,
            pFn,
            { ...d.goal_titles, ...sd.goal_titles },
            td,
          )}
      </section>
    </div>
  )
}

const score = (ws: PersonWeekLoad[]) =>
  ws.reduce(
    (s, w) => s + w.committed_work_percent * 10 + w.total_load_percent,
    0,
  )
const wTone = (w: PersonWeekLoad) =>
  w.is_overloaded
    ? loadColors.overloaded.surface
    : w.used_forecast
      ? forecastSurface
      : w.is_insufficient_data
        ? loadColors.unconfirmed.surface
        : loadColors.available.surface
const wlRed = (
  xs: { person_id: string }[] | undefined,
  src: WorkloadOutput | undefined,
) =>
  Boolean(
    xs?.some(
      (x) =>
        isR(x.person_id) ||
        isR(src?.person_names?.[x.person_id]) ||
        (src?.visibility_mode === "department_scoped" &&
          !src.person_names?.[x.person_id]),
    ),
  )

function weekNode(w: PersonWeekLoad, tw: Tr) {
  const { elCap, elUsed, regPct, elPct } = weekQuotaMetrics(w)
  const bar = (lbl: string, pct: number, cls: string) => (
    <div key={lbl}>
      <div>{lbl}</div>
      <div className={BAR}>
        <div className={cn("h-full", cls)} style={{ width: `${pct}%` }} />
      </div>
    </div>
  )
  return (
    <div
      key={w.week_start}
      className={cn("space-y-1 rounded border p-2", wTone(w))}
    >
      <div className="flex justify-between gap-1 font-medium tabular-nums">
        <span>{w.week_start}</span>
        <span>{tw("tot", { total: w.total_load_percent })}</span>
      </div>
      <div className="space-y-0.5 text-[11px] text-muted-foreground tabular-nums">
        {bar(
          tw("reg", {
            used: w.regular_used_percent,
            cap: w.regular_cap_percent,
          }),
          regPct,
          loadColors.available.bar,
        )}
        {bar(
          tw("ela", { used: elUsed, cap: elCap }),
          elPct,
          w.is_overloaded ? loadColors.overloaded.bar : loadColors.full.bar,
        )}
      </div>
      <div className="flex flex-wrap gap-1">
        {w.is_overloaded && bdg(tw("over"), "destructive")}
        {w.is_insufficient_data &&
          bdg(tw("unconf"), "outline", undefined, loadColors.unconfirmed.badge)}
        {w.used_forecast && bdg(tw("forecast"))}
      </div>
    </div>
  )
}

function bnNode(b: CapabilityBottleneckOut, capName: string, tw: Tr) {
  const [dem, av, sh] = [
    b.demand_percent_weeks,
    b.available_regular_percent_weeks,
    b.shortage_percent_weeks,
  ]
  const wh = Boolean(b.withheld || dem == null || av == null || sh == null)
  return (
    <div
      key={b.capability_key}
      className={cn(
        C,
        "space-y-1",
        !wh && b.is_bottleneck && "border-destructive/50 bg-destructive/5",
      )}
    >
      <div className={FB}>
        <span className="font-medium">{capName}</span>
        {bdg(
          tw(wh ? "withheld" : b.is_bottleneck ? "shortage" : "ok"),
          wh ? "outline" : b.is_bottleneck ? "destructive" : "secondary",
        )}
      </div>
      <p className={M}>
        {wh
          ? tw("withheldHint", { demand: b.nominal_demand_percent_weeks })
          : tw("bnStats", {
              demand: dem ?? 0,
              avail: av ?? 0,
              shortage: sh ?? 0,
            })}
      </p>
    </div>
  )
}

function idleSection(
  g: WorkloadOutput,
  caps: Record<string, string>,
  t: TFunction,
  tw: Tr,
) {
  const capN = (k: string) => caps[k] ?? k
  const ppl = g.visible_idle_people ?? []
  return (
    <section className="space-y-2">
      {secHdr(tw("idle"), tw("globalScopeTag"))}
      {Boolean(g.idle_capabilities?.length) && (
        <div className="flex flex-wrap gap-1.5">
          {g.idle_capabilities!.map((ic) =>
            bdg(
              ic.withheld || ic.total_free_regular_percent_weeks == null
                ? tw("idleWithheld", { cap: capN(ic.capability_key) })
                : tw("idleFree", {
                    cap: capN(ic.capability_key),
                    free: ic.total_free_regular_percent_weeks,
                  }),
              "outline",
              ic.capability_key,
            ),
          )}
        </div>
      )}
      {!ppl.length ? (
        <p className={M}>{tw("noIdle")}</p>
      ) : (
        <ul className="space-y-1.5">
          {ppl.map((ip, i) => {
            const nm = safe(ip.person_id, g.person_names)
            if (!nm)
              return (
                <li key={`idle-r-${i}`} className={cn(C, FB)}>
                  {redBody(t, tw)}
                </li>
              )
            const badges = ip.capability_statuses?.length
              ? ip.capability_statuses.map(([ck, st]) =>
                  bdg(
                    `${capN(ck)} · ${tw(`capStatus.${st}`)}`,
                    st === "confirmed" ? "secondary" : "outline",
                    ck,
                    st === "tentative" ? TENT : undefined,
                  ),
                )
              : ip.capability_keys.map((ck) => bdg(capN(ck), "secondary", ck))
            const win = ip.free_windows.length
              ? ` (${ip.free_windows.map(([w, pct]) => `${w}: ${pct}%`).join(" · ")})`
              : ""
            return (
              <li key={ip.person_id} className={cn(C, FB)}>
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-medium">{nm}</span>
                  {badges}
                </div>
                <span
                  className={cn(M, "tabular-nums")}
                >{`${tw("idleTotal", { free: ip.total_free_regular_percent_weeks })}${win}`}</span>
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}

/** Read-only member weekly load, bottlenecks, and idle capability panel. */
export function BlockerWorkloadPanel(props: BlockerWorkloadPanelProps) {
  const { orgId, projectId } = props
  const { t } = useTranslation()
  const tw = trNs(t, "collab.w")
  const elId = useId()
  const [elastic, setElastic] = useState(false)
  const [scope, setScope] = useState<SubpanelScope>(
    projectId ? "goal" : "global",
  )
  const eff: SubpanelScope = projectId ? scope : "global"

  const qWl = (gids?: string[]) =>
    CollabService.readWorkloadOutput({
      path: { org_id: orgId },
      query: { ...(gids ? { goal_ids: gids } : {}), allow_elastic: elastic },
    }).then((r) => r.data)
  const gQ = useQuery({
    queryKey: ["collab", orgId, "workload", "global", elastic],
    queryFn: () => qWl(),
  })
  const pQ = useQuery({
    queryKey: [
      "collab",
      orgId,
      "goal",
      projectId ?? "none",
      "workload",
      elastic,
    ],
    queryFn: () => qWl([projectId!]),
    enabled: Boolean(projectId && eff === "goal"),
  })
  const dQ = useQuery({
    queryKey: ["assignment-feedback-capabilities", orgId],
    queryFn: () =>
      CapabilitiesService.readCapabilities({ path: { org_id: orgId } }).then(
        (r) => r.data.data,
      ),
    staleTime: 60_000,
    retry: false,
  })
  const aQ = eff === "goal" ? pQ : gQ
  const [d, g] = [aQ.data, gQ.data]
  const caps = Object.fromEntries((dQ.data ?? []).map((c) => [c.key, c.name]))
  const hasRed = Boolean(
    d?.has_redacted_cross_department ||
      g?.has_redacted_cross_department ||
      wlRed(d?.person_summaries, d) ||
      wlRed(g?.visible_idle_people, g),
  )
  const people = [...(d?.person_summaries ?? [])]
    .filter((p) => p.weeks.length > 0)
    .sort((a, b) => score(b.weeks) - score(a.weeks))
  const hasTot =
    d?.total_committed_work_percent_weeks != null &&
    d?.total_platform_load_percent_weeks != null

  return (
    <div className={P} data-testid="blocker-workload-panel">
      <div className={FB}>
        {scopeRow(tw("scopeAria"), eff, setScope, tw, !projectId)}
        <label htmlFor={elId} className={CHK}>
          <Checkbox
            id={elId}
            checked={elastic}
            onCheckedChange={(v) => setElastic(v === true)}
          />
          {tw("elastic")}
        </label>
      </div>
      {hasRed && <p className={RED}>{t("collab.redactedNotice")}</p>}
      {qErr(aQ) || !d ? (
        qErr(aQ)
      ) : (
        <>
          <div className="flex flex-wrap gap-1.5">
            {hasTot ? (
              <>
                {bdg(
                  tw(eff === "goal" ? "committed" : "globalCommitted", {
                    percent: d.total_committed_work_percent_weeks,
                  }),
                  "secondary",
                )}
                {bdg(
                  tw("platform", {
                    percent: d.total_platform_load_percent_weeks,
                  }),
                )}
              </>
            ) : (
              bdg(tw("redactedSum"))
            )}
          </div>
          <section className="space-y-2">
            {secHdr(
              tw("people"),
              tw(eff === "goal" ? "scopeGoal" : "scopeGlobal"),
            )}
            {!people.length ? (
              <p className={M}>{tw("noPeople")}</p>
            ) : (
              <div className="space-y-2">
                {people.map((p, i) => {
                  const nm = safe(p.person_id, d.person_names)
                  if (!nm)
                    return (
                      <div key={`pm-r-${i}`} className={cn(C, FB)}>
                        {redBody(t, tw)}
                      </div>
                    )
                  return (
                    <div key={p.person_id} className={cn(C, "space-y-2")}>
                      <div className="font-medium">{nm}</div>
                      <div className="grid grid-cols-2 gap-1.5">
                        {p.weeks.map((w) => weekNode(w, tw))}
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </section>
        </>
      )}
      {eff === "global" && !g ? null : qErr(gQ) || !g ? (
        qErr(gQ)
      ) : (
        <>
          <section className="space-y-2">
            {secHdr(tw("bottlenecks"), tw("globalScopeTag"))}
            {!g.capability_bottlenecks?.length ? (
              <p className={M}>{tw("noBottlenecks")}</p>
            ) : (
              <div className="grid gap-2">
                {g.capability_bottlenecks.map((b) =>
                  bnNode(b, caps[b.capability_key] ?? b.capability_key, tw),
                )}
              </div>
            )}
          </section>
          {idleSection(g, caps, t, tw)}
        </>
      )}
    </div>
  )
}
