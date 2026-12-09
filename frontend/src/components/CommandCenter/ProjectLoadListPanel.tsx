import { Archive } from "lucide-react"
import { useTranslation } from "react-i18next"
import type { GoalSummary, ProjectLoadSummaryOut } from "@/client"
import { collabLabel } from "@/components/Collab/plainLabels"
import type { ProjectRouteRef } from "@/components/CommandCenter/contextRouting"
import { SectionCard } from "@/components/Common/WorkbenchPrimitives"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"

const LOAD_BARS = [
  ["full", "bg-red-500", "collab.dispatch.loadLegendFull"],
  ["blocked", "bg-amber-500", "collab.dispatch.loadLegendBlocked"],
  ["free", "bg-emerald-500", "collab.dispatch.loadLegendFree"],
] as const

const DOT_CLS: Record<string, string> = {
  full: "bg-red-500",
  blocked: "bg-amber-500",
  free: "bg-emerald-500",
}

export function normalizeLoadSegments(load?: ProjectLoadSummaryOut) {
  if (!load?.visible_member_count)
    return { full: 0, blocked: 0, free: 0, count: 0 }
  const full = Math.max(0, Math.min(100, load.full_percent ?? 0))
  const blocked = Math.max(0, Math.min(100 - full, load.blocked_percent ?? 0))
  const free = Math.max(
    0,
    Math.min(100 - full - blocked, load.free_percent ?? 0),
  )
  return { full, blocked, free, count: load.visible_member_count }
}

export function ProjectLoadListPanel({
  goals,
  loadByProjectId,
  currentGoalId,
  focusedProjectId,
  filterPlanGoalId,
  canArchiveDecision,
  onSelectProject,
  onOpenArchiveDecision,
}: {
  goals: readonly (GoalSummary & ProjectRouteRef)[]
  loadByProjectId: ReadonlyMap<string, ProjectLoadSummaryOut>
  currentGoalId?: string
  focusedProjectId?: string
  filterPlanGoalId?: string
  canArchiveDecision: boolean
  onSelectProject: (projectId: string) => void
  onOpenArchiveDecision: () => void
}) {
  const { t } = useTranslation()
  return (
    <SectionCard
      className="space-y-3 p-3"
      data-testid="project-load-list-panel"
    >
      <h2 className="text-sm font-semibold">{t("collab.goalsListTitle")}</h2>
      {!goals.length ? (
        <p className="text-xs text-muted-foreground">
          {t("collab.emptyGoals")}
        </p>
      ) : (
        <ul className="space-y-2">
          {goals.map((g) => {
            const load = loadByProjectId.get(g.id)
            const seg = normalizeLoadSegments(load)
            const dots = load?.member_dots ?? []
            const owner =
              load?.owner_name ?? g.owner_name ?? t("collab.plan.ownerUnknown")
            const hi = focusedProjectId
              ? g.id === focusedProjectId
              : filterPlanGoalId
                ? g.plan_goal_id === filterPlanGoalId || g.id === currentGoalId
                : g.id === currentGoalId
            return (
              <li key={g.id}>
                <button
                  type="button"
                  data-testid={`collab-project-item-${g.id}`}
                  onClick={() => onSelectProject(g.id)}
                  aria-current={hi ? "true" : undefined}
                  className={`w-full space-y-2 rounded-md border p-2.5 text-left transition-colors ${hi ? "border-primary bg-primary/5 ring-1 ring-primary" : "border-surface-border hover:bg-muted/50"}`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate text-sm font-medium">
                      {g.title}
                    </span>
                    <div className="flex shrink-0 items-center gap-1">
                      <Badge
                        variant="secondary"
                        className="h-5 px-1.5 text-[10px]"
                      >
                        {t("collab.dispatch.memberCount", { count: seg.count })}
                      </Badge>
                      <Badge
                        variant="outline"
                        className="h-5 px-1.5 text-[10px]"
                      >
                        {collabLabel(g.status)}
                      </Badge>
                    </div>
                  </div>
                  <p className="truncate text-xs text-muted-foreground">
                    {t("collab.dispatch.projectOwnerShort", { name: owner })} ·{" "}
                    {g.target_start} – {g.target_end}
                  </p>
                  <div
                    className="flex h-2 w-full overflow-hidden rounded-full bg-muted"
                    aria-hidden="true"
                  >
                    {LOAD_BARS.map(([k, cls]) =>
                      seg[k] > 0 ? (
                        <span
                          key={k}
                          className={`h-full ${cls}`}
                          style={{ width: `${seg[k]}%` }}
                        />
                      ) : null,
                    )}
                  </div>
                  <div className="flex flex-wrap gap-2.5 text-[11px] tabular-nums text-muted-foreground">
                    {LOAD_BARS.map(([k, cls, labelKey]) => (
                      <span key={k} className="inline-flex items-center gap-1">
                        <span className={`size-2 rounded-xs ${cls}`} />
                        {t(labelKey, { percent: seg[k] })}
                      </span>
                    ))}
                  </div>
                  {dots.length > 0 && (
                    <div className="flex flex-wrap gap-1.5 pt-0.5">
                      {dots.map((m) => (
                        <span
                          key={m.employee_id}
                          role="img"
                          aria-label={`${m.display_name} · ${m.load_percent}%`}
                          title={`${m.display_name} · ${m.load_percent}%`}
                          data-initial={m.display_name.slice(0, 1)}
                          className="relative inline-flex size-6 items-center justify-center rounded-full bg-primary/15 text-[11px] font-semibold text-primary before:content-[attr(data-initial)]"
                        >
                          <span
                            className={`absolute -right-0.5 -bottom-0.5 size-2.5 rounded-full border border-surface ${DOT_CLS[m.status] ?? "bg-muted-foreground"}`}
                          />
                        </span>
                      ))}
                    </div>
                  )}
                </button>
              </li>
            )
          })}
        </ul>
      )}
      <Button
        type="button"
        size="sm"
        variant="outline"
        data-testid="collab-archive-decision-btn"
        disabled={!canArchiveDecision}
        title={
          canArchiveDecision
            ? undefined
            : t("collab.dispatch.archiveRequiresBindingHint")
        }
        className="w-full justify-center text-xs"
        onClick={onOpenArchiveDecision}
      >
        <Archive aria-hidden="true" className="size-3.5" />
        {t("collab.dispatch.archiveDecisionBtn")}
      </Button>
    </SectionCard>
  )
}
