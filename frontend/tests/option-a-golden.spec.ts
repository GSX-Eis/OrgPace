import { expect, type Page, test } from "@playwright/test"
import { mockCompletedSetup } from "./utils/adminAssistant"
import { logInUser } from "./utils/user"

// Golden journey for PROP-20261215-002 Option A: Cmd+K, G-then-X, live admin bar, dual resolution.
test.use({ storageState: { cookies: [], origins: [] } })

const ACCOUNTS = {
  org_admin: "admin@demo.example.com",
  dept_manager: "manager.platform@demo.example.com",
  employee: "employee.platform@demo.example.com",
} as const
const VIEWPORTS = [
  { width: 1440, height: 900 },
  { width: 1024, height: 768 },
]
const OUT_OF_SCOPE = "00000000-0000-0000-0000-0000000000e0"

async function signIn(page: Page, role: keyof typeof ACCOUNTS) {
  await mockCompletedSetup(page)
  await page.route("**/admin/policy-impact", (route) =>
    route.fulfill({
      json: {
        active_employees_count: 37,
        department_count: 6,
        department_depth: 2,
        active_projects_count: 3,
      },
    }),
  )
  await logInUser(page, ACCOUNTS[role], process.env.DEMO_USER_PASSWORD!)
  await page.goto("/inbox")
  await expect(page.getByTestId("cmdk-topbar-trigger")).toBeVisible()
}

function watchErrors(page: Page) {
  const errors: string[] = []
  // Chromium logs every 4xx fetch as a console error; the 403 isolation fixture below is expected.
  page.on("console", (m) => {
    if (m.type() === "error" && !m.text().startsWith("Failed to load resource"))
      errors.push(m.text())
  })
  page.on("pageerror", (e) => errors.push(e.message))
  return errors
}

const palette = (page: Page) => page.getByTestId("command-palette")
const openPalette = async (page: Page) => {
  await page.keyboard.press("Control+k")
  await expect(palette(page)).toBeVisible()
}
const noHorizontalOverflow = async (page: Page) =>
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    ),
  ).toBe(false)

test("employee: read-only palette never exposes admin entries or cross-department detail", async ({
  page,
}) => {
  await signIn(page, "employee")
  await openPalette(page)
  await expect(page.getByTestId("cmdk-readonly-notice")).toContainText(
    "严禁从命令面板直接执行高影响写操作",
  )
  for (const q of ["企业管理", "审批规则", "data-ai", "audit"]) {
    await page.getByTestId("cmdk-input").fill(q)
    await expect(page.getByTestId("cmdk-option")).toHaveCount(1)
    await expect(palette(page)).toContainText("能力词典（只读归档）")
    await expect(palette(page)).not.toContainText("进入企业管理空间")
  }
  await page.getByTestId("cmdk-input").fill("E099")
  const card = page.getByTestId("cmdk-redacted-card")
  await expect(card).toContainText("department_scoped")
  await expect(card).not.toContainText("%")
  // Keys typed into the palette input are text, never shortcuts.
  await page.getByTestId("cmdk-input").fill("gi")
  await expect(page).toHaveURL(/\/inbox$/)
  await page.keyboard.press("Escape")
  await expect(palette(page)).toBeHidden()
  // Employees cannot use G E, but G S and G L work with zero confirmation.
  await page.keyboard.press("g")
  await page.keyboard.press("e")
  await expect(page).toHaveURL(/\/inbox$/)
  await page.keyboard.press("g")
  await page.keyboard.press("s")
  await expect(page).toHaveURL(/\/plan\/schedule$/)
  await page.keyboard.press("g")
  await page.keyboard.press("l")
  await expect(page).toHaveURL(/\/capacity\?tab=mine$/)
  await expect(page.getByRole("alertdialog")).toHaveCount(0)
})

test("dept_manager: cross-department search shows only server aggregates and G E works", async ({
  page,
}) => {
  await page.route("**/capacity/workloads?*", (route) =>
    route.fulfill({
      json: {
        data: [],
        count: 0,
        redacted_department_summaries: [
          {
            department_id: "00000000-0000-0000-0000-0000000000d1",
            department_name: "测试部",
            department_path: ["测试部"],
            employee_count: 5,
            load_min_percent: 60,
            load_max_percent: 75,
            available_borrow_count: 2,
            manager_approval_required: true,
          },
        ],
      },
    }),
  )
  await page.route("**/orgs/*/employees?*", (route) =>
    new URL(route.request().url()).searchParams.get("q") === "E099"
      ? route.fulfill({ json: { data: [], count: 0 } })
      : route.fallback(),
  )
  await signIn(page, "dept_manager")
  await openPalette(page)
  const input = page.getByTestId("cmdk-input")
  await input.fill("测试部")
  const card = page.getByTestId("cmdk-redacted-card")
  await expect(card).toContainText("60–75%")
  await expect(card).toContainText("可借调 2 人")
  await input.fill("E099")
  await expect(card).toBeVisible()
  await expect(page.getByTestId("cmdk-option")).toHaveCount(0)
  await input.fill("/admin/people/E099")
  const row = page.getByTestId("cmdk-option")
  await expect(row).toContainText("/employees/E099")
  await expect(row).toContainText("受 department_scoped 隔离")
  await input.fill("/admin/model")
  await expect(row).toHaveAttribute("aria-disabled", "true")
  await expect(row).toContainText("仅企业管理员可写入")
  await input.fill("企业管理")
  await expect(palette(page)).not.toContainText("进入企业管理空间")
  await page.keyboard.press("Escape")
  // Radix restores focus only after the close animation; wait so G does not land in the input.
  await expect(palette(page)).toBeHidden()
  await page.keyboard.press("g")
  await page.keyboard.press("e")
  await expect(page).toHaveURL(/\/employees$/)
})

test("org_admin: palette enters the admin shell whose bar shows live policy-impact numbers", async ({
  page,
}) => {
  await signIn(page, "org_admin")
  await openPalette(page)
  await page.getByTestId("cmdk-input").fill("企业管理")
  await expect(palette(page)).toContainText("进入企业管理空间")
  await page.keyboard.press("ArrowDown")
  await page.keyboard.press("ArrowUp")
  await page
    .getByTestId("cmdk-option")
    .filter({ hasText: "进入企业管理空间" })
    .click()
  const bar = page.getByTestId("admin-context-bar")
  await expect(bar).toContainText("全企业 37 名员工 · 6 个部门")
  await expect(bar).not.toContainText("500 名员工")
  await openPalette(page)
  await page.getByTestId("cmdk-input").fill("/admin/model")
  await page.keyboard.press("Enter")
  await expect(page).toHaveURL(/\/admin\/data-ai\?tab=model/)
})

for (const size of VIEWPORTS) {
  test(`golden walk at ${size.width}x${size.height}: 0 console errors, 0 horizontal overflow`, async ({
    page,
  }) => {
    await page.setViewportSize(size)
    const errors = watchErrors(page)
    await page.route(
      new RegExp(
        `/api/v1/orgs/[^/]+/employees/${OUT_OF_SCOPE}/profile(\\?.*)?$`,
      ),
      (route) =>
        route.fulfill({
          status: 403,
          json: { detail: { code: "department_scoped" } },
        }),
    )
    await signIn(page, "org_admin")
    await noHorizontalOverflow(page)
    await openPalette(page)
    await noHorizontalOverflow(page)
    await page.keyboard.press("Escape")
    await page.goto("/admin/rules?tab=approval")
    await expect(page.getByTestId("admin-context-bar")).toContainText("37")
    await noHorizontalOverflow(page)
    await page.goto(`/employees/${OUT_OF_SCOPE}`)
    await expect(
      page.getByTestId("employee-department-scoped-card"),
    ).toBeVisible()
    await openPalette(page)
    await page.getByTestId("cmdk-input").fill(OUT_OF_SCOPE)
    await expect(palette(page)).not.toContainText("合成测试员工")
    await noHorizontalOverflow(page)
    expect(errors).toEqual([])
  })
}
