import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import { test } from "node:test"
import { fileURLToPath } from "node:url"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import type {
  CarryOverPlanItem,
  RedactedDepartmentSummary,
  WeekLoad,
  WorkloadPublic,
} from "@/client"
import { validateCollabSearch } from "@/components/CommandCenter/contextRouting"
import { TooltipProvider } from "@/components/ui/tooltip"
import i18n from "@/i18n"
import zhCapacity from "@/i18n/locales/zh-CN/capacity.json"
import zhCollab from "@/i18n/locales/zh-CN/collab.json"
import { BorrowContextBanner } from "./BorrowContextBanner"
import { capacityKeys } from "./queries"
import { Adjustment } from "./TeamWorkloadAdjustment"
import { TeamWorkloadCarryOverControls } from "./TeamWorkloadCarryOver"
import { TeamWorkloadGantt } from "./TeamWorkloadGantt"
import { Timeline } from "./WorkloadTimeline"
import {
  buildDepartmentGroups,
  carryOverPreviewSignature,
  computeAdjustmentOverLimit,
  deriveCarryOverPreviewState,
  effectiveWeekCap,
  filterDepartmentGroups,
  getCarryOverEligibility,
  INVALIDATED_CARRY_OVER_SIGNATURE,
  resolveCappedRingState,
  resolveFocusWeek,
} from "./workloadMatrixHelpers"

const W5 = "2027-01-04"
const W6 = "2027-01-11"

function week(
  week_start: string,
  total: number | null,
  extra: Partial<WeekLoad> = {},
): WeekLoad {
  return {
    week_start,
    capacity_percent: 100,
    other_percent: total,
    platform_percent: 0,
    hold_percent: 0,
    holds: [],
    status: total === null ? "unconfirmed" : "confirmed",
    confirmed_at: total === null ? null : `${week_start}T00:00:00Z`,
    legacy_start: false,
    ...extra,
  }
}

function row(
  id: string,
  dept: { id: string; path: string[] } | null,
  weeks: WeekLoad[],
  extra: Partial<WorkloadPublic> = {},
): WorkloadPublic {
  return {
    employee_id: id,
    employee_name: `Name-${id}`,
    department_id: dept?.id ?? null,
    department_name: dept ? dept.path[dept.path.length - 1] : null,
    department_path: dept?.path ?? [],
    jira_task_count: 0,
    base_percent: 0,
    platform_percent: 0,
    confirmed_percent: null,
    band: "available",
    correction_pending: {},
    last_confirmed: null,
    weeks,
    unavailabilities: [],
    assignments: [],
    holds: [],
    ...extra,
  } as WorkloadPublic
}

function planItem(id: string): CarryOverPlanItem {
  return {
    employee_id: id,
    employee_name: `Name-${id}`,
    department_name: "R&D",
    baseline_week_start: W5,
    target_week_start: W6,
    other_percent: 60,
    before_state: "unconfirmed",
  } as CarryOverPlanItem
}

test("#5 500 employees / 18 departments aggregate per L1>L2>L3 path with exact header pills", () => {
  const rows: WorkloadPublic[] = []
  for (let d = 0; d < 18; d += 1) {
    const dept = {
      id: `d${d}`,
      path: ["Center", `Div-${Math.floor(d / 6)}`, `Dept-${d}`],
    }
    const size = d < 14 ? 28 : 27 // 14*28 + 4*27 = 500
    for (let i = 0; i < size; i += 1) {
      const slot = i % 4
      const total = [60, 90, 105, 80][slot]
      rows.push(
        row(
          `e${d}-${i}`,
          dept,
          [
            week(W5, 50),
            week(W6, total, slot === 3 ? { hold_percent: 10 } : {}),
          ],
          {
            last_confirmed: { percent: 50 } as WorkloadPublic["last_confirmed"],
          },
        ),
      )
    }
  }
  equal(rows.length, 500)
  const groups = buildDepartmentGroups(rows, {
    focusWeek: W6,
    planByEmployee: new Map(),
    unassignedLabel: "-",
  })
  equal(groups.length, 18)
  equal(groups[0].label, "Center › Div-0 › Dept-0")
  const g0 = groups[0]
  equal(g0.rows.length, 28)
  // 28 rows cycle 60/90/105/80 => 7 each
  equal(g0.overloadCount, 7)
  equal(g0.elasticCount, 14) // 90 & 80 (>70, <=100)... 105 is over_limit
  equal(g0.holdCount, 7)
  equal(g0.avgLoad, Math.round((60 + 90 + 105 + 80) / 4))
})

test("#2 read-only quick filters never mutate groups and keep only matching rows", () => {
  const dept = { id: "d1", path: ["A", "B"] }
  const rows = [
    row("over", dept, [week(W6, 105)]),
    row("ok", dept, [week(W6, null)]),
  ]
  const plan = new Map([["ok", planItem("ok")]])
  const groups = buildDepartmentGroups(rows, {
    focusWeek: W6,
    planByEmployee: plan,
    canManage: true,
    unassignedLabel: "-",
  })
  const before = JSON.stringify(groups)
  const overload = filterDepartmentGroups(groups, "overload", {
    focusWeek: W6,
    planByEmployee: plan,
    canManage: true,
  })
  const carry = filterDepartmentGroups(groups, "carryover", {
    focusWeek: W6,
    planByEmployee: plan,
    canManage: true,
  })
  deepEqual(
    overload.map((g) => g.rows.map((r) => r.employee_id)),
    [["over"]],
  )
  deepEqual(
    carry.map((g) => g.rows.map((r) => r.employee_id)),
    [["ok"]],
  )
  equal(JSON.stringify(groups), before)
  equal(filterDepartmentGroups(groups, "all", { planByEmployee: plan }), groups)
})

test("#4 adjustment hard lock: 100% saves, 105% is blocked", async () => {
  const w = row("e", { id: "d", path: ["A"] }, [
    week(W6, 0, { platform_percent: 30 }),
  ])
  deepEqual(computeAdjustmentOverLimit(w, W6, W6, 70), {
    overLimit: false,
    maxTotal: 100,
    overWeeks: [],
    unverifiedWeeks: [],
  })
  const blocked = computeAdjustmentOverLimit(w, W6, W6, 75)
  equal(blocked.overLimit, true)
  equal(blocked.maxTotal, 105)
  deepEqual(blocked.overWeeks, [W6])

  const prev = i18n.language
  try {
    await i18n.changeLanguage("zh-CN")
    const render = (initialPercent: number) =>
      renderToStaticMarkup(
        createElement(
          QueryClientProvider,
          { client: new QueryClient() },
          createElement(Adjustment, {
            orgId: "org",
            workload: w,
            week: W6,
            initialPercent,
            close: () => {},
          }),
        ),
      )
    const saveBtn = (html: string) =>
      html.match(/<button[^>]*type="submit"[^>]*>/)?.[0] ?? ""
    const ok = render(70)
    equal(ok.includes("adjustment-over-limit-alert"), false)
    equal(/\sdisabled=""/.test(saveBtn(ok)), false)
    const over = render(75)
    equal(over.includes("adjustment-over-limit-alert"), true)
    equal(over.includes("总周负荷 105% 超过当周可用上限，不可保存"), true)
    equal(/\sdisabled=""/.test(saveBtn(over)), true)
  } finally {
    await i18n.changeLanguage(prev)
  }
})

test("#3 department_scoped redacted row renders only aggregates, lock, and dual-sign entry", async () => {
  const prev = i18n.language
  try {
    await i18n.changeLanguage("zh-CN")
    const own = row("own", { id: "own", path: ["研发中心", "研发二部"] }, [
      week(W5, 50),
      week(W6, 60),
    ])
    const groups = buildDepartmentGroups([own], {
      focusWeek: W6,
      planByEmployee: new Map(),
      unassignedLabel: "-",
    })
    const redacted: RedactedDepartmentSummary = {
      department_id: "ext",
      department_name: "市场部",
      department_path: ["市场中心", "市场部"],
      employee_count: 12,
      load_min_percent: 40,
      load_max_percent: 65,
      available_borrow_count: 3,
      manager_approval_required: true,
    }
    const html = renderToStaticMarkup(
      createElement(
        TooltipProvider,
        null,
        createElement(TeamWorkloadGantt, {
          groups,
          redactedDepartments: [redacted],
          collapsedGroups: new Set<string>(),
          onToggleGroup: () => {},
          canEdit: () => true,
          planByEmployee: new Map(),
          selectedEmployeeIds: new Set<string>(),
          onToggleEmployee: () => {},
          appliedCarryOver: new Map(),
          focusWeek: W6,
          current: W5,
          actions: () => null,
          onSelect: () => {},
          onOpenRedactedNotice: () => {},
          onOpenCrossDeptBorrow: () => {},
        }),
      ),
    )
    const start = html.indexOf('data-testid="redacted-dept-row"')
    equal(start > 0, true)
    const redactedHtml = html.slice(start)
    equal(redactedHtml.includes("区间 40%–65%"), true)
    equal(redactedHtml.includes("可借调 3 人（双签审批）"), true)
    equal(redactedHtml.includes("发起跨部门借调"), true)
    equal(redactedHtml.includes('role="checkbox"'), false)
    equal(html.includes("研发中心 › 研发二部（1 员工）"), true)
  } finally {
    await i18n.changeLanguage(prev)
  }
})

test("#1 Floating Action Dock lists only selected rows and states the atomic-scope guarantee", async () => {
  const prev = i18n.language
  try {
    await i18n.changeLanguage("zh-CN")
    const render = (selected: CarryOverPlanItem[]) =>
      renderToStaticMarkup(
        createElement(
          QueryClientProvider,
          { client: new QueryClient() },
          createElement(TeamWorkloadCarryOverControls, {
            orgId: "org",
            selectedPlanItems: selected,
            reversibleCount: 0,
            latestBatch: null,
            isFetching: false,
            onClearSelection: () => {},
            onCommitted: () => {},
            onReverted: () => {},
            onBeforeOpen: () => {},
            onMessage: () => {},
          }),
        ),
      )
    equal(render([]).includes("carry-over-floating-dock"), false)
    const html = render([planItem("a"), planItem("b")])
    equal(html.includes("carry-over-floating-dock"), true)
    equal(html.includes("已勾选 2 人"), true)
    equal(
      html.includes(
        "原子范围保证：仅变更已选 2 行 CapacityWeek，其余行字节级不变。",
      ),
      true,
    )
    equal(html.includes("Name-a"), true)
    equal(html.includes("Name-b"), true)
    equal(html.includes("Name-c"), false)
  } finally {
    await i18n.changeLanguage(prev)
  }
})

test("only eligible target weeks enter the carry-over filter (hold, >100% total)", () => {
  const dept = { id: "d1", path: ["A"] }
  for (const [base, platform, held] of [
    [60, 20, 20],
    [75, 30, 0],
  ]) {
    const w = row("a", dept, [
      week(W5, base),
      week(W6, null, { platform_percent: platform, hold_percent: held }),
    ])
    const opts = {
      canManage: true,
      focusWeek: W6,
      unassignedLabel: "-",
      planByEmployee: new Map([
        ["a", { ...planItem("a"), other_percent: base }],
      ]),
    }
    equal(getCarryOverEligibility(w, opts).eligible, false)
    const groups = buildDepartmentGroups([w], opts)
    deepEqual(filterDepartmentGroups(groups, "carryover", opts), [])
    equal(groups[0].carryOverCount, 0)
  }
})

test("#1 carry-over eligibility reports why a row is excluded", () => {
  const dept = { id: "d1", path: ["A"] }
  const plan = new Map([["a", planItem("a")]])
  const opts = { canManage: true, planByEmployee: plan }
  const confirmedBase = {
    last_confirmed: { percent: 50 } as WorkloadPublic["last_confirmed"],
  }
  const cases: [WorkloadPublic, typeof opts, string | undefined][] = [
    [row("a", dept, [week(W6, null)]), opts, undefined],
    [
      row("a", dept, [week(W6, null)]),
      { ...opts, canManage: false },
      "NotManaged",
    ],
    [row("n", dept, [week(W6, null)]), opts, "NoBaseline"],
    [row("n", dept, [week(W6, 50)], confirmedBase), opts, "AlreadyConfirmed"],
    [row("a", dept, [week(W6, 50)]), opts, "AlreadyConfirmed"],
    [row("a", dept, [week(W5, 50)]), opts, "TargetNotLoaded"],
    [
      row("a", dept, [week(W6, null, { hold_percent: 20 })]),
      opts,
      "HoldConflict",
    ],
  ]
  for (const [r, o, reason] of cases) {
    const e = getCarryOverEligibility(r, o)
    equal(e.eligible, reason === undefined)
    equal(e.reasonKey, reason && `capacity.team.exclude${reason}`)
  }
})

test("adjustment waits for load data for the selected date", () => {
  const workload = row("a", null, [week(W5, 60)])
  const html = renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: new QueryClient() },
      createElement(Adjustment, {
        orgId: "org",
        workload,
        week: W6,
        initialPercent: 75,
        close: () => {},
      }),
    ),
  )
  const save = html.match(/<button[^>]*type="submit"[^>]*>/)?.[0] ?? ""
  equal(/\sdisabled=""/.test(save), true)
  equal(html.includes("adjustment-unverified-weeks"), true)
  const range = computeAdjustmentOverLimit(workload, W5, W6, 50)
  deepEqual(range.unverifiedWeeks, [W6])
})

test("the floating dock prevents a 201-row batch but allows 200", async () => {
  const prev = i18n.language
  try {
    await i18n.changeLanguage("zh-CN")
    const render = (count: number) => {
      const items = Array.from({ length: count }, (_, i) => planItem(String(i)))
      const html = renderToStaticMarkup(
        createElement(
          QueryClientProvider,
          { client: new QueryClient() },
          createElement(TeamWorkloadCarryOverControls, {
            orgId: "org",
            selectedPlanItems: items,
            reversibleCount: 0,
            latestBatch: null,
            isFetching: false,
            onClearSelection() {},
            onCommitted() {},
            onReverted() {},
            onBeforeOpen() {},
            onMessage() {},
          }),
        ),
      )
      return {
        dock: html.match(/<button[^>]*>批量结转预览 →<\/button>/)?.[0] ?? "",
        header:
          html.match(/<button[^>]*aria-label="沿用上次配置"[^>]*>/)?.[0] ?? "",
      }
    }
    const over = render(201)
    equal(/\sdisabled=""/.test(over.dock), true)
    equal(/\sdisabled=""/.test(over.header), true)
    const ok = render(200)
    equal(/\sdisabled=""/.test(ok.dock), false)
    equal(/\sdisabled=""/.test(ok.header), false)
    equal(/\sdisabled=""/.test(render(0).header), true)
  } finally {
    await i18n.changeLanguage(prev)
  }
})

test("W7 overload is excluded from W6 aggregation and filtering", () => {
  const w = row("a", { id: "d1", path: ["A"] }, [
    week(W6, 60),
    week("2027-01-18", 105),
  ])
  const opts = {
    focusWeek: W6,
    planByEmployee: new Map<string, CarryOverPlanItem>(),
    unassignedLabel: "-",
  }
  const groups = buildDepartmentGroups([w], opts)
  equal(groups[0].overloadCount, 0)
  deepEqual(filterDepartmentGroups(groups, "overload", opts), [])
  const moved = buildDepartmentGroups([w], { ...opts, focusWeek: "2027-01-18" })
  equal(moved[0].overloadCount, 1)
  equal(
    resolveFocusWeek(
      [w],
      [{ ...planItem("a"), target_week_start: "2099-01-04" }],
    ),
    W6,
  )
})

test("an unconfirmed week still shows its 20% hold ring", () => {
  const w = row("a", null, [
    week(W6, null, {
      load_state: "unconfirmed",
      platform_percent: 20,
      hold_percent: 20,
      holds: [
        { allocation_percent: 20, expires_at: "2027-01-11T12:00:00Z" },
      ] as WeekLoad["holds"],
    }),
  ])
  const html = renderToStaticMarkup(
    createElement(
      TooltipProvider,
      null,
      createElement(Timeline, { row: w, onSelect: () => {} }),
    ),
  )
  equal(html.includes('stroke="#0284c7"'), true)
  equal(html.includes(">20%</span>"), true)
  equal(html.includes('data-load-state="unconfirmed"'), true)
  const plain = renderToStaticMarkup(
    createElement(
      TooltipProvider,
      null,
      createElement(Timeline, {
        row: row("a", null, [week(W6, null)]),
        onSelect: () => {},
      }),
    ),
  )
  equal(plain.includes('stroke="#0284c7"'), false)
  equal(plain.includes(">—</span>"), true)
})

test("borrow context keeps only the department id and renders aggregates", async () => {
  deepEqual(validateCollabSearch({ tab: "workload", borrowFrom: "dept-9" }), {
    tab: "workload",
    borrowFrom: "dept-9",
  })
  deepEqual(validateCollabSearch({ borrowFrom: "" }), {})
  const prev = i18n.language
  try {
    await i18n.changeLanguage("zh-CN")
    const client = new QueryClient()
    client.setQueryData(capacityKeys.workloadTeam("org"), {
      data: [row("own", { id: "own", path: ["研发中心"] }, [week(W6, 50)])],
      redacted_department_summaries: [
        {
          department_id: "ext",
          department_name: "市场部",
          department_path: ["市场中心", "市场部"],
          employee_count: 12,
          load_min_percent: 40,
          load_max_percent: 65,
          available_borrow_count: 3,
          manager_approval_required: true,
        },
      ],
    })
    const render = (departmentId: string) =>
      renderToStaticMarkup(
        createElement(
          QueryClientProvider,
          { client },
          createElement(BorrowContextBanner, {
            orgId: "org",
            departmentId,
            onClear: () => {},
          }),
        ),
      )
    const hit = render("ext")
    equal(hit.includes("市场中心 › 市场部"), true)
    equal(hit.includes("区间 40%–65%"), true)
    equal(hit.includes("可借调 3 人（双签审批）"), true)
    equal(hit.includes("manager_of_person"), true)
    const miss = render("unknown-dept")
    equal(miss.includes("市场部") || miss.includes("区间"), false)
  } finally {
    await i18n.changeLanguage(prev)
  }
})

test("an open carry-over preview is voided when selection or target-week load changes", () => {
  const item = { ...planItem("a"), other_percent: 75 }
  const opened = (
    platform: number,
  ): Parameters<typeof deriveCarryOverPreviewState>[0] => ({
    previewItems: [item],
    previewSignature: carryOverPreviewSignature(
      [item],
      new Map([["a", platform]]),
    ),
    selectedPlanItems: [item],
    platformByEmployee: new Map([["a", platform]]),
    isFetching: false,
    confirmChecked: true,
  })
  const cases: [
    string,
    Parameters<typeof deriveCarryOverPreviewState>[0],
    boolean,
  ][] = [
    ["unchanged", opened(20), false],
    [
      "platform 20 -> 30 (105%) and selection cleared",
      {
        ...opened(20),
        selectedPlanItems: [],
        platformByEmployee: new Map([["a", 30]]),
      },
      true,
    ],
    [
      "platform 20 -> 25 (still 100%) changes the delta",
      { ...opened(20), platformByEmployee: new Map([["a", 25]]) },
      true,
    ],
    [
      "latched: 20 -> 25 -> 20 stays voided",
      { ...opened(20), previewSignature: INVALIDATED_CARRY_OVER_SIGNATURE },
      true,
    ],
    ["refetch in flight", { ...opened(20), isFetching: true }, true],
    [
      "reviewer probe: opened at 95%, now 105% with empty selection",
      {
        ...opened(20),
        previewSignature: null,
        selectedPlanItems: [],
        platformByEmployee: new Map([["a", 30]]),
      },
      true,
    ],
  ]
  for (const [name, input, voided] of cases) {
    const r = deriveCarryOverPreviewState(input)
    equal(r.effectiveConfirmed, !voided, name)
    equal(r.isPreviewStale || input.isFetching, voided, name)
  }
})

// Module mocks leak across files in bun, so these two regressions run in child processes.
const MOCKS = `
import { deepEqual, equal } from "node:assert/strict"
import { mock } from "bun:test"
import * as R from "react"
import * as Q from "@tanstack/react-query"
import * as I18n from "react-i18next"
mock.module("react-i18next", () => ({ ...I18n, useTranslation: () => ({ t: (k) => k }) }))
const find = (node, pred) => R.Children.toArray(node).flatMap((n) =>
  !R.isValidElement(n) ? [] : [...(pred(n) ? [n] : []), ...find(n.props.children, pred)])
`
const PROBE_A = `${MOCKS}
mock.module("react", () => ({ ...R, useCallback: (fn) => fn, useRef: (current) => ({ current }),
  useMemo: (fn) => fn(), useState: (v) => [typeof v === "function" ? v() : v, () => {}] }))
mock.module("@tanstack/react-query", () => ({ ...Q, useQueryClient: () => ({}), useIsMutating: () => 0,
  useMutation: () => ({}), useQuery: ({ queryKey }) => ({ isFetching: queryKey[2] === "team" }) }))
mock.module("@/hooks/useOrg", () => ({
  useOrg: () => ({ employeeId: "manager", managedDepartmentIds: ["dept"], roles: [] }) }))
const { TeamWorkload } = await import("./src/components/Capacity/TeamWorkload")
const controls = find(TeamWorkload({ orgId: "org" }), (n) => Array.isArray(n.props.selectedPlanItems))
equal(controls.length, 1)
equal(controls[0].props.isFetching, true)
`
const PROBE_B = `${MOCKS}
const item = { employee_id: "a", employee_name: "A", other_percent: 75, baseline_week_start: "2027-01-04",
  target_week_start: "2027-01-11", before_state: "unconfirmed" }
const state = [[item], true, false, null]
let cursor = 0
mock.module("react", () => ({ ...R, useState: () => { const i = cursor++; return [state[i], (v) => { state[i] = v }] } }))
mock.module("@tanstack/react-query", () => ({ ...Q, useQueryClient: () => ({}),
  useMutation: () => ({ isPending: false, reset() {} }) }))
const { TeamWorkloadCarryOverControls: Controls } = await import("./src/components/Capacity/TeamWorkloadCarryOver")
const { carryOverPreviewSignature } = await import("./src/components/Capacity/workloadMatrixHelpers")
state.push(carryOverPreviewSignature([item], new Map([["a", 20]])))
const render = (pct) => (cursor = 0, Controls({ orgId: "org", selectedPlanItems: [item],
  platformByEmployee: new Map([["a", pct]]), reversibleCount: 0, latestBatch: null, isFetching: false,
  onClearSelection() {}, onCommitted() {}, onReverted() {}, onBeforeOpen() {}, onMessage() {} }))
const confirmOn = (tree) => find(tree, (n) => n.props.children === "capacity.team.confirmCarryOverCount").some((n) => !n.props.disabled)
const seq = [confirmOn(render(20)), confirmOn(render(25))]
let tree = render(20)
seq.push(confirmOn(tree))
find(tree, (n) => n.props.children === "capacity.team.carryOverRepreview")[0].props.onClick()
tree = render(20)
seq.push(confirmOn(tree))
find(tree, (n) => n.props.id === "carry-over-confirm-checkbox")[0].props.onCheckedChange(true)
seq.push(confirmOn(render(20)))
deepEqual(seq, [true, false, false, false, true])
`
const PROBE_C = `${MOCKS}
const W5 = "2027-01-04", W6 = "2027-01-11"
const wk = (week_start) => ({ week_start, capacity_percent: 100, other_percent: null, platform_percent: 0, hold_percent: 0, holds: [], status: "unconfirmed" })
const employee = { employee_id: "a", employee_name: "A", department_id: "d", department_name: "D", department_path: ["D"], weeks: [wk(W5), wk(W6)] }
const summary = (min, count) => ({ department_id: "x", load_min_percent: min, load_max_percent: 65, available_borrow_count: count })
const response = (week) => ({ data: [employee], redacted_department_summaries: [week === W6 ? summary(40, 2) : summary(10, 5)] })
let bannerQuery, sent
mock.module("react", () => ({ ...R, useCallback: (fn) => fn, useMemo: (fn) => fn(), useRef: (current) => ({ current }),
  useState: (v) => [typeof v === "function" ? v() : v, () => {}] }))
mock.module("@tanstack/react-query", () => ({ ...Q, useQueryClient: () => ({}), useIsMutating: () => 0, useMutation: () => ({}),
  useQuery: (o) => o.queryKey[2] === "team" ? (bannerQuery = o, { data: response(o.queryKey[3]) })
    : o.queryKey[2] === "carry-over-preview" ? { data: { items: [{ employee_id: "a", target_week_start: W6, baseline_week_start: W5, other_percent: 60 }] } } : {} }))
mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ employeeId: "m", managedDepartmentIds: ["d"], roles: [] }) }))
const client = await import("./src/client/index.ts")
mock.module("@/client", () => ({ ...client, CapacityService: { listWorkloads: async ({ query }) => (sent = query.from_week, { data: response(sent) }) } }))
const { TeamWorkload } = await import("./src/components/Capacity/TeamWorkload")
const { BorrowContextBanner } = await import("./src/components/Capacity/BorrowContextBanner")
const gantt = find(TeamWorkload({ orgId: "org" }), (n) => n.type.name === "TeamWorkloadGantt")[0].props
equal(gantt.focusWeek, W6)
BorrowContextBanner({ orgId: "org", departmentId: "x", weekStart: gantt.focusWeek, onClear() {} })
deepEqual([(await bannerQuery.queryFn()).redacted_department_summaries[0], sent, gantt.redactedDepartments[0]], [summary(40, 2), W6, summary(40, 2)])
`
const frontendDir = fileURLToPath(new URL("../../../", import.meta.url))
for (const [name, script] of [
  ["waits for both carry-over queries", PROBE_A],
  [
    "keeps voided confirmation disabled until re-preview and confirmation",
    PROBE_B,
  ],
  [
    "NERE-2751 CB6 locked rows and the borrow banner request the same focus week",
    PROBE_C,
  ],
] as const) {
  test(name, () => {
    const result = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(result.status, 0, result.stderr || result.stdout)
  })
}

test("NERE-2751 CB1 leave cap lowers the effective ceiling for eligibility, adjustment and preview", () => {
  const dept = { id: "d1", path: ["A"] }
  // [capacity, other, platform, eligible, adjustment over limit]
  for (const [cap, other, platform, ok] of [
    [80, 60, 30, false], // leave week: 90% > cap 80%
    [80, 50, 30, true], // exactly the cap
    [100, 70, 30, true], // 100% stays elastic, not blocked
    [100, 71, 30, false], // 101% blocked
  ] as const) {
    const w = row("a", dept, [
      week(W5, other),
      week(W6, null, { capacity_percent: cap, platform_percent: platform }),
    ])
    const item = { ...planItem("a"), other_percent: other }
    const opts = { canManage: true, planByEmployee: new Map([["a", item]]) }
    const elig = getCarryOverEligibility(w, opts)
    equal(elig.eligible, ok, `eligibility cap=${cap} total=${other + platform}`)
    if (!ok) equal(elig.reasonKey, "capacity.team.excludeOverLimit")
    equal(
      computeAdjustmentOverLimit(w, W6, W6, other).overLimit,
      !ok,
      `adjustment cap=${cap} total=${other + platform}`,
    )
    const preview = (capByEmployee?: Map<string, number>) =>
      deriveCarryOverPreviewState({
        previewItems: [item],
        previewSignature: null,
        selectedPlanItems: [item],
        platformByEmployee: new Map([["a", platform]]),
        capByEmployee,
        isFetching: false,
        confirmChecked: true,
      }).isPreviewStale
    equal(preview(new Map([["a", effectiveWeekCap(cap)]])), !ok)
  }
  // lowering the cap in the form (capOverride) triggers the lock without saved leave
  const full = row("b", dept, [week(W6, 0, { platform_percent: 30 })])
  equal(computeAdjustmentOverLimit(full, W6, W6, 60).overLimit, false)
  equal(computeAdjustmentOverLimit(full, W6, W6, 60, 80).overLimit, true)
  equal(computeAdjustmentOverLimit(full, W6, W6, 50, 80).overLimit, false)
  // a different cap on the same selection voids an open preview
  const item = { ...planItem("a"), other_percent: 60 }
  equal(
    carryOverPreviewSignature(
      [item],
      new Map([["a", 20]]),
      new Map([["a", 100]]),
    ) ===
      carryOverPreviewSignature(
        [item],
        new Map([["a", 20]]),
        new Map([["a", 80]]),
      ),
    false,
  )
})

test("NERE-2751 CB6 group average counts only confirmed focus-week samples", async () => {
  const dept = { id: "d1", path: ["A"] }
  const opts = {
    focusWeek: W6,
    planByEmployee: new Map(),
    unassignedLabel: "-",
  }
  const mixed = buildDepartmentGroups(
    [
      row("a", dept, [week(W5, 10), week(W6, null)], { confirmed_percent: 10 }),
      row("b", dept, [week(W5, 50), week(W6, 90)], { confirmed_percent: 50 }),
    ],
    opts,
  )
  equal(mixed[0].avgLoad, 90)
  const none = buildDepartmentGroups(
    [
      row("a", dept, [week(W5, 10), week(W6, null)], { confirmed_percent: 10 }),
      row("b", dept, [week(W5, 50), week(W6, null)], { confirmed_percent: 50 }),
    ],
    opts,
  )
  equal(none[0].avgLoad, null)
  const prev = i18n.language
  try {
    await i18n.changeLanguage("zh-CN")
    const html = renderToStaticMarkup(
      createElement(
        TooltipProvider,
        null,
        createElement(TeamWorkloadGantt, {
          groups: none,
          redactedDepartments: [],
          collapsedGroups: new Set<string>(),
          onToggleGroup: () => {},
          canEdit: () => false,
          planByEmployee: new Map(),
          selectedEmployeeIds: new Set<string>(),
          onToggleEmployee: () => {},
          appliedCarryOver: new Map(),
          focusWeek: W6,
          current: W5,
          actions: () => null,
          onSelect: () => {},
          onOpenRedactedNotice: () => {},
          onOpenCrossDeptBorrow: () => {},
        }),
      ),
    )
    equal(html.includes("均荷 —"), true)
    equal(html.includes("均荷 0%") || html.includes("均荷 10%"), false)
  } finally {
    await i18n.changeLanguage(prev)
  }
})

test("NERE-2751 CB6 borrowWeek is optional, validated, and drives the banner week", async () => {
  deepEqual(validateCollabSearch({ borrowFrom: "d", borrowWeek: W6 }), {
    borrowFrom: "d",
    borrowWeek: W6,
  })
  for (const bad of ["x; drop", "2027-01-12", "2027-02-30"]) {
    deepEqual(validateCollabSearch({ borrowFrom: "d", borrowWeek: bad }), {
      borrowFrom: "d",
    })
  }
  const prev = i18n.language
  try {
    await i18n.changeLanguage("zh-CN")
    const client = new QueryClient()
    const summary = (min: number) => ({
      data: [],
      redacted_department_summaries: [
        {
          department_id: "ext",
          department_name: "市场部",
          department_path: ["市场部"],
          employee_count: 12,
          load_min_percent: min,
          load_max_percent: 65,
          available_borrow_count: 3,
          manager_approval_required: true,
        },
      ],
    })
    client.setQueryData(capacityKeys.workloadTeam("org"), summary(10))
    client.setQueryData(capacityKeys.workloadTeam("org", W6), summary(40))
    const render = (weekStart?: string) =>
      renderToStaticMarkup(
        createElement(
          QueryClientProvider,
          { client },
          createElement(BorrowContextBanner, {
            orgId: "org",
            departmentId: "ext",
            weekStart,
            onClear: () => {},
          }),
        ),
      )
    equal(render(W6).includes("区间 40%–65%"), true)
    equal(render().includes("区间 10%–65%"), true)
  } finally {
    await i18n.changeLanguage(prev)
  }
})

test("NERE-2751 CB7 retired D1/D6 phrases are gone from active copy and replaced by the frozen terms", () => {
  const zh = JSON.stringify([zhCollab, zhCapacity])
  for (const banned of [
    "无指派计划",
    "新建计划草稿",
    "投入 {{percent}}%",
    "设置周投入",
  ]) {
    equal(zh.includes(banned), false, banned)
  }
  for (const wanted of [
    "无分配项目",
    "新建项目草稿",
    "分配 {{percent}}%",
    "设置周负荷 · {{name}}",
  ]) {
    equal(zh.includes(wanted), true, wanted)
  }
})

test("NERE-2751 CB1 cross-week warning quotes the week that actually breaks its cap", () => {
  const employee = row("a", { id: "d", path: ["A"] }, [
    week(W5, 0, { capacity_percent: 100, platform_percent: 30 }),
    week(W6, 0, { capacity_percent: 60, platform_percent: 10 }),
  ])
  const check = computeAdjustmentOverLimit(employee, W5, W6, 60)
  deepEqual(check.overWeeks, [W6])
  equal(check.maxTotal, 70)
})

test("NERE-2751 CB1 tier follows the org regular quota and the person's cap", () => {
  // [total, regularCap, cap, expected]
  for (const [total, regular, cap, expected] of [
    [65, 60, 100, "elastic"],
    [75, 80, 100, "regular"],
    [100, 70, 100, "elastic"],
    [90, 70, 80, "over_limit"],
    [80, 70, 80, "elastic"],
  ] as const) {
    equal(resolveCappedRingState(total, regular, cap), expected, `${total}`)
  }
})
