import { expect, test } from "@playwright/test"
import type { ProfileView } from "../src/client"
import { expectChineseCopy } from "./utils/copy"
import { setupProjectManagers } from "./utils/projects"
import { logInUser } from "./utils/user"

test.use({ storageState: { cookies: [], origins: [] } })

test("admin saves approval policy versions and category overrides", async ({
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
  const memberships = await (
    await request.get("/api/v1/me/memberships", { headers })
  ).json()
  const url = `/api/v1/orgs/${memberships[0].org.id}/approval-policy`
  const original = await (await request.get(url, { headers })).json()
  try {
    await page.goto("/admin/rules?tab=approval")
    await page.getByRole("link", { name: "审批规则", exact: true }).click()
    const form = page.getByRole("form", { name: "审批规则", exact: true })
    await expect(form.getByLabel("默认需要经理审批")).toBeVisible()
    await expect(form.getByLabel("无需审批（Pi 起草后直接发布）")).toHaveCount(
      0,
    )
    await expect(form.getByText(/仅对勾选的能力类别生效/)).toBeVisible()
    await expect(form.getByText(/新增类别默认不开启/)).toBeVisible()
    const summary = page.getByRole("region", { name: "当前生效摘要" })
    const [formBox, summaryBox] = await Promise.all([
      form.boundingBox(),
      summary.boundingBox(),
    ])
    expect(summaryBox!.x).toBeGreaterThan(formBox!.x + formBox!.width)
    await expectChineseCopy(page)
    await form.getByLabel("默认需要经理审批").uncheck()
    await form.getByLabel(original.categories[0], { exact: true }).click()
    await page.getByRole("option", { name: "经理审批", exact: true }).click()
    await form.getByLabel(original.categories[1], { exact: true }).click()
    await page
      .getByRole("option", { name: "无需审批（Pi 起草直接发布）", exact: true })
      .click()
    await form.getByLabel("员工确认期限（天）").fill("7")
    await expect(summary).toContainText(
      `${original.current.owner_review_days} 天`,
    )
    const saveButton = form.getByRole("button", { name: "保存审批规则" })
    await expect(saveButton).toBeDisabled()
    await expect(form.getByTestId("policy-write-gate-impact")).toBeVisible()
    await expect(
      form.getByTestId("policy-write-gate-rollback-notice"),
    ).toBeVisible()
    await form.getByTestId("policy-write-gate-confirm").check()
    await expect(saveButton).toBeEnabled()
    await saveButton.click()
    await expect(summary).toContainText("7 天")
    await expect(summary).toContainText("员工确认后发布为暂定")
    await expect(page.getByRole("region", { name: "修改记录" })).toContainText(
      "保存审批规则",
    )
    await expect(form.getByRole("status")).toHaveText("审批规则已保存")
    const saved = await (await request.get(url, { headers })).json()
    expect(saved.current.version).toBe(original.current.version + 1)
    expect(saved.current.require_manager).toBe(false)
    expect("no_approval" in saved.current).toBe(false)
    expect(saved.current.category_overrides[original.categories[0]]).toBe(true)
    expect(
      saved.current.no_approval_category_overrides[original.categories[1]],
    ).toBe(true)
    expect(
      saved.current.no_approval_category_overrides[original.categories[0]],
    ).toBeUndefined()
    expect(saved.current.owner_review_days).toBe(7)
    const history = page.getByRole("region", { name: "审批规则历史" })
    await history.getByText("历史版本", { exact: true }).click()
    await expect(history).toContainText(`第 ${saved.current.version} 版`)
    await expect(history).toContainText("员工确认期限：7 天")
    await form.getByLabel(original.categories[0], { exact: true }).click()
    await page.getByRole("option", { name: "跟随默认", exact: true }).click()
    await form.getByLabel("员工确认期限（天）").fill("9")
    await expect(saveButton).toBeDisabled()
    await form.getByTestId("policy-write-gate-confirm").check()
    await saveButton.click()
    await expect(history).toContainText(`第 ${saved.current.version + 1} 版`)
    await expect(history).toContainText("员工确认期限：7 天")
    await page.reload()
    await page.getByRole("link", { name: "审批规则", exact: true }).click()
    await expect(form.getByLabel("员工确认期限（天）")).toHaveValue("9")
    await expect(
      form.getByLabel(original.categories[0], { exact: true }),
    ).toHaveText("跟随默认")
    await expect(
      form.getByLabel(original.categories[1], { exact: true }),
    ).toHaveText("无需审批（Pi 起草直接发布）")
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
            owner_review_days: original.current.owner_review_days,
          },
        })
      ).ok(),
    ).toBeTruthy()
  }
})

test("employee cannot see approval policy settings", async ({ page }) => {
  await logInUser(
    page,
    "employee.platform@demo.example.com",
    process.env.DEMO_USER_PASSWORD!,
  )
  await page.goto("/settings")
  await expect(page.getByRole("region", { name: "个人信息" })).toBeVisible()
  await expect(page.getByTestId("enter-admin-space")).toHaveCount(0)
  await expect(
    page.getByRole("link", { name: "审批规则", exact: true }),
  ).toHaveCount(0)
})

test("profile preview shows the current approval rule and exempt changes publish as tentative", async ({
  page,
  request,
}) => {
  const { base, adminToken, managerToken, open } = await setupProjectManagers(
    request,
    "质量",
  )
  await open(page, "A", "/assistant")
  await page.getByRole("link", { name: "我的能力画像", exact: true }).click()
  await page.getByRole("button", { name: "添加能力", exact: true }).click()
  const editor = page.getByRole("dialog")
  await editor.getByRole("button", { name: "合成交付", exact: true }).click()
  await editor.getByRole("button", { name: "手动编辑", exact: true }).click()
  const statement = "独立完成合成交付"
  await editor
    .getByRole("textbox", { name: "能力说明", exact: true })
    .fill(statement)
  const preview = editor.getByRole("button", {
    name: "预览并提交",
    exact: true,
  })
  await preview.click()
  await expect(editor.getByText(/^提交后由 .+审批$/)).toBeVisible()
  await expect(editor).toHaveAccessibleDescription(/批准前可随时撤回/)
  await editor.getByRole("button", { name: "返回修改", exact: true }).click()

  const policy = await request.put(`${base}/approval-policy`, {
    headers: { Authorization: `Bearer ${adminToken}` },
    data: { category_overrides: { 工程: false } },
  })
  expect(policy.ok(), await policy.text()).toBeTruthy()
  await preview.click()
  await expect(
    editor.getByText("本能力无需经理确认，提交后将直接发布为暂定", {
      exact: true,
    }),
  ).toBeVisible()
  await expect(editor.getByText(/^提交后由 .+审批$/)).toHaveCount(0)
  await expect(editor).toHaveAccessibleDescription(
    /所选能力无需经理确认，确认后将直接发布为暂定/,
  )
  await expect(editor).not.toContainText("批准前可随时撤回")
  await editor.getByRole("button", { name: "确认提交", exact: true }).click()

  await expect(editor).toBeHidden()
  const capability = page.getByRole("article", {
    name: "合成交付",
    exact: true,
  })
  await expect(capability.getByText(statement, { exact: true })).toBeVisible()
  await expect(capability.getByText("暂定", { exact: true })).toBeVisible()

  const draft = await request.post(`${base}/me/requests`, {
    headers: { Authorization: `Bearer ${managerToken}` },
    data: {
      items: [
        { op: "retract", capability_key: "delivery", statement: "撤回判断" },
        { op: "add", capability_key: "validation", statement: "补充验证能力" },
      ],
    },
  })
  expect(draft.ok(), await draft.text()).toBeTruthy()
  await page.reload()
  await page.locator("summary", { hasText: /^其他待处理请求/ }).click()
  await page.getByRole("button", { name: "继续修改", exact: true }).click()
  await preview.click()

  const retractNotice = "提交后立即撤回，能力状态变为未知"
  const delivery = editor.locator("section").filter({
    has: page.getByRole("heading", { name: "合成交付", exact: true }),
  })
  const validation = editor.locator("section").filter({
    has: page.getByRole("heading", { name: "合成验证", exact: true }),
  })
  await expect(delivery.getByText(retractNotice, { exact: true })).toBeVisible()
  await expect(
    validation.getByText("提交后需经理确认", { exact: true }),
  ).toBeVisible()
  await expect(
    validation.getByText(retractNotice, { exact: true }),
  ).toHaveCount(0)
  await expect(editor.getByText(/直接发布为暂定/)).toHaveCount(0)

  await editor.getByRole("button", { name: "返回修改", exact: true }).click()
  const switched = await request.put(`${base}/approval-policy`, {
    headers: { Authorization: `Bearer ${adminToken}` },
    data: { category_overrides: { 质量: false } },
  })
  expect(switched.ok(), await switched.text()).toBeTruthy()
  await preview.click()
  await expect(
    delivery.getByText("提交后需经理确认", { exact: true }),
  ).toBeVisible()
  await expect(editor.getByText(retractNotice, { exact: true })).toHaveCount(0)
  await expect(validation.getByText(/直接发布为暂定/)).toBeVisible()
  await expect(editor).toHaveAccessibleDescription(
    /发布为暂定。其余改动送交经理审批，批准前可撤回/,
  )

  const readDelivery = async () => {
    const response = await request.get(`${base}/me/profile`, {
      headers: { Authorization: `Bearer ${managerToken}` },
    })
    expect(response.ok(), await response.text()).toBeTruthy()
    const profile: ProfileView = await response.json()
    return profile.items.find(({ capability }) => capability.key === "delivery")
  }
  const before = await readDelivery()
  expect(before?.claim?.statement).toBe(statement)
  const updated = await request.put(`${base}/approval-policy`, {
    headers: { Authorization: `Bearer ${adminToken}` },
    data: { category_overrides: { 工程: false } },
  })
  expect(updated.ok(), await updated.text()).toBeTruthy()

  const confirm = editor.getByRole("button", { name: "确认提交", exact: true })
  await confirm.click()
  await expect(editor).toBeVisible()
  await expect(
    editor.getByText("审批规则已更新，请核对最新预览后再确认提交"),
  ).toBeVisible()
  await expect(delivery.getByText(retractNotice, { exact: true })).toBeVisible()
  await expect(
    validation.getByText("提交后需经理确认", { exact: true }),
  ).toBeVisible()
  expect(await readDelivery()).toEqual(before)

  await confirm.click()
  await expect(editor).toBeHidden()
  expect((await readDelivery())?.status).toBe("unknown")
})

test("blocks saving while impact counts are unavailable", async ({
  page,
  request,
}) => {
  const { base, open } = await setupProjectManagers(request)
  let writes = 0
  await page.route(`${base}/approval-policy`, async (route) => {
    if (route.request().method() !== "PUT") return route.continue()
    writes++
    await route.fulfill({ status: 503 })
  })
  await page.route(`${base}/admin/policy-impact`, (route) =>
    route.fulfill({ status: 503 }),
  )
  await open(page, "admin", "/admin/rules?tab=approval")
  const form = page.getByRole("form", { name: "审批规则", exact: true })
  await form.getByLabel("员工确认期限（天）").fill("7")
  await expect(form.getByText(/暂无法加载实时影响统计/)).toBeVisible()
  const confirm = form.getByTestId("policy-write-gate-confirm")
  await expect(confirm).toBeDisabled()
  await expect(
    form.getByRole("button", { name: "保存审批规则" }),
  ).toBeDisabled()
  await form.evaluate((element) =>
    element.dispatchEvent(
      new Event("submit", { bubbles: true, cancelable: true }),
    ),
  )
  expect(writes).toBe(0)
})

test("previews a changed category when the exception count is unchanged", async ({
  page,
  request,
}) => {
  const { base, adminToken, open } = await setupProjectManagers(request)
  const saved = await request.put(`${base}/approval-policy`, {
    headers: { Authorization: `Bearer ${adminToken}` },
    data: { category_overrides: { 工程: true } },
  })
  expect(saved.ok()).toBeTruthy()
  await open(page, "admin", "/admin/rules?tab=approval")
  const form = page.getByRole("form", { name: "审批规则", exact: true })
  await form.getByLabel("工程", { exact: true }).click()
  await page
    .getByRole("option", { name: /无需审批（Pi 起草直接发布）/ })
    .click()
  const diff = form
    .getByTestId("policy-write-gate")
    .getByRole("listitem")
    .filter({ hasText: "工程" })
  await expect(diff).toContainText("经理审批")
  await expect(diff).toContainText("无需审批")
})
