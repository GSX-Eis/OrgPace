import { expect, test } from "@playwright/test"
import type { DemandPublic } from "../src/client"
import { setupProjectManagers } from "./utils/projects"

test.use({ storageState: { cookies: [], origins: [] } })

const demandInput = {
  capability_key: "delivery",
  headcount: 1,
  allocation_percent: 30,
  window_start: "2026-12-01",
  window_end: "2026-12-31",
}

test("待审批角标汇总、分类与协作需求的角色入口", async ({ page, request }) => {
  test.setTimeout(90_000)
  const { base, departments, open } = await setupProjectManagers(request)
  const demand: DemandPublic = {
    ...demandInput,
    id: crypto.randomUUID(),
    requesting_department_id: departments.A,
    target_department_id: departments.B,
    capability_name: "合成交付",
    description: "合成待答复需求",
    status: "submitted",
    revision: 1,
    created_at: "2026-12-01T00:00:00Z",
    can_reply: true,
  }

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
  await page.route(`**${base}/capacity/borrow-requests?mine=false`, (route) =>
    route.fulfill({
      json: [
        {
          id: "pending",
          status: "pending_selection",
          description: "合成待选人借调",
          borrower_department: "合成借入部门",
          capability_name: "合成交付",
        },
        { id: "done", status: "selected" },
      ],
    }),
  )
  await page.route(`**${base}/me/inbox?*`, (route) =>
    route.fulfill({
      json: { data: [], count: 0, unread_count: 2, pending_count: 0 },
    }),
  )
  const demandList = `**${base}/capacity/demands?*`
  const demandQueries: URLSearchParams[] = []
  await page.route(demandList, (route) => {
    demandQueries.push(new URL(route.request().url()).searchParams)
    return route.fulfill({
      json: {
        count: 1,
        data: [
          { ...demand, can_reply: true },
          {
            ...demand,
            id: crypto.randomUUID(),
            capability_name: "合成不可答复需求",
            can_reply: false,
          },
        ],
      },
    })
  })

  await open(page, "B", "/reviews")
  const rail = page.getByRole("navigation", { name: "主导航" })
  const sidebar = page.getByRole("navigation", { name: "空间导航" })
  const filters = page.getByRole("navigation", { name: "待审批类型" })
  await expect(
    rail.getByRole("link", { name: "协同 6", exact: true }),
  ).toBeVisible()
  await expect(
    sidebar.getByRole("link", { name: "待审批 4", exact: true }),
  ).toBeVisible()
  await expect(filters.getByRole("link")).toHaveText([
    "全部4",
    "画像变更1",
    "负荷与延期1",
    "协作需求1",
    "借调确认1",
  ])
  expect(demandQueries).toHaveLength(1)
  const [query] = demandQueries
  expect(query.get("side")).toBe("incoming")
  expect(query.has("status")).toBe(false)
  expect(query.get("actionable_only")).toBe("true")
  expect(query.get("limit")).toBe("100")
  expect(query.has("skip")).toBe(false)
  await expect(page.getByText("合成不可答复需求")).toHaveCount(0)
  await expect(page.getByText("合成画像员工", { exact: false })).toBeVisible()
  await expect(
    page.getByText("外部 AI（MCP） · 合成外部客户端", { exact: true }),
  ).toBeVisible()
  await expect(page.getByText("合成调整员工", { exact: false })).toBeVisible()
  await expect(
    page.locator("summary").filter({ hasText: "合成待选人借调" }),
  ).toBeVisible()

  await filters.getByRole("link", { name: /^协作需求/ }).click()
  await expect(page).toHaveURL("/reviews?type=demand")
  await expect(
    filters.getByRole("link", { name: /^协作需求/ }),
  ).toHaveAttribute("aria-current", "page")
  await expect(page.getByRole("region", { name: "画像变更" })).toHaveCount(0)
  const details = page.getByRole("link", { name: "查看详情" })
  const simulate = page.getByRole("link", { name: "用助手拟定方案" })
  const demandPath = `/capacity?tab=incoming&demand=${demand.id}`
  await expect(details).toHaveAttribute("href", demandPath)
  await simulate.click()
  await expect(page).toHaveURL(/\/assistant\?mode=personal&prompt=/)
  const prompt = new URL(page.url()).searchParams.get("prompt")
  expect(prompt).toContain(demand.id)
  expect(prompt).toContain("合成交付")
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
