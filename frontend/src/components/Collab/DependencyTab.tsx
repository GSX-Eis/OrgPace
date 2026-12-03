import { useQuery } from "@tanstack/react-query"
import { useId, useState } from "react"
import { useTranslation } from "react-i18next"
import { CollabService, type GoalDetail } from "@/client"
import { SectionCard } from "@/components/Common/WorkbenchPrimitives"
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
import { collabLabel, safePersonName, safeTitle } from "./plainLabels"

export type DependencyScope = "goal" | "global"

const M = "text-xs text-muted-foreground"
const row =
  "flex flex-wrap items-center justify-between gap-2 rounded-md border border-surface-border p-2.5 text-xs"
const colList = (
  title: string,
  empty: string,
  items: {
    k: string
    main: string
    sub?: string
    badge: string
    dest?: boolean
  }[],
) => (
  <div className="space-y-2">
    <h3 className="text-sm font-semibold">{title}</h3>
    {!items.length ? (
      <p className={M}>{empty}</p>
    ) : (
      <ul className="space-y-1.5">
        {items.map((x) => (
          <li key={x.k} className={row}>
            <div>
              <div className="font-medium">{x.main}</div>
              {x.sub && <div className="text-muted-foreground">{x.sub}</div>}
            </div>
            <Badge variant={x.dest ? "destructive" : "outline"}>
              {x.badge}
            </Badge>
          </li>
        ))}
      </ul>
    )}
  </div>
)

export function DependencyTab({
  orgId,
  goalId,
  goalDetail,
}: {
  orgId: string
  goalId: string
  goalDetail?: GoalDetail
}) {
  const { t } = useTranslation()
  const simDaysId = useId()
  const [selectedWorkId, setSelectedWorkId] = useState("")
  const [delayDays, setDelayDays] = useState("3")
  const [activeSim, setActiveSim] = useState<{
    workId: string
    days: number
  } | null>(null)
  const [scope, setScope] = useState<DependencyScope>("goal")
  const switchScope = (next: DependencyScope) => {
    if (next === scope) return
    setScope(next)
    setActiveSim(null)
    setSelectedWorkId("")
  }
  const baseQ = useQuery({
    queryKey: ["collab", orgId, "goal", goalId, "dependency", scope] as const,
    queryFn: async () =>
      (
        await CollabService.readDependencyOutput({
          path: { org_id: orgId },
          query: scope === "goal" ? { goal_ids: [goalId] } : {},
        })
      ).data,
  })
  const simQ = useQuery({
    queryKey: [
      "collab",
      orgId,
      "goal",
      goalId,
      "dependency-sim",
      activeSim?.workId ?? "",
      activeSim?.days ?? 0,
      scope,
    ] as const,
    queryFn: async () =>
      (
        await CollabService.readDependencyOutput({
          path: { org_id: orgId },
          query: {
            ...(scope === "goal" ? { goal_ids: [goalId] } : {}),
            delay_work_id: activeSim!.workId,
            delay_days: activeSim!.days,
          },
        })
      ).data,
    enabled:
      !!activeSim &&
      (scope !== "goal" ||
        !goalDetail?.works?.length ||
        goalDetail.works.some((w) => w.id === activeSim.workId)),
  })
  if (baseQ.isPending) return <ProfileLoading />
  if (baseQ.isError) return <ProfileError retry={() => baseQ.refetch()} />

  const d = baseQ.data
  const red = t("collab.redactedPerson")
  const redactedWork = t("collab.redactedWork")
  const untitled = t("collab.s.untitled")
  const workEntries = (goalDetail?.works ?? []).map(
    (w) => [w.id, w.title] as const,
  )
  const goalWorkIds = new Set(workEntries.map(([id]) => id))
  const workGoalMap: Record<string, string> = {
    ...d.work_goal_ids,
    ...simQ.data?.work_goal_ids,
    ...Object.fromEntries(workEntries.map(([id]) => [id, goalId])),
  }
  const isCrossGoalConflict = (wa: string, wb: string) => {
    if (wa === "redacted" && wb === "redacted") return false
    if (wa === "redacted" || wb === "redacted") {
      return Boolean(workGoalMap[wa === "redacted" ? wb : wa])
    }
    const ga = workGoalMap[wa]
    const gb = workGoalMap[wb]
    if (ga && gb) return ga !== gb
    return (
      scope === "goal" &&
      goalWorkIds.size > 0 &&
      goalWorkIds.has(wa) !== goalWorkIds.has(wb)
    )
  }
  const workTitles = {
    ...Object.fromEntries(workEntries),
    ...d.work_titles,
    ...simQ.data?.work_titles,
  }
  const goalTitles = { ...d.goal_titles, ...simQ.data?.goal_titles }
  const wt = (id?: string | null) =>
    id === "redacted" ? redactedWork : safeTitle(id, workTitles, untitled)
  const personName = (id?: string | null, names = d.person_names) =>
    safePersonName(id, names, red)
  const allWorkEntries = Object.entries(workTitles).filter(
    ([id]) => id !== "redacted",
  )
  const simWorks =
    scope === "global"
      ? allWorkEntries
      : workEntries.length
        ? workEntries
        : Object.entries(d.work_titles ?? {}).filter(
            ([id]) => id !== "redacted",
          )
  const effectiveWorkId = simWorks.some(([id]) => id === selectedWorkId)
    ? selectedWorkId
    : (simWorks[0]?.[0] ?? "")
  const chain = (ids: readonly string[]) => ids.map((id) => wt(id)).join(" → ")
  const diff = simQ.data?.diff_impact
  const simNames = simQ.data?.person_names ?? d.person_names
  const sortedImpacts = diff
    ? [...diff.work_impacts].sort(
        (a, b) =>
          b.cascade_delay_days - a.cascade_delay_days ||
          b.direct_delay_days - a.direct_delay_days,
      )
    : []
  const risks = diff
    ? [
        ...diff.new_resource_conflict_chains.map((c) =>
          t("collab.d.rConflict", {
            person: personName(c.person_id, simNames),
            week: c.week_start,
            works: c.work_ids.map(wt).join(" × "),
          }),
        ),
        ...diff.new_overloaded_weeks.map(([pid, wk]) =>
          t("collab.d.rOver", { person: personName(pid, simNames), week: wk }),
        ),
        ...(diff.new_dependency_cycles ?? []).map((ch) =>
          t("collab.d.rCycle", { chain: chain(ch) }),
        ),
        ...diff.new_logic_blocking_chains.map((ch) =>
          t("collab.d.rLogic", { chain: chain(ch) }),
        ),
        ...(diff.new_insufficient_data_weeks ?? []).map(([pid, wk]) =>
          t("collab.d.rInsuff", {
            person: personName(pid, simNames),
            week: wk,
          }),
        ),
      ]
    : []
  const paths = [
    [
      "collab.d.logicPath",
      d.logic_critical_path ?? [],
      d.logic_critical_path_days ?? 0,
      "secondary",
      "border-primary/40 bg-primary/5",
    ],
    [
      "collab.d.resPath",
      d.resource_constrained_critical_path ?? [],
      d.resource_constrained_critical_path_days ?? 0,
      "outline",
      "border-amber-500/40 bg-amber-500/5",
    ],
  ] as const

  return (
    <SectionCard className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="space-y-1">
          <p className={M}>{t("collab.dependencyHint")}</p>
          <Badge variant="outline">
            {t(
              scope === "goal"
                ? "collab.d.scopeGoalTag"
                : "collab.d.scopeGlobalTag",
            )}
          </Badge>
        </div>
        <fieldset
          aria-label={t("collab.d.scopeAria")}
          className="inline-flex items-center gap-1 border-0 p-0 m-0"
        >
          <Button
            type="button"
            size="sm"
            variant={scope === "global" ? "default" : "outline"}
            aria-pressed={scope === "global"}
            onClick={() => switchScope("global")}
          >
            {t("collab.d.scopeGlobal")}
          </Button>
          <Button
            type="button"
            size="sm"
            variant={scope === "goal" ? "default" : "outline"}
            aria-pressed={scope === "goal"}
            onClick={() => switchScope("goal")}
          >
            {t("collab.d.scopeGoal")}
          </Button>
        </fieldset>
      </div>
      {d.has_redacted_cross_department && (
        <p className={cn("rounded bg-muted/60 px-2.5 py-1.5", M)}>
          {t("collab.redactedNotice")}
        </p>
      )}
      {d.has_cycle && (
        <p
          role="alert"
          className="rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2 text-xs text-destructive"
        >
          {t("collab.d.cycle")}
        </p>
      )}
      <div className="grid gap-2 md:grid-cols-2">
        {paths.map(([tk, path, days, v, hi]) => (
          <div
            key={tk}
            className={cn(
              "space-y-1.5 rounded-md border border-surface-border p-3 text-xs",
              path.length > 0 && hi,
            )}
          >
            <div className="flex items-center justify-between gap-2">
              <span className="font-semibold">{t(tk)}</span>
              <Badge variant={v}>{t("collab.d.days", { days })}</Badge>
            </div>
            <p className="text-muted-foreground">
              {path.length ? chain(path) : t("collab.d.noPath")}
            </p>
          </div>
        ))}
      </div>
      <div className="grid gap-3 lg:grid-cols-3">
        {colList(
          t("collab.d.workDeps"),
          t("collab.emptyRelations"),
          (d.work_dependencies ?? []).map((e) => ({
            k: e.relation_id,
            main: `${wt(e.source_id)} → ${wt(e.target_id)}`,
            badge: collabLabel(e.kind),
          })),
        )}
        {colList(
          t("collab.d.personCollab"),
          t("collab.emptyRelations"),
          (d.person_collaborations ?? []).map((e) => ({
            k: e.relation_id,
            main: `${personName(e.source_id)} → ${personName(e.target_id)}`,
            sub: e.work_id ? wt(e.work_id) : undefined,
            badge: collabLabel(e.kind),
          })),
        )}
        {colList(
          t("collab.d.conflicts"),
          t("collab.d.noConflicts"),
          (d.resource_conflicts ?? []).map((rc, i) => {
            const isCrossGoal = isCrossGoalConflict(rc.work_a, rc.work_b)
            return {
              k: `${rc.work_a}-${rc.work_b}-${rc.week_start}-${i}`,
              main: `${wt(rc.work_a)} × ${wt(rc.work_b)}`,
              sub: `${personName(rc.person_id)} · ${rc.week_start}${
                isCrossGoal ? ` · ${t("collab.d.crossGoalTag")}` : ""
              }`,
              badge:
                rc.combined_load_percent != null && rc.cap_percent != null
                  ? t("collab.d.load", {
                      used: rc.combined_load_percent,
                      cap: rc.cap_percent,
                    })
                  : t("collab.d.redactedLoad"),
              dest: rc.overloaded,
            }
          }),
        )}
      </div>
      <section className="space-y-3 rounded-md border border-surface-border bg-muted/20 p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold">{t("collab.d.simTitle")}</h3>
          <Badge variant="secondary">{t("collab.d.simRO")}</Badge>
        </div>
        {!simWorks.length ? (
          <p className={M}>{t("collab.d.simEmpty")}</p>
        ) : (
          <form
            className="flex flex-wrap items-end gap-2"
            onSubmit={(e) => {
              e.preventDefault()
              const trimmed = delayDays.trim()
              if (!/^\d+$/.test(trimmed)) return
              const days = Number(trimmed)
              if (!Number.isInteger(days) || days < 1 || days > 180) return
              if (effectiveWorkId)
                setActiveSim({ workId: effectiveWorkId, days })
            }}
          >
            <div className="min-w-48 space-y-1 text-xs">
              <span className="block">{t("collab.d.simWork")}</span>
              <Select value={effectiveWorkId} onValueChange={setSelectedWorkId}>
                <SelectTrigger aria-label={t("collab.d.simWork")} size="sm">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {simWorks.map(([id, title]) => (
                    <SelectItem key={id} value={id}>
                      {title}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="w-28 space-y-1 text-xs">
              <label htmlFor={simDaysId} className="block">
                {t("collab.d.simDays")}
              </label>
              <Input
                id={simDaysId}
                type="number"
                min={1}
                max={180}
                step={1}
                required
                value={delayDays}
                onChange={(e) => setDelayDays(e.target.value)}
              />
            </div>
            <Button type="submit" size="sm">
              {t("collab.d.simBtn")}
            </Button>
            {activeSim && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => setActiveSim(null)}
              >
                {t("collab.d.simClear")}
              </Button>
            )}
          </form>
        )}
        {simQ.isPending && activeSim && <ProfileLoading />}
        {simQ.isError && <ProfileError retry={() => simQ.refetch()} />}
        {diff && (
          <div className="space-y-2 rounded-md border border-surface-border bg-background p-3 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <Badge
                variant={
                  diff.max_cascade_delay_days > 0 ? "destructive" : "secondary"
                }
              >
                {t("collab.d.simMax", { days: diff.max_cascade_delay_days })}
              </Badge>
              {diff.goal_impacts.map((gi) => (
                <span key={gi.goal_id} className="text-muted-foreground">
                  {diff.goal_impacts.length > 1 && goalTitles[gi.goal_id]
                    ? `${goalTitles[gi.goal_id]} · `
                    : ""}
                  {t("collab.d.simGoal", {
                    before: gi.before_delivery_date,
                    after: gi.after_effective_delivery_date,
                    days: gi.delay_days,
                  })}
                </span>
              ))}
            </div>
            <ul className="space-y-1">
              {sortedImpacts.map((wi) => (
                <li
                  key={wi.work_id}
                  className="rounded border border-surface-border px-2.5 py-1.5"
                >
                  <div>
                    {t(
                      wi.direct_delay_days > 0
                        ? "collab.d.simRowDirect"
                        : "collab.d.simRow",
                      {
                        title: wt(wi.work_id),
                        direct: wi.direct_delay_days,
                        cascade: wi.cascade_delay_days,
                        end: wi.after_effective_end,
                      },
                    )}
                  </div>
                  {wi.blocked_by_work_ids.length > 0 && (
                    <div className="text-muted-foreground">
                      {t("collab.d.simBlocked", {
                        works: wi.blocked_by_work_ids.map(wt).join("、"),
                      })}
                    </div>
                  )}
                </li>
              ))}
            </ul>
            {!risks.length ? (
              <p className="text-muted-foreground">{t("collab.d.simOk")}</p>
            ) : (
              <ul className="space-y-1 text-destructive">
                {risks.map((msg, i) => (
                  <li key={i}>{msg}</li>
                ))}
              </ul>
            )}
          </div>
        )}
      </section>
    </SectionCard>
  )
}
