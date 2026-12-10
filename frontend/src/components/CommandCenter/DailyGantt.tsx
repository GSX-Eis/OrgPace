import type { TFunction } from "i18next"
import { ChevronDown, ChevronRight } from "lucide-react"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { collabLabel } from "@/components/Collab/plainLabels"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { getLocale } from "@/i18n"
import { cn } from "@/lib/utils"
import {
  type BlockerReason,
  buildDailyGanttModel,
  type DailyGanttDependencyInput,
  type DailyGanttProjectInput,
} from "./dailyGantt.ts"

const monthLabel = (k: string) => {
  const d = new Date(`${k}-01T00:00:00Z`)
  return Number.isNaN(d.getTime())
    ? k
    : new Intl.DateTimeFormat(getLocale(), {
        year: "numeric",
        month: "short",
        timeZone: "UTC",
      }).format(d)
}
const blockerText = (r: BlockerReason, t: TFunction) =>
  r.kind === "overdue"
    ? t("collab.gantt.blockerOverdue", { targetEnd: r.targetEnd })
    : r.kind === "dependency"
      ? t("collab.gantt.blockerDependency", { source: r.sourceTitle })
      : t("collab.gantt.blockerConflict", {
          person: r.personName,
          week: r.weekStart,
        })

export function DailyGantt({
  projects,
  dependency,
  focusedProjectId,
  todayIso,
  onBackToPlan,
  onCompleteWork,
  completingWorkId,
}: {
  projects: readonly DailyGanttProjectInput[]
  dependency?: DailyGanttDependencyInput
  focusedProjectId?: string
  todayIso?: string
  onBackToPlan?: (projectId: string, planGoalId?: string | null) => void
  onCompleteWork?: (workId: string) => void
  completingWorkId?: string | null
}) {
  const { t } = useTranslation()
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({})
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, "0")
  const model = buildDailyGanttModel({
    projects,
    dependency,
    todayIso:
      todayIso ??
      `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`,
    redactedPersonLabel: t("collab.redactedPerson"),
  })
  if (model.isEmpty)
    return (
      <p className="text-sm text-muted-foreground">{t("collab.gantt.empty")}</p>
    )

  const rows = model.rows.filter(
    (r) => !r.ancestorIds.some((id) => collapsed[id]),
  )
  const canComplete = (r: (typeof rows)[number]) =>
    r.kind !== "project" &&
    Boolean(r.canManage && r.workId && onCompleteWork) &&
    (r.status === "open" || r.status === "in_progress")
  const sel = selectedId
    ? model.rows.find((r) => r.id === selectedId)
    : undefined
  const gridCols = {
    gridTemplateColumns: `repeat(${model.totalDays}, minmax(28px, 1fr))`,
  }

  return (
    <div className="space-y-2" data-testid="daily-gantt">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <span className="text-sm font-semibold">{t("collab.gantt.title")}</span>
        <div className="flex flex-wrap items-center gap-3 text-muted-foreground">
          <span className="inline-flex items-center gap-1">
            <span className="h-2 w-3 rounded-xs bg-emerald-600" />
            {t("collab.gantt.legendNormal")}
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="h-2 w-3 rounded-xs bg-red-600" />
            {t("collab.gantt.legendCritical")}
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="inline-block size-2 rotate-45 bg-red-500" />
            {t("collab.gantt.legendBlocker")}
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="w-3 border-t-2 border-dashed border-red-500" />
            {t("collab.gantt.legendCritline")}
          </span>
          {model.todayIndex !== null && (
            <span className="inline-flex items-center gap-1">
              <span className="h-3 w-0.5 bg-primary" />
              {t("collab.gantt.legendToday")}
            </span>
          )}
        </div>
      </div>

      <div className="overflow-x-auto rounded-md border border-surface-border">
        <div
          style={{ minWidth: `${240 + Math.max(560, model.totalDays * 28)}px` }}
        >
          <div className="grid grid-cols-[240px_1fr] border-b border-surface-border bg-muted/30 text-[11px]">
            <div className="sticky left-0 z-10 flex items-end border-r border-surface-border bg-surface px-3 py-1.5 font-medium text-muted-foreground">
              {t("collab.goalsListTitle")}
            </div>
            <div>
              <div
                className="grid border-b border-surface-border/70"
                style={gridCols}
              >
                {model.months.map((m) => (
                  <div
                    key={m.key}
                    style={{
                      gridColumn: `${m.startCol + 1} / span ${m.spanCols}`,
                    }}
                    className="truncate border-l border-surface-border/60 px-1.5 py-0.5 font-medium text-muted-foreground"
                  >
                    {monthLabel(m.key)}
                  </div>
                ))}
              </div>
              <div
                className="grid border-b border-surface-border/70"
                style={gridCols}
              >
                {model.weeks.map((w) => (
                  <div
                    key={w.key}
                    style={{
                      gridColumn: `${w.startCol + 1} / span ${w.spanCols}`,
                    }}
                    className="truncate border-l border-surface-border/60 px-1 py-0.5 text-center text-[10px] text-muted-foreground"
                  >
                    {t("collab.gantt.weekPrefix", { week: w.weekNum })}
                  </div>
                ))}
              </div>
              <div className="grid" style={gridCols}>
                {model.days.map((d) => (
                  <div
                    key={d.iso}
                    className={cn(
                      "border-l border-surface-border/50 py-0.5 text-center text-[10px] tabular-nums",
                      d.isWeekend && "bg-muted/60 text-muted-foreground/80",
                      d.isToday && "bg-primary/15 font-semibold text-primary",
                    )}
                  >
                    {d.dayOfMonth}
                  </div>
                ))}
              </div>
            </div>
          </div>

          {rows.map((row) => {
            const focused = focusedProjectId === row.projectId
            const isCol = Boolean(collapsed[row.id])
            const bSum = row.blockerReasons
              .map((r) => blockerText(r, t))
              .join("；")
            const tip = [
              row.title,
              `${row.startIso} ~ ${row.endIso} (${t("collab.gantt.daysSpan", { days: row.durationDays })})`,
              bSum,
            ]
              .filter(Boolean)
              .join(" · ")
            return (
              <div
                key={row.id}
                data-testid={
                  row.kind === "project"
                    ? `gantt-lane-${row.projectId}`
                    : `gantt-row-${row.id}`
                }
                data-gantt-level={row.level}
                className={cn(
                  "grid grid-cols-[240px_1fr] items-center border-b border-surface-border/60 last:border-b-0",
                  focused && "bg-primary/5",
                )}
              >
                <div
                  style={{ paddingLeft: `${8 + row.level * 14}px` }}
                  className={cn(
                    "sticky left-0 z-10 flex min-h-10 items-center gap-1 border-r border-surface-border bg-surface pr-2 text-xs",
                    focused && "shadow-[inset_3px_0_0_var(--color-primary)]",
                    row.level === 0
                      ? "font-semibold"
                      : row.level >= 2 && "text-muted-foreground",
                  )}
                >
                  {row.hasChildren ? (
                    <button
                      type="button"
                      aria-expanded={!isCol}
                      aria-label={t("collab.gantt.toggleExpand")}
                      className="inline-flex size-4 shrink-0 items-center justify-center rounded hover:bg-muted"
                      onClick={() =>
                        setCollapsed((p) => ({ ...p, [row.id]: !p[row.id] }))
                      }
                    >
                      {isCol ? (
                        <ChevronRight aria-hidden="true" className="size-3" />
                      ) : (
                        <ChevronDown aria-hidden="true" className="size-3" />
                      )}
                    </button>
                  ) : (
                    <span className="inline-block size-4 shrink-0" />
                  )}
                  <span className="truncate" title={row.title}>
                    {row.title}
                  </span>
                  {row.kind === "project" && onBackToPlan && (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="ml-auto h-6 shrink-0 px-1.5 text-[11px] text-primary"
                      onClick={() =>
                        onBackToPlan(row.projectId, row.planGoalId)
                      }
                    >
                      {t("collab.commandCenter.backToPlan")}
                    </Button>
                  )}
                  {canComplete(row) && (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      data-testid={`gantt-complete-work-${row.workId}`}
                      disabled={completingWorkId === row.workId}
                      className="ml-auto h-6 shrink-0 px-1.5 text-[11px] text-primary"
                      onClick={() => onCompleteWork!(row.workId!)}
                    >
                      {t("collab.markCompleteBtn")}
                    </Button>
                  )}
                </div>
                <div className="relative grid min-h-10" style={gridCols}>
                  {model.days.map((d) => (
                    <div
                      key={d.iso}
                      className={cn(
                        "h-full border-l border-surface-border/40",
                        d.isWeekend && "bg-muted/35",
                      )}
                    />
                  ))}
                  {model.todayIndex !== null && (
                    <div
                      aria-hidden="true"
                      style={{
                        left: `${((model.todayIndex + 0.5) / model.totalDays) * 100}%`,
                      }}
                      className="pointer-events-none absolute inset-y-0 z-1 border-l-2 border-primary/70"
                    />
                  )}
                  {row.isCritical && (
                    <div
                      aria-hidden="true"
                      data-testid={`gantt-critline-${row.id}`}
                      style={{
                        left: `${row.leftPct}%`,
                        width: `${row.widthPct}%`,
                      }}
                      className="pointer-events-none absolute bottom-[3px] z-3 border-t-2 border-dashed border-red-500"
                    />
                  )}
                  <button
                    type="button"
                    title={tip}
                    onClick={() =>
                      setSelectedId((c) => (c === row.id ? null : row.id))
                    }
                    style={{
                      left: `${row.leftPct}%`,
                      width: `${row.widthPct}%`,
                    }}
                    className={cn(
                      "absolute top-1/2 z-2 flex h-5 min-w-1.5 -translate-y-1/2 items-center truncate rounded px-1.5 text-[11px] font-medium text-white shadow-xs hover:opacity-90",
                      row.kind === "project"
                        ? "h-6 bg-slate-600 dark:bg-slate-500"
                        : row.isCritical
                          ? "bg-red-600 ring-1 ring-red-400/70"
                          : "bg-emerald-600",
                    )}
                  >
                    <span className="truncate">{row.title}</span>
                  </button>
                  {row.isBlocker && (
                    <button
                      type="button"
                      data-testid={`gantt-blocker-${row.id}`}
                      aria-label={bSum || row.title}
                      title={bSum || row.title}
                      onClick={() => setSelectedId(row.id)}
                      style={{ left: `${row.endEdgePct}%` }}
                      className="absolute top-1/2 z-3 size-3 -translate-x-1/2 -translate-y-1/2 rotate-45 bg-red-500 ring-2 ring-surface"
                    />
                  )}
                </div>
              </div>
            )
          })}
        </div>
      </div>

      {sel && (
        <div
          role="status"
          className="flex flex-wrap items-center gap-2 rounded-md border border-surface-border bg-muted/20 px-3 py-2 text-xs"
        >
          <span className="font-semibold">{sel.title}</span>
          <span className="tabular-nums text-muted-foreground">
            {sel.startIso} ~ {sel.endIso} ·{" "}
            {t("collab.gantt.daysSpan", { days: sel.durationDays })}
          </span>
          {sel.status && (
            <Badge variant="outline">{collabLabel(sel.status as "open")}</Badge>
          )}
          {sel.isCritical && (
            <Badge variant="destructive">
              {t("collab.gantt.legendCritical")}
            </Badge>
          )}
          {sel.blockerReasons.map((r, i) => (
            <span key={i} className="text-destructive">
              ◆ {blockerText(r, t)}
            </span>
          ))}
          {canComplete(sel) && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              data-testid="gantt-detail-complete-work"
              disabled={completingWorkId === sel.workId}
              className="h-6 px-2 text-xs"
              onClick={() => onCompleteWork!(sel.workId!)}
            >
              {t("collab.markCompleteBtn")}
            </Button>
          )}
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="ml-auto h-6 px-2 text-xs"
            onClick={() => setSelectedId(null)}
          >
            {t("collab.gantt.detailClose")}
          </Button>
        </div>
      )}
    </div>
  )
}
