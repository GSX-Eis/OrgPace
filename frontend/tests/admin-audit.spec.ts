import assert from "node:assert/strict"
import { expect, test } from "@playwright/test"
import { localMidnight } from "../src/components/Admin/auditLabels"
import { expectChineseCopy } from "./utils/copy"
import { setupProjectManagers } from "./utils/projects"
import { logInUser } from "./utils/user"

test.use({ storageState: { cookies: [], origins: [] } })

test("audit records show account and revoked role labels with filters", async ({
  page,
  request,
}) => {
  await logInUser(
    page,
    "admin@demo.example.com",
    process.env.DEMO_USER_PASSWORD!,
  )
  const token = await page.evaluate(() => localStorage.getItem("access_token"))
  const headers = { Authorization: `Bearer ${token}` }
  const memberships = await request.get("/api/v1/me/memberships", { headers })
  const orgId = (await memberships.json())[0].org.id
  const base = `/api/v1/orgs/${orgId}`
  const accounts = await request.get(`${base}/accounts?q=E11`, { headers })
  const employee = (await accounts.json()).data.find(
    (e: { employee_code: string }) => e.employee_code === "E11",
  )
  expect(employee).toBeTruthy()
  const issued = await request.post(`${base}/accounts/issue`, {
    headers,
    data: { employee_ids: [employee.id], regenerate_pending: true },
  })
  expect(issued.ok()).toBeTruthy()
  const updated = await request.get(`${base}/accounts?q=E11`, { headers })
  const userId = (await updated.json()).data.find(
    (e: { employee_code: string }) => e.employee_code === "E11",
  ).account.user_id
  for (const action of ["reset-password", "disable", "enable"]) {
    const response = await request.post(
      `${base}/accounts/${userId}/${action}`,
      { headers },
    )
    expect(response.ok()).toBeTruthy()
  }
  const departments = await request.get(`${base}/departments`, { headers })
  const department = (await departments.json()).data.find(
    (d: { name: string }) => d.name === "平台研发部",
  )
  const granted = await request.post(`${base}/role-grants`, {
    headers,
    data: {
      user_id: userId,
      role: "dept_manager",
      department_id: department.id,
    },
  })
  expect(granted.ok()).toBeTruthy()
  const grantId = (await granted.json()).id
  const revoked = await request.delete(`${base}/role-grants/${grantId}`, {
    headers,
  })
  expect(revoked.ok()).toBeTruthy()
  const enterAdmin = page.getByTestId("enter-admin-space")
  if (await enterAdmin.isVisible()) await enterAdmin.click()
  await page.getByRole("link", { name: "审计日志", exact: true }).click()
  const rows = page
    .getByRole("row")
    .filter({ hasText: "（employee11@demo.example.com）" })
  await expect(rows.nth(5)).toBeVisible()
  for (const action of [
    "发放账号",
    "重置密码",
    "停用账号",
    "启用账号",
    "授予角色",
    "撤销角色",
  ]) {
    const row = rows.filter({
      has: page.getByRole("cell", { name: action, exact: true }),
    })
    await expect(row.first()).toContainText(
      "企业管理员（admin@demo.example.com）",
    )
  }
  await expect(rows.first()).toContainText("撤销角色")
  await expect(rows.nth(1)).toContainText("授予角色")
  await expect(rows.filter({ hasText: "撤销角色" }).first()).toContainText(
    "部门经理 · 平台研发部",
  )
  await expectChineseCopy(page, ["admin"])
  const revokedRow = rows.filter({ hasText: "撤销角色" }).first()
  await revokedRow.click()
  const drawer = page.getByRole("dialog", { name: "审计事件详情" })
  await expect(drawer).toContainText("企业管理员（admin@demo.example.com）")
  await expect(drawer).toContainText("role.revoked")
  await expect(drawer).toContainText(grantId)
  const payload = drawer
    .getByRole("region", { name: "结构化载荷" })
    .locator("pre")
  const payloadText = await payload.textContent()
  assert(payloadText !== null, "Expected the structured audit payload")
  expect(JSON.parse(payloadText)).toMatchObject({
    id: grantId,
    user_id: userId,
    role: "dept_manager",
    department_id: department.id,
  })
  await page.keyboard.press("Escape")
  await expect(drawer).toBeHidden()
  await expect(revokedRow).toBeFocused()
  await revokedRow.press("Enter")
  await expect(drawer).toBeVisible()
  await drawer.getByRole("button", { name: "关闭" }).click()
  await expect(drawer).toBeHidden()
  await page.screenshot({
    path: "test-results/admin-audit.png",
    fullPage: true,
  })
  await page.getByRole("combobox", { name: "操作类型筛选" }).click()
  await page.getByRole("option", { name: "角色", exact: true }).click()
  await expect(rows.nth(1)).toBeVisible()
  for (const row of await rows.all())
    await expect(row).toContainText(/授予角色|撤销角色/)
  const yesterday = new Date()
  yesterday.setDate(yesterday.getDate() - 1)
  const date = `${yesterday.getFullYear()}-${String(yesterday.getMonth() + 1).padStart(2, "0")}-${String(yesterday.getDate()).padStart(2, "0")}`
  await page.getByLabel("结束日期（含当天）").fill(date)
  await expect(rows).toHaveCount(0)
  await expectChineseCopy(page, ["admin"])
})

test("date filters use local calendar boundaries", () => {
  expect(localMidnight("")).toBeUndefined()
  const start = new Date(localMidnight("2026-03-08")!)
  const end = new Date(localMidnight("2026-03-08", true)!)
  expect([start.getDate(), start.getHours()]).toEqual([8, 0])
  expect([end.getDate(), end.getHours()]).toEqual([9, 0])
})

test("rollback refreshes the mounted capacity settings query", async ({
  page,
  request,
}) => {
  const { base, adminToken, open } = await setupProjectManagers(request)
  const path = `${base}/capacity-settings`
  const changed = await request.put(path, {
    headers: { Authorization: `Bearer ${adminToken}` },
    data: { enabled: false },
  })
  expect(changed.ok()).toBeTruthy()
  const readSettings = () =>
    page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === path &&
        res.request().method() === "GET" &&
        res.ok(),
    )
  const [initial] = await Promise.all([
    readSettings(),
    open(page, "admin", "/admin/audit"),
  ])
  expect((await initial.json()).enabled).toBe(false)
  await page
    .getByRole("row")
    .filter({
      has: page.getByRole("cell", { name: "修改负荷与需求规则", exact: true }),
    })
    .first()
    .click()
  await page.getByTestId("audit-rollback-trigger").click()
  const [refreshed] = await Promise.all([
    readSettings(),
    page.getByTestId("audit-rollback-confirm").click(),
  ])
  expect((await refreshed.json()).enabled).toBe(true)
})

test("NERE-2781: approved decisions get a 24h rollback entry, rejections do not", async ({
  page,
  request,
}) => {
  const { open } = await setupProjectManagers(request)
  const now = new Date().toISOString()
  const event = (id: string, action: string, details: object) => ({
    id,
    created_at: now,
    actor_type: "user",
    actor: null,
    action,
    target_type: "profile_change_request",
    target_id: id,
    target_label: null,
    details,
  })
  const data = [
    event("11111111-1111-4111-8111-111111111111", "change_request.decided", {
      published_version_id: "22222222-2222-4222-8222-222222222222",
    }),
    event("33333333-3333-4333-8333-333333333333", "change_request.decided", {
      published_version_id: null,
    }),
    event(
      "44444444-4444-4444-8444-444444444444",
      "capacity.workload_request_approved",
      { before_weeks: { "2026-12-14": { other_percent: 20 } } },
    ),
  ]
  await page.route(/\/audit-events(\?|$)/, (route) =>
    route.request().method() === "GET"
      ? route.fulfill({ json: { data, count: data.length } })
      : route.fallback(),
  )
  await open(page, "admin", "/admin/audit")
  const rows = page.getByRole("row")
  await rows.filter({ hasText: "同意负荷调整申请" }).first().click()
  await expect(page.getByTestId("audit-rollback-trigger")).toBeVisible()
  await page.keyboard.press("Escape")
  const decided = rows.filter({ hasText: "审批画像请求" })
  await decided.nth(0).click()
  await expect(page.getByTestId("audit-rollback-trigger")).toBeVisible()
  await page.keyboard.press("Escape")
  await decided.nth(1).click()
  await expect(page.getByTestId("audit-rollback-section")).toHaveCount(0)
})
