import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test"
import type { EmployeeAccount, WorkloadPublic } from "../src/client"
import { expectEnglishCopy } from "./utils/copy"

test.use({
  storageState: { cookies: [], origins: [] },
  viewport: { width: 1440, height: 900 },
})

const TEST_PASSWORD = "synthetic-capacity-i18n-2026"

interface RosterRow {
  code: string
  name: string
  dept: string
  managerCode?: string
}

interface OrgFixture {
  admin: { org_id: string; access_token: string }
  base: string
  accounts: EmployeeAccount[]
  tokens: Map<string, string>
  api: (
    url: string,
    token?: string,
    data?: object,
    method?: string,
  ) => Promise<any>
  open: (token: string, path: string) => Promise<void>
}

async function setupEnglishCapacityOrg(
  page: Page,
  request: APIRequestContext,
  orgName: string,
  rows: RosterRow[],
  options: {
    enabled?: boolean
    managerCodes?: string[]
    capabilities?: Array<{ key: string; name: string; category: string }>
  } = {},
): Promise<OrgFixture> {
  await page.addInitScript(() => {
    localStorage.setItem("locale", "en")
  })

  const api = async (
    url: string,
    token?: string,
    data?: object,
    method = data ? "POST" : "GET",
  ) => {
    const response = await request.fetch(url, {
      method,
      data,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    expect(
      response.ok(),
      `${method} ${url}: ${await response.text()}`,
    ).toBeTruthy()
    return response.headers()["content-type"]?.includes("application/json")
      ? response.json()
      : null
  }

  const setup = await api("/api/v1/private/setup-tokens", undefined, {
    purpose: "new_org",
  })
  const admin = await api("/api/v1/setup/initialize", undefined, {
    token: setup.token,
    org_name: orgName,
    admin_username: `cap-i18n-${crypto.randomUUID()}@example.com`,
    admin_password: TEST_PASSWORD,
  })
  await api(
    "/api/v1/users/me/preferences",
    admin.access_token,
    { preferred_locale: "en" },
    "PATCH",
  )

  const base = `/api/v1/orgs/${admin.org_id}`
  const csv = [
    "工号,姓名,部门,上级工号,邮箱",
    ...rows.map(
      (row) =>
        `${row.code},${row.name},${row.dept},${row.managerCode ?? ""},${row.code.toLowerCase()}-${crypto.randomUUID()}@example.com`,
    ),
  ].join("\n")
  const roster = await request.post(`${base}/roster/imports`, {
    headers: { Authorization: `Bearer ${admin.access_token}` },
    multipart: {
      file: {
        name: "roster.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(csv),
      },
    },
  })
  expect(roster.ok(), await roster.text()).toBeTruthy()
  const preview = await roster.json()
  await api(`${base}/roster/imports/${preview.id}/apply`, admin.access_token, {
    base_revision: preview.base_revision,
  })
  await api(`${base}/accounts/issue`, admin.access_token, {})
  const accounts: EmployeeAccount[] = (
    await api(`${base}/accounts`, admin.access_token)
  ).data
  const byCode = (code: string) =>
    accounts.find((account) => account.employee_code === code)!

  for (const code of options.managerCodes ?? []) {
    const account = byCode(code)
    await api(`${base}/role-grants`, admin.access_token, {
      user_id: account.account!.user_id,
      role: "dept_manager",
      department_id: account.department!.id,
    })
  }

  if (options.capabilities?.length) {
    await api(`${base}/capabilities/versions`, admin.access_token, {
      expected_version: 0,
      definitions: options.capabilities.map((cap) => ({
        key: cap.key,
        name: cap.name,
        category: cap.category,
        description: `${cap.name} capability`,
        level_rubric: {
          levels: [
            {
              key: "routine",
              label: "Routine",
              description: "Independent execution",
            },
          ],
        },
      })),
    })
  }

  if (options.enabled) {
    await api(
      `${base}/capacity-settings`,
      admin.access_token,
      { enabled: true },
      "PUT",
    )
  }

  const tokens = new Map<string, string>()
  for (const row of rows) {
    const account = byCode(row.code)
    const reset = await api(
      `${base}/accounts/${account.account!.user_id}/reset-password`,
      admin.access_token,
      {},
    )
    const login = await request.post("/api/v1/login/access-token", {
      form: { username: reset.username, password: reset.initial_password },
    })
    expect(login.ok()).toBeTruthy()
    const changed = await api(
      "/api/v1/users/me/password",
      (await login.json()).access_token,
      {
        current_password: reset.initial_password,
        new_password: TEST_PASSWORD,
      },
      "PATCH",
    )
    await api(
      "/api/v1/users/me/preferences",
      changed.access_token,
      { preferred_locale: "en" },
      "PATCH",
    )
    tokens.set(row.code, changed.access_token)
  }

  const open = async (token: string, path: string) => {
    await page.goto("/login")
    await page.evaluate(
      ({ authToken, orgId }) => {
        localStorage.setItem("access_token", authToken)
        localStorage.setItem("current_org_id", orgId)
        localStorage.setItem("locale", "en")
      },
      { authToken: token, orgId: admin.org_id },
    )
    await page.goto(path)
  }

  return { admin, base, accounts, tokens, api, open }
}

function nextWeekdayIso(minDaysAhead = 1): string {
  const date = new Date()
  date.setUTCDate(date.getUTCDate() + minDaysAhead)
  while (date.getUTCDay() === 0 || date.getUTCDay() === 6) {
    date.setUTCDate(date.getUTCDate() + 1)
  }
  return date.toISOString().slice(0, 10)
}

test("capacity settings, forecast policies, team workload, my workload, borrows disabled, and approvals render in English", async ({
  page,
  request,
}) => {
  test.setTimeout(120000)
  const fixture = await setupEnglishCapacityOrg(
    page,
    request,
    "Synthetic Capacity Org",
    [
      { code: "M", name: "Bob Lead", dept: "Engineering" },
      { code: "E", name: "Carol Dev", dept: "Engineering", managerCode: "M" },
    ],
    { enabled: false, managerCodes: ["M"] },
  )

  // Disabled state copy
  await fixture.open(fixture.tokens.get("E")!, "/capacity")
  await expect(
    page.getByText(
      "Planning and workload features are not enabled. Contact your organization administrator to enable them.",
    ),
  ).toBeVisible()
  await expectEnglishCopy(page)

  // Admin: capacity settings + forecast policy & fluctuation event validation
  await fixture.open(fixture.admin.access_token, "/admin/rules?tab=capacity")
  const settingsForm = page.getByRole("form", {
    name: "Capacity and demand rules",
  })
  await expect(settingsForm).toBeVisible()
  await settingsForm
    .getByRole("checkbox", { name: "Enable planning & workload features" })
    .check()
  await settingsForm
    .getByLabel("Default recommended allocation cap (quota %)")
    .fill("40")
  await expect(settingsForm).toContainText(
    "Please enter an integer percentage between 50 and 100.",
  )
  await expect(
    settingsForm.getByRole("button", { name: "Save settings", exact: true }),
  ).toBeDisabled()
  await settingsForm
    .getByLabel("Default recommended allocation cap (quota %)")
    .fill("80")
  await expect(settingsForm).toContainText("Reserved elastic buffer: 20%")
  await expect(
    settingsForm.getByRole("button", { name: "Save settings", exact: true }),
  ).toBeEnabled()
  await settingsForm
    .getByRole("button", { name: "Save settings", exact: true })
    .click()
  await expect(settingsForm.getByRole("status")).toContainText(
    "Capacity and demand rules saved.",
  )
  await expectEnglishCopy(settingsForm)

  const policySection = page.getByRole("region", {
    name: "Forecast policy configuration",
  })
  const eventSection = page.getByRole("region", {
    name: "Business fluctuation events",
  })
  await expect(policySection).toBeVisible()
  await expect(eventSection).toContainText(
    "No current or upcoming business fluctuation events.",
  )
  await expectEnglishCopy(policySection)
  await expectEnglishCopy(eventSection)

  await eventSection
    .getByRole("button", { name: "Add Event", exact: true })
    .click()
  const addEventForm = eventSection.getByRole("form", { name: "Add Event" })
  await expect(addEventForm).toBeVisible()
  await addEventForm.getByLabel("Event title").fill("   ")
  await addEventForm.getByLabel("Modifier value").fill("0.5")
  await addEventForm.getByLabel("Reason").fill("Peak season")
  await addEventForm
    .getByRole("button", { name: "Save Event", exact: true })
    .click()
  await expect(addEventForm).toContainText(
    "Event title must be 1–100 characters.",
  )
  await expectEnglishCopy(addEventForm)
  await addEventForm
    .getByRole("button", { name: "Cancel", exact: true })
    .first()
    .click()

  // Manager: Team Workload Gantt, legend, toolbar layout, drawers, borrows disabled, mobile view
  await fixture.open(fixture.tokens.get("M")!, "/capacity?tab=team")
  await expect(page).toHaveTitle("Plan - OrgPace")
  const gantt = page.getByRole("table", {
    name: "Team workload, sorted by department and name",
  })
  await expect(gantt).toBeVisible()
  await page
    .getByRole("button", { name: "Team workload guide and legend" })
    .click()
  await expect(
    page.getByText(
      "Shows effort reference for the next 8 weeks. Actual commitment is subject to the department manager's reply.",
    ),
  ).toBeVisible()
  await expectEnglishCopy(page)
  await page.keyboard.press("Escape")
  await expect(
    page.getByRole("list", { name: "Gantt chart legend" }),
  ).toContainText("Time off / Unavailable")
  await expect(gantt).toContainText("Bob Lead")
  await expect(gantt).toContainText("Carol Dev")

  // Verify 1440x900 desktop toolbar fits cleanly without horizontal overflow or clipped controls
  const overflow = await page.evaluate(
    () =>
      document.documentElement.scrollWidth -
      document.documentElement.clientWidth,
  )
  expect(overflow).toBeLessThanOrEqual(1)
  for (const label of [
    "Prev",
    "This Week",
    "Next",
    "Policies & Events",
    "Refresh Forecasts",
    "Carry Over",
  ]) {
    const box = await page
      .getByRole("button", { name: label, exact: true })
      .boundingBox()
    expect(box, `Missing bounding box for ${label}`).not.toBeNull()
    expect(box!.x).toBeGreaterThanOrEqual(0)
    expect(box!.x + box!.width).toBeLessThanOrEqual(1440)
    expect(box!.height).toBeGreaterThanOrEqual(24)
  }
  await expectEnglishCopy(page)

  // Open Forecast Policy drawer from Team Workload
  await page
    .getByRole("button", { name: "Policies & Events", exact: true })
    .click()
  const policyDrawer = page.getByRole("dialog", { name: "Policies & Events" })
  await expect(policyDrawer).toContainText("Hierarchical Forecast Policies")
  await expectEnglishCopy(policyDrawer)
  await policyDrawer.press("Escape")

  // Set a confirmed week on Team Workload and verify percentage + Carry Over dialog
  await gantt
    .getByRole("row")
    .filter({ hasText: "Carol Dev" })
    .getByRole("button", { name: "Set", exact: true })
    .click()
  const editDrawer = page.getByRole("dialog", {
    name: "Set Weekly Workload · Carol Dev",
  })
  await expect(editDrawer).toBeVisible()
  await editDrawer.getByLabel("Off-platform work (%)").fill("50")
  await expectEnglishCopy(editDrawer)
  await editDrawer
    .getByRole("button", { name: "Save Settings", exact: true })
    .click()
  await expect(editDrawer).toBeHidden()
  await expect(gantt).toContainText("50%")

  await page.getByRole("button", { name: "Carry Over", exact: true }).click()
  const carryDialog = page.getByRole("dialog", {
    name: "Carry Over Previous Configuration",
  })
  await expect(carryDialog).toContainText("Carol Dev")
  await expectEnglishCopy(carryDialog)
  await carryDialog.getByRole("button", { name: "Cancel", exact: true }).click()

  // Disabled cross-department borrows page
  await page.goto("/capacity?tab=borrows")
  await expect(
    page.getByRole("region", { name: "Cross-department borrowing disabled" }),
  ).toContainText("Cross-department borrowing is currently disabled")
  await expect(
    page.getByRole("link", { name: "View Outgoing Demands" }),
  ).toBeVisible()
  await expectEnglishCopy(page)

  // Read-only Outgoing Demands & Project List views in English
  await page.getByRole("link", { name: "View Outgoing Demands" }).click()
  await expect(page).toHaveURL(/\/capacity\?tab=outgoing/)
  await expect(
    page.getByRole("region", { name: "Outgoing demands" }),
  ).toContainText("Pending Target Dept")
  await page.getByRole("button", { name: "List", exact: true }).click()
  await expect(
    page.getByRole("region", { name: "Outgoing demands" }),
  ).toContainText("No outgoing demands yet.")
  await expectEnglishCopy(page)

  await page.goto("/capacity?tab=projects")
  await expect(
    page.getByRole("region", { name: "Project list" }),
  ).toContainText("No project demands yet.")
  await expectEnglishCopy(page)

  // Mobile Team Workload layout
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto("/capacity?tab=team")
  await expect(
    page
      .getByRole("article", { name: "Carol Dev" })
      .getByText("Swipe horizontally to view 8-week schedule"),
  ).toBeVisible()
  await expectEnglishCopy(page)
  await page.setViewportSize({ width: 1440, height: 900 })

  // Employee: My Workload, compliance notice, time-off registration, adjustment request
  await fixture.open(fixture.tokens.get("E")!, "/capacity?tab=mine")
  await expect(
    page.getByRole("heading", { name: "My Workload", exact: true }),
  ).toBeVisible()
  await page.getByRole("button", { name: "Workload data guide" }).click()
  await expect(
    page.getByText(
      "Workload data is for reference only and is not used for performance evaluation or ranking.",
    ),
  ).toBeVisible()
  await expectEnglishCopy(page)
  await page.keyboard.press("Escape")
  await expect(
    page.getByRole("region", { name: "Adjustment request history" }),
  ).toContainText("No adjustment requests yet.")
  await expectEnglishCopy(page)

  const leaveDate = nextWeekdayIso(2)
  await page.getByRole("button", { name: "Time off", exact: true }).click()
  const leaveDrawer = page.getByRole("dialog", { name: "Time Off" })
  await leaveDrawer.getByLabel("Start date", { exact: true }).fill(leaveDate)
  await leaveDrawer.getByLabel("End date", { exact: true }).fill(leaveDate)
  await leaveDrawer
    .getByRole("button", { name: "Submit time off", exact: true })
    .click()
  await expect(leaveDrawer).toBeHidden()
  await expect(
    page.getByText(
      "Time off recorded. Your department manager has been notified and available capacity for the week is updated.",
    ),
  ).toBeVisible()
  await expectEnglishCopy(page)

  await page
    .getByRole("button", { name: "Request adjustment", exact: true })
    .click()
  const adjustDrawer = page.getByRole("dialog", { name: "Request Adjustment" })
  await expect(adjustDrawer).toContainText(
    "Will be sent to Bob Lead for approval",
  )
  await adjustDrawer.getByLabel("Requested workload (%)").fill("75")
  await adjustDrawer.getByLabel("Reason").fill("Off-platform client onboarding")
  await expectEnglishCopy(adjustDrawer)
  await adjustDrawer
    .getByRole("button", { name: "Submit request", exact: true })
    .click()
  await expect(adjustDrawer).toBeHidden()
  await expect(
    page.getByRole("region", { name: "Adjustment request history" }),
  ).toContainText("An adjustment request is currently pending approval.")

  // Manager: /capacity?tab=approvals redirects to /reviews?type=workload and handles adjustment approvals
  await fixture.open(fixture.tokens.get("M")!, "/capacity?tab=approvals")
  await page.waitForURL(/\/reviews\?type=workload/)
  const approvalsRegion = page.getByRole("region", {
    name: "Pending workload adjustment requests",
  })
  await expect(approvalsRegion).toContainText("Carol Dev · Requested 75%")
  await expectEnglishCopy(approvalsRegion)
  await approvalsRegion.getByText("Review", { exact: true }).click()
  await expectEnglishCopy(approvalsRegion)
  await approvalsRegion
    .getByRole("button", { name: "Approve", exact: true })
    .click()
  await expect(
    page.getByText("No pending workload adjustment approvals"),
  ).toBeVisible()
})

test("team workload gantt timeline and details update borrow/hold labels on live locale switch without remount", async ({
  page,
  request,
}) => {
  test.setTimeout(120000)
  const fixture = await setupEnglishCapacityOrg(
    page,
    request,
    "Synthetic Live Locale Org",
    [{ code: "M", name: "Alice Lead", dept: "Engineering" }],
    { enabled: true, managerCodes: ["M"] },
  )
  const manager = fixture.accounts.find((a) => a.employee_code === "M")!
  const weeks = Array.from({ length: 8 }, (_, index) => {
    const date = new Date(Date.UTC(2027, 0, 4 + index * 7))
    return {
      week_start: date.toISOString().slice(0, 10),
      capacity_percent: 100,
      other_percent: 0,
      platform_percent: index === 0 ? 35 : 0,
      hold_percent: index === 0 ? 10 : 0,
      holds: [],
      status: "confirmed" as const,
      confirmed_at: "2027-01-01T00:00:00Z",
      legacy_start: false,
    }
  })
  const identicalWorkloadPayload: { data: WorkloadPublic[]; count: number } = {
    count: 1,
    data: [
      {
        employee_id: manager.id,
        employee_name: "Alice Lead",
        department_id: manager.department!.id,
        department_name: manager.department!.name,
        jira_task_count: 0,
        base_percent: 0,
        platform_percent: 35,
        confirmed_percent: 35,
        band: "available",
        correction_pending: {},
        last_confirmed: null,
        weeks,
        unavailabilities: [],
        assignments: [
          {
            id: "a-synth",
            demand_id: "d-1",
            title: "Synthetic",
            capability_name: "Delivery",
            requesting_department_name: "Sales",
            kind: "borrow",
            allocation_percent: 25,
            start_date: "2027-01-04",
            due_date: "2027-01-08",
            legacy_start: true,
          },
        ],
        holds: [
          {
            proposal_id: "p-synth",
            demand_id: "d-2",
            title: "Synthetic hold",
            capability_name: "Delivery",
            requesting_department_name: "Ops",
            is_borrow: false,
            allocation_percent: 10,
            start_date: "2027-01-04",
            end_date: "2027-01-08",
            expires_at: "2027-01-08T10:00:00Z",
          },
        ],
      },
    ],
  }

  await page.route(
    `**/api/v1/orgs/${fixture.admin.org_id}/capacity/workloads*`,
    (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(identicalWorkloadPayload),
      }),
  )

  await fixture.open(fixture.tokens.get("M")!, "/capacity?tab=team")
  await page.getByTestId("language-switch-zh-CN").click()
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-CN")

  const ganttZh = page.getByRole("table", {
    name: "团队负荷，按部门、姓名排序",
  })
  await expect(ganttZh).toContainText("借调 · Synthetic · 25%")
  await expect(ganttZh).toContainText("暂留 · Synthetic hold · 10%")

  await ganttZh.getByRole("button", { name: /借调 · Synthetic/ }).click()
  const drawerZh = page.getByRole("dialog", {
    name: "负荷明细 · Alice Lead",
  })
  await expect(drawerZh).toContainText("开始日期未确认")
  await expect(drawerZh).toContainText("待确认，到期：")

  // Switch zh-CN -> en without page reload; backend returns the exact same JSON payload.
  await page.getByTestId("language-switch-en").click()
  await expect(page.locator("html")).toHaveAttribute("lang", "en")

  const ganttEn = page.getByRole("table", {
    name: "Team workload, sorted by department and name",
  })
  await expect(ganttEn).toContainText("Borrow · Synthetic · 25%")
  await expect(ganttEn).toContainText("Hold · Synthetic hold · 10%")
  await expect(ganttEn).not.toContainText("借调 ·")
  await expect(ganttEn).not.toContainText("暂留 ·")

  const drawerEn = page.getByRole("dialog", {
    name: "Workload Details · Alice Lead",
  })
  await expect(drawerEn).toContainText("Start date unconfirmed")
  await expect(drawerEn).toContainText("Pending confirmation, expires:")
  await expect(drawerEn).not.toContainText("开始日期未确认")
  await expect(drawerEn).not.toContainText("待确认，到期：")

  // Switch en -> zh-CN without reload to verify bidirectional updates.
  await page.getByTestId("language-switch-zh-CN").click()
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-CN")
  await expect(ganttZh).toContainText("借调 · Synthetic · 25%")
  await expect(ganttZh).toContainText("暂留 · Synthetic hold · 10%")
  await expect(drawerZh).toContainText("开始日期未确认")
  await expect(drawerZh).toContainText("待确认，到期：")
})
