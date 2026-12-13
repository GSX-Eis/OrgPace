import { expect, test } from "@playwright/test"
import type { EmployeeAccount } from "../src/client"
import { setupProjectManagers } from "./utils/projects"

test.use({ storageState: { cookies: [], origins: [] } })

const nextMondayIso = () => {
  const d = new Date()
  d.setUTCHours(0, 0, 0, 0)
  d.setUTCDate(d.getUTCDate() + ((8 - d.getUTCDay()) % 7 || 7))
  return d.toISOString().slice(0, 10)
}

const addDaysIso = (iso: string, days: number) =>
  new Date(Date.parse(`${iso}T00:00:00Z`) + days * 86_400_000)
    .toISOString()
    .slice(0, 10)

test("NERE-2530 golden flow 1: /plan fallback create -> canvas edit/undo/assign -> publish -> /inbox accept -> C3 redaction", async ({
  page,
  request,
}) => {
  test.setTimeout(150_000)
  page.setDefaultTimeout(12_000)
  const setup = await setupProjectManagers(request)
  const { base, adminToken, targetManagerToken, accounts, open } = setup
  const api = async (
    method: string,
    path: string,
    token: string,
    data?: object,
  ) => {
    const r = await request.fetch(`${base}${path}`, {
      method,
      headers: { Authorization: `Bearer ${token}` },
      data,
    })
    expect(r.ok(), `${method} ${path} -> ${r.status()}`).toBeTruthy()
    return r.json()
  }

  await api("PUT", "/collab/settings", adminToken, {
    visibility_mode: "open",
    approval_mode: "direct_consent",
  })

  const empB = (accounts as EmployeeAccount[]).find(
    (a) => a.employee_code === "B",
  )
  const empC = (accounts as EmployeeAccount[]).find(
    (a) => a.employee_code === "C",
  )
  expect(empB && empC).toBeTruthy()
  const startIso = nextMondayIso()
  const endIso = addDaysIso(startIso, 11)

  await open(page, "A", "/plan")
  await expect(
    page.getByRole("heading", { name: "项目计划", level: 1 }),
  ).toBeVisible()

  await page
    .getByTestId("plan-ai-prompt-input")
    .fill("采购协作试点\n安排跨部门联调")
  await page.getByTestId("plan-ai-draft-btn").click()
  await expect(page.getByTestId("plan-manual-create-dialog")).toBeVisible({
    timeout: 20_000,
  })
  await expect(page.getByTestId("plan-ai-fallback-notice")).toBeVisible()
  await expect(page.getByTestId("plan-create-title")).toHaveValue(
    "采购协作试点",
  )
  await page.getByTestId("plan-create-start").fill(startIso)
  await page.getByTestId("plan-create-end").fill(endIso)
  await page.getByRole("button", { name: "创建项目", exact: true }).click()

  await expect(page).toHaveURL(/\/plan\/goal\/[^/]+$/)
  const goalId = page.url().split("/").pop() ?? ""
  expect(goalId).not.toEqual("")

  await page.getByTestId("plan-add-stage-btn").click()
  const addWorkBtn = page
    .locator('[data-testid^="plan-stage-add-work-"]')
    .first()
  await expect(addWorkBtn).toBeVisible()
  await addWorkBtn.click()
  await page
    .locator('[data-testid^="plan-stage-new-work-input-"]')
    .first()
    .fill("接口联调")
  await page
    .locator('[data-testid^="plan-stage-new-work-submit-"]')
    .first()
    .click()
  await expect(page.getByText("接口联调", { exact: true })).toBeVisible()

  await page.getByTestId("plan-undo-btn").click()
  await expect(page.getByText("接口联调", { exact: true })).toHaveCount(0)

  await page.locator('[data-testid^="plan-stage-add-work-"]').first().click()
  await page
    .locator('[data-testid^="plan-stage-new-work-input-"]')
    .first()
    .fill("接口联调")
  await page
    .locator('[data-testid^="plan-stage-new-work-submit-"]')
    .first()
    .click()
  await expect(page.getByText("接口联调", { exact: true })).toBeVisible()

  const workCard = page.locator('[data-testid^="plan-canvas-work-"]').first()
  await expect(workCard).toContainText("缺人")
  await page.locator('[data-testid^="plan-work-select-"]').first().click()
  const drawer = page.getByTestId("plan-candidate-drawer")
  await expect(drawer).toBeVisible()
  await drawer.getByTestId("plan-drawer-toggle-all").click()
  await drawer.getByTestId(`plan-candidate-select-${empC!.id}`).click()
  await expect(workCard).toContainText("合成测试员工")
  await drawer.getByTestId("plan-candidate-drawer-close").click()
  await expect(drawer).toHaveCount(0)

  await page.locator('[data-testid^="plan-stage-add-work-"]').first().click()
  await page
    .locator('[data-testid^="plan-stage-new-work-input-"]')
    .first()
    .fill("后端开发")
  await page
    .locator('[data-testid^="plan-stage-new-work-submit-"]')
    .first()
    .click()
  await expect(page.getByText("后端开发", { exact: true })).toBeVisible()
  await page.locator('[data-testid^="plan-work-select-"]').nth(1).click()
  await drawer.getByTestId("plan-drawer-toggle-all").click()
  const availAfterB = page.waitForResponse(
    (r) => r.url().includes("/available-people") && r.status() === 200,
  )
  await drawer.getByTestId(`plan-candidate-select-${empB!.id}`).click()
  await availAfterB
  await expect(
    page.locator('[data-testid^="plan-canvas-work-"]').nth(1),
  ).toContainText("合成研发经理")
  await drawer.getByTestId("plan-candidate-drawer-close").click()
  await expect(drawer).toHaveCount(0)

  await page.getByTestId("plan-check-send-btn").click()
  const modal = page.getByTestId("publish-plan-modal")
  await expect(modal).toBeVisible()
  await expect(modal).toContainText("合成测试员工")
  await modal.getByTestId("publish-plan-submit-btn").click()
  await expect(modal).toHaveCount(0)

  const bInbox = (await api("GET", "/me/inbox", targetManagerToken)) as {
    data: { target_id: string | null }[]
  }
  for (const item of bInbox.data) {
    if (item.target_id) {
      await api(
        "POST",
        `/collab/patches/${item.target_id}/decide`,
        targetManagerToken,
        {
          decision: "approved",
          allow_elastic: true,
        },
      )
    }
  }

  await open(page, "C", "/inbox")
  const agreeBtn = page
    .getByRole("button", { name: "同意", exact: true })
    .first()
  await expect(agreeBtn).toBeVisible()
  await agreeBtn.click()
  await expect(page.getByText("已同意", { exact: true }).first()).toBeVisible()

  await api("PUT", "/collab/settings", adminToken, {
    visibility_mode: "department_scoped",
    approval_mode: "direct_consent",
  })
  await open(page, "B", `/plan/goal/${goalId}`)
  await expect(page.getByTestId("plan-canvas-board")).toBeVisible()
  await expect(page.locator("body")).toContainText("其他部门成员（细节已隐藏）")
  await expect(page.locator("body")).not.toContainText("合成测试员工")
})
