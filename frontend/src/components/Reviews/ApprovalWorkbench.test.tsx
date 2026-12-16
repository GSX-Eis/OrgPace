import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import { readFileSync } from "node:fs"
import { test } from "node:test"
import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router"
import { createElement, type ReactElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import type { AppealPublic, PatchOut, ReviewSummary } from "@/client"
import i18n from "@/i18n"
import en from "@/i18n/locales/en/reviews.json"
import zh from "@/i18n/locales/zh-CN/reviews.json"
import {
  ApprovalQueueTable,
  ApprovalSummaryCards,
  waitTone,
} from "./ApprovalWorkbench"
import {
  buildApprovalRows,
  parseApprovalFilter,
  summarizeRows,
} from "./approvalRows"

const NOW = Date.parse("2026-12-10T00:00:00Z")
const noop = () => {}

async function render(ui: ReactElement, url = "/reviews") {
  const root = createRootRoute({ component: () => ui })
  const router = createRouter({
    routeTree: root.addChildren([
      createRoute({
        getParentRoute: () => root,
        path: "/reviews",
        validateSearch: (s: Record<string, unknown>) => ({
          type: parseApprovalFilter(s.type),
        }),
      }),
    ]),
    history: createMemoryHistory({ initialEntries: [url] }),
  })
  await router.load()
  return renderToStaticMarkup(createElement(RouterProvider, { router }))
}

const profile = (id: string, extra: Partial<ReviewSummary> = {}) =>
  ({
    id,
    employee_name: `员工${id}`,
    department_name: "研发二部",
    item_count: 1,
    can_decide: true,
    owner_reviewed: true,
    revision: 1,
    submitted_at: "2026-12-09T00:00:00Z",
    capability_preview: ["数据建模 L1→L2"],
    safe_batch_eligible: true,
    ...extra,
  }) as ReviewSummary

const patch = (id: string, extra: Partial<PatchOut> = {}) =>
  ({
    id,
    status: "pending",
    goal_title: "移动端发布",
    my_pending_roles: ["manager_of_person"],
    created_at: "2026-12-08T00:00:00Z",
    ...extra,
  }) as PatchOut

const appeal = (extra: Partial<AppealPublic> = {}) =>
  ({
    id: "ap1",
    status: "open",
    employee_id: "me",
    employee_name: "林小雨",
    capability_name: "系统设计",
    reason: "评级与实际贡献不符",
    created_at: "2026-12-01T00:00:00Z",
    ...extra,
  }) as AppealPublic

const mixed = () =>
  buildApprovalRows({
    profiles: [
      profile("safe"),
      profile("feedback", { has_employee_feedback: true }),
    ],
    workloads: [
      { id: "w85", status: "pending", requested_percent: 85 },
      { id: "w105", status: "pending", requested_percent: 105 },
    ] as never,
    patches: [
      patch("loan", {
        visibility_mode: "department_scoped",
        proposed_by_name: "SecretProposer",
      }),
      patch("crit", {
        displaced_projects: [
          {
            goal_id: "g",
            project_name: "核心账务升级",
            is_critical_path: true,
          },
        ],
      }),
    ],
    appeals: [appeal()],
    employeeId: "me",
  })

const table = (rows = mixed()) =>
  render(
    createElement(ApprovalQueueTable, {
      rows,
      selected: new Set<string>(),
      now: NOW,
      onToggle: noop,
      onOpen: noop,
    }),
  )

const checkboxes = (html: string) =>
  [...html.matchAll(/<input[^>]*type="checkbox"[^>]*>/g)].map((m) => m[0])

test("NERE-2804: only the server-eligible profile row has an enabled checkbox; the 7 others are disabled with a reason", async () => {
  const html = await table()
  const boxes = checkboxes(html)
  equal(boxes.length, 7)
  const enabled = boxes.filter((b) => !b.includes('disabled=""'))
  equal(enabled.length, 1)
  equal(enabled[0].includes("batch-select-profile:safe"), true)
  for (const b of boxes.filter((b) => b.includes('disabled=""')))
    equal(/title="[^"]+"/.test(b), true, b)
  equal(html.includes("低风险 · 可安全批量"), true)
  equal(html.includes("&gt;100% 禁区 · 禁批量"), true)
  equal(html.includes("受挤占：核心账务升级"), true)
})

test("NERE-2804: cross-department rows show the requester project only and never name the proposer", async () => {
  const html = await table()
  equal(html.includes("SecretProposer"), false)
  equal(html.includes("移动端发布"), true)
  equal(html.includes("其他部门员工与审批细节已隐藏"), true)
})

test("NERE-2804: own appeal is locked, read-only and shows the employee and capability", async () => {
  const html = await table(
    buildApprovalRows({ appeals: [appeal()], employeeId: "me" }),
  )
  for (const text of [
    "林小雨",
    "系统设计",
    "SelfApprovalForbidden",
    "ownAppealNotice",
    "已锁定",
    "查看只读",
  ])
    equal(html.includes(text), true, text)
  equal(html.includes("已等"), false)
  const other = await table(
    buildApprovalRows({ appeals: [appeal()], employeeId: "someone" }),
  )
  equal(other.includes("查看只读"), false)
  equal(other.includes("已等 9 天"), true)
  const unnamed = await table(
    buildApprovalRows({
      appeals: [appeal({ employee_name: null, capability_name: null })],
      employeeId: "x",
    }),
  )
  equal(unnamed.includes("能力画像申诉"), true)
})

test("NERE-2804: actingFor badge, wait tones and the empty bucket", async () => {
  const html = await table(
    buildApprovalRows({
      profiles: [profile("a", { acting_for_name: "张明" })],
    }),
  )
  equal(html.includes("汇报线自动代理 · 代表 张明（actingFor）"), true)
  equal(html.includes("已等 1 天"), true)
  deepEqual([null, 0, 2, 3, 4, 5, 9].map(waitTone), [
    "text-muted-foreground",
    "text-muted-foreground",
    "text-muted-foreground",
    "font-medium text-amber-700 dark:text-amber-300",
    "font-medium text-amber-700 dark:text-amber-300",
    "font-medium text-red-600 dark:text-red-400",
    "font-medium text-red-600 dark:text-red-400",
  ])
  equal((await table([])).includes("该分类暂无待审批事项"), true)
})

const cards = (bucket: "all" | "delegated") =>
  render(
    createElement(ApprovalSummaryCards, {
      counts: summarizeRows(mixed()),
      bucket,
      delegates: [{ user_id: "u", name: "张明", relations: [] }],
    }),
  )

test("NERE-2804: four read-only cards, no write or confirm entry, delegate summary only on its card", async () => {
  const all = await cards("all")
  for (const id of ["all", "self_consent", "appeals", "delegated"])
    equal(all.includes(`summary-card-${id}`), true, id)
  equal(all.includes('aria-current="page"'), true)
  for (const text of [
    "新建",
    "取消委托",
    "撤销委托",
    "<button",
    'role="dialog"',
  ])
    equal(all.includes(text), false, text)
  equal(all.includes("含 1 项低风险可安全批量"), true)
  equal(all.includes("delegates-summary"), false)
  const delegated = await cards("delegated")
  equal(delegated.includes("汇报线自动代理（只读）：张明"), true)
  equal(delegated.includes("<button"), false)
})

test("NERE-2804: English view has no Chinese copy and shares the same keys", async () => {
  await i18n.changeLanguage("en")
  try {
    const html = (await cards("delegated")) + (await table())
    equal(
      /[\u4e00-\u9fff]/.test(
        html.replace(
          /员工safe|员工feedback|张明|林小雨|系统设计|研发二部|数据建模|评级与实际贡献不符|移动端发布|核心账务升级/g,
          "",
        ),
      ),
      false,
    )
    equal(html.includes("Review one by one"), true)
  } finally {
    await i18n.changeLanguage("zh-CN")
  }
  const leaves = (o: unknown, p = ""): string[] =>
    typeof o === "object" && o
      ? Object.entries(o).flatMap(([k, v]) => leaves(v, p ? `${p}.${k}` : k))
      : [p]
  deepEqual(leaves(en.workbench), leaves(zh.workbench))
})

test("NERE-2804: every new reviews.workbench key is used by the component (no dead keys)", () => {
  const source = readFileSync(
    new URL("./ApprovalWorkbench.tsx", import.meta.url),
    "utf8",
  )
  const dead = Object.entries(zh.workbench)
    .filter(([group]) => group !== "batch")
    .flatMap(([group, value]) =>
      typeof value === "string"
        ? [[group, group]]
        : Object.keys(value).map((k) => [group, `${group}.${k}`]),
    )
    .filter(
      ([group, path]) =>
        !source.includes(`reviews.workbench.${path}`) &&
        !source.includes(`reviews.workbench.${group}.\${`),
    )
  deepEqual(dead, [])
})

test("NERE-2804: clicking a high-risk row opens it once and never touches the batch selection", () => {
  const result = spawnSync(
    process.execPath,
    [
      "-e",
      `
    import { mock } from "bun:test"
    import { deepEqual } from "node:assert/strict"
    const ri = await import("react-i18next")
    mock.module("react-i18next", () => ({ ...ri, useTranslation: () => ({ t: (key) => key }) }))
    const { ApprovalQueueTable } = await import("./src/components/Reviews/ApprovalWorkbench")
    const { buildApprovalRows } = await import("./src/components/Reviews/approvalRows")
    const rows = buildApprovalRows({ workloads: [{ id: "rush", status: "pending", requested_percent: 85 }] })
    const opened = [], toggled = []
    const table = ApprovalQueueTable({ rows, selected: new Set(), now: 0,
      onOpen: (key) => opened.push(key), onToggle: (key) => toggled.push(key) })
    const entry = table.props.children.props.children[2].props.children[0]
    const row = entry.type(entry.props)
    row.props.onClick({ target: { closest: () => null } })
    row.props.onClick({ target: { closest: () => ({}) } })
    deepEqual([opened, toggled], [["workload:rush"], []])
  `,
    ],
    { cwd: `${import.meta.dirname}/../../..`, encoding: "utf8" },
  )
  equal(result.status, 0, result.stderr)
})

test("NERE-2804: only the selected card is current", async () => {
  for (const [bucket, url] of [
    ["delegated", "/reviews?type=delegated"],
    ["all", "/reviews"],
  ] as const) {
    const html = await render(
      createElement(ApprovalSummaryCards, {
        counts: summarizeRows([]),
        bucket,
        delegates: [],
      }),
      url,
    )
    const current = [...html.matchAll(/<a\b[^>]*>/g)]
      .map(([tag]) => tag)
      .filter((tag) => tag.includes('aria-current="page"'))
      .map((tag) => /data-testid="([^"]+)"/.exec(tag)?.[1])
    deepEqual(current, [`summary-card-${bucket}`], url)
  }
})

test("NERE-2804: the row action can wrap inside its column in English", async () => {
  await i18n.changeLanguage("en")
  try {
    const html = await table(
      buildApprovalRows({
        workloads: [
          { id: "rush", status: "pending", requested_percent: 85 } as never,
        ],
      }),
    )
    const attrs =
      /<button\b([^>]*)>Review one by one<\/button>/.exec(html)?.[1] ?? ""
    const classes = (/class="([^"]+)"/.exec(attrs)?.[1] ?? "").split(" ")
    equal(classes.includes("whitespace-nowrap"), false)
    equal(classes.includes("whitespace-normal"), true)
    equal(classes.includes("max-w-full"), true)
  } finally {
    await i18n.changeLanguage("zh-CN")
  }
})
