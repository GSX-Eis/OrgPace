import { expect, test } from "@playwright/test"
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
  const rail = page.getByRole("navigation", { name: "主导航" })
  const sidebar = page.getByRole("navigation", { name: "空间导航" })
  const filters = page.getByRole("navigation", { name: "待审批类型" })
  await expect(
    rail.getByRole("link", { name: "协同 4", exact: true }),
  ).toBeVisible()
  await expect(
    sidebar.getByRole("link", { name: "待审批 2", exact: true }),
  ).toBeVisible()
  await expect(filters.getByRole("link")).toHaveText([
    "全部2",
    "画像变更1",
    "负荷与延期1",
  ])
  await expect(page.getByText("合成画像员工", { exact: false })).toBeVisible()
  await expect(
    page.getByText("外部 AI（MCP） · 合成外部客户端", { exact: true }),
  ).toBeVisible()
  await expect(page.getByText("合成调整员工", { exact: false })).toBeVisible()

  await filters.getByRole("link", { name: /^负荷与延期/ }).click()
  await expect(page).toHaveURL("/reviews?type=workload")
  await expect(
    filters.getByRole("link", { name: /^负荷与延期/ }),
  ).toHaveAttribute("aria-current", "page")
  await expect(page.getByRole("region", { name: "画像变更" })).toHaveCount(0)

  for (const legacyType of ["demand", "borrow"]) {
    await page.goto(`/reviews?type=${legacyType}`)
    await expect(filters.getByRole("link", { name: /^全部/ })).toHaveAttribute(
      "aria-current",
      "page",
    )
    await expect(page.getByText("合成画像员工", { exact: false })).toBeVisible()
    await expect(page.getByText("合成调整员工", { exact: false })).toBeVisible()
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
  await expect(page.getByText("暂无待审批事项", { exact: true })).toBeVisible()
  await expect(page.getByText("正在加载")).toHaveCount(0)
  expect(reviewRequests).toEqual([])

  await open(page, "C", "/reviews?type=profile")
  await expect(page.getByText("0 条待审批", { exact: true })).toBeVisible()
  await expect(page.getByText("正在加载")).toHaveCount(0)
  expect(reviewRequests).toEqual([])
})
