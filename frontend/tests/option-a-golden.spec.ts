import { expect, type Page, type Request, test } from "@playwright/test"
import { mockCompletedSetup } from "./utils/adminAssistant"
import { logInUser } from "./utils/user"

// Golden journeys for PROP-20261215-002 Option A: Cmd+K, G-then-X, live admin bar, dual resolution.
test.use({ storageState: { cookies: [], origins: [] } })

const ACCOUNTS = {
  org_admin: "admin@demo.example.com",
  dept_manager: "manager.platform@demo.example.com",
  employee: "employee.platform@demo.example.com",
} as const
type Role = keyof typeof ACCOUNTS
const OUT_OF_SCOPE = "00000000-0000-0000-0000-0000000000e0"
// Synthetic out-of-scope person whose data must never reach the DOM.
const GHOST = {
  display_name: "跨部门人员甲",
  employee_code: "E099",
  project: "幽灵项目Ω",
  load: "88%",
}
const GHOST_TEXTS = Object.values(GHOST)
// Every employee-scoped endpoint answers 403 for an out-of-scope employee.
const isolatedUrl = (id: string) =>
  new RegExp(`/api/v1/orgs/[^/]+/employees/${id}(/[^?]*)?(\\?.*)?$`)
const ISOLATED_URL = isolatedUrl(OUT_OF_SCOPE)

async function signIn(
  page: Page,
  role: Role,
  { capacity = false }: { capacity?: boolean } = {},
) {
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
  if (capacity)
    await page.route("**/orgs/*/capacity-settings", (route) =>
      route.fulfill({ json: { enabled: true } }),
    )
  // The only requests allowed to fail: the server's department_scoped answer, carrying ghost data a leaky UI would render.
  await page.route(ISOLATED_URL, (route) =>
    route.fulfill({
      status: 403,
      json: { detail: { code: "department_scoped", employee: GHOST } },
    }),
  )
  await logInUser(page, ACCOUNTS[role], process.env.DEMO_USER_PASSWORD!)
  await page.goto("/inbox")
  await expect(page.getByTestId("cmdk-topbar-trigger")).toBeVisible()
}

function watchErrors(page: Page, ...allowed: RegExp[]) {
  const errors: string[] = []
  page.on("console", (m) => {
    // The ghost fixture only ever answers 403; a real out-of-scope employee may also get a hiding 404.
    const url = m.location().url
    const fixture =
      (m.text().includes("status of 403") && ISOLATED_URL.test(url)) ||
      (/status of (403|404)/.test(m.text()) &&
        allowed.some((re) => re.test(url)))
    if (m.type() === "error" && !fixture)
      errors.push(`${m.text()} @ ${m.location().url}`)
  })
  page.on("pageerror", (e) => errors.push(e.message))
  return errors
}

function watchNavigation(page: Page) {
  const urls: string[] = []
  page.on("framenavigated", (f) => {
    if (f === page.mainFrame()) urls.push(new URL(f.url()).pathname)
  })
  return urls
}

const palette = (page: Page) => page.getByTestId("command-palette")
const input = (page: Page) => page.getByTestId("cmdk-input")
const openPalette = async (page: Page) => {
  await page.keyboard.press("Control+k")
  await expect(palette(page)).toBeVisible()
}
const closePalette = async (page: Page) => {
  await page.keyboard.press("Escape")
  // Radix restores focus only after the close animation; wait so G does not land in the input.
  await expect(palette(page)).toBeHidden()
}
const press = async (page: Page, ...keys: string[]) => {
  for (const key of keys) await page.keyboard.press(key)
}
const expectNoGhost = async (page: Page) => {
  for (const text of GHOST_TEXTS)
    await expect(page.locator("body")).not.toContainText(text)
}
const noHorizontalOverflow = async (page: Page) =>
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    ),
  ).toBe(false)
const expectIsolatedDetail = async (page: Page) => {
  await expect(page).toHaveURL(
    new RegExp(`/employees/${OUT_OF_SCOPE}(\\?tab=account)?$`),
  )
  await expect(
    page.getByTestId("employee-department-scoped-card"),
  ).toBeVisible()
  await expectNoGhost(page)
}

test("employee: own name is found, out-of-scope names show only the isolation card", async ({
  page,
}) => {
  const navigations = watchNavigation(page)
  await page.route("**/orgs/*/employees?*", (route) => {
    const q = new URL(route.request().url()).searchParams.get("q")
    return q === "合成本人"
      ? route.fulfill({
          json: {
            data: [
              { id: "self-1", display_name: "合成本人", employee_code: "E01" },
            ],
            count: 1,
          },
        })
      : q === GHOST.display_name || q === GHOST.employee_code
        ? route.fulfill({ json: { data: [], count: 0 } })
        : route.fallback()
  })
  await signIn(page, "employee", { capacity: true })
  navigations.length = 0
  await openPalette(page)
  await expect(page.getByTestId("cmdk-readonly-notice")).toContainText(
    "严禁从命令面板直接执行高影响写操作",
  )
  for (const q of ["企业管理", "审批规则", "data-ai", "audit"]) {
    await input(page).fill(q)
    await expect(page.getByTestId("cmdk-option")).toHaveCount(1)
    await expect(palette(page)).toContainText("能力词典（只读归档）")
    await expect(palette(page)).not.toContainText("进入企业管理空间")
  }
  // Same visibility as the sidebar: a bound employee finds the assistant.
  await input(page).fill("助手")
  await expect(page.getByTestId("cmdk-option")).toHaveAttribute(
    "data-href",
    "/assistant",
  )
  await input(page).fill("合成本人")
  await expect(page.getByTestId("cmdk-option")).toContainText("合成本人")
  await expect(page.getByTestId("cmdk-redacted-card")).toHaveCount(0)
  for (const q of [GHOST.display_name, GHOST.employee_code]) {
    await input(page).fill(q)
    const card = page.getByTestId("cmdk-redacted-card")
    await expect(card).toContainText("department_scoped")
    await expect(card).not.toContainText("%")
    await expectNoGhostInPalette(page)
  }
  // Real key events typed into the palette input are text, never shortcuts.
  await input(page).clear()
  await input(page).pressSequentially("gi")
  await expect(input(page)).toHaveValue("gi")
  expect(navigations.filter((p) => p !== "/inbox")).toEqual([])
  await closePalette(page)
  // Employees cannot use G E, but G S and G L work with zero confirmation.
  await press(page, "g", "e")
  await press(page, "g", "s")
  await expect(page).toHaveURL(/\/plan\/schedule$/)
  await press(page, "g", "l")
  await expect(page).toHaveURL(/\/capacity\?tab=mine$/)
  expect(navigations).not.toContain("/employees")
  await expect(page.getByRole("alertdialog")).toHaveCount(0)
  // A legacy bookmark to an out-of-scope person lands on the isolation state without PII.
  await page.goto(`/admin/people/${OUT_OF_SCOPE}`)
  await expectIsolatedDetail(page)
})

test("employee: employee-list bookmarks land once on /employees with the migration banner and a boundary card", async ({
  page,
}) => {
  const navigations = watchNavigation(page)
  const errors = watchErrors(page)
  await signIn(page, "employee")
  // The appeals queue moved to /reviews; employees see an empty one, never a manager boundary.
  navigations.length = 0
  await page.goto("/admin/appeals")
  await expect(page).toHaveURL(/\/reviews\?type=appeals$/)
  await expect(page.getByTestId("legacy-migration-banner")).toBeVisible()
  await expect(page.getByTestId("admin-permission-boundary")).toHaveCount(0)
  await expect(page.getByTestId("summary-card-appeals")).toHaveAttribute(
    "aria-current",
    "page",
  )
  await expect(page.getByTestId("my-appeals-self-lock-notice")).toContainText(
    "你不能审批自己发起的申诉，系统已自动交给企业管理员处理",
  )
  await expect(page.getByTestId("my-appeals-empty")).toBeVisible()
  await expect(page.getByRole("table")).toHaveCount(0)
  expect(navigations).not.toContain("/")
  for (const [old, target] of [
    ["accounts", /\/employees$/],
    ["identities", /\/employees\?filter=identities$/],
    ["roles", /\/employees\?filter=roles$/],
    ["people", /\/employees$/],
  ] as const) {
    navigations.length = 0
    await page.goto(`/admin/${old}`)
    await expect(page).toHaveURL(target)
    await expect(page.getByTestId("legacy-migration-banner")).toBeVisible()
    const boundary = page.getByTestId("admin-permission-boundary")
    await expect(boundary).toContainText("仅部门经理及以上可查看员工列表")
    await expect(
      boundary.getByRole("link", { name: "返回日常工作台" }),
    ).toBeVisible()
    await expect(page.getByRole("table")).toHaveCount(0)
    // No second hop away from /employees, so the banner is never wiped.
    expect(navigations).not.toContain("/")
  }
  await expect(page.getByTestId("legacy-migration-banner")).toContainText(
    "/admin/people",
  )
  expect(errors).toEqual([])
})

async function expectNoGhostInPalette(page: Page) {
  for (const text of GHOST_TEXTS)
    await expect(palette(page)).not.toContainText(text)
}

test("employee: real server scope isolates a real out-of-scope employee and still finds the caller", async ({
  page,
  request,
}) => {
  await signIn(page, "employee")
  const token = await page.evaluate(() => localStorage.getItem("access_token"))
  const memberships = await (
    await request.get("/api/v1/me/memberships", {
      headers: { Authorization: `Bearer ${token}` },
    })
  ).json()
  const { org, employee_id: ownId } = memberships[0]
  // Ground truth comes from an admin read; the page under test is never mocked.
  const adminLogin = await request.post("/api/v1/login/access-token", {
    form: {
      username: ACCOUNTS.org_admin,
      password: process.env.DEMO_USER_PASSWORD!,
    },
  })
  expect(adminLogin.ok()).toBeTruthy()
  const roster = await request.get(
    `/api/v1/orgs/${org.id}/employees?limit=100`,
    {
      headers: {
        Authorization: `Bearer ${(await adminLogin.json()).access_token}`,
      },
    },
  )
  const people: {
    id: string
    display_name: string
    employee_code: string | null
    department: { id: string } | null
  }[] = (await roster.json()).data
  const own = people.find((p) => p.id === ownId)!
  const other = people.find(
    (p) =>
      p.id !== own.id &&
      p.department?.id !== own.department?.id &&
      p.employee_code &&
      !own.display_name.includes(p.display_name),
  )!
  expect(other).toBeTruthy()
  const errors = watchErrors(page, isolatedUrl(other.id))

  // Legacy bookmark -> real redirect -> real department_scoped answer with no identity details.
  await page.goto(`/admin/people/${other.id}`)
  const card = page.getByTestId("employee-department-scoped-card")
  await expect(card).toBeVisible()
  await expect(page.locator("body")).not.toContainText(other.display_name)
  await expect(page.getByRole("main")).not.toContainText(other.employee_code!)

  // Palette: the real employee search returns nothing for the out-of-scope person.
  await openPalette(page)
  await input(page).fill(other.display_name)
  await expect(page.getByTestId("cmdk-redacted-card")).toContainText(
    "department_scoped",
  )
  await expect(page.getByTestId("cmdk-option")).toHaveCount(0)
  await expect(palette(page)).not.toContainText(other.display_name)
  await expect(palette(page)).not.toContainText(other.employee_code!)

  // Positive hit: the caller finds themselves by name and gets no isolation card.
  await input(page).fill(own.display_name)
  await expect(
    page.getByTestId("cmdk-option").filter({ hasText: own.display_name }),
  ).toBeVisible()
  await expect(page.getByTestId("cmdk-redacted-card")).toHaveCount(0)
  expect(errors).toEqual([])
})

test("dept_manager: cross-department search shows only server aggregates and G E works", async ({
  page,
}) => {
  const summary = {
    department_id: "00000000-0000-0000-0000-0000000000d1",
    department_name: "测试部",
    department_path: ["测试部"],
    employee_count: 5,
    load_min_percent: 60,
    load_max_percent: 75,
    available_borrow_count: 2,
    manager_approval_required: true,
    // Ghost fields a leaky UI could render.
    employee_names: [GHOST.display_name],
    employee_code: GHOST.employee_code,
    project: GHOST.project,
  }
  await page.route("**/capacity/workloads?*", (route) =>
    route.fulfill({
      json: {
        data: [
          {
            employee_id: "ghost",
            employee_name: GHOST.display_name,
            weeks: [],
          },
          {
            employee_id: "mate-1",
            employee_name: "合成同事",
            weeks: [
              {
                status: "confirmed",
                other_percent: 40,
                platform_percent: 25,
                capacity_percent: 100,
              },
            ],
          },
        ],
        count: 2,
        redacted_department_summaries: [summary],
      },
    }),
  )
  await page.route("**/orgs/*/employees?*", (route) => {
    const q = new URL(route.request().url()).searchParams.get("q")
    return q === "E099"
      ? route.fulfill({ json: { data: [], count: 0 } })
      : q === "合成同事"
        ? route.fulfill({
            json: {
              data: [
                {
                  id: "mate-1",
                  display_name: "合成同事",
                  employee_code: "E02",
                  department: { name: "本部门" },
                },
              ],
              count: 1,
            },
          })
        : route.fallback()
  })
  await signIn(page, "dept_manager", { capacity: true })
  await openPalette(page)
  await input(page).fill("测试部")
  const card = page.getByTestId("cmdk-redacted-card")
  await expect(card).toContainText("60–75%")
  await expect(card).toContainText("可借调 2 人")
  await expectNoGhost(page)
  await input(page).fill("E099")
  await expect(card).toBeVisible()
  await expect(page.getByTestId("cmdk-option")).toHaveCount(0)
  // A managed employee shows this week's load tier from the already-fetched workload table.
  await input(page).fill("合成同事")
  await expect(page.getByTestId("cmdk-option")).toContainText(
    "E02 · 本部门 · 65% 常规",
  )
  await expectNoGhost(page)
  await input(page).fill("/admin/people/E099")
  const row = page.getByTestId("cmdk-option")
  await expect(row).toContainText("/employees/E099")
  await expect(row).toContainText("受 department_scoped 隔离")
  await input(page).fill("/admin/model")
  await expect(row).toHaveAttribute("aria-disabled", "true")
  await expect(row).toContainText("仅企业管理员可写入")
  await input(page).fill("企业管理")
  await expect(palette(page)).not.toContainText("进入企业管理空间")
  await closePalette(page)
  await press(page, "g", "e")
  await expect(page).toHaveURL(/\/employees$/)
  await page.goto(`/admin/people/${OUT_OF_SCOPE}`)
  await expectIsolatedDetail(page)
})

test("dept_manager: planning module off hides its entries, keys and aggregate request", async ({
  page,
}) => {
  const navigations = watchNavigation(page)
  const workloadCalls: Request[] = []
  page.on("request", (r) => {
    if (new URL(r.url()).pathname.endsWith("/capacity/workloads"))
      workloadCalls.push(r)
  })
  await signIn(page, "dept_manager")
  navigations.length = 0
  await openPalette(page)
  for (const q of ["团队负荷", "我的负荷", "排期总览"]) {
    await input(page).fill(q)
    await expect(page.getByTestId("cmdk-option")).toHaveCount(0)
  }
  await input(page).fill("测试部")
  await expect(page.getByTestId("cmdk-redacted-card")).toBeVisible()
  await expect(page.getByTestId("cmdk-redacted-card")).not.toContainText("%")
  await closePalette(page)
  await press(page, "g", "s")
  await press(page, "g", "l")
  await press(page, "g", "e")
  await expect(page).toHaveURL(/\/employees$/)
  expect(
    navigations.filter((p) => p.startsWith("/plan") || p === "/capacity"),
  ).toEqual([])
  expect(workloadCalls).toHaveLength(0)
})

test("org_admin: sidebar groups, space switching, palette entry, live bar and write gate with 24h rollback", async ({
  page,
  request,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, "org_admin", { capacity: true })
  const nav = page.getByRole("navigation", { name: "空间导航" })
  for (const group of ["助手与收件箱", "项目与排期", "负荷", "员工与架构"])
    await expect(nav.getByText(group, { exact: true })).toBeVisible()
  await expect(nav.getByText("规则与基础词典")).toHaveCount(0)
  await expect(nav.locator("a[href^='/admin/']")).toHaveCount(0)
  // Personal settings is its own space and returns to the daily workspace.
  await page.getByRole("link", { name: /^个人设置/ }).click()
  await expect(page).toHaveURL(/\/settings/)
  await expect(page.getByTestId("personal-scope-badge")).toBeVisible()
  await page.getByRole("link", { name: "返回日常工作台" }).click()
  await expect(page.getByTestId("enter-admin-space")).toBeVisible()
  // Enter the enterprise space through the palette; the bar shows live numbers.
  await openPalette(page)
  await input(page).fill("企业管理")
  await expect(palette(page)).toContainText("进入企业管理空间")
  await page
    .getByTestId("cmdk-option")
    .filter({ hasText: "进入企业管理空间" })
    .click()
  const bar = page.getByTestId("admin-context-bar")
  await expect(bar).toContainText("全企业 37 名员工 · 6 个部门")
  await expect(bar).not.toContainText("500 名员工")
  await page.getByTestId("exit-admin-space").click()
  await expect(page.getByTestId("enter-admin-space")).toBeVisible()
  await openPalette(page)
  await input(page).fill("/admin/model")
  await page.keyboard.press("Enter")
  await expect(page).toHaveURL(/\/admin\/data-ai\?tab=model/)
  // Contract 3: explicit confirmation before the write, then a 24h rollback from the audit log.
  const token = await page.evaluate(() => localStorage.getItem("access_token"))
  const headers = { Authorization: `Bearer ${token}` }
  const orgs = await (
    await request.get("/api/v1/me/memberships", { headers })
  ).json()
  const url = `/api/v1/orgs/${orgs[0].org.id}/approval-policy`
  const original = await (await request.get(url, { headers })).json()
  const before = original.current.owner_review_days
  try {
    await page.goto("/admin/rules?tab=approval")
    const form = page.getByRole("form", { name: "审批规则", exact: true })
    await form
      .getByLabel("员工确认期限（天）")
      .fill(String(before === 7 ? 9 : 7))
    const save = form.getByRole("button", { name: "保存审批规则" })
    await expect(save).toBeDisabled()
    await expect(form.getByTestId("policy-write-gate-impact")).toBeVisible()
    await expect(
      form.getByTestId("policy-write-gate-rollback-notice"),
    ).toBeVisible()
    await form.getByTestId("policy-write-gate-confirm").check()
    await expect(save).toBeEnabled()
    await save.click()
    await expect(form.getByRole("status")).toHaveText("审批规则已保存")
    await page.goto("/admin/audit")
    await page
      .getByRole("row")
      .filter({
        has: page.getByRole("cell", { name: "保存审批规则", exact: true }),
      })
      .first()
      .click()
    await page.getByTestId("audit-rollback-trigger").click()
    await page.getByTestId("audit-rollback-confirm").click()
    await expect
      .poll(
        async () =>
          (await (await request.get(url, { headers })).json()).current
            .owner_review_days,
      )
      .toBe(before)
  } finally {
    expect(
      (
        await request.put(url, {
          headers,
          data: {
            require_manager: original.current.require_manager,
            category_overrides: original.current.category_overrides,
            no_approval_category_overrides:
              original.current.no_approval_category_overrides,
            owner_review_days: before,
          },
        })
      ).ok(),
    ).toBeTruthy()
  }
})

for (const size of [
  { width: 1440, height: 900 },
  { width: 1024, height: 768 },
]) {
  for (const role of ["org_admin", "dept_manager"] as const) {
    test(`golden walk as ${role} at ${size.width}x${size.height}: 0 console errors, 0 horizontal overflow`, async ({
      page,
    }) => {
      await page.setViewportSize(size)
      const errors = watchErrors(page)
      await signIn(page, role)
      await noHorizontalOverflow(page)
      await openPalette(page)
      await noHorizontalOverflow(page)
      await input(page).fill(`/admin/people/${OUT_OF_SCOPE}`)
      await expect(page.getByTestId("cmdk-option")).toContainText(
        `/employees/${OUT_OF_SCOPE}`,
      )
      await closePalette(page)
      if (role === "org_admin") {
        await page.goto("/admin/rules?tab=approval")
        await expect(page.getByTestId("admin-context-bar")).toContainText("37")
        await noHorizontalOverflow(page)
      }
      await page.goto(`/admin/people/${OUT_OF_SCOPE}`)
      await expectIsolatedDetail(page)
      await openPalette(page)
      await input(page).fill(GHOST.employee_code)
      await expectNoGhostInPalette(page)
      await noHorizontalOverflow(page)
      expect(errors).toEqual([])
    })
  }
}
