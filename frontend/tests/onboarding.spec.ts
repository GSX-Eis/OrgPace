import type { Locator, Page } from "@playwright/test"
import { expectChineseCopy, expectEnglishCopy, RAW_KEY_RE } from "./utils/copy"
import { configureModel, expect, test } from "./utils/model"

test.use({ storageState: { cookies: [], origins: [] } })
test.describe.configure({ mode: "serial" })

async function createSetupToken(page: Page) {
  const response = await page.request.post("/api/v1/private/setup-tokens", {
    data: { purpose: "new_org" },
  })
  expect(response.ok()).toBeTruthy()
  return (await response.json()).token as string
}

async function submitSetupForm(page: Page, orgName = "合成测试企业") {
  await page.getByLabel("企业名称", { exact: true }).fill(orgName)
  await page
    .getByLabel("管理员邮箱", { exact: true })
    .fill(`onboarding-${crypto.randomUUID()}@example.com`)
  await page.getByLabel("密码", { exact: true }).fill("synthetic-password-2026")
  await page
    .getByLabel("确认密码", { exact: true })
    .fill("synthetic-password-2026")
  await page.getByRole("button", { name: "创建企业并继续" }).click()
  await expect(page).toHaveURL("/onboarding")
  await expect(
    page.getByRole("heading", { name: `欢迎配置「${orgName}」`, level: 1 }),
  ).toBeVisible()
  await expect(page.getByText("已完成 0 / 4", { exact: true })).toBeVisible()
  await expect(
    page.getByRole("button", { name: "跳过剩余，先进入工作台", exact: true }),
  ).toBeDisabled()
}

async function initializeToOnboarding(page: Page, orgName = "合成测试企业") {
  const token = await createSetupToken(page)
  await page.goto(`/setup#token=${token}`)
  await submitSetupForm(page, orgName)
  return token
}

function milestoneRegion(page: Page, title: string): Locator {
  return page.getByRole("region", { name: title })
}

async function expectDegradedManualTab(region: Locator) {
  await expect(
    region.getByRole("tab", { name: "手动填表（备用）", exact: true }),
  ).toHaveAttribute("aria-selected", "true")
  await region
    .getByRole("tab", { name: "✦ AI 快捷引导舱（默认）", exact: true })
    .click()
  await expect(region.getByRole("alert")).toContainText(
    "请先在里程碑 1 配置并启用 AI 模型",
  )
}

async function connectAndEnableModel(page: Page, modelUrl: string) {
  await configureModel(page, modelUrl)
  await page.getByRole("button", { name: "测试连接", exact: true }).click()
  await expect(page.getByText(/连通性测试通过（\d+ ms）/)).toBeVisible({
    timeout: 45000,
  })
  await page
    .getByRole("button", { name: "启用并展开里程碑 2", exact: true })
    .click()
  await expect(
    milestoneRegion(page, "搭建能力词典与画像扩展字段").getByRole("button", {
      name: /搭建能力词典与画像扩展字段/,
    }),
  ).toHaveAttribute("aria-expanded", "true")
}

test("path 1: AI primary onboarding loop from model setup through copilot and workspace", async ({
  page,
  modelUrl,
}) => {
  test.setTimeout(150000)
  await initializeToOnboarding(page)

  // Cannot bypass Milestone 1 without enabling a model.
  await page
    .getByRole("button", { name: "启用并展开里程碑 2", exact: true })
    .click()
  await expect(page.getByRole("alert")).toContainText("模型")

  await connectAndEnableModel(page, modelUrl)
  await expect(page.getByText("已完成 1 / 4", { exact: true })).toBeVisible()
  await expect(
    page.getByRole("button", { name: "跳过剩余，先进入工作台", exact: true }),
  ).toBeEnabled()

  const m2 = milestoneRegion(page, "搭建能力词典与画像扩展字段")
  await expect(
    m2.getByRole("tab", { name: "✦ AI 快捷引导舱（默认）", exact: true }),
  ).toHaveAttribute("aria-selected", "true")

  // Reload stays on /onboarding with 1 / 4 progress.
  await page.reload()
  await expect(page).toHaveURL("/onboarding")
  await expect(page.getByText("已完成 1 / 4", { exact: true })).toBeVisible()

  // Milestone 2: apply built-in tech-rnd template + employee fields via real ChangeSetCard.
  await m2.getByRole("button", { name: /科技研发推荐（tech-rnd）/ }).click()
  const m2Card = m2.getByRole("region", { name: "设置改动确认卡" })
  await expect(m2Card).toBeVisible({ timeout: 30000 })
  await expect(m2Card).toContainText("应用能力词典模板")
  await m2Card.getByRole("button", { name: "确认生效", exact: true }).click()
  await expect(page.getByText("已完成 2 / 4", { exact: true })).toBeVisible()
  await expect(m2.getByText("已完成", { exact: true })).toBeVisible()

  const m3 = milestoneRegion(page, "导入组织架构、员工花名册与首批账号")
  await expect(
    m3.getByRole("button", { name: /导入组织架构、员工花名册与首批账号/ }),
  ).toHaveAttribute("aria-expanded", "true")

  // Milestone 3: bulk roster import requires high-risk 2nd confirmation; then issue accounts & download .xlsx.
  await m3.getByRole("button", { name: /建立最小试点团队/ }).click()
  const rosterCard = m3.getByRole("region", { name: "设置改动确认卡" }).first()
  await expect(rosterCard).toBeVisible({ timeout: 30000 })
  await rosterCard
    .getByRole("button", { name: "确认生效", exact: true })
    .click()
  await expect(rosterCard.getByRole("status")).toHaveText("请再次确认")
  await rosterCard
    .getByRole("button", { name: "再次确认", exact: true })
    .click()
  await expect(rosterCard.getByRole("status")).toHaveText("已应用")

  await m3
    .getByRole("textbox", { name: "向 AI 引导舱描述配置需求" })
    .fill("签发首批账号")
  await m3.getByRole("button", { name: "发送", exact: true }).click()
  const issueCard = m3.getByRole("region", { name: "设置改动确认卡" }).last()
  await expect(issueCard).toContainText("发放账号", { timeout: 30000 })
  await issueCard.getByRole("button", { name: "确认生效", exact: true }).click()

  await expect(
    page.getByText("一次性初始账号凭据（仅本次展示，请立即下载或复制）"),
  ).toBeVisible()
  const downloadPromise = page.waitForEvent("download")
  await page.getByRole("button", { name: "下载账号表", exact: true }).click()
  const download = await downloadPromise
  expect(download.suggestedFilename()).toMatch(/\.xlsx$/)
  expect(await download.failure()).toBeNull()

  await expect(page.getByText("已完成 3 / 4", { exact: true })).toBeVisible()
  const m4 = milestoneRegion(
    page,
    "确认审批规则 (E21/E51)、70%/30% 负荷与外部接入",
  )
  await expect(
    m4.getByRole("button", {
      name: /确认审批规则 \(E21\/E51\)、70%\/30% 负荷与外部接入/,
    }),
  ).toHaveAttribute("aria-expanded", "true")

  // Verify floating AI copilot & 3 compliance red-line presets.
  await page
    .getByRole("button", { name: "✦ 问问 AI 副驾", exact: true })
    .click()
  const copilot = page.getByRole("region", { name: "配置问答副驾" })
  await expect(copilot).toBeVisible()
  for (const [label, answer] of [
    ["部门经理 (E8) 能看到哪些下属和受限自述？", /获授权部门及其全部下级部门/],
    [
      "正式画像会被用来做绩效或薪酬评估吗？",
      /严禁用于绩效考核、薪酬定级或晋升判断/,
    ],
    [
      "「免经理确认」和「无需审批 (E51)」有什么区别？",
      /免经理确认由本人确认后发布为「暂定」/,
    ],
  ] as const) {
    const button = copilot.getByRole("button", { name: label, exact: true })
    await expect(button).toBeEnabled()
    await button.click()
    await expect(copilot.getByRole("log")).toContainText(answer, {
      timeout: 30000,
    })
  }
  await copilot
    .getByRole("button", { name: "关闭问答副驾", exact: true })
    .click()

  // Milestone 4: relaxed governance preset triggers high-risk 2nd confirmation -> 4 / 4 -> workspace.
  await m4.getByRole("button", { name: /轻量敏捷协作/ }).click()
  const govCard = m4.getByRole("region", { name: "设置改动确认卡" })
  await expect(govCard).toBeVisible({ timeout: 30000 })
  await govCard.getByTestId("policy-write-gate-confirm").check()
  await govCard.getByRole("button", { name: "确认生效", exact: true }).click()
  await expect(govCard.getByRole("status")).toHaveText("请再次确认")
  await govCard.getByRole("button", { name: "再次确认", exact: true }).click()

  await expect(page.getByText("已完成 4 / 4", { exact: true })).toBeVisible()
  await page
    .getByRole("button", { name: "完成并进入工作台", exact: true })
    .click()
  await expect(page).toHaveURL(/\/assistant\?mode=admin/)
  await expect(page.getByTestId("onboarding-progress-dot")).toHaveCount(0)
  await expect(
    page.getByRole("link", { name: "企业初始化引导", exact: true }),
  ).toHaveCount(0)
  await page.goto("/onboarding")
  await expect(page.getByText("已完成 4 / 4", { exact: true })).toBeVisible()
})

test("path 2: skip model degraded fallback, manual completion, and re-enabling AI", async ({
  page,
  modelUrl,
}) => {
  test.setTimeout(120000)
  await initializeToOnboarding(page)

  await page
    .getByRole("button", { name: "暂不配置模型，降级手动填表", exact: true })
    .click()
  await expect(
    page.getByText(
      /当前未连接 AI 模型 · 里程碑 2–4 已切换至「手动填表（备用）」/,
    ),
  ).toBeVisible()
  await expect(
    page.getByRole("button", { name: "✦ 问问 AI 副驾", exact: true }),
  ).toHaveCount(0)

  const m2 = milestoneRegion(page, "搭建能力词典与画像扩展字段")
  await expectDegradedManualTab(m2)
  await page.reload()
  await expect(page).toHaveURL("/onboarding")
  await expect(
    page.getByText(
      /当前未连接 AI 模型 · 里程碑 2–4 已切换至「手动填表（备用）」/,
    ),
  ).toBeVisible()
  await expect(
    m2.getByRole("tab", { name: "手动填表（备用）", exact: true }),
  ).toHaveAttribute("aria-selected", "true")

  // Milestone 2 manual: built-in 11 templates + extended fields.
  const templateSelect = m2.getByLabel("选择内置行业模板", { exact: true })
  expect(await templateSelect.locator("option").count()).toBeGreaterThanOrEqual(
    11,
  )
  await templateSelect.selectOption("saas-software")
  await m2.getByLabel("岗位序列", { exact: true }).check()
  await m2.getByLabel("工作地点", { exact: true }).check()
  await m2.getByRole("button", { name: "启用模板并保存", exact: true }).click()
  await expect(page.getByText("已完成 1 / 4", { exact: true })).toBeVisible()

  // Milestone 3 manual: E16 required work email validation + quick onboard + issue accounts.
  const m3 = milestoneRegion(page, "导入组织架构、员工花名册与首批账号")
  await expect(
    m3.getByRole("button", { name: /导入组织架构、员工花名册与首批账号/ }),
  ).toHaveAttribute("aria-expanded", "true")
  await expectDegradedManualTab(m3)
  await m3.getByLabel("工号", { exact: true }).fill("E101")
  await m3.getByLabel("姓名", { exact: true }).fill("李四")
  await m3.getByLabel("部门", { exact: true }).fill("研发中心/平台工程部")
  await m3.getByRole("button", { name: "录入并应用", exact: true }).click()
  await expect(
    m3
      .getByRole("alert")
      .filter({ hasText: "请填写工号、姓名、部门路径和工作邮箱" }),
  ).toBeVisible()
  await m3.getByLabel("工作邮箱（必填）", { exact: true }).fill("not-an-email")
  await m3.getByRole("button", { name: "录入并应用", exact: true }).click()
  await expect(
    m3.getByRole("alert").filter({ hasText: "工作邮箱格式无效" }),
  ).toBeVisible()
  await m3
    .getByLabel("工作邮箱（必填）", { exact: true })
    .fill(`lisi-${crypto.randomUUID()}@example.com`)
  await m3.getByRole("button", { name: "录入并应用", exact: true }).click()
  await expect(m3.getByText("已录入员工 李四。")).toBeVisible()

  const issueBtn = m3.getByRole("button", {
    name: "一键签发并下载密码表（.xlsx）",
    exact: true,
  })
  await expect(issueBtn).toBeEnabled()
  const dlPromise = page.waitForEvent("download")
  await issueBtn.click()
  expect(await (await dlPromise).failure()).toBeNull()
  await expect(page.getByText(/已签发 1 个初始账号/)).toBeVisible()
  await expect(page.getByText("已完成 2 / 4", { exact: true })).toBeVisible()

  // Milestone 4 manual: non-default governance persistence across reload.
  const m4 = milestoneRegion(
    page,
    "确认审批规则 (E21/E51)、70%/30% 负荷与外部接入",
  )
  await expect(
    m4.getByRole("button", {
      name: /确认审批规则 \(E21\/E51\)、70%\/30% 负荷与外部接入/,
    }),
  ).toHaveAttribute("aria-expanded", "true")
  await expectDegradedManualTab(m4)
  await m4.getByLabel("默认需要经理审批", { exact: true }).uncheck()
  await m4.getByLabel("员工确认期限（天）", { exact: true }).fill("7")
  await m4.getByLabel("企业时区", { exact: true }).selectOption("Asia/Tokyo")
  const capInput = m4.getByLabel("员工默认建议分配上限（配额 %）", {
    exact: true,
  })
  await capInput.fill("49")
  expect(
    await capInput.evaluate((input: HTMLInputElement) => input.validity.valid),
  ).toBe(false)
  await expect(
    m4.getByText("常规配额上限须为 50–100 之间的整数。", { exact: true }),
  ).toBeVisible()
  await capInput.fill("80")
  await m4.getByLabel("跨部门可见范围", { exact: true }).selectOption("open")
  await m4
    .getByLabel("协作确认方式", { exact: true })
    .selectOption("direct_consent")
  await m4
    .getByLabel("我已了解并确认放宽跨部门协作策略的影响", { exact: true })
    .check()
  const saveGovernance = m4.getByRole("button", {
    name: "保存治理规则",
    exact: true,
  })
  // Changed enterprise rules stay unsaveable until the write gate is confirmed.
  await expect(saveGovernance).toBeDisabled()
  await m4.getByTestId("policy-write-gate-confirm").check()
  await saveGovernance.click()
  await expect(page.getByText("已完成 3 / 4", { exact: true })).toBeVisible()
  await expect(m4.getByText("已完成", { exact: true })).toBeVisible()

  await page.reload()
  await m4.getByRole("button", { name: /确认审批规则/ }).click()
  await expect(
    m4.getByLabel("默认需要经理审批", { exact: true }),
  ).not.toBeChecked()
  await expect(
    m4.getByLabel("员工确认期限（天）", { exact: true }),
  ).toHaveValue("7")
  await expect(m4.getByLabel("企业时区", { exact: true })).toHaveValue(
    "Asia/Tokyo",
  )
  await expect(
    m4.getByLabel("员工默认建议分配上限（配额 %）", { exact: true }),
  ).toHaveValue("80")
  await expect(m4.getByLabel("跨部门可见范围", { exact: true })).toHaveValue(
    "open",
  )
  await expect(m4.getByLabel("协作确认方式", { exact: true })).toHaveValue(
    "direct_consent",
  )

  // Re-enable AI from degraded banner -> banner gone, AI pod & copilot unlocked.
  await page
    .getByRole("button", { name: "立即配置模型，开启 AI 引导舱", exact: true })
    .click()
  await connectAndEnableModel(page, modelUrl)
  await expect(page.getByText(/当前未连接 AI 模型/)).toHaveCount(0)
  await expect(page.getByText("已完成 4 / 4", { exact: true })).toBeVisible()
  await expect(
    page.getByRole("button", { name: "✦ 问问 AI 副驾", exact: true }),
  ).toBeVisible()
  await expect(
    m2.getByRole("tab", { name: "✦ AI 快捷引导舱（默认）", exact: true }),
  ).toHaveAttribute("aria-selected", "true")
  await expect(
    m2.getByRole("textbox", { name: "向 AI 引导舱描述配置需求" }),
  ).toBeEnabled()
})

test("path 3: skip remaining milestones into workspace, rail resume, /setup-wizard redirect, i18n, and 375px mobile", async ({
  page,
  modelUrl,
}) => {
  test.setTimeout(120000)
  const token = await createSetupToken(page)
  await page.goto(`/setup#token=${token}`)

  // Verify /setup LanguageSwitch 中文 / EN toggle.
  await expect(page.getByTestId("language-switch")).toBeVisible()
  await page.getByTestId("language-switch-en").click()
  await expect(
    page.getByRole("heading", { name: "Initialize Organization", level: 1 }),
  ).toBeVisible()
  await expect(page.locator("body")).not.toContainText(RAW_KEY_RE)
  await expectEnglishCopy(page)
  await page.getByTestId("language-switch-zh-CN").click()
  await expect(
    page.getByRole("heading", { name: "初始化企业", level: 1 }),
  ).toBeVisible()
  await expectChineseCopy(page)

  await submitSetupForm(page)
  await page.setViewportSize({ width: 375, height: 812 })
  await expect(
    milestoneRegion(page, "连接 AI 模型，解锁各阶段智能引导舱").getByRole(
      "button",
      { name: /连接 AI 模型/ },
    ),
  ).toHaveAttribute("aria-expanded", "true")
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBeTruthy()
  await page.setViewportSize({ width: 1280, height: 720 })

  await connectAndEnableModel(page, modelUrl)
  const m2 = milestoneRegion(page, "搭建能力词典与画像扩展字段")
  await m2.getByRole("button", { name: "暂缓此步", exact: true }).click()
  await expect(m2.getByText("已暂缓", { exact: true })).toBeVisible()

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
  // Revisiting / stays in workspace instead of forcing back to /onboarding.
  await page.goto("/")
  await expect(page).toHaveURL(/\/assistant\?mode=admin/)

  // /setup-wizard redirects to /onboarding.
  await page.goto("/setup-wizard")
  await expect(page).toHaveURL("/onboarding")
  await expect(page.getByTestId("onboarding-progress-dot")).toBeVisible()

  // Resume skipped milestone via Org Admin space "企业初始化引导" entry.
  await page.goto("/assistant?mode=admin")
  await page.getByTestId("enter-admin-space").click()
  await expect(page.getByTestId("onboarding-progress-dot")).toBeVisible()
  await page.getByRole("link", { name: "企业初始化引导", exact: true }).click()
  await expect(page).toHaveURL("/onboarding")

  const m2Toggle = m2.getByRole("button", {
    name: /搭建能力词典与画像扩展字段/,
  })
  if ((await m2Toggle.getAttribute("aria-expanded")) !== "true") {
    await m2Toggle.click()
  }
  await expect(m2.getByText("已暂缓", { exact: true })).toBeVisible()
  await m2.getByRole("tab", { name: "手动填表（备用）", exact: true }).click()
  await m2.getByRole("button", { name: "启用模板并保存", exact: true }).click()
  await expect(page.getByText("已完成 2 / 4", { exact: true })).toBeVisible()

  // Collapse open milestone before EN copy check so backend template catalog strings do not interfere.
  const m3Toggle = milestoneRegion(
    page,
    "导入组织架构、员工花名册与首批账号",
  ).getByRole("button", { name: /导入组织架构、员工花名册与首批账号/ })
  if ((await m3Toggle.getAttribute("aria-expanded")) === "true") {
    await m3Toggle.click()
  }

  // Verify /onboarding 中文 / EN switch with zero raw translation keys.
  await page.getByTestId("language-switch-en").click()
  await expect(
    page.getByRole("heading", { name: "Set up 合成测试企业", level: 1 }),
  ).toBeVisible()
  await expect(page.getByText("Completed 2 / 4", { exact: true })).toBeVisible()
  await expect(page.locator("body")).not.toContainText(RAW_KEY_RE)
  await expectEnglishCopy(page, { allow: ["合成测试企业", "合"] })

  await page.getByTestId("language-switch-zh-CN").click()
  await expect(
    page.getByRole("heading", { name: "欢迎配置「合成测试企业」", level: 1 }),
  ).toBeVisible()
  await expect(page.locator("body")).not.toContainText(RAW_KEY_RE)

  // Verify 375px mobile viewport has zero horizontal overflow.
  await page.setViewportSize({ width: 375, height: 812 })
  await page.reload()
  await expect(page).toHaveURL("/onboarding")
  await expect(
    page.getByRole("heading", { name: "欢迎配置「合成测试企业」", level: 1 }),
  ).toBeVisible()
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBeTruthy()
})
