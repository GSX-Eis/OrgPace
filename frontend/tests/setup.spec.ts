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
  await page.goto("/")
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

test("model re-edit clears stale test pass and governance capacity toggles workspace route immediately", async ({
  page,
  modelUrl,
}) => {
  await initialize(page)
  await configureModel(page, modelUrl)
  await page.getByRole("button", { name: "测试连接", exact: true }).click()
  await expect(page.getByText(/连通性测试通过（\d+ ms）/)).toBeVisible({
    timeout: 45000,
  })
  await page.getByLabel("模型名称", { exact: true }).fill("synthetic-b")
  await expect(page.getByText(/连通性测试通过/)).toHaveCount(0)
  await page.route("**/api/v1/orgs/*/model-setting/test", (route) =>
    route.fulfill({ status: 200, json: { ok: false, message: "连接超时" } }),
  )
  await page.getByRole("button", { name: "保存", exact: true }).click()
  await expect(page.getByText("模型设置已保存。")).toBeVisible()
  await expect(page.getByText(/连通性测试通过/)).toHaveCount(0)
  await page.getByRole("button", { name: "测试连接", exact: true }).click()
  await expect(page.getByRole("alert")).toContainText("连通性测试失败")
  await expect(page.getByText(/连通性测试通过/)).toHaveCount(0)
  await page.unroute("**/api/v1/orgs/*/model-setting/test")
  await page
    .getByRole("button", { name: "暂不配置模型，降级手动填表", exact: true })
    .click()
  const govToggle = page.getByRole("button", { name: /确认审批规则/ })
  await govToggle.click()
  await page.getByLabel("启用规划与负荷功能", { exact: true }).check()
  await page.getByRole("button", { name: "保存治理规则", exact: true }).click()
  await expect(
    page
      .getByRole("region", { name: /确认审批规则/ })
      .getByText("已完成", { exact: true }),
  ).toBeVisible()
  await page
    .getByRole("button", { name: "跳过剩余，先进入工作台", exact: true })
    .click()
  await expect(page).toHaveURL("/collab")
  await expect(
    page
      .getByTestId("app-rail")
      .getByRole("link", { name: "规划", exact: true }),
  ).toBeVisible()
  await page
    .getByTestId("app-rail")
    .getByRole("link", { name: "启动", exact: true })
    .click()
  await govToggle.click()
  await page.getByLabel("启用规划与负荷功能", { exact: true }).uncheck()
  await page.getByRole("button", { name: "保存治理规则", exact: true }).click()
  await expect(page.getByText("治理规则已保存。")).toBeVisible()
  await page
    .getByRole("button", { name: "跳过剩余，先进入工作台", exact: true })
    .click()
  await expect(page).toHaveURL(/\/assistant\?mode=admin/)
})

test("setup session persists across reloads, forwards continue prompt, and guards org rename", async ({
  page,
  modelUrl,
}) => {
  await initialize(page)
  await configureModel(page, modelUrl)
  await page
    .getByRole("button", { name: "启用并展开里程碑 2", exact: true })
    .click()
  await expect(page.getByText("已完成 1 / 4", { exact: true })).toBeVisible()
  await page.goto("/assistant?mode=admin")
  await expect(page).toHaveURL(/\/assistant\?mode=admin/)
  await page
    .getByRole("link", { name: /首次设置/ })
    .first()
    .click()
  await expect(page).toHaveURL(/\/assistant\?mode=admin&session=/)
  const sessionUrl = page.url()
  const steps = page.getByRole("list", { name: "设置步骤" })
  await expect(steps).toBeVisible()
  await page.getByText("企业名称 · 已完成（展开修改）", { exact: true }).click()
  await page.route("**/api/v1/orgs/*", (route) =>
    route.request().method() === "PATCH"
      ? route.fulfill({ status: 500, json: { detail: "保存失败，请重试" } })
      : route.continue(),
  )
  await page.getByLabel("企业名称", { exact: true }).fill("合成更新")
  await page.getByRole("button", { name: "保存企业名称", exact: true }).click()
  await expect(page.getByRole("alert")).toContainText("保存失败，请重试")
  await expect(page.getByLabel("企业名称", { exact: true })).toBeEnabled()
  await expect(steps).toBeVisible()
  await page.unroute("**/api/v1/orgs/*")
  await page.getByLabel("企业名称", { exact: true }).fill("合成测试企业更新")
  await page.getByRole("button", { name: "保存企业名称", exact: true }).click()
  await expect(
    page.getByRole("img", { name: "合成测试企业更新" }),
  ).toBeVisible()
  let savedReply: unknown
  await page.route(
    "**/admin-assistant/sessions/*/messages?*",
    async (route) => {
      const response = await route.fetch()
      const initial = await response.json()
      await route.fulfill({
        json: savedReply
          ? [
              ...initial,
              {
                id: crypto.randomUUID(),
                role: "assistant",
                payload: savedReply,
                created_at: new Date().toISOString(),
              },
            ]
          : initial,
      })
    },
  )
  const sent: string[] = []
  await page.route("**/admin-assistant/sessions/*/turns?*", async (route) => {
    sent.push(route.request().postDataJSON().text)
    const reply = {
      messages: [{ type: "text", text: "先导入员工名单，请上传名单材料。" }],
    }
    expect(route.request().url()).toContain(
      new URL(sessionUrl).searchParams.get("session")!,
    )
    savedReply = reply
    await route.fulfill({
      contentType: "application/x-ndjson",
      body: `${JSON.stringify({ type: "final", response: reply })}\n`,
    })
  })
  await page.reload()
  await expect(page).toHaveURL(sessionUrl)
  await expect(steps).toBeVisible()
  await page.getByText("企业名称 · 已完成（展开修改）", { exact: true }).click()
  await expect(page.getByLabel("企业名称", { exact: true })).toHaveValue(
    "合成测试企业更新",
  )
  await page
    .getByRole("button", { name: "继续完成首次设置", exact: true })
    .click()
  await expect(
    page.getByText("先导入员工名单，请上传名单材料。").last(),
  ).toBeVisible()
  expect(sent).toEqual(["帮我完成首次设置"])
  await page.goto("/admin/assistant")
  await expect(steps).toHaveCount(0)
  await expect(
    page.getByRole("heading", { name: "有什么可以帮你处理？" }),
  ).toBeVisible()
})
