import type {
  DependencyOutput,
  GoalCommitmentOut,
  GoalDetail,
  GoalSchedule,
  ProjectLoadSummaryOut,
  ScheduleOutput,
  WorkPersonSchedule,
} from "@/client"
import {
  addDaysIso,
  currentMondayIso,
  DAY_MS,
  mondayUtcMs,
  parseIsoDateUtc,
} from "@/components/Capacity/dateUtils"
import {
  type BlockerReason,
  buildDailyGanttModel,
  type DailyGanttRow,
  fromScheduleAndDependency,
} from "./dailyGantt.ts"

export type WeeklySpan = 4 | 8 | 12
export type WeeklyProjectStatusKind = "late" | "atRisk" | "normal"
export type WeeklyBlockerReason = BlockerReason
export type WeeklyGanttMonth = {
  key: string
  startCol: number
  spanCols: number
}
export type WeeklyGanttWeek = { startIso: string; endIso: string }
export type WeeklyDependencyEdge = {
  id: string
  sourceWorkId: string
  targetWorkId: string
  projectId: string
  kind: string
  isCritical: boolean
  x1Pct: number
  y1RowIndex: number
  x2Pct: number
  y2RowIndex: number
}
export type WeeklyGanttRow = Omit<
  DailyGanttRow,
  "parentRowId" | "canManage"
> & {
  isVisible: boolean
  clippedLeft: boolean
  clippedRight: boolean
  completedBeforeWindow: boolean
  canManage: boolean
  isRedacted: boolean
  assigneeName: string | null
  assigneeInitial: string | null
  ownerName?: string | null
  memberCount?: number | null
  blockerCount?: number
  lateDays?: number
  statusKind?: WeeklyProjectStatusKind
  progressPct?: number
  targetEndIso?: string | null
  targetEndPct?: number | null
  overdueLeftPct?: number
  overdueWidthPct?: number
  defaultExpanded?: boolean
}
export type WeeklyGanttModel = {
  isEmpty: boolean
  weekSpan: WeeklySpan
  windowStartIso: string
  windowEndIso: string
  totalDays: number
  todayPct: number | null
  months: WeeklyGanttMonth[]
  weeks: WeeklyGanttWeek[]
  rows: WeeklyGanttRow[]
}
export type WeeklyVisibilityOptions = {
  expandedProjects?: Readonly<Record<string, boolean>>
  collapsedSubworks?: Readonly<Record<string, boolean>>
  focusedProjectId?: string
  onlyBlockers?: boolean
}
export type BuildWeeklyGanttInput = {
  scheduleOutput?: ScheduleOutput | null
  dependencyOutput?: DependencyOutput | null
  goalDetailsById?: ReadonlyMap<string, GoalDetail>
  projectLoads?:
    | ReadonlyMap<string, ProjectLoadSummaryOut>
    | readonly ProjectLoadSummaryOut[]
  planGoalByProjectId?: ReadonlyMap<string, string | null | undefined>
  canManageProject?: (projectId: string, detail?: GoalDetail) => boolean
  todayIso?: string
  windowStartIso?: string
  weekSpan?: WeeklySpan
  redactedPersonLabel?: string
  redactedWorkLabel?: string
}

const diffD = (a: string, b: string) => {
  const x = parseIsoDateUtc(a)
  const y = parseIsoDateUtc(b)
  return x && y ? Math.round((y.getTime() - x.getTime()) / DAY_MS) : null
}
const nSpan = (rs?: string | null, re?: string | null) => {
  const s = rs ? parseIsoDateUtc(rs) : null
  const e = re ? parseIsoDateUtc(re) : null
  if (!s && !e) return null
  if (!s) return { start: re!, end: re! }
  return !e || e < s ? { start: rs!, end: rs! } : { start: rs!, end: re! }
}
const fmtUtc = (iso: string, l: string, o: Intl.DateTimeFormatOptions) => {
  const d = parseIsoDateUtc(iso)
  return d
    ? new Intl.DateTimeFormat(l, { ...o, timeZone: "UTC" }).format(d)
    : iso
}
export const alignMondayIso = (iso?: string) => {
  const d = iso ? parseIsoDateUtc(iso) : null
  return d
    ? new Date(mondayUtcMs(d)).toISOString().slice(0, 10)
    : currentMondayIso()
}
export const shiftWindowMonday = (s: string, dw: number) =>
  addDaysIso(alignMondayIso(s), dw * 7) ?? alignMondayIso(s)
export const formatWeekColLabel = (m: string, l: string) =>
  l.startsWith("zh")
    ? `${m.slice(5)} ${fmtUtc(m, "zh-CN", { weekday: "short" })[0] ?? ""}`
    : fmtUtc(m, "en", { month: "short", day: "numeric" })
export const formatMonthHeaderLabel = (mk: string, l: string) =>
  fmtUtc(`${mk}-01`, l, { year: "numeric", month: "short" })
export function formatDateWithWeekday(iso: string, l: string) {
  if (!parseIsoDateUtc(iso)) return iso
  if (l.startsWith("zh")) {
    return `${iso.slice(5)} ${fmtUtc(iso, "zh-CN", { weekday: "short" })}`
  }
  return `${fmtUtc(iso, "en", { month: "short", day: "numeric" })} (${fmtUtc(iso, "en", { weekday: "short" })})`
}

/** Extract an unredacted assignee display name and initial; never leak IDs or redacted placeholders. */
export function extractUnredactedAssignee(opts: {
  people?: readonly Pick<WorkPersonSchedule, "person_id" | "role_in_work">[]
  commitments?: readonly Pick<
    GoalCommitmentOut,
    "employee_id" | "employee_name" | "role_in_work" | "person_redacted"
  >[]
  personNames?: Readonly<Record<string, string>>
}): { name: string | null; initial: string | null } {
  const red = new Set(
    (opts.commitments ?? [])
      .filter((c) => c.person_redacted && c.employee_id)
      .map((c) => c.employee_id!),
  )
  const names = opts.personNames
  const toOut = (n: string | null) => ({
    name: n,
    initial: n ? (Array.from(n)[0]?.toUpperCase() ?? null) : null,
  })
  let fb: string | null = null
  for (const p of opts.people ?? []) {
    const n =
      p.person_id !== "redacted" && !red.has(p.person_id)
        ? names?.[p.person_id]?.trim()
        : ""
    if (!n || n === "redacted") continue
    if (p.role_in_work === "execution") return toOut(n)
    if (!fb) fb = n
  }
  if (!fb) {
    for (const c of opts.commitments ?? []) {
      if (c.person_redacted || c.employee_id === "redacted") continue
      const n = (
        c.employee_name || (c.employee_id ? names?.[c.employee_id] : null)
      )?.trim()
      if (!n || n === "redacted") continue
      if (c.role_in_work === "execution") return toOut(n)
      if (!fb) fb = n
    }
  }
  return toOut(fb)
}

function barGeom(
  start: string,
  end: string,
  win: string,
  days: number,
  status?: string,
) {
  const sp = nSpan(start, end)
  const s = sp ? (diffD(win, sp.start) ?? 0) : 0
  const e = sp ? (diffD(win, sp.end) ?? 0) : 0
  const vs = Math.max(0, s)
  const ve = Math.min(days, e + 1)
  const vis = Boolean(sp && days > 0 && ve > vs)
  const off = s >= days ? 100 : 0
  return {
    startIso: sp?.start ?? start,
    endIso: sp?.end ?? start,
    durationDays: sp ? Math.max(1, e - s + 1) : 1,
    leftPct: vis ? (vs / days) * 100 : off,
    widthPct: vis ? ((ve - vs) / days) * 100 : 0,
    endEdgePct: vis ? (ve / days) * 100 : off,
    isVisible: vis,
    clippedLeft: Boolean(sp && s < 0),
    clippedRight: Boolean(sp && e + 1 > days),
    completedBeforeWindow: Boolean(sp && e < 0 && status === "done"),
  }
}

export function buildWeeklyGanttModel(
  input: BuildWeeklyGanttInput,
): WeeklyGanttModel {
  const span = input.weekSpan ?? 8
  const wS = alignMondayIso(input.windowStartIso ?? input.todayIso)
  const days = span * 7
  const weeks: WeeklyGanttWeek[] = []
  const months: WeeklyGanttMonth[] = []
  for (let c = 0; c < span; c += 1) {
    const startIso = addDaysIso(wS, c * 7)!
    weeks.push({ startIso, endIso: addDaysIso(startIso, 6)! })
    const k = startIso.slice(0, 7)
    const last = months[months.length - 1]
    if (last?.key === k) last.spanCols += 1
    else months.push({ key: k, startCol: c, spanCols: 1 })
  }
  const tI = input.todayIso ? diffD(wS, input.todayIso) : null
  const todayPct =
    tI !== null && tI >= 0 && tI < days ? ((tI + 0.5) / days) * 100 : null
  const hdr = {
    weekSpan: span,
    windowStartIso: wS,
    windowEndIso: addDaysIso(wS, days - 1)!,
    totalDays: days,
    todayPct,
    months,
    weeks,
  }

  const canM =
    input.canManageProject ??
    ((_id: string, d?: GoalDetail) => Boolean(d?.can_manage))
  const { projects: baseP, dependency } = fromScheduleAndDependency({
    goalDetailsById: input.goalDetailsById,
    scheduleOutput: input.scheduleOutput,
    dependencyOutput: input.dependencyOutput,
    planGoalByProjectId: input.planGoalByProjectId,
    canManageProject: canM,
  })
  const seenP = new Set(baseP.map((p) => p.id))
  const projects = [...baseP]
  for (const det of input.goalDetailsById?.values() ?? []) {
    if (!seenP.has(det.id))
      projects.push(
        ...fromScheduleAndDependency({
          goalDetail: det,
          planGoalByProjectId: input.planGoalByProjectId,
          canManageProject: canM,
        }).projects,
      )
  }
  const pN: Record<string, string> = {
    ...input.scheduleOutput?.person_names,
    ...dependency?.personNames,
  }
  const daily = buildDailyGanttModel({
    projects,
    dependency: dependency ? { ...dependency, personNames: pN } : undefined,
    todayIso: input.todayIso,
    redactedPersonLabel: input.redactedPersonLabel,
  })
  if (daily.isEmpty) return { isEmpty: true, ...hdr, rows: [] }

  const sgM = new Map<string, GoalSchedule>(
    (input.scheduleOutput?.goals ?? []).map((g) => [g.goal_id, g]),
  )
  const pl = input.projectLoads
  const lM =
    pl && "get" in pl ? pl : new Map((pl ?? []).map((l) => [l.project_id, l]))
  const rl = input.redactedWorkLabel || "redacted"
  const byProj = new Map<string, typeof daily.rows>()
  for (const r of daily.rows)
    byProj.set(r.projectId, [...(byProj.get(r.projectId) ?? []), r])

  const rows: WeeklyGanttRow[] = []
  for (const p of projects) {
    const pRows = byProj.get(p.id) ?? []
    const projBase = pRows.find((r) => r.kind === "project")
    if (!projBase) continue
    const sg = sgM.get(p.id)
    const det = input.goalDetailsById?.get(p.id)
    const load = lM.get(p.id)
    const swM = new Map((sg?.works ?? []).map((w) => [w.work_id, w]))
    const cM = new Map<string, GoalCommitmentOut[]>()
    for (const c of det?.commitments ?? [])
      cM.set(c.work_id, [...(cM.get(c.work_id) ?? []), c])
    const ids = new Set<string>()
    let act = 0
    let done = 0
    for (const w of p.works) {
      if (w.status !== "cancelled") {
        act += 1
        if (w.status === "done") done += 1
      }
      for (const wp of swM.get(w.id)?.people ?? [])
        if (wp.person_id && wp.person_id !== "redacted") ids.add(wp.person_id)
      for (const c of cM.get(w.id) ?? [])
        if (!c.person_redacted && c.employee_id && c.employee_id !== "redacted")
          ids.add(c.employee_id)
    }

    const workRows: WeeklyGanttRow[] = pRows
      .filter((r) => r.kind !== "project")
      .map(({ parentRowId: _, ...r }) => {
        const wid = r.workId!
        const asg = extractUnredactedAssignee({
          people: swM.get(wid)?.people,
          commitments: cM.get(wid),
          personNames: pN,
        })
        const reasons = r.blockerReasons.map((b) =>
          b.kind === "dependency" && b.sourceTitle === "redacted"
            ? { ...b, sourceTitle: rl }
            : b,
        )
        return {
          ...r,
          ...barGeom(r.startIso, r.endIso, wS, days, r.status),
          canManage: Boolean(r.canManage),
          blockerReasons: reasons,
          isRedacted: wid === "redacted" || wid.startsWith("redacted:"),
          assigneeName: asg.name,
          assigneeInitial: asg.initial,
        }
      })

    const te = nSpan(p.target_start, p.target_end)?.end ?? null
    const effR = sg?.projected_delivery_date ?? p.milestone_end ?? p.target_end
    const ee = parseIsoDateUtc(effR) ? effR : null
    const late = te && ee && ee > te ? Math.max(0, diffD(te, ee) ?? 0) : 0
    const pG = barGeom(
      projBase.startIso,
      late > 0 && te ? te : (ee ?? p.target_end),
      wS,
      days,
    )
    const ov =
      late > 0 && te && ee ? barGeom(addDaysIso(te, 1)!, ee, wS, days) : null
    const teI = late > 0 && te ? diffD(wS, te) : null
    const tePct =
      teI !== null && teI >= 0 && teI < days ? ((teI + 1) / days) * 100 : null
    const ow = (load?.owner_name ?? det?.owner_name)?.trim()
    const bCnt = workRows.filter((r) => r.isBlocker).length
    const { parentRowId: _, ...pRest } = projBase
    rows.push(
      {
        ...pRest,
        ...pG,
        canManage: Boolean(p.can_manage),
        isBlocker: bCnt > 0,
        isRedacted: false,
        assigneeName: null,
        assigneeInitial: null,
        ownerName: ow && ow !== "redacted" ? ow : null,
        memberCount: load?.visible_member_count ?? (ids.size || null),
        blockerCount: bCnt,
        lateDays: late,
        progressPct: act ? Math.round((done / act) * 100) : 0,
        statusKind: late > 0 ? "late" : bCnt > 0 ? "atRisk" : "normal",
        targetEndIso: te,
        targetEndPct: tePct,
        overdueLeftPct: ov?.leftPct ?? 0,
        overdueWidthPct: ov?.widthPct ?? 0,
        defaultExpanded: late > 0,
      },
      ...workRows,
    )
  }
  return { isEmpty: false, ...hdr, rows }
}

export function isWeeklyProjectExpanded(
  pr: Pick<WeeklyGanttRow, "projectId" | "defaultExpanded" | "blockerCount">,
  opts: WeeklyVisibilityOptions = {},
): boolean {
  if (opts.expandedProjects && pr.projectId in opts.expandedProjects)
    return Boolean(opts.expandedProjects[pr.projectId])
  return Boolean(
    pr.defaultExpanded ||
      opts.focusedProjectId === pr.projectId ||
      (opts.onlyBlockers && (pr.blockerCount ?? 0) > 0),
  )
}

export function getVisibleWeeklyRows(
  rows: readonly WeeklyGanttRow[],
  opts: WeeklyVisibilityOptions = {},
): WeeklyGanttRow[] {
  const sub = opts.collapsedSubworks ?? {}
  const pMap = new Map(
    rows.filter((r) => r.kind === "project").map((r) => [r.projectId, r]),
  )
  return rows.filter((r) => {
    const pr = pMap.get(r.projectId)
    if (opts.onlyBlockers && (!pr || (pr.blockerCount ?? 0) === 0)) return false
    if (r.kind === "project") return true
    return (
      Boolean(pr && isWeeklyProjectExpanded(pr, opts)) &&
      !r.ancestorIds.some((a) => !a.startsWith("proj:") && sub[a])
    )
  })
}

export function buildWeeklyDependencyLines(
  visibleRows: readonly WeeklyGanttRow[],
  workDeps: DependencyOutput["work_dependencies"] = [],
): WeeklyDependencyEdge[] {
  const byW = new Map<string, { r: WeeklyGanttRow; i: number }>()
  for (const [i, r] of visibleRows.entries()) {
    if (r.kind !== "project" && r.workId) byW.set(r.workId, { r, i })
  }
  const seen = new Set<string>()
  const edges: WeeklyDependencyEdge[] = []
  for (const d of workDeps) {
    const s = d.source_id
    const t = d.target_id
    if (!s || !t || s === "redacted" || t === "redacted" || s === t) continue
    const [src, tgt] = [byW.get(s), byW.get(t)]
    const [sr, tr] = [src?.r, tgt?.r]
    if (!sr?.isVisible || !tr?.isVisible || sr.projectId !== tr.projectId)
      continue
    const id = `${s}->${t}:${d.kind ?? ""}`
    if (seen.has(id)) continue
    seen.add(id)
    edges.push({
      id,
      sourceWorkId: s,
      targetWorkId: t,
      projectId: sr.projectId,
      kind: d.kind ?? "finish_to_start",
      isCritical: sr.isCritical || tr.isCritical,
      x1Pct: sr.endEdgePct,
      y1RowIndex: src!.i,
      x2Pct: tr.leftPct,
      y2RowIndex: tgt!.i,
    })
  }
  return edges
}

export function buildDependencyElbowPath(
  e: WeeklyDependencyEdge,
  ys: readonly number[],
) {
  const [x1, x2] = [e.x1Pct * 10, e.x2Pct * 10]
  const [y1, y2] = [ys[e.y1RowIndex] ?? 0, ys[e.y2RowIndex] ?? 0]
  if (x2 >= x1 + 8) {
    const mx = x1 + Math.min(18, (x2 - x1) / 2)
    return `M ${x1} ${y1} L ${mx} ${y1} L ${mx} ${y2} L ${x2} ${y2}`
  }
  const [ox, ix, my] = [
    Math.min(1000, x1 + 10),
    Math.max(0, x2 - 10),
    (y1 + y2) / 2,
  ]
  return `M ${x1} ${y1} L ${ox} ${y1} L ${ox} ${my} L ${ix} ${my} L ${ix} ${y2} L ${x2} ${y2}`
}

export function computeDrawerScrollLeft(opts: {
  containerWidth: number
  drawerWidth: number
  barLeft: number
  barRight: number
  currentScrollLeft?: number
  scrollWidth?: number
  padding?: number
}): number {
  const cur = opts.currentScrollLeft ?? 0
  const visW = Math.max(0, opts.containerWidth - Math.max(0, opts.drawerWidth))
  if (opts.containerWidth <= 0 || opts.drawerWidth <= 0 || visW <= 0)
    return Math.max(0, cur)
  const bw = Math.max(0, opts.barRight - opts.barLeft)
  const maxPad = Math.max(0, Math.floor((visW - bw) / 2))
  const pad = Math.min(Math.max(0, opts.padding ?? 16), maxPad)
  let tgt = cur
  if (bw >= visW) tgt = Math.max(0, opts.barLeft)
  else if (opts.barRight > cur + visW) tgt = opts.barRight - visW + pad
  else if (opts.barLeft < cur) tgt = Math.max(0, opts.barLeft - pad)
  const maxS = opts.scrollWidth
  const cap = maxS !== undefined ? Math.max(0, maxS - opts.containerWidth) : tgt
  return Math.max(0, Math.min(tgt, cap))
}

export function formatWeeklyWorkTooltip(opts: {
  title: string
  startIso: string
  endIso: string
  durationDays: number
  locale: string
  assigneeName: string | null
  statusLabel?: string
  blockerSummary?: string
  formatDateRange: (s: string, e: string, d: number) => string
  formatAssignee: (n: string) => string
}): string {
  const s = formatDateWithWeekday(opts.startIso, opts.locale)
  const e = formatDateWithWeekday(opts.endIso, opts.locale)
  const parts = [opts.title, opts.formatDateRange(s, e, opts.durationDays)]
  if (opts.assigneeName) parts.push(opts.formatAssignee(opts.assigneeName))
  if (opts.statusLabel) parts.push(opts.statusLabel)
  if (opts.blockerSummary) parts.push(opts.blockerSummary)
  return parts.join(" · ")
}
