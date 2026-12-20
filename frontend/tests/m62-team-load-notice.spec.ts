import { expect, test } from "@playwright/test"
import type { EmployeeAccount } from "../src/client"

test.use({ storageState: { cookies: [], origins: [] } })

test("经理在团队负荷页看到当前参考和正式答复的口径说明", async ({
  page,
  request,
}) => {
  const password = "synthetic-m62-notice-password-2026"
  const api = async (
    url: string,
    data: object,
    token?: string,
    method = "POST",
  ) => {
    const response = await request.fetch(url, {
      method,
      data,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    expect(response.ok(), await response.text()).toBeTruthy()
    return response.json()
  }
  const setup = await api("/api/v1/private/setup-tokens", {
    purpose: "new_org",
  })
  const admin = await api("/api/v1/setup/initialize", {
    token: setup.token,
    org_name: "合成口径企业",
    admin_username: `${crypto.randomUUID()}@example.com`,
    admin_password: password,
  })
  const base = `/api/v1/orgs/${admin.org_id}`
  const root = admin.access_token
  await api(`${base}/capacity-settings`, { enabled: true }, root, "PUT")
  const roster = await request.post(`${base}/roster/imports`, {
    headers: { Authorization: `Bearer ${root}` },
    multipart: {
      file: {
        name: "roster.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(
          `工号,姓名,部门,上级工号,邮箱\nM,合成口径经理,研发,,m-${crypto.randomUUID()}@example.com\n`,
        ),
      },
    },
  })
  expect(roster.ok()).toBeTruthy()
  const preview = await roster.json()
  await api(
    `${base}/roster/imports/${preview.id}/apply`,
    { base_revision: preview.base_revision },
    root,
  )
  const issued = await request.post(`${base}/accounts/issue`, {
    headers: { Authorization: `Bearer ${root}` },
    data: {},
  })
  expect(issued.ok()).toBeTruthy()
  const response = await request.get(`${base}/accounts`, {
    headers: { Authorization: `Bearer ${root}` },
  })
  expect(response.ok()).toBeTruthy()
  const accounts: EmployeeAccount[] = (await response.json()).data
  const manager = accounts.find((row) => row.employee_code === "M")!
  await api(
    `${base}/role-grants`,
    {
      user_id: manager.account!.user_id,
      role: "dept_manager",
      department_id: manager.department!.id,
    },
    root,
  )
  const reset = await api(
    `${base}/accounts/${manager.account!.user_id}/reset-password`,
    {},
    root,
  )
  const login = await request.post("/api/v1/login/access-token", {
    form: { username: reset.username, password: reset.initial_password },
  })
  expect(login.ok()).toBeTruthy()
  const changed = await api(
    "/api/v1/users/me/password",
    { current_password: reset.initial_password, new_password: password },
    (await login.json()).access_token,
    "PATCH",
  )
  await page.goto("/login")
  await page.evaluate(
    ({ token, orgId }) => {
      localStorage.setItem("access_token", token)
      localStorage.setItem("current_org_id", orgId)
    },
    { token: changed.access_token, orgId: admin.org_id },
  )
  await page.goto("/capacity")
  await page.getByRole("link", { name: "团队负荷", exact: true }).click()
  const help = page.getByRole("button", { name: "团队负荷说明和图例" })
  await help.click()
  await expect(page.getByRole("tooltip")).toContainText(
    "展示未来 8 周的投入参考，实际承接以部门经理答复为准。",
  )
  await help.press("Escape")
  const chart = page.getByRole("table", { name: "团队负荷，按部门、姓名排序" })
  const dates = chart.locator("thead time")
  await expect(dates).toHaveCount(8)
  const current = (await dates.first().getAttribute("datetime"))!
  const shift = (weeks: number) => {
    const date = new Date(current)
    date.setUTCDate(date.getUTCDate() + 7 * weeks)
    return date.toISOString().slice(0, 10)
  }
  await page.getByRole("button", { name: "上一期" }).click()
  await expect(dates.first()).toHaveAttribute("datetime", shift(-1))
  await expect(chart.getByText("本周", { exact: true })).toBeVisible()
  await page.getByRole("button", { name: "回到本周" }).click()
  await expect(dates.first()).toHaveAttribute("datetime", current)
  await page.getByRole("button", { name: "下一期" }).click()
  await expect(dates.first()).toHaveAttribute("datetime", shift(1))
  await expect(page).toHaveURL(new RegExp(`week=${shift(1)}`))
  await page.reload()
  await expect(dates.first()).toHaveAttribute("datetime", shift(1))
  // NERE-2883: jump to any date; keyboard opens straight to the date input, Escape returns focus
  const picker = page.getByRole("button", { name: /选择起始周/ })
  await picker.press("Enter")
  const jumpInput = page.getByLabel("跳转到日期")
  await expect(jumpInput).toBeFocused()
  await page.keyboard.press("Escape")
  await expect(picker).toBeFocused()
  // a Wednesday snaps to its Monday
  await picker.click()
  const wednesday = new Date(shift(5))
  wednesday.setUTCDate(wednesday.getUTCDate() + 2)
  await jumpInput.fill(wednesday.toISOString().slice(0, 10))
  await page.getByRole("button", { name: "跳转", exact: true }).click()
  await expect(dates.first()).toHaveAttribute("datetime", shift(5))
  await page.getByRole("button", { name: "回到本周" }).click()
  await expect(page).not.toHaveURL(/week=/)
  await expect(chart.getByText("本周", { exact: true })).toBeVisible()

  // NERE-2883: 第 6 列注入已确认 110% 红格；外部脱敏部门仅在全量视图出现
  let injectOverload = true
  await page.route(/\/capacity\/workloads(\?|$)/, async (route) => {
    const response = await route.fetch()
    const payload = await response.json()
    payload.data = payload.data.map((row: { weeks: object[] }) => ({
      ...row,
      weeks: row.weeks.map((week, index) =>
        injectOverload && index === 5
          ? {
              ...week,
              status: "confirmed",
              other_percent: 110,
              platform_percent: 0,
              capacity_percent: 100,
              confirmed_at: new Date().toISOString(),
              load_state: undefined,
            }
          : week,
      ),
    }))
    payload.redacted_department_summaries = [
      {
        department_id: crypto.randomUUID(),
        department_name: "市场部",
        department_path: ["市场中心", "市场部"],
        employee_count: 12,
        load_min_percent: 40,
        load_max_percent: 65,
        available_borrow_count: 3,
        manager_approval_required: true,
      },
    ]
    await route.fulfill({ response, json: payload })
  })
  await page.goto("/capacity?tab=team")
  const lockedRows = page.getByTestId("redacted-dept-row")
  await expect(lockedRows).toHaveCount(1)
  const columnButton = chart.getByRole("button", {
    name: /超负荷 1 人，点击只看这些人/,
  })
  await expect(columnButton).toHaveCount(1)
  await expect(
    page.getByRole("button", { name: "只看超负荷（1）" }),
  ).toBeVisible()
  await columnButton.click()
  await expect(page).toHaveURL(/overloadWeek=/)
  await expect(
    page.getByRole("button", { name: /^只看超负荷 · .+ 周 1 人 ✕$/ }),
  ).toBeVisible()
  await expect(chart.getByTestId("dept-group-header")).toContainText(
    "周 超负荷 1 人",
  )
  await expect(lockedRows).toHaveCount(0)
  await expect(page.getByText("外部部门已隐藏（筛选中）")).toBeVisible()
  await expect(page.getByText("范围内暂无员工")).toHaveCount(0)
  await page.reload()
  await expect(columnButton).toHaveAttribute("aria-pressed", "true")
  await columnButton.click()
  await expect(page).not.toHaveURL(/overloadWeek=/)
  await expect(lockedRows).toHaveCount(1)

  // 无人超负荷：明确空态，不是泛化的“范围内暂无员工”，可一键清除
  injectOverload = false
  await page.reload()
  await page.getByRole("button", { name: "只看超负荷（0）" }).click()
  await expect(page.getByTestId("overload-empty-state")).toContainText(
    "没有人超负荷",
  )
  await expect(page.getByText("范围内暂无员工")).toHaveCount(0)
  await expect(lockedRows).toHaveCount(0)
  await page.getByRole("button", { name: "清除筛选" }).click()
  await expect(page.getByTestId("overload-empty-state")).toHaveCount(0)
  await expect(lockedRows).toHaveCount(1)
})
