import { FileText, FolderKanban, Pencil, Plus, Star } from "lucide-react"
import type { PlanGoalNodeOut } from "@/client"
import { SectionCard } from "@/components/Common/WorkbenchPrimitives"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { usePlanI18n } from "./ArchiveDecisionModal"

const selC = (s: boolean) =>
  s
    ? "border-primary bg-primary/5 ring-1 ring-primary"
    : "border-surface-border hover:bg-muted/40"
const okC =
  "h-4 shrink-0 bg-emerald-500/15 px-1.5 text-[10px] text-emerald-700 dark:text-emerald-300"
const dashC = "rounded-lg border border-dashed border-surface-border"

export function GoalTreePanel(p: {
  northStars: readonly PlanGoalNodeOut[]
  objectives: readonly PlanGoalNodeOut[]
  selectedGoalId?: string
  hasFilters: boolean
  onSelectGoal: (id: string) => void
  onNorthStarAction: (g?: PlanGoalNodeOut) => void
  onCreateObjective: () => void
  onClearFilters: () => void
}) {
  const { tp } = usePlanI18n()
  const ns = p.northStars[0]
  return (
    <SectionCard className="space-y-3 p-3" data-testid="plan-goal-tree">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">{tp("treeTitle")}</h2>
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="h-7 text-xs"
          onClick={p.onCreateObjective}
        >
          <Plus aria-hidden="true" className="size-3.5" />
          {tp("newObjectiveBtn")}
        </Button>
      </div>
      {ns ? (
        <div
          className={`rounded-lg border p-3 transition-colors bg-primary/5 ${selC(p.selectedGoalId === ns.id)}`}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-primary">
              <Star aria-hidden="true" className="size-3 fill-current" />
              {tp("northStarLabel")}
            </span>
            <Button
              type="button"
              size="icon-sm"
              variant="ghost"
              aria-label={tp("editGoalBtn")}
              className="size-6"
              onClick={() => p.onNorthStarAction(ns)}
            >
              <Pencil aria-hidden="true" className="size-3" />
            </Button>
          </div>
          <button
            type="button"
            data-testid={`plan-north-star-${ns.id}`}
            onClick={() => p.onSelectGoal(ns.id)}
            className="mt-1 block w-full text-left"
          >
            <p className="text-sm font-semibold">{ns.title}</p>
            {ns.description && (
              <p className="mt-1 line-clamp-2 text-xs text-muted-foreground">
                {ns.description}
              </p>
            )}
          </button>
        </div>
      ) : (
        <div className={`flex items-center justify-between p-3 ${dashC}`}>
          <span className="text-xs text-muted-foreground">
            {tp("northStarLabel")}
          </span>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="h-7 text-xs"
            onClick={() => p.onNorthStarAction()}
          >
            <Plus aria-hidden="true" className="size-3.5" />
            {tp("newNorthStarBtn")}
          </Button>
        </div>
      )}
      {!p.objectives.length ? (
        <div
          className={`space-y-2 p-4 text-center text-xs text-muted-foreground ${dashC}`}
        >
          <p>{tp(p.hasFilters ? "emptyFiltered" : "emptyTree")}</p>
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={p.hasFilters ? p.onClearFilters : p.onCreateObjective}
          >
            {tp(p.hasFilters ? "clearFiltersBtn" : "newObjectiveBtn")}
          </Button>
        </div>
      ) : (
        <ul className="space-y-2">
          {p.objectives.map((g) => {
            const pct = g.progress_percent ?? 0
            const krs = (g.children ?? []).filter(
              (c) => c.kind === "key_result",
            )
            const sel = p.selectedGoalId === g.id
            return (
              <li key={g.id}>
                <button
                  type="button"
                  data-testid={`plan-goal-node-${g.id}`}
                  aria-current={sel ? "true" : undefined}
                  onClick={() => p.onSelectGoal(g.id)}
                  className={`w-full rounded-lg border p-3 text-left transition-colors ${selC(sel)}`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <span className="text-sm font-semibold leading-snug">
                      {g.title}
                    </span>
                    <Badge
                      variant={sel ? "default" : "secondary"}
                      className="shrink-0 text-[11px]"
                    >
                      {pct}%
                    </Badge>
                  </div>
                  <div className="mt-1.5 flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground">
                    {g.quarter && <span>{g.quarter}</span>}
                    <span className="inline-flex items-center gap-1">
                      <FolderKanban aria-hidden="true" className="size-3" />
                      {tp("projectsCount", {
                        count: g.linked_project_count ?? 0,
                      })}
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <FileText aria-hidden="true" className="size-3" />
                      {tp("docsCount", { count: g.doc_count ?? 0 })}
                    </span>
                  </div>
                  <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-muted">
                    <div
                      className="h-full rounded-full bg-primary transition-all"
                      style={{ width: `${pct}%` }}
                    />
                  </div>
                  {krs.length > 0 && (
                    <ul className="mt-2 space-y-1">
                      {krs.map((k) => (
                        <li
                          key={k.id}
                          className="flex items-center justify-between gap-2 text-xs text-muted-foreground"
                        >
                          <span className="truncate">• {k.title}</span>
                          {k.achieved && (
                            <Badge variant="secondary" className={okC}>
                              {tp("krAchieved")}
                            </Badge>
                          )}
                        </li>
                      ))}
                    </ul>
                  )}
                </button>
              </li>
            )
          })}
        </ul>
      )}
    </SectionCard>
  )
}
