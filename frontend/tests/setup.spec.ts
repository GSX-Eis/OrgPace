import type { Page } from "@playwright/test"
import { expectChineseCopy } from "./utils/copy"
import { configureModel, expect, test } from "./utils/model"

test.use({ storageState: { cookies: [], origins: [] } })
test.describe.configure({ mode: "serial" })
const invalidLink = "初始化链接无效或已过期，请联系部署人员重新获取。"

async function fillSetup(page: Page) {
  await page.getByLabel("企业名称", { exact: true }).fill("合成测试医院")
  await page
    .getByLabel("管理员邮箱", { exact: true })
    .fill(`setup-${crypto.randomUUID()}@example.com`)
  await page.getByLabel("密码", { exact: true }).fill("synthetic-password-2026")
  await page
    .getByLabel("确认密码", { exact: true })
    .fill("synthetic-password-2026")
}

async function initialize(page: Page) {
  const response = await page.request.post("/api/v1/private/setup-tokens", {
    data: { purpose: "new_org" },
  })
  expect(response.ok()).toBeTruthy()
  const { token } = await response.json()
  await page.goto(`/setup#token=${token}`)
  await fillSetup(page)
  await expect(page).toHaveURL(/\/setup$/)
  await page.getByRole("button", { name: "创建企业并继续" }).click()
  await expect(page).toHaveURL("/onboarding")
  await expect(
    page.getByRole("heading", { name: "欢迎配置「合成测试医院」", level: 1 }),
  ).toBeVisible()
  await expect(page.getByText("已完成 0 / 4", { exact: true })).toBeVisible()
  await expect(
    page.getByRole("button", { name: "跳过剩余，先进入工作台", exact: true }),
  ).toBeDisabled()
  return token
}

test("initialize, configure model, and advance onboarding milestones", async ({
  page,
  modelUrl,
}, testInfo) => {
  await initialize(page)
  await page
    .getByRole("button", { name: "启用并展开里程碑 2", exact: true })
    .click()
  await expect(page.getByRole("alert")).toContainText("模型")
  await configureModel(page, modelUrl)
  await page.getByRole("button", { name: "测试连接", exact: true }).click()
  await expect(page.getByText(/连通性测试通过（\d+ ms）/)).toBeVisible({
    timeout: 45000,
  })
  await page
    .getByRole("button", { name: "启用并展开里程碑 2", exact: true })
    .click()
  await expect(page.getByText("已完成 1 / 4", { exact: true })).toBeVisible()
  await expect(
    page.getByRole("button", { name: "跳过剩余，先进入工作台", exact: true }),
  ).toBeEnabled()
  await expect(
    page.getByRole("tab", { name: "✦ AI 快捷引导舱（默认）", exact: true }),
  ).toHaveAttribute("aria-selected", "true")
  await page.reload()
  await expect(page).toHaveURL("/onboarding")
  await expect(page.getByText("已完成 1 / 4", { exact: true })).toBeVisible()
  await page.getByRole("button", { name: "暂缓此步", exact: true }).click()
  await expect(
    page
      .getByRole("region", { name: "搭建能力词典与画像扩展字段" })
      .getByText("已暂缓", { exact: true }),
  ).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath("setup-onboarding.png") })
  await page
    .getByRole("button", { name: "跳过剩余，先进入工作台", exact: true })
    .click()
  await expect(page).toHaveURL(/\/assistant\?mode=admin/)
  await expect(page.getByTestId("onboarding-progress-dot")).toBeVisible()
  await page
    .getByTestId("app-rail")
    .getByRole("link", { name: "启动", exact: true })
    .click()
  await expect(page).toHaveURL("/onboarding")
})

test("initialization validation and mobile onboarding layout at 375px", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 375, height: 812 })
  const token = await initialize(page)
  await page.reload()
  await expect(page).toHaveURL("/onboarding")
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBeTruthy()
  await page.screenshot({
    path: testInfo.outputPath("setup-start-mobile.png"),
    fullPage: true,
  })
  await page.goto(`/setup#token=${token}`)
  await fillSetup(page)
  const email = page.getByLabel("管理员邮箱", { exact: true })
  const validEmail = await email.inputValue()
  await email.fill("invalid-email")
  await page.getByRole("button", { name: "创建企业并继续" }).click()
  expect(
    await email.evaluate((input: HTMLInputElement) => input.validity.valid),
  ).toBe(false)
  await email.fill(validEmail)
  await page.getByRole("button", { name: "创建企业并继续" }).click()
  await expect(page.getByRole("alert")).toHaveText(invalidLink)
})

test("missing and invalid initialization links and uninitialized login hint", async ({
  page,
}) => {
  await page.goto("/setup")
  await expect(page.getByRole("alert")).toHaveText(invalidLink)
  await page.goto("/setup#token=invalid")
  await fillSetup(page)
  await page.getByLabel("确认密码", { exact: true }).fill("different-password")
  await page.getByRole("button", { name: "创建企业并继续" }).click()
  await expect(page.getByRole("alert")).toHaveText("两次输入的密码不一致")
  await page
    .getByLabel("确认密码", { exact: true })
    .fill("synthetic-password-2026")
  await page.getByRole("button", { name: "创建企业并继续" }).click()
  await expect(page.getByRole("alert")).toHaveText(invalidLink)
  await page.route("**/setup/status", (route) =>
    route.fulfill({ json: { initialized: false } }),
  )
  await page.goto("/login")
  await expect(page.getByRole("status")).toContainText("系统尚未初始化")
  await expectChineseCopy(page)
})

test("skip model shows degraded banner, guards AI tab, and redirects /setup-wizard", async ({
  page,
}) => {
  await initialize(page)
  await page
    .getByRole("button", { name: "暂不配置模型，降级手动填表", exact: true })
    .click()
  await expect(page.getByText(/当前未连接 AI 模型/)).toBeVisible()
  await expect(
    page.getByRole("tab", { name: "手动填表（备用）", exact: true }),
  ).toHaveAttribute("aria-selected", "true")
  await page
    .getByRole("tab", { name: "✦ AI 快捷引导舱（默认）", exact: true })
    .click()
  await expect(page.getByRole("alert")).toContainText(
    "请先在里程碑 1 配置并启用 AI 模型",
  )
  await page.reload()
  await expect(page).toHaveURL("/onboarding")
  await expect(page.getByText(/当前未连接 AI 模型/)).toBeVisible()
  await page
    .getByRole("button", { name: "跳过剩余，先进入工作台", exact: true })
    .click()
  await expect(page).toHaveURL(/\/assistant\?mode=admin/)
  const todo = page
    .getByRole("listitem")
    .filter({ hasText: "步首次设置没完成" })
  await expect(
    todo.getByRole("link", { name: "去处理", exact: true }),
  ).toHaveAttribute("href", "/onboarding")
  await page.goto("/setup-wizard")
  await expect(page).toHaveURL("/onboarding")
  await expect(page.getByTestId("onboarding-progress-dot")).toBeVisible()
})

test("model save failure keeps onboarding milestone editable", async ({
  page,
  modelUrl,
}) => {
  await initialize(page)
  await page.route("**/api/v1/orgs/*/model-setting", (route) =>
    route.request().method() === "PUT"
      ? route.fulfill({
          status: 500,
          json: { detail: "保存失败，请重试" },
        })
      : route.continue(),
  )
  await page.getByLabel("模型类型").selectOption("openai_compatible")
  await page.getByLabel("启用模型").check()
  await page.getByLabel("模型名称", { exact: true }).fill("synthetic")
  await page.getByLabel(/base URL/).fill(modelUrl)
  await page.getByLabel("密钥", { exact: false }).first().fill("synthetic-key")
  await page.getByRole("button", { name: "保存", exact: true }).click()
  await expect(page.getByRole("alert")).toContainText("保存失败，请重试")
  await expect(page.getByLabel("模型名称", { exact: true })).toBeEnabled()
  await expect(page).toHaveURL("/onboarding")
})
