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

test("NERE-2781: real approvals revoke within 24h and restore state; a rejection cannot", async ({
  page,
  request,
}) => {
  const { base, adminToken, managerToken, accounts, open } =
    await setupProjectManagers(request)
  const as =
    (token: string) => async (method: string, url: string, data?: object) => {
      const headers = { Authorization: `Bearer ${token}` }
      const res = await request.fetch(`${base}${url}`, {
        method,
        data,
        headers,
      })
      expect(res.ok(), await res.text()).toBeTruthy()
      return res.json()
    }
  const [admin, owner] = [as(adminToken), as(managerToken)]
  const subject = accounts.find((row) => row.employee_code === "A")!
  const decide = async (decision: "approved" | "rejected") => {
    const draft = await owner("POST", "/me/requests", {
      items: [
        {
          op: "add",
          capability_key: "delivery",
          statement: "合成交付陈述",
          level: "routine",
          owner_statement: "本人确认的合成依据",
        },
      ],
    })
    await owner("POST", `/me/requests/${draft.id}/submit`, {
      revision: draft.revision,
    })
    const { revision, items } = await admin("GET", `/reviews/${draft.id}`)
    await admin("POST", `/reviews/${draft.id}/decisions`, {
      revision,
      comment: null,
      decisions: items.map(({ after }: { after: { id: string } }) => ({
        item_id: after.id,
        decision,
        reason: decision === "rejected" ? "依据不足" : "",
      })),
    })
  }
  const claimStatus = async () =>
    (await admin("GET", `/employees/${subject.id}/profile`)).items.find(
      (item: { capability: { key: string } }) =>
        item.capability.key === "delivery",
    ).status
  const load = async () =>
    (await owner("GET", "/capacity/workloads/me")).weeks[0]
  await decide("rejected")
  await decide("approved")
  const week = (await load()).week_start
  expect((await load()).status).toBe("unconfirmed")
  const requested = await owner("POST", "/capacity/workloads/me/requests", {
    requested_percent: 60,
    reason: "本周配合重点版本发布",
    start_week: week,
    end_week: week,
  })
  await admin("POST", `/capacity/workload-requests/${requested.id}/decision`, {
    approve: true,
  })
  expect(await claimStatus()).not.toBe("unknown")
  expect(await load()).toMatchObject({ status: "confirmed", other_percent: 60 })

  await open(page, "admin", "/admin/audit")
  const rows = page.getByRole("row")
  const section = page.getByTestId("audit-rollback-section")
  // The rejection (older row) never had a snapshot: no rollback section at all.
  await rows.filter({ hasText: "审批画像请求" }).nth(1).click()
  await expect(section).toHaveCount(0)
  await page.keyboard.press("Escape")
  for (const label of ["同意负荷调整申请", "审批画像请求"]) {
    await rows.filter({ hasText: label }).first().click()
    await page.getByTestId("audit-rollback-trigger").click()
    const [response] = await Promise.all([
      page.waitForResponse(
        (res) =>
          /\/audit-events\/[^/]+\/rollback$/.test(res.url()) &&
          res.request().method() === "POST",
      ),
      page.getByTestId("audit-rollback-confirm").click(),
    ])
    expect(response.ok(), await response.text()).toBeTruthy()
    await expect(section.getByRole("status")).toContainText("已撤回此审批决定")
    await page.keyboard.press("Escape")
  }
  expect((await load()).status).toBe("unconfirmed")
  expect(await claimStatus()).toBe("unknown")
})

test("NERE-2820: an audit event decided by delegation shows the acting-for badge", async ({
  page,
  request,
}) => {
  const { base, open } = await setupProjectManagers(request)
  const event = {
    id: "00000000-0000-4000-8000-0000000028a1",
    created_at: "2026-12-17T01:00:00Z",
    actor_type: "user",
    actor: { user_id: "u-delegate", username: "delegate", full_name: "李主管" },
    action: "change_request.decided",
    target_type: "change_request",
    target_id: null,
    target_label: "周宁",
    details: { acting_for_user_id: "u-original" },
    acting_for_name: "张明",
    rolled_back: false,
  }
  const plain = {
    ...event,
    id: "00000000-0000-4000-8000-0000000028a2",
    details: {},
    acting_for_name: null,
  }
  // One signature covering duties of two original managers keeps both.
  const several = {
    ...event,
    id: "00000000-0000-4000-8000-0000000028a3",
    acting_for_name: "张明",
    acting_for_names: ["张明", "王芳"],
  }
  await page.route(`**${base}/audit-events*`, (route) =>
    route.fulfill({ json: { data: [event, plain, several], count: 3 } }),
  )
  await open(page, "admin", "/admin/audit")
  const rows = page.getByRole("row")
  await rows.nth(1).click()
  await expect(page.getByTestId("audit-acting-for")).toHaveText(
    "汇报线自动代理 · 代表 张明（actingFor）",
  )
  await page.keyboard.press("Escape")
  await rows.nth(2).click()
  await expect(page.getByTestId("audit-acting-for")).toHaveCount(0)
  await page.keyboard.press("Escape")
  await rows.nth(3).click()
  await expect(page.getByTestId("audit-acting-for")).toHaveText([
    "汇报线自动代理 · 代表 张明（actingFor）",
    "汇报线自动代理 · 代表 王芳（actingFor）",
  ])
})
