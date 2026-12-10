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

export type WeeklySpan = 4 | 8 | 12
export type WeeklyProjectStatusKind = "late" | "atRisk" | "normal"
export type WeeklyBlockerReason =
  | { kind: "overdue"; targetEnd: string }
  | { kind: "dependency"; sourceTitle: string }
  | { kind: "conflict"; personName: string; weekStart: string }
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
export type WeeklyGanttRow = ReturnType<typeof rangeGeom> & {
  id: string
  workId?: string
  projectId: string
  ancestorIds: string[]
  level: number
  kind: "project" | "work" | "subwork"
  title: string
  startIso: string
  endIso: string
  durationDays: number
  completedBeforeWindow: boolean
  status?: string
  planGoalId?: string | null
  canManage: boolean
  hasChildren: boolean
  isCritical: boolean
  isBlocker: boolean
  blockerReasons: WeeklyBlockerReason[]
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
  autoExpandProjectIds?: readonly string[]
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
  const [x, y] = [parseIsoDateUtc(a), parseIsoDateUtc(b)]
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
  if (l.startsWith("zh"))
    return `${iso.slice(5)} ${fmtUtc(iso, "zh-CN", { weekday: "short" })}`
  const md = fmtUtc(iso, "en", { month: "short", day: "numeric" })
  return `${md} (${fmtUtc(iso, "en", { weekday: "short" })})`
}

const isRedactedToken = (v?: string | null) =>
  !v || v === "redacted" || v.startsWith("redacted:")
const safeLabel = (raw: string | null | undefined, fallback: string) => {
  const n = raw?.trim()
  return !n || isRedactedToken(n) ? fallback : n
}

/** Extract an unredacted assignee name and initial; never leak IDs or redacted placeholders. */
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
  let fb = ""
  const candidates: Array<{ raw?: string | null; role?: string | null }> = []
  for (const p of opts.people ?? [])
    if (!isRedactedToken(p.person_id) && !red.has(p.person_id))
      candidates.push({ raw: names?.[p.person_id], role: p.role_in_work })
  for (const c of opts.commitments ?? [])
    if (
      !c.person_redacted &&
      !(c.employee_id && isRedactedToken(c.employee_id))
    )
      candidates.push({
        raw: c.employee_name || (c.employee_id ? names?.[c.employee_id] : null),
        role: c.role_in_work,
      })
  for (const item of candidates) {
    const n = safeLabel(item.raw, "")
    if (!n) continue
    if (item.role === "execution")
      return { name: n, initial: Array.from(n)[0]?.toUpperCase() ?? null }
    if (!fb) fb = n
  }
  return fb
    ? { name: fb, initial: Array.from(fb)[0]?.toUpperCase() ?? null }
    : { name: null, initial: null }
}

const ZERO_G = {
  leftPct: 0,
  widthPct: 0,
  endEdgePct: 0,
  isVisible: false,
  clippedLeft: false,
  clippedRight: false,
}
function rangeGeom(start: string, end: string, win: string, days: number) {
  const [sD, eD] = [parseIsoDateUtc(start), parseIsoDateUtc(end)]
  if (!sD || !eD || eD < sD || days <= 0) return ZERO_G
  const [s, e] = [diffD(win, start) ?? 0, diffD(win, end) ?? 0]
  const [vs, ve] = [Math.max(0, s), Math.min(days, e + 1)]
  const [vis, off] = [ve > vs, s >= days ? 100 : 0]
  return {
    leftPct: vis ? (vs / days) * 100 : off,
    widthPct: vis ? ((ve - vs) / days) * 100 : 0,
    endEdgePct: vis ? (ve / days) * 100 : off,
    isVisible: vis,
    clippedLeft: s < 0,
    clippedRight: e + 1 > days,
  }
}
function barGeom(
  start: string,
  end: string,
  win: string,
  days: number,
  status?: string,
) {
  const sp = nSpan(start, end)
  const [s, e] = sp
    ? [diffD(win, sp.start) ?? 0, diffD(win, sp.end) ?? 0]
    : [0, 0]
  const g = sp ? rangeGeom(sp.start, sp.end, win, days) : ZERO_G
  return {
    ...g,
    startIso: sp?.start ?? start,
    endIso: sp?.end ?? start,
    durationDays: sp ? Math.max(1, e - s + 1) : 1,
    completedBeforeWindow: Boolean(sp && e < 0 && status === "done"),
  }
}

type WorkItem = {
  id: string
  parent_work_id?: string | null
  title: string
  window_start?: string | null
  window_end?: string | null
  status?: string
}
function makeRow(
  o: Partial<WeeklyGanttRow> &
    Pick<
      WeeklyGanttRow,
      | "id"
      | "projectId"
      | "ancestorIds"
      | "level"
      | "kind"
      | "title"
      | "startIso"
      | "endIso"
      | "durationDays"
      | "leftPct"
      | "widthPct"
      | "endEdgePct"
      | "isVisible"
      | "clippedLeft"
      | "clippedRight"
      | "canManage"
      | "hasChildren"
    >,
): WeeklyGanttRow {
  return {
    completedBeforeWindow: false,
    isCritical: false,
    isBlocker: false,
    blockerReasons: [],
    isRedacted: false,
    assigneeName: null,
    assigneeInitial: null,
    ...o,
  }
}

export function buildWeeklyGanttModel(
  input: BuildWeeklyGanttInput,
): WeeklyGanttModel {
  const [span, wS] = [
    input.weekSpan ?? 8,
    alignMondayIso(input.windowStartIso ?? input.todayIso),
  ]
  const days = span * 7
  const weeks: WeeklyGanttWeek[] = []
  const months: WeeklyGanttMonth[] = []
  for (let c = 0; c < span; c += 1) {
    const startIso = addDaysIso(wS, c * 7)!
    weeks.push({ startIso, endIso: addDaysIso(startIso, 6)! })
    const [k, last] = [startIso.slice(0, 7), months[months.length - 1]]
    if (last?.key === k) last.spanCols += 1
    else months.push({ key: k, startCol: c, spanCols: 1 })
  }
  const tI = input.todayIso ? diffD(wS, input.todayIso) : null
  const hdr = {
    weekSpan: span,
    windowStartIso: wS,
    windowEndIso: addDaysIso(wS, days - 1)!,
    totalDays: days,
    todayPct:
      tI !== null && tI >= 0 && tI < days ? ((tI + 0.5) / days) * 100 : null,
    months,
    weeks,
  }
  const dep =
    input.dependencyOutput && !Array.isArray(input.dependencyOutput)
      ? input.dependencyOutput
      : undefined
  const canM =
    input.canManageProject ??
    ((_id: string, d?: GoalDetail) => Boolean(d?.can_manage))
  const detById = input.goalDetailsById
  const pN = { ...input.scheduleOutput?.person_names, ...dep?.person_names }
  const wTitles: Record<string, string> = {
    ...input.scheduleOutput?.work_titles,
    ...dep?.work_titles,
  }
  for (const g of detById?.values() ?? [])
    for (const w of g.works ?? []) wTitles[w.id] ??= w.title

  const entries: Array<[GoalDetail | undefined, GoalSchedule | undefined]> = (
    input.scheduleOutput?.goals ?? []
  ).map((sg) => [detById?.get(sg.goal_id), sg])
  const seenP = new Set(entries.map(([det, sg]) => sg?.goal_id ?? det!.id))
  for (const det of detById?.values() ?? [])
    if (!seenP.has(det.id)) entries.push([det, undefined])
  const hasDates = entries.some(([det, sg]) =>
    Boolean(
      nSpan(
        sg?.milestone_start ?? det?.target_start ?? sg?.target_start,
        sg?.milestone_end ?? det?.target_end ?? sg?.target_end,
      ) ||
        nSpan(
          det?.target_start ?? sg?.target_start,
          det?.target_end ?? sg?.target_end,
        ) ||
        (det?.works ?? []).some((w) => nSpan(w.window_start, w.window_end)) ||
        (sg?.works ?? []).some((w) =>
          nSpan(w.milestone_start, w.milestone_end),
        ),
    ),
  )
  if (!entries.length || !hasDates) return { isEmpty: true, ...hdr, rows: [] }

  const perCrit = Object.values(dep?.project_critical_paths ?? {}).flatMap(
    (v) => (Array.isArray(v) ? v : []),
  )
  const critIds = new Set(
    perCrit.length > 0
      ? perCrit
      : Array.isArray(dep?.logic_critical_path)
        ? dep.logic_critical_path
        : [],
  )
  const [deps, conflicts] = [
    Array.isArray(dep?.work_dependencies) ? dep.work_dependencies : [],
    Array.isArray(dep?.resource_conflicts) ? dep.resource_conflicts : [],
  ]
  const pl = input.projectLoads
  const lM =
    pl && "get" in pl ? pl : new Map((pl ?? []).map((l) => [l.project_id, l]))
  const [rl, rp] = [
    input.redactedWorkLabel || "redacted",
    input.redactedPersonLabel || "",
  ]
  const rows: WeeklyGanttRow[] = []

  for (const [det, sg] of entries) {
    const pid = sg?.goal_id ?? det!.id
    const swM = new Map((sg?.works ?? []).map((w) => [w.work_id, w]))
    const works: WorkItem[] = det
      ? (det.works ?? []).map((w) => ({
          id: w.id,
          parent_work_id: w.parent_work_id ?? null,
          title: w.title,
          window_start: swM.get(w.id)?.milestone_start ?? w.window_start,
          window_end: swM.get(w.id)?.milestone_end ?? w.window_end,
          status: w.status,
        }))
      : (sg?.works ?? []).map((w) => ({
          id: w.work_id,
          title: wTitles[w.work_id] ?? w.work_id,
          window_start: w.milestone_start,
          window_end: w.milestone_end,
        }))
    const load = lM.get(pid)
    const cM = new Map<string, GoalCommitmentOut[]>()
    for (const c of det?.commitments ?? [])
      cM.set(c.work_id, [...(cM.get(c.work_id) ?? []), c])
    const ids = new Set<string>()
    let [act, done] = [0, 0]
    for (const w of works) {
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

    const tStart = det?.target_start ?? sg?.target_start
    const tEnd = det?.target_end ?? sg?.target_end
    const te = nSpan(tStart, tEnd)?.end ?? null
    const ee =
      [sg?.projected_delivery_date, sg?.milestone_end, tEnd].find(
        (d) => d && parseIsoDateUtc(d),
      ) ?? null
    const pAct = nSpan(sg?.milestone_start ?? tStart, ee ?? tEnd) ?? {
      start: wS,
      end: wS,
    }
    const pActG = barGeom(pAct.start, pAct.end, wS, days)
    const normG =
      !te || pAct.start <= te
        ? rangeGeom(pAct.start, te && te < pAct.end ? te : pAct.end, wS, days)
        : ZERO_G
    const nextIso = te ? addDaysIso(te, 1)! : null
    let ovStart: string | null = null
    if (nextIso && pAct.end >= nextIso) {
      ovStart = nextIso
      if (pAct.start > nextIso) ovStart = pAct.start
    }
    const ovG = ovStart ? rangeGeom(ovStart, pAct.end, wS, days) : ZERO_G
    const teI = te ? diffD(wS, te) : null
    const tePct =
      teI !== null && teI >= 0 && teI < days ? ((teI + 1) / days) * 100 : null
    const late = te && ee && ee > te ? Math.max(0, diffD(te, ee) ?? 0) : 0
    const canManage = canM(pid, det)

    const byW = new Map(works.map((w) => [w.id, w]))
    const chMap = new Map<string, WorkItem[]>()
    const topW: WorkItem[] = []
    for (const w of works) {
      if (
        w.parent_work_id &&
        w.parent_work_id !== w.id &&
        byW.has(w.parent_work_id)
      )
        chMap.set(w.parent_work_id, [...(chMap.get(w.parent_work_id) ?? []), w])
      else topW.push(w)
    }
    const [workRows, seenW]: [WeeklyGanttRow[], Set<string>] = [[], new Set()]
    const pushWork = (w: WorkItem, lvl: number, parents: string[]) => {
      if (seenW.has(w.id)) return
      seenW.add(w.id)
      const g = barGeom(
        w.window_start ?? pActG.startIso,
        w.window_end ?? w.window_start ?? pActG.startIso,
        wS,
        days,
        w.status,
      )
      const [ch, crit] = [chMap.get(w.id) ?? [], critIds.has(w.id)]
      const reasons: WeeklyBlockerReason[] = []
      if (crit && w.status !== "done" && w.status !== "cancelled") {
        if (te && g.endIso > te)
          reasons.push({ kind: "overdue", targetEnd: te })
        for (const d of deps) {
          if (d.target_id !== w.id) continue
          const src = byW.get(d.source_id)
          const ok =
            d.kind === "start_to_start"
              ? src?.status === "in_progress" || src?.status === "done"
              : src?.status === "done"
          if (!ok) {
            reasons.push({
              kind: "dependency",
              sourceTitle: safeLabel(
                isRedactedToken(d.source_id)
                  ? null
                  : (src?.title ?? wTitles[d.source_id]),
                rl,
              ),
            })
          }
        }
        for (const rc of conflicts)
          if (
            (rc.work_a === w.id || rc.work_b === w.id) &&
            rc.overloaded !== false
          )
            reasons.push({
              kind: "conflict",
              personName: safeLabel(
                isRedactedToken(rc.person_id) ? null : pN[rc.person_id!],
                rp,
              ),
              weekStart: rc.week_start ?? "",
            })
      }
      const asg = extractUnredactedAssignee({
        people: swM.get(w.id)?.people,
        commitments: cM.get(w.id),
        personNames: pN,
      })
      const rowId = `work:${w.id}`
      workRows.push(
        makeRow({
          ...g,
          id: rowId,
          workId: w.id,
          projectId: pid,
          ancestorIds: parents,
          level: lvl,
          kind: lvl === 1 ? "work" : "subwork",
          title: w.title,
          status: w.status,
          canManage,
          hasChildren: ch.length > 0,
          isCritical: crit,
          isBlocker: crit && reasons.length > 0,
          blockerReasons: reasons,
          isRedacted: isRedactedToken(w.id),
          assigneeName: asg.name,
          assigneeInitial: asg.initial,
        }),
      )
      for (const c of ch) pushWork(c, lvl + 1, [...parents, rowId])
    }
    for (const w of topW) pushWork(w, 1, [`proj:${pid}`])

    const ow = (load?.owner_name ?? det?.owner_name)?.trim()
    const bCnt = workRows.filter((r) => r.isBlocker).length
    const isVis = normG.isVisible || ovG.isVisible
    const visLeft = isVis
      ? !normG.isVisible && ovG.isVisible
        ? ovG.leftPct
        : normG.leftPct
      : pActG.leftPct
    const visEnd = isVis
      ? Math.max(
          normG.isVisible ? normG.endEdgePct : 0,
          ovG.isVisible ? ovG.endEdgePct : 0,
        )
      : pActG.endEdgePct
    rows.push(
      makeRow({
        ...pActG,
        leftPct: visLeft,
        widthPct: normG.widthPct,
        endEdgePct: visEnd,
        isVisible: isVis,
        completedBeforeWindow: false,
        id: `proj:${pid}`,
        projectId: pid,
        ancestorIds: [],
        level: 0,
        kind: "project",
        title: det?.title ?? input.scheduleOutput?.goal_titles?.[pid] ?? pid,
        planGoalId: input.planGoalByProjectId?.get(pid) ?? null,
        canManage,
        hasChildren: topW.length > 0,
        isBlocker: bCnt > 0,
        ownerName: ow && ow !== "redacted" ? ow : null,
        memberCount: load?.visible_member_count ?? (ids.size || null),
        blockerCount: bCnt,
        lateDays: late,
        progressPct: act ? Math.round((done / act) * 100) : 0,
        statusKind: late > 0 ? "late" : bCnt > 0 ? "atRisk" : "normal",
        targetEndIso: te,
        targetEndPct: tePct,
        overdueLeftPct: ovG.leftPct,
        overdueWidthPct: ovG.widthPct,
        defaultExpanded: late > 0,
      }),
      ...workRows,
    )
  }
  return { isEmpty: false, ...hdr, rows }
}

export function isWeeklyProjectExpanded(
  pr: Pick<WeeklyGanttRow, "projectId" | "defaultExpanded" | "blockerCount">,
  opts: WeeklyVisibilityOptions = {},
): boolean {
  if (opts.focusedProjectId === pr.projectId) return true
  if (opts.expandedProjects && pr.projectId in opts.expandedProjects)
    return Boolean(opts.expandedProjects[pr.projectId])
  if (opts.autoExpandProjectIds?.includes(pr.projectId)) return true
  return Boolean(
    pr.defaultExpanded || (opts.onlyBlockers && (pr.blockerCount ?? 0) > 0),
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
  for (const [i, r] of visibleRows.entries())
    if (r.kind !== "project" && r.workId) byW.set(r.workId, { r, i })
  const [seen, edges]: [Set<string>, WeeklyDependencyEdge[]] = [new Set(), []]
  for (const d of workDeps) {
    const [s, t] = [d.source_id, d.target_id]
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
  const [x1, x2, y1, y2] = [
    e.x1Pct * 10,
    e.x2Pct * 10,
    ys[e.y1RowIndex] ?? 0,
    ys[e.y2RowIndex] ?? 0,
  ]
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
  const [cur, visW] = [
    opts.currentScrollLeft ?? 0,
    Math.max(0, opts.containerWidth - Math.max(0, opts.drawerWidth)),
  ]
  if (opts.containerWidth <= 0 || opts.drawerWidth <= 0 || visW <= 0)
    return Math.max(0, cur)
  const bw = Math.max(0, opts.barRight - opts.barLeft)
  const pad = Math.min(
    Math.max(0, opts.padding ?? 16),
    Math.max(0, Math.floor((visW - bw) / 2)),
  )
  let tgt = cur
  if (bw >= visW) tgt = Math.max(0, opts.barLeft)
  else if (opts.barRight > cur + visW) tgt = opts.barRight - visW + pad
  else if (opts.barLeft < cur) tgt = Math.max(0, opts.barLeft - pad)
  const cap =
    opts.scrollWidth !== undefined
      ? Math.max(0, opts.scrollWidth - opts.containerWidth)
      : tgt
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
  const parts = [
    opts.title,
    opts.formatDateRange(
      formatDateWithWeekday(opts.startIso, opts.locale),
      formatDateWithWeekday(opts.endIso, opts.locale),
      opts.durationDays,
    ),
  ]
  if (opts.assigneeName) parts.push(opts.formatAssignee(opts.assigneeName))
  if (opts.statusLabel) parts.push(opts.statusLabel)
  if (opts.blockerSummary) parts.push(opts.blockerSummary)
  return parts.join(" · ")
}
