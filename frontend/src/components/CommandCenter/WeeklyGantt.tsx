import { ChevronDown, ChevronLeft, ChevronRight } from "lucide-react"
import {
  type CSSProperties,
  type KeyboardEvent,
  type ReactNode,
  useEffect,
  useRef,
  useState,
} from "react"
import { useTranslation } from "react-i18next"
import {
  type CollabLabelKey,
  collabLabel,
} from "@/components/Collab/plainLabels"
import { getLocale } from "@/i18n"
import { cn } from "@/lib/utils"
import * as wg from "./weeklyGantt.ts"

const rowH = (k: wg.WeeklyGanttRow["kind"]) => (k === "project" ? 44 : 38)
const SPANS: readonly wg.WeeklySpan[] = [4, 8, 12]
const pct = (l: number, w?: number): CSSProperties =>
  w == null ? { left: `${l}%` } : { left: `${l}%`, width: `${w}%` }
const stripe = (s: number, a: string, b: string): CSSProperties => ({
  backgroundImage: `repeating-linear-gradient(135deg,${a} 0 ${s}px,${b} ${s}px ${s * 2}px)`,
})
const VAR = {
  redacted: "bg-zinc-200 ring-1 ring-zinc-300/80",
  done: "bg-emerald-200 dark:bg-emerald-900/70",
  critical: "bg-red-600 ring-1 ring-red-400/70",
  normal: "bg-emerald-600",
} as const
const OV_ST = stripe(4, "#ef4444", "#fca5a5")
const RED_ST = stripe(5, "#d4d4d8", "#e4e4e7")
const LEGEND: ReadonlyArray<[string, string, CSSProperties?]> = [
  ["ganttWeekly.legendProgress", "h-2 w-3.5 rounded-xs bg-slate-700"],
  ["gantt.legendNormal", "h-2 w-3.5 rounded-xs bg-emerald-600"],
  ["gantt.legendCritical", "h-2 w-3.5 rounded-xs bg-red-600"],
  ["gantt.legendBlocker", "inline-block size-2 rotate-45 bg-red-500"],
  ["ganttWeekly.legendOverdue", "h-2 w-3.5 rounded-xs", OV_ST],
  ["gantt.legendToday", "h-3 w-0.5 bg-primary"],
]
const S = {
  ava: "inline-flex size-3.5 shrink-0 items-center justify-center rounded-full bg-white/95 text-[9px] font-semibold text-slate-900 shadow-xs",
  bar: "absolute top-1/2 z-2 flex h-[18px] min-w-1.5 -translate-y-1/2 items-center rounded-[5px] px-0.5 shadow-xs hover:opacity-90 focus-visible:outline-2 focus-visible:outline-ring",
  btn: "inline-flex h-7 items-center gap-1 rounded-md border border-surface-border bg-background px-1.5 text-xs font-medium whitespace-nowrap hover:bg-muted min-[1400px]:px-2",
  crit: "pointer-events-none absolute bottom-[3px] z-3 border-t-2 border-dashed border-red-500",
  dia: "absolute top-1/2 z-3 size-3 -translate-x-1/2 -translate-y-1/2 rotate-45 bg-red-500 ring-2 ring-surface focus-visible:outline-2 focus-visible:outline-ring",
  lg: "inline-flex items-center gap-1.5",
  mo: "truncate border-l border-surface-border/60 px-2 py-0.5 font-medium",
  old: "absolute top-1/2 left-2 z-2 -translate-y-1/2 rounded px-1.5 py-0.5 text-[11px] text-muted-foreground hover:bg-muted whitespace-nowrap",
  prog: "absolute top-1/2 z-2 flex h-2.5 -translate-y-1/2 overflow-hidden rounded-[3px]",
  svg: "pointer-events-none absolute inset-0 z-1 h-full w-full",
  tip: "pointer-events-none absolute z-10 max-w-[300px] rounded-md border border-surface-border bg-popover px-2.5 py-1 text-[11px] text-popover-foreground shadow-md",
  wk: "flex items-center justify-center truncate border-l border-surface-border/60 px-1 text-[11px] font-medium tabular-nums",
  wl: "border-l border-surface-border/50",
} as const
const isRed = (v?: string | null) =>
  !v || v === "redacted" || v.startsWith("redacted:")
const safeTitle = (r: wg.WeeklyGanttRow, g: (k: string) => string) =>
  r.isRedacted && isRed(r.title) ? g("redactedWork") : r.title
const blkMsg = (
  r: wg.WeeklyBlockerReason,
  g: (k: string, o?: Record<string, unknown>) => string,
) =>
  r.kind === "overdue"
    ? g("gantt.blockerOverdue", { targetEnd: r.targetEnd })
    : r.kind === "dependency"
      ? g("gantt.blockerDependency", {
          source: isRed(r.sourceTitle) ? g("redactedWork") : r.sourceTitle,
        })
      : g("gantt.blockerConflict", {
          person: isRed(r.personName) ? g("redactedPerson") : r.personName,
          week: r.weekStart,
        })

export type WeeklyGanttProps = Omit<
  wg.BuildWeeklyGanttInput,
  "windowStartIso" | "weekSpan" | "redactedPersonLabel" | "redactedWorkLabel"
> & {
  focusedProjectId?: string
  autoExpandProjectIds?: readonly string[]
  selectedRowId?: string | null
  drawerOpenWidth?: number
  defaultWeekSpan?: wg.WeeklySpan
  onSelectRow?: (row: wg.WeeklyGanttRow) => void
  onOpenBlockers?: (blockerCount: number) => void
  toolbarFilterSlot?: ReactNode
  toolbarActionsSlot?: ReactNode
}
type Tip = {
  rowId: string
  kind: "bar" | "blocker"
  text: string
  leftPct: number
  rowIndex: number
}

export function WeeklyGantt(props: WeeklyGanttProps) {
  const { t } = useTranslation()
  const g = (k: string, o?: Record<string, unknown>) =>
    o ? t(`collab.${k}`, o) : t(`collab.${k}`)
  const w = (k: string, o?: Record<string, unknown>) => g(`ganttWeekly.${k}`, o)
  const locale = getLocale()
  const today = props.todayIso ?? new Date().toLocaleDateString("sv-SE")
  const drawerW = Math.max(props.drawerOpenWidth ?? 0, 0)
  const [weekSpan, setWeekSpan] = useState<wg.WeeklySpan>(
    props.defaultWeekSpan ?? 8,
  )
  const [winStart, setWinStart] = useState(() => wg.alignMondayIso(today))
  const [onlyBlockers, setOnlyBlockers] = useState(false)
  const [showCritline, setShowCritline] = useState(false)
  const [expProj, setExpProj] = useState<Record<string, boolean>>({})
  const [colSub, setColSub] = useState<Record<string, boolean>>({})
  const [selSync, setSelSync] = useState<string | null>(null)
  const autoExpKey = (props.autoExpandProjectIds ?? []).join(",")
  const [autoExpSync, setAutoExpSync] = useState(autoExpKey)
  const [innerSel, setInnerSel] = useState<string | null>(null)
  const [tip, setTip] = useState<Tip | null>(null)
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const selId =
    props.selectedRowId !== undefined ? props.selectedRowId : innerSel

  const model = wg.buildWeeklyGanttModel({
    ...props,
    todayIso: today,
    windowStartIso: winStart,
    weekSpan,
    redactedPersonLabel: g("redactedPerson"),
    redactedWorkLabel: g("redactedWork"),
  })
  const selRow = selId ? model.rows.find((r) => r.id === selId) : undefined
  let effExpProj = expProj
  let effColSub = colSub
  if (autoExpKey !== autoExpSync) {
    if (props.autoExpandProjectIds?.length) {
      const matchSet = new Set(props.autoExpandProjectIds)
      const subMatchIds = new Set(
        model.rows
          .filter((r) => r.kind !== "project" && matchSet.has(r.projectId))
          .map((r) => r.id),
      )
      effExpProj = Object.fromEntries(
        Object.entries(effExpProj).filter(
          ([k, v]) => !(matchSet.has(k) && v === false),
        ),
      )
      effColSub = Object.fromEntries(
        Object.entries(effColSub).filter(([k]) => !subMatchIds.has(k)),
      )
      setExpProj(effExpProj)
      setColSub(effColSub)
    }
    setAutoExpSync(autoExpKey)
  }
  if (!selId && selSync !== null) {
    setSelSync(null)
  } else if (selId && selRow && selId !== selSync) {
    if (selRow.kind !== "project") {
      effExpProj = { ...effExpProj, [selRow.projectId]: true }
      effColSub = Object.fromEntries(
        Object.entries(effColSub).filter(
          ([k]) => !selRow.ancestorIds.includes(k),
        ),
      )
      setExpProj(effExpProj)
      setColSub(effColSub)
    }
    setSelSync(selId)
  }
  const visOpts: wg.WeeklyVisibilityOptions = {
    expandedProjects: effExpProj,
    collapsedSubworks: effColSub,
    focusedProjectId: props.focusedProjectId,
    autoExpandProjectIds: props.autoExpandProjectIds,
    onlyBlockers,
  }
  const visible = wg.getVisibleWeeklyRows(model.rows, visOpts)
  const dep = Array.isArray(props.dependencyOutput)
    ? undefined
    : props.dependencyOutput
  const edges = wg.buildWeeklyDependencyLines(visible, dep?.work_dependencies)
  let accY = 0
  const rowYs = visible.map((r) => {
    const cy = accY + rowH(r.kind) / 2
    accY += rowH(r.kind)
    return cy
  })
  const blockerTotal = model.rows.filter(
    (r) => r.kind !== "project" && r.isBlocker,
  ).length
  const {
    isVisible: selVis = false,
    leftPct: selL = 0,
    endEdgePct: selR = 0,
  } = visible.find((r) => r.id === selId) ?? {}

  useEffect(() => {
    const el = scrollRef.current
    if (!el || drawerW <= 0 || !selId || !selVis) return
    const baseW =
      el.scrollWidth >= el.clientWidth + drawerW
        ? el.scrollWidth - drawerW
        : el.clientWidth
    if (baseW <= 0) return
    const left = wg.computeDrawerScrollLeft({
      containerWidth: el.clientWidth,
      drawerWidth: drawerW,
      barLeft: (selL / 100) * baseW,
      barRight: (selR / 100) * baseW,
      currentScrollLeft: el.scrollLeft,
      scrollWidth: el.scrollWidth,
    })
    if (Math.abs(left - el.scrollLeft) <= 1) return
    if (typeof el.scrollTo === "function")
      el.scrollTo({ left, behavior: "smooth" })
    else el.scrollLeft = left
  }, [selId, selVis, selL, selR, drawerW])

  const gridSt: CSSProperties = {
    gridTemplateColumns: `repeat(${model.weeks.length}, minmax(0, 1fr))`,
  }
  const selectRow = (r: wg.WeeklyGanttRow) => {
    setInnerSel(r.id)
    props.onSelectRow?.(r)
  }
  const shiftWin = (d: number) =>
    setWinStart((c) =>
      d === 0 ? wg.alignMondayIso(today) : wg.shiftWindowMonday(c, d),
    )
  const fmtRange = (start: string, end: string, days: number) =>
    w("dateRangeWithDays", { start, end, days })
  const fmtAsg = (name: string) => w("assigneeLine", { name })
  const wkLbl = (iso: string) => wg.formatWeekColLabel(iso, locale)
  const moLbl = (key: string) => wg.formatMonthHeaderLabel(key, locale)
  const depAttr = (e: wg.WeeklyDependencyEdge) => ({
    "data-testid": `gantt-dep-${e.sourceWorkId}-${e.targetWorkId}`,
    d: wg.buildDependencyElbowPath(e, rowYs),
    className: "fill-none stroke-[1.5]",
    stroke: e.isCritical ? "#ef4444" : "#94a3b8",
    vectorEffect: "non-scaling-stroke" as const,
  })

  const renderName = (row: wg.WeeklyGanttRow) => {
    const isProj = row.kind === "project"
    const exp = isProj
      ? wg.isWeeklyProjectExpanded(row, visOpts)
      : !colSub[row.id]
    const title = safeTitle(row, g)
    const ow = row.ownerName ?? w("ownerHidden")
    const owFull =
      row.memberCount != null
        ? `${ow} · ${g("dispatch.memberCount", { count: row.memberCount })}`
        : ow
    const toggle = () =>
      isProj
        ? setExpProj((p) => ({ ...p, [row.projectId]: !exp }))
        : setColSub((p) => ({ ...p, [row.id]: !p[row.id] }))
    const Chev = exp ? ChevronDown : ChevronRight
    const cls = cn(
      "flex items-center gap-1.5 border-b border-surface-border/60 pr-2.5 text-xs last:border-b-0",
      isProj ? "font-semibold" : "text-foreground/90",
      props.focusedProjectId === row.projectId &&
        "shadow-[inset_3px_0_0_var(--color-primary)]",
      selId === row.id && "bg-red-50/70 dark:bg-red-950/20",
    )
    const st = {
      height: rowH(row.kind),
      paddingLeft: isProj ? 8 : 10 + row.level * 14,
    }
    const badge =
      row.statusKind && row.statusKind !== "normal"
        ? row.statusKind === "late"
          ? w("lateDays", { days: row.lateDays ?? 0 })
          : w("atRisk")
        : null
    const badCls = cn(
      "shrink-0 rounded px-1 text-[10px] font-medium whitespace-nowrap",
      row.statusKind === "late"
        ? "bg-red-100 text-red-700"
        : "bg-amber-100 text-amber-800",
    )
    return (
      <div
        key={row.id}
        data-testid={
          isProj ? `gantt-lane-${row.projectId}` : `gantt-row-${row.id}`
        }
        data-gantt-level={row.level}
        style={st}
        className={cls}
      >
        {row.hasChildren ? (
          <button
            type="button"
            aria-expanded={exp}
            aria-label={g("gantt.toggleExpand")}
            data-testid={`gantt-toggle-${row.id}`}
            className="inline-flex size-4 shrink-0 items-center justify-center rounded hover:bg-muted"
            onClick={toggle}
          >
            <Chev className="size-3.5" />
          </button>
        ) : (
          <span
            className={cn(
              "shrink-0",
              !isProj && row.isBlocker
                ? "mx-1 inline-block size-2 rotate-45 bg-red-500"
                : "inline-block size-4",
            )}
          />
        )}
        <span
          title={title}
          className={cn(
            "min-w-0 flex-1 truncate",
            row.isRedacted && "text-muted-foreground",
          )}
        >
          {title}
        </span>
        {isProj ? (
          <>
            <span
              className="max-w-[92px] shrink-0 truncate text-[11px] font-normal text-muted-foreground"
              title={owFull}
            >
              {owFull}
            </span>
            {(row.blockerCount ?? 0) > 0 && (
              <span className="inline-flex shrink-0 items-center gap-0.5 text-[11px] font-semibold text-red-700">
                <i className="inline-block size-1.5 rotate-45 bg-red-500" />
                {row.blockerCount}
              </span>
            )}
            {badge && <span className={badCls}>{badge}</span>}
            <span className="shrink-0 text-[11px] font-normal tabular-nums text-muted-foreground">
              {row.progressPct ?? 0}%
            </span>
          </>
        ) : row.status === "done" ? (
          <span className="shrink-0 text-[11px] text-muted-foreground">
            {g("labels.done")}
          </span>
        ) : null}
      </div>
    )
  }

  const renderTrack = (row: wg.WeeklyGanttRow, idx: number) => {
    const title = safeTitle(row, g)
    const rowCls = cn(
      "relative border-b border-surface-border/60 last:border-b-0",
      selId === row.id && "bg-red-50/70 dark:bg-red-950/20",
    )
    if (row.kind === "project") {
      const normalW = row.widthPct
      const ovW = row.overdueWidthPct ?? 0
      const totalW = Math.max(0, row.endEdgePct - row.leftPct)
      const te = row.targetEndPct
      const pCls = cn(
        S.prog,
        row.clippedLeft && "rounded-l-none",
        row.clippedRight && "rounded-r-none",
      )
      const teCls = cn(
        "pointer-events-none absolute inset-y-0.5 z-2 border-l-2 border-dashed border-red-700",
        (te ?? 0) >= 99 && "-translate-x-full",
      )
      const tagCls = cn(
        "absolute top-0 rounded bg-surface/90 px-1 text-[10px] font-semibold text-red-700 whitespace-nowrap",
        (te ?? 0) >= 85 ? "right-1" : "left-1",
      )
      return (
        <div
          key={row.id}
          style={{ height: rowH("project") }}
          className={rowCls}
        >
          {te != null && row.targetEndIso && (
            <div aria-hidden style={pct(te)} className={teCls}>
              <span className={tagCls}>
                {w("targetLine", { md: row.targetEndIso.slice(5) })}
              </span>
            </div>
          )}
          {row.isVisible && (normalW > 0 || ovW > 0) && totalW > 0 && (
            <button
              type="button"
              data-testid={`gantt-bar-${row.id}`}
              aria-pressed={selId === row.id}
              aria-label={`${title} · ${row.progressPct ?? 0}%`}
              title={`${title} · ${row.progressPct ?? 0}%`}
              style={pct(row.leftPct, totalW)}
              className={cn(
                pCls,
                "cursor-pointer border-0 p-0 text-left focus-visible:outline-2 focus-visible:outline-ring",
              )}
              onClick={() => selectRow(row)}
            >
              {normalW > 0 && (
                <div
                  style={{ width: `${(normalW / totalW) * 100}%` }}
                  className="h-full shrink-0 overflow-hidden bg-slate-300 dark:bg-slate-700"
                >
                  <div
                    style={{ width: `${row.progressPct ?? 0}%` }}
                    className="h-full bg-slate-700 dark:bg-slate-200"
                  />
                </div>
              )}
              {ovW > 0 && (
                <div
                  aria-hidden
                  style={{
                    width: `${(ovW / totalW) * 100}%`,
                    ...OV_ST,
                  }}
                  className="h-full shrink-0"
                />
              )}
            </button>
          )}
        </div>
      )
    }
    const blkSum = row.blockerReasons
      .map((r) => blkMsg(r, g))
      .join(locale.startsWith("zh") ? "；" : "; ")
    const tipText = wg.formatWeeklyWorkTooltip({
      title,
      startIso: row.startIso,
      endIso: row.endIso,
      durationDays: row.durationDays,
      locale,
      assigneeName: row.assigneeName,
      statusLabel: row.status
        ? collabLabel(row.status as CollabLabelKey)
        : undefined,
      blockerSummary: blkSum || undefined,
      formatDateRange: fmtRange,
      formatAssignee: fmtAsg,
    })
    const ev = (k: "bar" | "blocker", text: string, leftPct: number) => {
      const show = () =>
        setTip({ rowId: row.id, kind: k, text, leftPct, rowIndex: idx })
      const hide = () =>
        setTip((c) => (c?.rowId === row.id && c.kind === k ? null : c))
      return {
        type: "button" as const,
        "data-testid": `gantt-${k}-${row.id}`,
        "aria-label": text,
        title: text,
        onClick: () => selectRow(row),
        onMouseEnter: show,
        onMouseLeave: hide,
        onFocus: show,
        onBlur: hide,
        onKeyDown: (e: KeyboardEvent) => e.key === "Escape" && setTip(null),
      }
    }
    const {
      isVisible,
      leftPct: lp,
      widthPct: wp,
      completedBeforeWindow: pre,
    } = row
    const showBar = isVisible && wp > 0
    const vk = row.isRedacted
      ? "redacted"
      : row.status === "done"
        ? "done"
        : row.isCritical
          ? "critical"
          : "normal"
    const barCls = pre
      ? S.old
      : cn(
          S.bar,
          VAR[vk],
          row.clippedLeft && "rounded-l-none",
          row.clippedRight && "rounded-r-none",
          selId === row.id && "ring-2 ring-foreground ring-offset-1",
        )
    const barStyle = pre
      ? undefined
      : row.isRedacted
        ? { ...pct(lp, wp), ...RED_ST }
        : pct(lp, wp)
    const barProps = ev("bar", tipText, pre ? 4 : lp + wp / 2)
    return (
      <div key={row.id} style={{ height: rowH(row.kind) }} className={rowCls}>
        {showCritline && row.isCritical && showBar && (
          <div
            aria-hidden
            data-testid={`gantt-critline-${row.id}`}
            style={pct(lp, wp)}
            className={S.crit}
          />
        )}
        {(pre || showBar) && (
          <button {...barProps} style={barStyle} className={barCls}>
            {pre ? (
              w("completedBefore")
            ) : row.assigneeName && row.assigneeInitial ? (
              <span
                aria-hidden
                data-testid={`gantt-avatar-${row.id}`}
                className={S.ava}
              >
                {row.assigneeInitial}
              </span>
            ) : null}
          </button>
        )}
        {row.isBlocker && isVisible && (
          <button
            {...ev("blocker", blkSum || title, row.endEdgePct)}
            style={{ left: `clamp(9px, ${row.endEdgePct}%, calc(100% - 9px))` }}
            className={S.dia}
          />
        )}
      </div>
    )
  }

  return (
    <div className="space-y-2.5" data-testid="weekly-gantt">
      <div
        data-testid="weekly-gantt-toolbar"
        className={cn(
          "flex flex-wrap items-center gap-1 text-xs min-[1400px]:gap-1.5",
          drawerW === 0 && "xl:flex-nowrap",
          drawerW > 0 && "md:pr-[var(--wg-drawer-w)]",
        )}
        style={
          drawerW > 0
            ? ({ "--wg-drawer-w": `${drawerW}px` } as CSSProperties)
            : undefined
        }
      >
        <div className="inline-flex items-center rounded-md border border-surface-border bg-muted/30 p-0.5">
          {SPANS.map((s) => (
            <button
              key={s}
              type="button"
              aria-pressed={weekSpan === s}
              data-testid={`gantt-span-${s}`}
              onClick={() => setWeekSpan(s)}
              className={cn(
                "rounded px-1.5 py-1 text-xs font-medium whitespace-nowrap min-[1400px]:px-2",
                weekSpan === s
                  ? "bg-background text-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {w("spanWeeks", { weeks: s })}
            </button>
          ))}
        </div>
        <div className="inline-flex items-center gap-1">
          {([-1, 0, 1] as const).map((d) => {
            const Icon = d < 0 ? ChevronLeft : d > 0 ? ChevronRight : null
            const tid =
              d < 0
                ? "gantt-prev-week"
                : d > 0
                  ? "gantt-next-week"
                  : "gantt-today-btn"
            const lbl =
              d < 0 ? w("prevWeek") : d > 0 ? w("nextWeek") : undefined
            return (
              <button
                key={d}
                type="button"
                data-testid={tid}
                aria-label={lbl}
                className={cn(S.btn, !Icon && "px-2.5")}
                onClick={() => shiftWin(d)}
              >
                {Icon ? <Icon className="size-3.5" /> : w("todayBtn")}
              </button>
            )
          })}
        </div>
        {props.toolbarFilterSlot}
        <button
          type="button"
          aria-pressed={onlyBlockers}
          data-testid="gantt-only-blockers"
          className={cn(
            S.btn,
            "min-[1400px]:px-2.5",
            onlyBlockers && "border-red-300 bg-red-50 text-red-700",
          )}
          onClick={() => setOnlyBlockers((v) => !v)}
        >
          {w("onlyBlockers")}
        </button>
        {(props.onOpenBlockers || props.toolbarActionsSlot) && (
          <div
            className={cn(
              "ml-auto flex items-center gap-1 min-[1400px]:gap-1.5",
              drawerW > 0 ? "flex-wrap" : "shrink-0 flex-nowrap",
            )}
          >
            {props.onOpenBlockers && (
              <button
                type="button"
                data-testid="gantt-open-blockers"
                className={cn(
                  S.btn,
                  "gap-1 min-[1400px]:gap-1.5 min-[1400px]:px-2.5",
                )}
                onClick={() => props.onOpenBlockers?.(blockerTotal)}
              >
                <i className="inline-block size-2 rotate-45 bg-red-500" />
                <span>{g("gantt.legendBlocker")}</span>
                <span className="rounded bg-red-600 px-1 text-[10px] font-semibold text-white">
                  {blockerTotal}
                </span>
              </button>
            )}
            {props.toolbarActionsSlot}
          </div>
        )}
      </div>
      <div className="overflow-hidden rounded-lg border border-surface-border bg-surface">
        {model.isEmpty || visible.length === 0 ? (
          <p
            data-testid={model.isEmpty ? "gantt-empty" : "gantt-empty-filtered"}
            className="px-4 py-8 text-center text-sm text-muted-foreground"
          >
            {model.isEmpty ? g("gantt.empty") : w("emptyFiltered")}
          </p>
        ) : (
          <div className="flex min-w-0">
            <div className="w-[276px] shrink-0 border-r border-surface-border bg-surface xl:w-[308px]">
              <div className="flex h-12 items-end border-b border-surface-border bg-muted/30 px-3 pb-1.5 text-[11px] font-medium text-muted-foreground">
                <span className="truncate">{w("headerCol")}</span>
              </div>
              {visible.map(renderName)}
            </div>
            <div
              ref={scrollRef}
              data-testid="gantt-timeline-scroll"
              className="min-w-0 flex-1 overflow-x-auto"
            >
              <div
                data-testid="gantt-timeline-track"
                data-drawer-space={drawerW}
                style={{
                  width: "100%",
                  minWidth: 560,
                  boxSizing: "content-box",
                  paddingRight: drawerW || undefined,
                }}
              >
                <div className="relative w-full">
                  <div className="h-12 border-b border-surface-border bg-muted/30 text-[11px] text-muted-foreground">
                    <div
                      className="grid h-5 border-b border-surface-border/70"
                      style={gridSt}
                    >
                      {model.months.map((m) => (
                        <div
                          key={m.key}
                          style={{
                            gridColumn: `${m.startCol + 1} / span ${m.spanCols}`,
                          }}
                          className={S.mo}
                        >
                          {moLbl(m.key)}
                        </div>
                      ))}
                    </div>
                    <div className="grid h-7" style={gridSt}>
                      {model.weeks.map((x) => (
                        <div key={x.startIso} className={S.wk}>
                          {wkLbl(x.startIso)}
                        </div>
                      ))}
                    </div>
                  </div>
                  <div className="relative" style={{ height: accY }}>
                    <div
                      aria-hidden
                      className="pointer-events-none absolute inset-0 grid"
                      style={gridSt}
                    >
                      {model.weeks.map((x) => (
                        <div key={x.startIso} className={S.wl} />
                      ))}
                    </div>
                    {model.todayPct !== null && (
                      <div
                        aria-hidden
                        data-testid="gantt-today-line"
                        style={pct(model.todayPct)}
                        className={cn(
                          "pointer-events-none absolute inset-y-0 z-1 border-l-2 border-primary/70",
                          model.todayPct >= 99 && "-translate-x-full",
                        )}
                      />
                    )}
                    {edges.length > 0 && (
                      <svg
                        aria-hidden
                        data-testid="gantt-deps-svg"
                        viewBox={`0 0 1000 ${Math.max(1, accY)}`}
                        preserveAspectRatio="none"
                        className={S.svg}
                      >
                        {edges.map((e) => (
                          <path key={e.id} {...depAttr(e)} />
                        ))}
                      </svg>
                    )}
                    {visible.map(renderTrack)}
                    {tip && (
                      <div
                        role="tooltip"
                        data-testid="gantt-tooltip"
                        style={{
                          left: `${Math.max(2, Math.min(50, tip.leftPct))}%`,
                          top: Math.max(4, (rowYs[tip.rowIndex] ?? 20) - 34),
                        }}
                        className={S.tip}
                      >
                        {tip.text}
                      </div>
                    )}
                  </div>
                </div>
              </div>
            </div>
          </div>
        )}
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-surface-border bg-muted/20 px-3 py-2 text-[11px] text-muted-foreground">
          <div className="flex flex-wrap items-center gap-3">
            {LEGEND.map(([k, cls, st]) => (
              <span key={k} className={S.lg}>
                <span className={cls} style={st} />
                {g(k)}
              </span>
            ))}
            <button
              type="button"
              data-testid="gantt-toggle-critline"
              aria-pressed={showCritline}
              onClick={() => setShowCritline((v) => !v)}
              className={cn(
                "inline-flex items-center gap-1.5 rounded px-1.5 py-0.5 hover:bg-muted",
                showCritline && "bg-red-50 text-red-700",
              )}
            >
              <span className="w-3.5 border-t-2 border-dashed border-red-500" />
              {w("legendCritlineToggle")}
            </button>
          </div>
          <span className="whitespace-nowrap">{w("hoverHint")}</span>
        </div>
      </div>
    </div>
  )
}
