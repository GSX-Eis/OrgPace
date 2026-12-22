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
  localizePreview,
  waitTone,
} from "./ApprovalWorkbench"
import {
  buildApprovalRows,
  parseApprovalFilter,
  summarizeRows,
} from "./approvalRows"
import { MyAppealsPanel } from "./MyAppealsPanel"

const leaves = (o: unknown, p = ""): string[] =>
  typeof o === "object" && o
    ? Object.entries(o).flatMap(([k, v]) => leaves(v, p ? `${p}.${k}` : k))
    : [p]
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
    employee_name: `Emp ${id}`,
    department_name: "Platform Dept",
    can_decide: true,
    submitted_at: "2026-12-09T00:00:00Z",
    capability_preview: ["Modeling L1→L2"],
    safe_batch_eligible: true,
    ...extra,
  }) as ReviewSummary

const patch = (id: string, extra: Partial<PatchOut> = {}) =>
  ({
    id,
    status: "pending",
    goal_title: "Mobile Release",
    my_pending_roles: ["manager_of_person"],
    ...extra,
  }) as PatchOut

const appeal = (extra: Partial<AppealPublic> = {}) =>
  ({
    id: "ap1",
    status: "open",
    employee_id: "me",
    employee_name: "Lin Xiaoyu",
    capability_name: "System Design",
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
      {
        id: "w85",
        status: "pending",
        requested_percent: 85,
        projected_max_total_percent: 85,
      },
      {
        id: "w105",
        status: "pending",
        requested_percent: 105,
        projected_max_total_percent: 105,
      },
    ] as never,
    patches: [
      patch("loan", {
        visibility_mode: "department_scoped",
        has_redacted_cross_department: true,
        proposed_by_name: "SecretProposer",
      }),
      patch("crit", {
        displaced_projects: [
          {
            goal_id: "g",
            project_name: "Core Billing",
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
  equal(html.includes("受挤占：Core Billing"), true)
})

test("NERE-2804: cross-department rows show the requester project only and never name the proposer", async () => {
  const html = await table()
  equal(html.includes("SecretProposer"), false)
  equal(html.includes("Mobile Release"), true)
  equal(html.includes("其他部门员工与审批细节已隐藏"), true)
})

const critical = (extra: Partial<PatchOut>) =>
  patch("crit", {
    displaced_projects: [
      { goal_id: "g", project_name: "Core Billing", is_critical_path: true },
    ],
    ...extra,
  })

// NERE-2821 CB-2: the org-default department_scoped mode alone must not hide what the viewer may see.
test("NERE-2821: only a really redacted cross-department row is masked, not every department_scoped one", async () => {
  const visible = await table(
    buildApprovalRows({
      patches: [
        critical({
          visibility_mode: "department_scoped",
          has_redacted_cross_department: false,
          proposed_by_name: "Visible Proposer",
        }),
      ],
    }),
  )
  equal(visible.includes("受挤占：Core Billing"), true)
  equal(visible.includes("Visible Proposer"), true)
  equal(visible.includes("其他部门员工与审批细节已隐藏"), false)
  const masked = await table(
    buildApprovalRows({
      patches: [
        critical({
          visibility_mode: "department_scoped",
          has_redacted_cross_department: true,
          proposed_by_name: "Visible Proposer",
        }),
      ],
    }),
  )
  equal(masked.includes("受挤占：Core Billing"), false)
  equal(masked.includes("Visible Proposer"), false)
  equal(masked.includes("其他部门员工与审批细节已隐藏"), true)
})

test("NERE-2821: a second row of a ticked employee is locked with the reason, the others stay tickable", async () => {
  const rows = buildApprovalRows({
    profiles: [
      profile("a1", { subject_employee_id: "emp-a" }),
      profile("a2", { subject_employee_id: "emp-a" }),
      profile("b1", { subject_employee_id: "emp-b" }),
    ],
  })
  const html = await render(
    createElement(ApprovalQueueTable, {
      rows,
      selected: new Set(["profile:a1"]),
      now: NOW,
      onToggle: noop,
      onOpen: noop,
    }),
  )
  const state = Object.fromEntries(
    checkboxes(html).map((b) => [
      /batch-select-profile:(\w+)/.exec(b)?.[1],
      b.includes('disabled=""'),
    ]),
  )
  deepEqual(state, { a1: false, a2: true, b1: false })
  equal(
    html.split("同一员工每次安全批量仅限 1 项，保障 24 小时可撤回").length - 1,
    2, // tooltip on the locked checkbox + the visible note, for a2 only
  )
  equal(html.includes('data-testid="same-employee-note"'), true)
})

test("NERE-2825: at 50 ticked rows the other eligible rows lock with the limit note, and unticking one frees them", async () => {
  const ids = Array.from({ length: 51 }, (_, i) => `p${i}`)
  const rows = buildApprovalRows({
    profiles: ids.map((id) =>
      profile(id, { subject_employee_id: `emp-${id}` }),
    ),
  })
  const state = async (count: number) => {
    const html = await render(
      createElement(ApprovalQueueTable, {
        rows,
        selected: new Set(ids.slice(0, count).map((id) => `profile:${id}`)),
        now: NOW,
        onToggle: noop,
        onOpen: noop,
      }),
    )
    return {
      html,
      disabled: checkboxes(html)
        .filter((b) => b.includes('disabled=""'))
        .map((b) => /batch-select-profile:(\w+)/.exec(b)?.[1]),
    }
  }
  const limit = "单次安全批量最多 50 项，请先提交当前批次"
  const full = await state(50) // B2
  deepEqual(full.disabled, ["p50"])
  equal(full.html.split(limit).length - 1, 2) // tooltip + visible note
  const open = await state(49) // B1, B3
  deepEqual(open.disabled, [])
  equal(open.html.includes(limit), false)
})

test("NERE-2821: over 100% rows read as read-only and an unverified row has its own label", async () => {
  const html = await table(
    buildApprovalRows({
      workloads: [
        {
          id: "x",
          status: "pending",
          requested_percent: 40,
          projected_max_total_percent: 115,
        },
        {
          id: "y",
          status: "pending",
          requested_percent: 40,
          projected_max_total_percent: null,
        },
      ] as never,
    }),
  )
  equal(html.includes("&gt;100% 禁区 · 禁批量"), true)
  equal(html.includes("缺平台负荷基准 · 待核验"), true)
  equal(html.split("查看只读").length - 1, 1)
})

test("NERE-2804: own appeal is locked, read-only and shows the employee and capability", async () => {
  const html = await table(
    buildApprovalRows({ appeals: [appeal()], employeeId: "me" }),
  )
  for (const text of [
    "Lin Xiaoyu",
    "System Design",
    "本人不可自审",
    "本人发起的申诉须由另一位企业管理员处理",
    "已锁定",
    "查看只读",
  ])
    equal(html.includes(text), true, text)
  equal(html.includes("SelfApprovalForbidden"), false)
  equal(html.includes("ownAppealNotice"), false)
  equal(html.includes("已等"), false)
  const other = await table(
    buildApprovalRows({
      appeals: [appeal({ employee_name: null, capability_name: null })],
      employeeId: "someone",
    }),
  )
  equal(other.includes("查看只读"), false)
  equal(other.includes("已等 9 天"), true)
  equal(other.includes("能力画像申诉"), true)
})

test("NERE-2804: actingFor badge, wait tones and the empty bucket", async () => {
  const html = await table(
    buildApprovalRows({
      profiles: [profile("a", { acting_for_name: "Zhang Ming" })],
    }),
  )
  equal(html.includes("汇报线自动代理 · 代表 Zhang Ming"), true)
  equal(html.includes("actingFor"), false)
  equal(html.includes("已等 1 天"), true)
  const tones = [null, 0, 2, 3, 4, 5, 9].map(waitTone)
  deepEqual(
    tones.map((x) => tones.indexOf(x)),
    [0, 0, 0, 3, 3, 5, 5],
  )
  equal(tones[3].includes("amber") && tones[5].includes("red"), true)
  equal((await table([])).includes("该分类暂无待审批事项"), true)
})

const cards = (bucket: "all" | "delegated", url?: string) =>
  render(
    createElement(ApprovalSummaryCards, {
      counts: summarizeRows(mixed()),
      bucket,
      delegates: [{ user_id: "u", name: "Zhang Ming", relations: [] }],
    }),
    url,
  )

test("NERE-2804: four read-only cards, one current, delegate summary only on its card", async () => {
  for (const [bucket, url] of [
    ["delegated", "/reviews?type=delegated"],
    ["all", "/reviews"],
  ] as const) {
    const html = await cards(bucket, url)
    const current = [...html.matchAll(/<a\b[^>]*>/g)]
      .map(([tag]) => tag)
      .filter((tag) => tag.includes('aria-current="page"'))
      .map((tag) => /data-testid="([^"]+)"/.exec(tag)?.[1])
    deepEqual(current, [`summary-card-${bucket}`], url)
    for (const id of ["all", "self_consent", "appeals", "delegated"])
      equal(html.includes(`summary-card-${id}`), true, id)
    for (const text of ["新建", "取消委托", "撤销委托", "<button", "dialog"])
      equal(html.includes(text), false, text)
    equal(
      html.includes("汇报线自动代理（只读）：Zhang Ming"),
      bucket === "delegated",
    )
  }
  equal((await cards("all")).includes("含 1 项低风险可安全批量"), true)
})

test("NERE-3003: non-admin appeals card and MyAppealsPanel are read-only and free of internal codes", async () => {
  const nonAdminCards = await render(
    createElement(ApprovalSummaryCards, {
      counts: summarizeRows(mixed()),
      bucket: "appeals",
      delegates: [],
      isOrgAdmin: false,
      myOpenAppealsCount: 2,
    }),
    "/reviews?type=appeals",
  )
  for (const text of [
    "我发起的申诉",
    "本人不可自审",
    "等企业管理员处理",
    ">2<",
  ])
    equal(nonAdminCards.includes(text), true, text)
  const nonAdminVisible = nonAdminCards.replace(/<[^>]*>/g, " ")
  for (const bad of [
    "SelfApprovalForbidden",
    "self_consent",
    "actingFor",
    "ownAppealNotice",
  ])
    equal(nonAdminVisible.includes(bad), false, bad)

  const panelHtml = await render(
    createElement(MyAppealsPanel, {
      appeals: [
        appeal({
          id: "ap-1",
          status: "open",
          capability_name: "数据分析",
          reason: "补充项目成果",
        }),
        appeal({
          id: "ap-2",
          status: "upheld",
          capability_name: "架构设计",
          resolved_at: "2026-12-05T08:00:00Z",
          resolution_note: "证据仍不足",
        }),
      ],
    }),
  )
  for (const text of [
    "my-appeals-self-lock-notice",
    "你不能审批自己发起的申诉，系统已自动交给企业管理员处理",
    "my-appeal-card-ap-1",
    "等企业管理员处理",
    "数据分析",
    "补充项目成果",
    "my-appeal-card-ap-2",
    "已维持原决定",
    "证据仍不足",
  ])
    equal(panelHtml.includes(text), true, text)
  for (const forbidden of [
    "<button",
    'type="checkbox"',
    "SelfApprovalForbidden",
  ])
    equal(panelHtml.includes(forbidden), false, forbidden)

  const emptyHtml = await render(createElement(MyAppealsPanel, { appeals: [] }))
  equal(emptyHtml.includes("my-appeals-empty"), true)
  equal(emptyHtml.includes("你目前没有发起中的申诉"), true)
})

test("NERE-3040: non-admin appeals card hides 0 while loading or errored in zh-CN and en", async () => {
  const renderCard = async (
    lang: "zh-CN" | "en",
    myAppealsStatus: "loading" | "error" | "ready",
    myOpenAppealsCount = 0,
  ) => {
    await i18n.changeLanguage(lang)
    try {
      const html = await render(
        createElement(ApprovalSummaryCards, {
          counts: summarizeRows(mixed()),
          bucket: "all",
          delegates: [],
          isOrgAdmin: false,
          myOpenAppealsCount,
          myAppealsStatus,
        }),
        "/reviews",
      )
      return (
        html.match(/data-testid="summary-card-appeals"[\s\S]*?<\/a>/)?.[0] ?? ""
      )
    } finally {
      await i18n.changeLanguage("zh-CN")
    }
  }

  for (const [lang, loadingSub, errorSub, emptySub, openSub] of [
    [
      "zh-CN",
      "正在加载申诉状态…",
      "加载失败，点击查看并重试",
      "由企业管理员处理",
      "等企业管理员处理",
    ],
    [
      "en",
      "Loading your appeals...",
      "Could not load; click to retry",
      "Handled by org admin",
      "Waiting for org admin",
    ],
  ] as const) {
    const loadingHtml = await renderCard(lang, "loading", 0)
    equal(loadingHtml.includes(">0<"), false, `${lang} loading`)
    equal(loadingHtml.includes(">—<"), true, `${lang} loading`)
    equal(loadingHtml.includes(loadingSub), true, `${lang} loading`)

    const errorHtml = await renderCard(lang, "error", 0)
    equal(errorHtml.includes(">0<"), false, `${lang} error`)
    equal(errorHtml.includes(">—<"), true, `${lang} error`)
    equal(errorHtml.includes(errorSub), true, `${lang} error`)

    const readyEmpty = await renderCard(lang, "ready", 0)
    equal(readyEmpty.includes(">0<"), true, `${lang} ready empty`)
    equal(readyEmpty.includes(emptySub), true, `${lang} ready empty`)

    const readyOpen = await renderCard(lang, "ready", 3)
    equal(readyOpen.includes(">3<"), true, `${lang} ready open`)
    equal(readyOpen.includes(openSub), true, `${lang} ready open`)

    for (const h of [loadingHtml, errorHtml, readyEmpty, readyOpen]) {
      const visible = h.replace(/<[^>]*>/g, " ")
      for (const bad of [
        "SelfApprovalForbidden",
        "self_consent",
        "actingFor",
        "ownAppealNotice",
      ])
        equal(visible.includes(bad), false, `${lang} ${bad}`)
    }
  }
  deepEqual(leaves(en.workbench), leaves(zh.workbench))
})

test("NERE-2804: English view has no Chinese copy and shares the same keys", async () => {
  await i18n.changeLanguage("en")
  try {
    const html = (await cards("delegated")) + (await table())
    equal(/[\u4e00-\u9fff]/.test(html), false)
    const attrs = /<button\b([^>]*)>Review one by one<\/button>/.exec(html)?.[1]
    const classes = (/class="([^"]+)"/.exec(attrs ?? "")?.[1] ?? "").split(" ")
    deepEqual(
      ["whitespace-nowrap", "whitespace-normal", "max-w-full"].map((c) =>
        classes.includes(c),
      ),
      [false, true, true],
    )
  } finally {
    await i18n.changeLanguage("zh-CN")
  }
  deepEqual(leaves(en.workbench), leaves(zh.workbench))
})

test("NERE-2804: every new reviews.workbench key is used by the component (no dead keys)", () => {
  const source = readFileSync(
    new URL("./ApprovalWorkbench.tsx", import.meta.url),
    "utf8",
  )
  const dead = leaves(zh.workbench).filter(
    (path) =>
      !path.startsWith("batch.") &&
      !source.includes(`reviews.workbench.${path}`) &&
      !source.includes(`reviews.workbench.${path.split(".")[0]}.\${`),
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
    const entry = table.props.children.props.children.at(-1).props.children[0]
    const row = entry.type(entry.props)
    const box = row.props.children[0].props.children
    // A disabled input would swallow the click; the pass-through class lets the cell open the drawer.
    deepEqual([box.props.disabled, box.props.className.includes("pointer-events-none")], [true, true])
    row.props.onClick({ target: { closest: () => null } })
    row.props.onClick({ target: { closest: () => ({}) } })
    deepEqual([opened, toggled], [["workload:rush"], []])
  `,
    ],
    { cwd: `${import.meta.dirname}/../../..`, encoding: "utf8" },
  )
  equal(result.status, 0, result.stderr)
})

test("NERE-2825: a full batch survives a filter change with its next action, and 51 items are never sent", () => {
  const result = spawnSync(
    process.execPath,
    [
      "-e",
      `
import { mock, spyOn } from "bun:test"
import { deepEqual, equal } from "node:assert/strict"
const react = await import("react")
const router = await import("@tanstack/react-router")
const translation = await import("react-i18next")
const query = await import("@tanstack/react-query")
const { ReviewsService } = await import("@/client")
const { buildApprovalRows } = await import("./src/components/Reviews/approvalRows")
const rows = buildApprovalRows({
  profiles: Array.from({ length: 51 }, (_, i) => ({
    id: "p" + i, subject_employee_id: "e" + i, employee_name: "Employee " + i,
    can_decide: true, safe_batch_eligible: true, revision: 3,
    acting_for_name: i === 50 ? "Manager A" : null,
  })),
})
let filter = "all"
let slot = 0
const state = []
const sent = []
spyOn(ReviewsService, "batchApprove").mockImplementation((input) => {
  sent.push(input.body.items.length)
  return Promise.resolve({})
})
mock.module("react", () => ({
  ...react,
  useState: (initial) => {
    const i = slot++
    if (!(i in state)) state[i] = typeof initial === "function" ? initial() : initial
    return [state[i], (next) => { state[i] = typeof next === "function" ? next(state[i]) : next }]
  },
}))
mock.module("@tanstack/react-router", () => ({
  ...router,
  createFileRoute: () => (options) => ({ ...options, useSearch: () => ({ type: filter }) }),
}))
mock.module("react-i18next", () => ({ ...translation, useTranslation: () => ({ t: (key) => key }) }))
mock.module("@tanstack/react-query", () => ({
  ...query, useQueryClient: () => ({}),
  useMutation: ({ mutationFn }) => ({ mutate: mutationFn, isPending: false, error: null }),
}))
mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ org: { id: "o" }, roles: [] }) }))
mock.module("@/hooks/usePendingApprovals", () => ({
  useApprovalWorkbench: () => ({ rows, queries: { profile: [], workload: [], collab: [], appeal: [] } }),
}))
mock.module("@/components/Reviews/ApprovalRowDrawer", () => ({ ApprovalRowDrawer: () => null }))
const { Route } = await import("./src/routes/_layout/reviews.index")
const { ApprovalQueueTable } = await import("./src/components/Reviews/ApprovalWorkbench")
const { SafeBatchBar } = await import("./src/components/Reviews/SafeBatchBar")
const find = (node, ok) => {
  if (!node || typeof node !== "object") return null
  if (Array.isArray(node)) return node.map((c) => find(c, ok)).find(Boolean) ?? null
  return ok(node) ? node : find(node.props?.children, ok)
}
const byId = (tree, id) => find(tree, (n) => n.props?.["data-testid"] === id)
const reviews = (bucket) => { slot = 0; filter = bucket; return Route.component() }
const checkbox = (page, key) => {
  const table = find(page, (n) => n.type === ApprovalQueueTable)
  const entry = find(ApprovalQueueTable(table.props), (n) => n.props?.row?.key === key)
  return byId(entry.type(entry.props), "batch-select-" + key).props
}
const batchBar = (page) => {
  const bar = find(page, (n) => n.type === SafeBatchBar)
  return bar ? SafeBatchBar(bar.props) : null
}
const confirmedButton = (count) => {
  state.length = 0
  const items = rows.slice(0, count)
  const render = () => { slot = 0; return SafeBatchBar({ orgId: "o", rows: items, excluded: 0, isOrgAdmin: false, onDone() {} }) }
  byId(render(), "batch-confirm-check").props.onChange({ target: { checked: true } })
  return byId(render(), "batch-submit").props
}
// Filtering away a full batch must leave the next row tickable.
for (let i = 0; i < 50; i++) {
  const box = checkbox(reviews("all"), "profile:p" + i)
  equal(box.disabled, false)
  box.onChange()
}
equal(checkbox(reviews("all"), "profile:p50").disabled, true)
const delegated = reviews("delegated")
equal(checkbox(delegated, "profile:p50").disabled, false)
checkbox(delegated, "profile:p50").onChange()
equal(batchBar(reviews("delegated")) === null, false)
// Confirming 50 sends 50 items, confirming 51 sends nothing.
const atLimit = confirmedButton(50)
equal(atLimit.disabled, false)
atLimit.onClick()
const overLimit = confirmedButton(51)
overLimit.onClick()
deepEqual({ disabled: overLimit.disabled, sent }, { disabled: true, sent: [50] })
  `,
    ],
    { cwd: `${import.meta.dirname}/../../..`, encoding: "utf8" },
  )
  equal(result.status, 0, result.stderr)
})

test("NERE-2805: Chinese review summary localizes the dictionary level keys", async () => {
  await i18n.changeLanguage("zh-CN")
  const rows = buildApprovalRows({
    profiles: [
      profile("p1", {
        employee_name: "合成员工",
        item_count: 1,
        capability_preview: [
          "系统设计：— → routine",
          "协作：needs_support → independent_complex",
        ],
      }),
    ],
  })
  const html = await render(
    createElement(ApprovalQueueTable, {
      rows,
      selected: new Set<string>(),
      now: NOW,
      onOpen: noop,
      onToggle: noop,
    }),
  )
  equal(html.includes("系统设计"), true)
  equal(html.includes("能完成常规任务"), true)
  equal(/\b(routine|needs_support|independent_complex)\b/.test(html), false)
})

test("NERE-2805: preview preserves capability names and custom levels", async () => {
  await i18n.changeLanguage("zh-CN")
  equal(
    localizePreview("Maintain routine operations：needs_support → routine"),
    "Maintain routine operations：需要协助 → 能完成常规任务",
  )
  equal(
    localizePreview("System Design：— → routine-plus"),
    "System Design：— → routine-plus",
  )
  equal(localizePreview("no level here routine"), "no level here routine")
  for (const ambiguous of [
    "System Design：advanced：routine → needs_support",
    "System Design：a → routine → needs_support",
  ])
    equal(localizePreview(ambiguous), ambiguous)
})
