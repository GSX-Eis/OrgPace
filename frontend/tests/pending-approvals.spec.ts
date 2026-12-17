import { expect, test } from "@playwright/test"
import { queueRow } from "./utils/approvals"
import { setupProjectManagers } from "./utils/projects"

test.use({ storageState: { cookies: [], origins: [] } })

test("待审批角标汇总、分类与旧筛选项平滑回落", async ({ page, request }) => {
  test.setTimeout(90_000)
  const { base, open } = await setupProjectManagers(request)

  await page.route(`**${base}/reviews`, (route) =>
    route.fulfill({
      json: {
        count: 1,
        data: [
          {
            id: crypto.randomUUID(),
            employee_name: "合成画像员工",
            submitted_via: "mcp",
            client_name: "合成外部客户端",
            item_count: 2,
            owner_reviewed: true,
            can_decide: true,
          },
        ],
      },
    }),
  )
  await page.route(`**${base}/capacity/workload-requests`, (route) =>
    route.fulfill({
      json: {
        count: 2,
        data: [
          {
            id: "pending",
            status: "pending",
            employee_name: "合成调整员工",
            requested_percent: 50,
          },
          { id: "done", status: "approved" },
        ],
      },
    }),
  )
  await page.route(`**${base}/me/inbox?*`, (route) =>
    route.fulfill({
      json: { data: [], count: 0, unread_count: 2, pending_count: 0 },
    }),
  )

  await open(page, "B", "/reviews")
  const sidebar = page.getByRole("navigation", { name: "空间导航" })
  const cards = page.getByRole("navigation", { name: "待审批类型" })
  const profileRow = page.getByTestId(/^approval-row-profile:/)
  const workloadRow = page.getByTestId("approval-row-workload:pending")
  await expect(
    sidebar.getByRole("link", { name: "收件箱 2", exact: true }),
  ).toBeVisible()
  await expect(
    sidebar.getByRole("link", { name: "待审批 2", exact: true }),
  ).toBeVisible()
  await expect(cards.getByRole("link")).toHaveText([
    "全部待审批2 项可决策2含 0 项低风险可安全批量",
    "待员工确认self_consent0与经理审批严格分轨",
    "申诉复核本人硬锁0SelfApprovalForbidden",
    "代理待办actingFor0汇报线自动代理（无手动入口）",
  ])
  await expect(page.getByTestId("summary-card-all")).toHaveAttribute(
    "aria-current",
    "page",
  )
  await expect(profileRow).toContainText("合成画像员工")
  await expect(profileRow).toContainText("外部 AI（MCP） · 合成外部客户端")
  await expect(workloadRow).toContainText("合成调整员工")

  // 旧深链按类型精准过滤，不再有对应聚合卡。
  for (const [type, shown, hidden] of [
    ["workload", workloadRow, profileRow],
    ["profile", profileRow, workloadRow],
  ] as const) {
    await page.goto(`/reviews?type=${type}`)
    await expect(shown).toBeVisible()
    await expect(hidden).toHaveCount(0)
    await expect(cards.locator("[aria-current=page]")).toHaveCount(0)
  }

  for (const legacyType of ["demand", "borrow"]) {
    await page.goto(`/reviews?type=${legacyType}`)
    await expect(page.getByTestId("summary-card-all")).toHaveAttribute(
      "aria-current",
      "page",
    )
    await expect(profileRow).toContainText("合成画像员工")
    await expect(workloadRow).toContainText("合成调整员工")
  }
})

test("普通员工冷缓存打开待审批全部与画像页展示空态且不请求画像审批接口", async ({
  page,
  request,
}) => {
  const { base, open } = await setupProjectManagers(request)
  const reviewRequests: string[] = []
  page.on("request", (req) => {
    const { pathname } = new URL(req.url())
    if (pathname === `${base}/reviews`) reviewRequests.push(req.url())
  })

  await open(page, "C", "/reviews")
  await expect(
    page.getByText("该分类暂无待审批事项", { exact: true }),
  ).toBeVisible()
  await expect(page.getByText("正在加载")).toHaveCount(0)
  expect(reviewRequests).toEqual([])

  await open(page, "C", "/reviews?type=profile")
  await expect(
    page.getByText("该分类暂无待审批事项", { exact: true }),
  ).toBeVisible()
  await expect(page.getByText("正在加载")).toHaveCount(0)
  expect(reviewRequests).toEqual([])
})

test("申诉深链：管理员进入复核，部门经理与普通员工受限且不请求申诉列表", async ({
  page,
  request,
}) => {
  test.setTimeout(90_000)
  const { base, open } = await setupProjectManagers(request)
  const appealId = crypto.randomUUID()
  const appealRequests: string[] = []
  await page.route(`**${base}/appeals`, (route) => {
    appealRequests.push(route.request().url())
    return route.fulfill({
      json: [
        {
          id: appealId,
          request_id: crypto.randomUUID(),
          item_id: crypto.randomUUID(),
          employee_id: crypto.randomUUID(),
          reason: "合成申诉原因",
          status: "open",
          created_at: new Date().toISOString(),
          resolved_at: null,
          resolution_note: null,
          employee_name: "合成申诉员工",
          capability_name: "合成能力",
          before_level: "L1",
          before_statement: "合成旧陈述",
          after_level: "L3",
          after_statement: "合成新陈述",
          employee_feedback: "合成审批前反馈",
        },
      ],
    })
  })

  await open(page, "admin", "/admin/appeals")
  await expect(page).toHaveURL("/reviews?type=appeals")
  await expect(page.getByTestId("summary-card-appeals")).toHaveAttribute(
    "aria-current",
    "page",
  )
  await expect(page.getByTestId("appeals-admin-only")).toHaveCount(0)
  await queueRow(page, "appeal", appealId)
    .getByRole("button", { name: "合成申诉员工", exact: false })
    .first()
    .click()
  const drawer = page.getByRole("dialog")
  await expect(drawer).toContainText("申诉原因：合成申诉原因")
  // Version comparison, employee feedback and the privacy boundary; the reason shows once.
  for (const text of ["合成旧陈述", "合成新陈述", "合成审批前反馈"])
    await expect(drawer).toContainText(text)
  await expect(drawer.getByTestId("appeal-privacy-note")).toBeVisible()
  await expect(drawer.getByText("申诉原因：合成申诉原因")).toHaveCount(1)
  await drawer.getByLabel("处理说明").fill("合成处理说明")
  await expect(
    drawer.getByRole("button", { name: "维持原决定", exact: true }),
  ).toBeDisabled()
  await drawer.getByTestId("appeal-confirm-check").check()
  await expect(
    drawer.getByRole("button", { name: "维持原决定", exact: true }),
  ).toBeEnabled()
  expect(appealRequests.length).toBeGreaterThan(0)

  for (const code of ["A", "C"]) {
    appealRequests.length = 0
    await open(page, code, "/admin/appeals")
    await expect(page).toHaveURL("/reviews?type=appeals")
    await expect(page.getByTestId("appeals-admin-only")).toContainText(
      "申诉复核仅企业管理员可处理",
    )
    await expect(queueRow(page, "appeal", appealId)).toHaveCount(0)
    await expect(page.getByText("合成申诉原因")).toHaveCount(0)
    expect(appealRequests).toEqual([])
  }
})
