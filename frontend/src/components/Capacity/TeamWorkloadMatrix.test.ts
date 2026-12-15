import { deepEqual, equal } from "node:assert/strict"
import { test } from "node:test"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import type {
  CarryOverPlanItem,
  RedactedDepartmentSummary,
  WeekLoad,
  WorkloadPublic,
} from "@/client"
import { TooltipProvider } from "@/components/ui/tooltip"
import i18n from "@/i18n"
import { Adjustment } from "./TeamWorkloadAdjustment"
import { TeamWorkloadCarryOverControls } from "./TeamWorkloadCarryOver"
import { TeamWorkloadGantt } from "./TeamWorkloadGantt"
import {
  buildDepartmentGroups,
  computeAdjustmentOverLimit,
  filterDepartmentGroups,
  getCarryOverEligibility,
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
  equal(
    groups.reduce((n, g) => n + g.rows.length, 0),
    500,
  )
})

test("#2 read-only quick filters never mutate groups and keep only matching rows", () => {
  const dept = { id: "d1", path: ["A", "B"] }
  const rows = [
    row("over", dept, [week(W6, 105)]),
    row("ok", dept, [week(W6, 50)]),
  ]
  const plan = new Map([["ok", planItem("ok")]])
  const groups = buildDepartmentGroups(rows, {
    focusWeek: W6,
    planByEmployee: plan,
    unassignedLabel: "-",
  })
  const before = JSON.stringify(groups)
  const overload = filterDepartmentGroups(groups, "overload", {
    focusWeek: W6,
    planByEmployee: plan,
  })
  const carry = filterDepartmentGroups(groups, "carryover", {
    focusWeek: W6,
    planByEmployee: plan,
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

test("#1 carry-over eligibility excludes no-baseline, already-confirmed, hold-conflict and unmanaged rows", () => {
  const dept = { id: "d1", path: ["A"] }
  const plan = new Map([
    ["a", planItem("a")],
    ["b", planItem("b")],
    ["hold", planItem("hold")],
  ])
  const opts = { canManage: true, planByEmployee: plan }
  const a = row("a", dept, [week(W6, null)])
  const noBaseline = row("nobase", dept, [week(W6, null)])
  const confirmed = row("done", dept, [week(W6, 50)], {
    last_confirmed: { percent: 50 } as WorkloadPublic["last_confirmed"],
  })
  const hold = row("hold", dept, [week(W6, null, { hold_percent: 20 })])
  equal(getCarryOverEligibility(a, opts).eligible, true)
  equal(getCarryOverEligibility(a, opts).planItem?.employee_id, "a")
  equal(
    getCarryOverEligibility(noBaseline, opts).reasonKey,
    "capacity.team.excludeNoBaseline",
  )
  equal(
    getCarryOverEligibility(confirmed, opts).reasonKey,
    "capacity.team.excludeAlreadyConfirmed",
  )
  equal(
    getCarryOverEligibility(hold, opts).reasonKey,
    "capacity.team.excludeHoldConflict",
  )
  equal(
    getCarryOverEligibility(a, { ...opts, canManage: false }).reasonKey,
    "capacity.team.excludeNotManaged",
  )
})

test("#4 adjustment hard lock: 100% saves, 105% is blocked", async () => {
  const w = row("e", { id: "d", path: ["A"] }, [
    week(W6, 0, { platform_percent: 30 }),
  ])
  deepEqual(computeAdjustmentOverLimit(w, W6, W6, 70), {
    overLimit: false,
    maxTotal: 100,
    overWeeks: [],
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
    equal(over.includes("总周负荷 105% &gt; 100%，不可保存"), true)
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
    // no checkbox / expand arrow / personal fields inside the locked row
    equal(redactedHtml.includes('role="checkbox"'), false)
    equal(redactedHtml.includes("aria-expanded"), false)
    equal(html.includes("Name-ext"), false)
    // own department group still renders a collapsible header with breadcrumb + pills
    equal(html.includes("研发中心 › 研发二部（1 员工）"), true)
    equal(html.includes("均荷 60%"), true)
    equal(html.includes("W6 超负荷 0 人"), true)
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
            planItems: ["a", "b", "c"].map(planItem),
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
    equal(html.includes("批量结转预览 →"), true)
  } finally {
    await i18n.changeLanguage(prev)
  }
})
