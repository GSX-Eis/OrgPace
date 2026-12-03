import { useQuery } from "@tanstack/react-query"
import { useId, useState } from "react"
import { useTranslation } from "react-i18next"
import { CapabilitiesService, CollabService } from "@/client"
import { forecastSurface, loadColors } from "@/components/Capacity/shared"
import { timelineWidth } from "@/components/Capacity/WorkloadGanttShared"
import { SectionCard } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { cn } from "@/lib/utils"
import { safePersonName, weekQuotaMetrics } from "./plainLabels"

export type WorkloadScope = "global" | "goal"

const M = "text-xs text-muted-foreground"
const C = "rounded-md border border-surface-border p-2.5 text-xs"
const meter = (pct: number, cls: string) => (
  <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
    <div className={cn("h-full", cls)} style={{ width: `${pct}%` }} />
  </div>
)

export function WorkloadTab({
  orgId,
  goalId,
}: {
  orgId: string
  goalId?: string
}) {
  const { t } = useTranslation()
  const elasticId = useId()
  const [allowElastic, setAllowElastic] = useState(false)
  const [scope, setScope] = useState<WorkloadScope>(goalId ? "goal" : "global")
  const effectiveScope: WorkloadScope = goalId ? scope : "global"
  const globalQ = useQuery({
    queryKey: ["collab", orgId, "workload", "global", allowElastic] as const,
    queryFn: async () =>
      (
        await CollabService.readWorkloadOutput({
          path: { org_id: orgId },
          query: { allow_elastic: allowElastic },
        })
      ).data,
  })
  const goalQ = useQuery({
    queryKey: [
      "collab",
      orgId,
      "goal",
      goalId ?? "none",
      "workload",
      allowElastic,
    ] as const,
    queryFn: async () =>
      (
        await CollabService.readWorkloadOutput({
          path: { org_id: orgId },
          query: { goal_ids: [goalId!], allow_elastic: allowElastic },
        })
      ).data,
    enabled: Boolean(goalId && effectiveScope === "goal"),
  })
  const dictQ = useQuery({
    queryKey: ["assignment-feedback-capabilities", orgId] as const,
    queryFn: async () =>
      (await CapabilitiesService.readCapabilities({ path: { org_id: orgId } }))
        .data.data,
    staleTime: 60_000,
    retry: false,
  })
  const activeQ = effectiveScope === "goal" ? goalQ : globalQ
  const d = activeQ.data
  const g = globalQ.data
  const red = t("collab.redactedPerson")
  const caps = Object.fromEntries(
    (dictQ.data ?? []).map((c) => [c.key, c.name]),
  )
  const cap = (k: string) => caps[k] ?? k
  const score = (
    ws: { committed_work_percent: number; total_load_percent: number }[],
  ) =>
    ws.reduce(
      (s, w) => s + w.committed_work_percent * 10 + w.total_load_percent,
      0,
    )
  const people = [...(d?.person_summaries ?? [])]
    .filter((p) => p.weeks.length > 0)
    .sort((a, b) => score(b.weeks) - score(a.weeks))
  const hasRedacted = Boolean(
    d?.has_redacted_cross_department || g?.has_redacted_cross_department,
  )
  const scopeLabel = t(
    effectiveScope === "goal" ? "collab.w.scopeGoal" : "collab.w.scopeGlobal",
  )
  const summarySection = activeQ.isPending ? (
    <ProfileLoading />
  ) : activeQ.isError || !d ? (
    <ProfileError retry={() => void activeQ.refetch()} />
  ) : (
    <>
      <div className="flex flex-wrap gap-2 text-xs">
        {d.total_committed_work_percent_weeks != null &&
        d.total_platform_load_percent_weeks != null ? (
          <>
            <Badge variant="secondary">
              {t(
                effectiveScope === "goal"
                  ? "collab.w.committed"
                  : "collab.w.globalCommitted",
                {
                  percent: d.total_committed_work_percent_weeks,
                },
              )}
            </Badge>
            <Badge variant="outline">
              {t("collab.w.platform", {
                percent: d.total_platform_load_percent_weeks,
              })}
            </Badge>
          </>
        ) : (
          <Badge variant="outline">{t("collab.w.redactedSum")}</Badge>
        )}
      </div>
      <section className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold">{t("collab.w.people")}</h3>
          <Badge variant="outline">{scopeLabel}</Badge>
        </div>
        {!people.length ? (
          <p className={M}>{t("collab.w.noPeople")}</p>
        ) : (
          <div className="space-y-2 overflow-x-auto">
            {people.map((p) => (
              <div
                key={p.person_id}
                className={cn("space-y-2", C, timelineWidth)}
              >
                <div className="text-sm font-medium">
                  {safePersonName(p.person_id, d.person_names, red)}
                </div>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-6">
                  {p.weeks.map((w) => {
                    const { elCap, elUsed, regPct, elPct } = weekQuotaMetrics(w)
                    const tone = w.is_overloaded
                      ? loadColors.overloaded.surface
                      : w.used_forecast
                        ? forecastSurface
                        : w.is_insufficient_data
                          ? loadColors.unconfirmed.surface
                          : loadColors.available.surface
                    return (
                      <div
                        key={w.week_start}
                        className={cn(
                          "space-y-1 rounded border p-2 text-xs",
                          tone,
                        )}
                      >
                        <div className="flex items-center justify-between gap-1 font-medium tabular-nums">
                          <span>{w.week_start}</span>
                          <span>
                            {t("collab.w.tot", { total: w.total_load_percent })}
                          </span>
                        </div>
                        <div className="space-y-0.5 text-[11px] text-muted-foreground tabular-nums">
                          <div>
                            {t("collab.w.reg", {
                              used: w.regular_used_percent,
                              cap: w.regular_cap_percent,
                            })}
                          </div>
                          {meter(regPct, loadColors.available.bar)}
                          <div>
                            {t("collab.w.ela", { used: elUsed, cap: elCap })}
                          </div>
                          {meter(
                            elPct,
                            w.is_overloaded
                              ? loadColors.overloaded.bar
                              : loadColors.full.bar,
                          )}
                        </div>
                        <div className="flex flex-wrap gap-1 pt-0.5">
                          {w.is_overloaded && (
                            <Badge variant="destructive">
                              {t("collab.w.over")}
                            </Badge>
                          )}
                          {w.is_insufficient_data && (
                            <Badge
                              variant="outline"
                              className={loadColors.unconfirmed.badge}
                            >
                              {t("collab.w.unconf")}
                            </Badge>
                          )}
                          {w.used_forecast && (
                            <Badge variant="outline">
                              {t("collab.w.forecast")}
                            </Badge>
                          )}
                        </div>
                      </div>
                    )
                  })}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
    </>
  )

  const globalSections =
    effectiveScope === "global" &&
    (globalQ.isPending || globalQ.isError || !g) ? null : globalQ.isPending ? (
      <ProfileLoading />
    ) : globalQ.isError || !g ? (
      <ProfileError retry={() => void globalQ.refetch()} />
    ) : (
      <>
        <section className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold">
              {t("collab.w.bottlenecks")}
            </h3>
            <Badge variant="outline">{t("collab.w.globalScopeTag")}</Badge>
          </div>
          {!g.capability_bottlenecks?.length ? (
            <p className={M}>{t("collab.w.noBottlenecks")}</p>
          ) : (
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {g.capability_bottlenecks.map((b) => {
                const isWithheld = Boolean(
                  b.withheld ||
                    b.demand_percent_weeks == null ||
                    b.available_regular_percent_weeks == null ||
                    b.shortage_percent_weeks == null,
                )
                return (
                  <div
                    key={b.capability_key}
                    className={cn(
                      "space-y-1.5",
                      C,
                      !isWithheld &&
                        b.is_bottleneck &&
                        "border-destructive/50 bg-destructive/5",
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium">
                        {cap(b.capability_key)}
                      </span>
                      <Badge
                        variant={
                          isWithheld
                            ? "outline"
                            : b.is_bottleneck
                              ? "destructive"
                              : "secondary"
                        }
                      >
                        {t(
                          isWithheld
                            ? "collab.w.withheld"
                            : b.is_bottleneck
                              ? "collab.w.shortage"
                              : "collab.w.ok",
                        )}
                      </Badge>
                    </div>
                    <p className="text-muted-foreground">
                      {isWithheld
                        ? t("collab.w.withheldHint", {
                            demand: b.nominal_demand_percent_weeks,
                          })
                        : t("collab.w.bnStats", {
                            demand: b.demand_percent_weeks ?? 0,
                            avail: b.available_regular_percent_weeks ?? 0,
                            shortage: b.shortage_percent_weeks ?? 0,
                          })}
                    </p>
                  </div>
                )
              })}
            </div>
          )}
        </section>
        <section className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold">{t("collab.w.idle")}</h3>
            <Badge variant="outline">{t("collab.w.globalScopeTag")}</Badge>
          </div>
          {!!g.idle_capabilities?.length && (
            <div className="flex flex-wrap gap-1.5">
              {g.idle_capabilities.map((ic) => (
                <Badge key={ic.capability_key} variant="outline">
                  {ic.withheld || ic.total_free_regular_percent_weeks == null
                    ? t("collab.w.idleWithheld", {
                        cap: cap(ic.capability_key),
                      })
                    : t("collab.w.idleFree", {
                        cap: cap(ic.capability_key),
                        free: ic.total_free_regular_percent_weeks,
                      })}
                </Badge>
              ))}
            </div>
          )}
          {!g.visible_idle_people?.length ? (
            <p className={M}>{t("collab.w.noIdle")}</p>
          ) : (
            <ul className="space-y-1.5">
              {g.visible_idle_people.map((ip) => (
                <li
                  key={ip.person_id}
                  className={cn(
                    "flex flex-wrap items-center justify-between gap-2",
                    C,
                  )}
                >
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-sm font-medium">
                      {safePersonName(ip.person_id, g.person_names, red)}
                    </span>
                    {ip.capability_statuses?.length
                      ? ip.capability_statuses.map(([ck, status]) => (
                          <Badge
                            key={ck}
                            variant={
                              status === "confirmed" ? "secondary" : "outline"
                            }
                            className={cn(
                              status === "tentative" &&
                                "border-amber-500/50 text-amber-700 dark:text-amber-300",
                            )}
                          >
                            {`${cap(ck)} · ${t(`collab.w.capStatus.${status}`)}`}
                          </Badge>
                        ))
                      : ip.capability_keys.map((ck) => (
                          <Badge key={ck} variant="secondary">
                            {cap(ck)}
                          </Badge>
                        ))}
                  </div>
                  <span className="text-muted-foreground tabular-nums">
                    {t("collab.w.idleTotal", {
                      free: ip.total_free_regular_percent_weeks,
                    })}
                    {ip.free_windows.length > 0 &&
                      ` (${ip.free_windows
                        .map(([wk, pct]) => `${wk}: ${pct}%`)
                        .join(" · ")})`}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>
      </>
    )

  return (
    <SectionCard className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className={M}>{t("collab.workloadHint")}</p>
        <div className="flex flex-wrap items-center gap-3">
          <fieldset
            aria-label={t("collab.w.scopeAria")}
            className="inline-flex items-center gap-1 border-0 p-0 m-0"
          >
            <Button
              type="button"
              size="sm"
              variant={effectiveScope === "global" ? "default" : "outline"}
              aria-pressed={effectiveScope === "global"}
              onClick={() => setScope("global")}
            >
              {t("collab.w.scopeGlobal")}
            </Button>
            <Button
              type="button"
              size="sm"
              variant={effectiveScope === "goal" ? "default" : "outline"}
              aria-pressed={effectiveScope === "goal"}
              disabled={!goalId}
              onClick={() => setScope("goal")}
            >
              {t("collab.w.scopeGoal")}
            </Button>
          </fieldset>
          <label
            htmlFor={elasticId}
            className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium"
          >
            <Checkbox
              id={elasticId}
              checked={allowElastic}
              onCheckedChange={(v) => setAllowElastic(v === true)}
            />
            {t("collab.w.elastic")}
          </label>
        </div>
      </div>
      {hasRedacted && (
        <p className={cn("rounded bg-muted/60 px-2.5 py-1.5", M)}>
          {t("collab.redactedNotice")}
        </p>
      )}
      {summarySection}
      {globalSections}
    </SectionCard>
  )
}
