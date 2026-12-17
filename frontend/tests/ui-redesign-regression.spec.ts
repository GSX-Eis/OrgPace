import {
  type APIRequestContext,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test"
import type {
  AppealPublic,
  ApprovalRole,
  AutoDelegatePublic,
  ConsentInfo,
  PatchOut,
  ReviewDetail,
  ReviewSummary,
  WorkloadRequestPublic,
} from "../src/client"
import { queueRow } from "./utils/approvals"
import { expectChineseCopy } from "./utils/copy"
import { setupProjectManagers } from "./utils/projects"
import { logInUser, logOutUser } from "./utils/user"

async function apiRequest(
  request: APIRequestContext,
  url: string,
  data?: object,
  token?: string,
  method = data ? "POST" : "GET",
) {
  const response = await request.fetch(url, {
    method,
    data,
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  })
  expect(response.ok(), await response.text()).toBeTruthy()
  return response.json()
}

const desktop = { width: 1440, height: 900 }
const mobile = { width: 390, height: 844 }
const demoPassword = process.env.DEMO_USER_PASSWORD!
const platformEmployee = "employee.platform@demo.example.com"

test.use({ viewport: desktop, storageState: { cookies: [], origins: [] } })

async function expectNoOverflow(page: Page) {
  await expect
    .poll(() =>
      page.evaluate(() =>
        Math.max(
          document.documentElement.scrollWidth,
          document.body.scrollWidth,
        ),
      ),
    )
    .toBeLessThanOrEqual(page.viewportSize()!.width)
}

async function box(locator: Locator) {
  await expect(locator).toBeVisible()
  return (await locator.boundingBox())!
}

async function expectOneRow(controls: Locator[]) {
  const bounds = await Promise.all(controls.map(box))
  expect(Math.max(...bounds.map(({ y }) => y))).toBeLessThan(
    Math.min(...bounds.map(({ y, height }) => y + height)),
  )
}

async function expectRightDrawer(page: Page, drawer: Locator) {
  await expect(drawer).toHaveAttribute("data-slot", "sheet-content")
  await expect
    .poll(async () => {
      const { x, width } = await box(drawer)
      return Math.round(x + width)
    })
    .toBe(page.viewportSize()!.width)
}

test("inbox keeps quick replies and editing in one card and saves the edited answer", async ({
  page,
  request,
}) => {
  await logInUser(page, platformEmployee, demoPassword)
  // The other inbox spec answers the separately seeded algorithm employee question.
  const questionText = "请描述一次你独立排查线上故障的经历。"
  await page.goto("/inbox")
  const list = page.getByRole("complementary", { name: "消息列表" })
  await list.getByRole("button", { name: new RegExp(questionText) }).click()
  const detail = page.getByRole("region", { name: "消息详情" })
  await expect(
    detail.getByRole("heading", { name: questionText }),
  ).toBeVisible()
  expect((await box(detail)).x).toBeGreaterThanOrEqual(
    (await box(list)).x + (await box(list)).width,
  )

  const form = detail.locator("form")
  await expect(form).toHaveCount(1)
  const quickReply = form
    .getByRole("group", { name: "快捷答复" })
    .getByRole("button", {
      name: "情况属实，我独立负责了相关工作",
    })
  const input = form.getByRole("textbox", { name: "你的回答" })
  const submit = form.getByRole("button", { name: "提交回答", exact: true })
  await expect(
    page.getByRole("button", { name: "提交回答", exact: true }),
  ).toHaveCount(1)
  await expect(submit).toBeDisabled()

  const submissions: string[] = []
  page.on("request", (sent) => {
    if (
      sent.method() === "POST" &&
      sent.url().includes("/me/questions/") &&
      sent.url().endsWith("/answer")
    )
      submissions.push(sent.url())
  })
  await quickReply.click()
  await expect(input).toBeFocused()
  await expect(input).toHaveValue("情况属实，我独立负责了相关工作")
  expect(submissions).toHaveLength(0)

  await page.setViewportSize(mobile)
  await expect(list).toBeHidden()
  await expectNoOverflow(page)
  const answer = "情况属实，我独立负责了相关工作，并用合成案例复查了故障恢复。"
  await input.fill(answer)
  await expect(quickReply).toHaveAttribute("aria-pressed", "false")
  const saved = page.waitForResponse(
    (response) =>
      response.url().includes("/me/questions/") &&
      response.url().endsWith("/answer"),
  )
  await submit.click()
  const result = await saved
  expect(result.ok()).toBeTruthy()
  await expect(detail.getByRole("status")).toHaveText(
    "已回答，已保存为受限自述证据",
  )
  expect(submissions).toHaveLength(1)
  const { answer_evidence_id } = await result.json()
  const base = new URL(result.url()).pathname.split("/me/questions/")[0]
  const authorization = await result.request().headerValue("authorization")
  if (!authorization) throw new Error("Missing authorization on inbox reply")
  const evidence = await request.get(`${base}/evidence/${answer_evidence_id}`, {
    headers: { Authorization: authorization },
  })
  expect(evidence.ok()).toBeTruthy()
  expect(await evidence.json()).toMatchObject({
    visibility: "restricted",
    content: { text: answer },
  })
  await expectNoOverflow(page)
})

test("review detail hides empty fields, opens evidence and switches decision reasons", async ({
  page,
  request,
}) => {
  const { base, adminToken, managerToken } = await setupProjectManagers(request)
  const description = "本人确认的合成审批证据"
  const draft = await apiRequest(
    request,
    `${base}/me/requests`,
    {
      items: [
        {
          op: "add",
          capability_key: "delivery",
          statement: "合成审批陈述",
          level: "routine",
          owner_statement: description,
        },
      ],
    },
    managerToken,
  )
  await apiRequest(
    request,
    `${base}/me/requests/${draft.id}/submit`,
    { revision: draft.revision },
    managerToken,
  )
  const orgId = base.split("/").pop()!
  await page.goto("/login")
  await page.evaluate(
    ({ token, org }) => {
      localStorage.setItem("access_token", token)
      localStorage.setItem("current_org_id", org)
    },
    { token: adminToken, org: orgId },
  )
  await page.goto(`/reviews/${draft.id}`)

  const changes = page.getByRole("region", { name: "待审批变更项" })
  await expect(changes).toContainText("合成审批陈述")
  await expectNoOverflow(page)
  await expectChineseCopy(page)
  await expect(changes.getByText(/^(暂无说明|无)$/)).toHaveCount(0)
  await expect(
    changes.getByText(/^(起草说明|待核实点|审批前员工反馈)：/),
  ).toHaveCount(0)
  const evidenceChip = changes.getByRole("button")
  await expect(evidenceChip).toHaveCount(1)
  await evidenceChip.click()
  const drawer = page.getByRole("dialog")
  await expectRightDrawer(page, drawer)
  await expect(drawer).toContainText(description)
  await drawer.getByRole("button", { name: "关闭", exact: true }).click()

  const decision = page.getByRole("group", { name: "合成交付的审批意见" })
  const reason = decision.getByRole("textbox", { name: "合成交付的原因" })
  await expect(decision.getByRole("button")).toHaveCount(2)
  await expect(reason).toHaveCount(0)
  for (const label of ["批准", "拒绝", "批准"]) {
    const selected = decision.getByRole("button", { name: label, exact: true })
    await selected.click()
    await expect(decision.getByRole("button", { pressed: true })).toHaveCount(1)
    await expect(selected).toHaveAttribute("aria-pressed", "true")
    if (label === "批准") await expect(reason).toHaveCount(0)
    else {
      await expect(reason).toBeVisible()
      await expect(reason).toHaveAttribute("required", "")
      await expect(decision.getByText("拒绝原因（必填）")).toBeVisible()
    }
  }
  await page.setViewportSize(mobile)
  await expect(
    decision.getByRole("button", { name: "批准", exact: true }),
  ).toBeVisible()
  await expectNoOverflow(page)
  await expectChineseCopy(page)
})

test("coverage is a compact row and an employee row opens quick peek before the profile", async ({
  page,
}) => {
  await logInUser(page, "manager.platform@demo.example.com", demoPassword)
  await page.goto("/employees")
  const coverage = page.getByRole("region", { name: "画像覆盖率" })
  const statuses = coverage
    .getByRole("button")
    .and(coverage.locator("[aria-pressed]"))
  await expect(statuses).toHaveCount(5)
  await expectOneRow([
    coverage.getByRole("heading", { name: "画像覆盖率" }),
    ...(await statuses.all()),
    coverage.getByRole("button", { name: "按部门分布" }),
  ])
  const bar = coverage.locator('[aria-hidden="true"]').filter({
    has: page.locator("span[style*=width]"),
  })
  await expect(bar).toBeVisible()
  const published = coverage.getByRole("button", { name: /^已发布/ })
  await published.click()
  await expect(published).toHaveAttribute("aria-pressed", "true")
  await published.click()

  const row = page.getByRole("row").filter({
    has: page.getByRole("cell", { name: "E02", exact: true }),
  })
  await row.getByRole("cell", { name: "E02", exact: true }).click()
  const drawer = page.getByRole("dialog", { name: "员工快速预览" })
  await expectRightDrawer(page, drawer)
  await expect(drawer).toContainText("张伟")
  await expect(page).toHaveURL(/\/employees\/?$/)
  await drawer.getByRole("link", { name: "进入完整画像" }).click()
  await expect(
    page.getByRole("heading", { name: "张伟", exact: true }),
  ).toBeVisible()
  await expect(page).toHaveURL(/\/employees\/[^/]+$/)
})

test("team workload toolbar stays on one line and the drawer switches directly between cells", async ({
  page,
  request,
}) => {
  const { base, targetManagerToken, accounts, open } =
    await setupProjectManagers(request)
  const start = (
    await apiRequest(
      request,
      `${base}/capacity/workloads/me`,
      undefined,
      targetManagerToken,
    )
  ).weeks[0].week_start as string
  const later = (days: number) =>
    new Date(Date.parse(`${start}T12:00:00Z`) + days * 86400000)
      .toISOString()
      .slice(0, 10)
  const dev = accounts.find((row) => row.employee_code === "D")!
  await apiRequest(
    request,
    `${base}/capacity/weeks`,
    {
      items: [{ employee_id: dev.id, other_percent: 40 }],
      start_week: start,
      end_week: later(14),
    },
    targetManagerToken,
    "PUT",
  )
  await open(page, "B", "/capacity?tab=team")
  await expectOneRow([
    page.getByRole("combobox", { name: "部门筛选" }),
    page.getByRole("button", { name: "上一期" }),
    page.getByRole("button", { name: "回到本周" }),
    page.getByRole("button", { name: "下一期" }),
    page.getByRole("button", { name: "团队负荷说明和图例" }),
    page.getByRole("button", { name: "沿用上次配置" }),
    page.getByRole("button", { name: "回撤最近一次沿用" }),
  ])
  const table = page.getByRole("table", { name: "团队负荷，按部门、姓名排序" })
  const row = table.getByRole("row").filter({ hasText: "合成研发员工" })
  const cells = row.getByRole("button", { name: /查看负荷明细$/ })
  await expect(cells).toHaveCount(8)
  await cells.first().click()
  const drawer = page.getByRole("dialog", { name: "负荷明细 · 合成研发员工" })
  await expectRightDrawer(page, drawer)
  await expect(drawer).not.toHaveAttribute("aria-modal", "true")
  await expect(page.locator('[data-slot="sheet-overlay"]')).toHaveCount(0)
  await expect(drawer).toContainText(`${start} 至 ${later(6)}`)
  await expect(
    drawer.getByRole("button", { name: "添加请假日期" }),
  ).toBeEnabled()
  await cells.nth(1).click()
  await expect(drawer).toContainText(`${later(7)} 至 ${later(13)}`)
  await expect(cells.first()).toHaveAttribute("aria-pressed", "false")
  await expect(cells.nth(1)).toHaveAttribute("aria-pressed", "true")
  await expectNoOverflow(page)
})

test("business action returns to its topbar slot after a working assistant conversation", async ({
  page,
  request,
}) => {
  const { open } = await setupProjectManagers(request)
  await open(page, "B", "/capacity?tab=mine")
  const slot = page.locator("header #workspace-topbar-actions")
  const action = page.getByRole("button", { name: "申请调整", exact: true })
  await expect(
    slot.getByRole("button", { name: "申请调整", exact: true }),
  ).toBeEnabled()
  await expect(action).toHaveCount(1)
  await page.getByRole("link", { name: "AI 助手", exact: true }).click()
  await expect(page).toHaveURL(/\/assistant(?:\?|$)/)
  await expect(slot).toHaveCount(0)
  await expect(action).toHaveCount(0)

  await page.route("**/bot/sessions/*/turns?*", (route) =>
    route.fulfill({
      contentType: "application/x-ndjson",
      body: `${JSON.stringify({ type: "final", response: { text: "已收到合成回归消息", cards: [], stopped: false } })}\n`,
    }),
  )
  const panel = page.getByRole("region", { name: "助手", exact: true })
  const input = panel.getByRole("textbox", { name: "发给助手的消息" })
  await input.fill("合成回归消息")
  await panel.getByRole("button", { name: "发送", exact: true }).click()
  await expect(panel.getByRole("log")).toContainText("已收到合成回归消息")
  await expect(input).toHaveValue("")
  await expectNoOverflow(page)
  await page.setViewportSize(mobile)
  await expect(input).toBeInViewport()
  await expectNoOverflow(page)
  await page.setViewportSize(desktop)

  await page.goBack()
  await expect(page).toHaveURL("/capacity?tab=mine")
  await expect(action).toHaveCount(1)
  const restoredAction = slot.getByRole("button", {
    name: "申请调整",
    exact: true,
  })
  await restoredAction.click()
  await expect(page.getByRole("dialog", { name: "申请调整" })).toBeVisible()
})

for (const viewport of [desktop, mobile]) {
  test(`primary non-assistant routes have Chinese copy and fit ${viewport.width}×${viewport.height}`, async ({
    page,
    request,
  }) => {
    test.setTimeout(120_000)
    await page.setViewportSize(viewport)
    const errors: string[] = []
    page.on("pageerror", (error) => errors.push(error.message))
    page.on("console", (message) => {
      if (message.type() === "error") errors.push(message.text())
    })
    const visit = async (
      path: string,
      title: string,
      terms: string[] = [],
      fixtureValues: string[] = [],
    ) => {
      await test.step(path.split("#")[0], async () => {
        await page.goto(path)
        await expect(
          page.getByRole("heading", { name: title, exact: true, level: 1 }),
        ).toBeVisible()
        await expect(
          page.getByRole("status", { name: "正在加载" }),
        ).toHaveCount(0)
        await page.waitForLoadState("networkidle")
        await page.evaluate(() => document.fonts.ready.then(() => undefined))
        await expectNoOverflow(page)
        await expectChineseCopy(page, terms, fixtureValues)
        expect(errors).toEqual([])
      })
    }
    await visit("/login", "登录知程")
    const setup = await request.post("/api/v1/private/setup-tokens", {
      data: { purpose: "new_org" },
    })
    expect(setup.ok()).toBeTruthy()
    await visit(`/setup#token=${(await setup.json()).token}`, "初始化企业")

    await logInUser(page, "admin@demo.example.com", demoPassword)
    for (const [path, title, terms] of [
      ["/inbox", "收件箱", ["AI"]],
      ["/reviews", "待审批", ["AI", "MCP", "self_consent"]],
      ["/employees", "员工", ["AI"]],
      ["/org-chart", "组织架构", ["AI"]],
      ["/admin/rules?tab=dictionary", "能力词典", ["AI", "SQL", "Python"]],
      ["/admin/rules?tab=approval", "审批规则", ["AI"]],
      ["/admin/rules?tab=reminders", "定期提醒", ["AI"]],
      ["/admin/rules?tab=capacity", "负荷与需求规则", ["AI"]],
      ["/settings?section=account", "账号与安全", ["AI"]],
      [
        "/settings?section=integrations",
        "连接与集成",
        ["Jira", "Telegram", "Slack"],
      ],
      ["/settings?section=preferences", "偏好与代理", ["AI"]],
      [
        "/admin/data-ai?tab=sources",
        "数据来源",
        ["AI", "Atlassian", "Cloud", "Data Center"],
      ],
      ["/admin/data-ai?tab=im", "IM 入口", ["AI", "Telegram", "Slack"]],
      [
        "/admin/data-ai?tab=model",
        "模型",
        [
          "AI",
          "OpenAI",
          "ChatGPT",
          "Anthropic",
          "Claude",
          "Google",
          "Gemini",
          "API Key",
        ],
      ],
      ["/admin/data-ai?tab=bot", "内置助手", ["AI"]],
      ["/admin/audit", "审计日志", ["AI"]],
    ] as const) {
      await visit(path, title, [...terms])
    }

    await logOutUser(page)
    await logInUser(page, platformEmployee, demoPassword)
    const consent = {
      client_name: "合成测试工具",
      org_name: "合成授权企业",
      callback_host: "client.example",
      reason: null,
    } satisfies ConsentInfo
    await page.route("**/api/v1/oauth/consent?*", (route) =>
      route.fulfill({ json: consent }),
    )
    await visit(
      "/oauth/consent?request=synthetic",
      "合成测试工具 申请访问你的账号",
      [],
      [consent.callback_host],
    )
    await expect(
      page
        .getByRole("list", { name: "授权后，该工具可以" })
        .getByRole("listitem"),
    ).toHaveCount(3)

    const openNav = page.getByRole("button", { name: "打开空间导航" })
    const sheet = page.getByRole("dialog", { name: "空间导航", exact: true })
    const clickNav = async (name: string) => {
      if (await openNav.isVisible()) {
        await openNav.click()
        await sheet.getByRole("link", { name, exact: true }).click()
        await expect(sheet).toBeHidden()
      } else {
        await page.getByRole("link", { name, exact: true }).click()
      }
    }
    await clickNav("返回日常工作台")
    await clickNav("我的能力画像")
    await expect(
      page.getByRole("heading", { name: "张伟", exact: true, level: 1 }),
    ).toBeVisible()
    await visit(new URL(page.url()).pathname, "张伟")

    await logOutUser(page)
    const { open } = await setupProjectManagers(request)
    await open(page, "B", "/capacity?tab=mine")
    await visit("/capacity?tab=mine", "我的负荷")
    await expect(
      page.getByRole("button", { name: "申请调整", exact: true }),
    ).toBeInViewport({ ratio: 1 })
    await visit("/capacity?tab=team", "团队负荷")
    await visit("/plan", "项目计划", ["AI", "DOCX", "PPTX"])
    await visit("/plan/schedule", "排期总览", ["AI"])
  })
}

// Stage 3 option B approval workbench: golden E2E at both desktop viewports.
// Queue data is mocked so every risk class is present; no real review is touched.
const tablet = { width: 1024, height: 768 }
const ownEmployeeId = "own-employee"
const stamp = (day: number) =>
  `2026-12-${String(day).padStart(2, "0")}T08:00:00Z`
const profileRow = (
  id: string,
  name: string,
  day: number,
  extra: Partial<ReviewSummary> = {},
): ReviewSummary => ({
  id,
  subject_employee_id: `employee-${id}`,
  employee_name: name,
  department_name: "合成研发部",
  submitted_at: stamp(day),
  submitted_via: "web",
  client_name: null,
  owner_reviewed: true,
  item_count: 1,
  can_decide: true,
  revision: 3,
  has_employee_feedback: false,
  safe_batch_eligible: true,
  capability_preview: ["合成交付：needs_support → routine"],
  ...extra,
})
const workloadRow = (
  id: string,
  name: string,
  percent: number,
  day: number,
  actingFor?: string,
): WorkloadRequestPublic => ({
  id,
  employee_id: `employee-${id}`,
  employee_name: name,
  on_behalf_of_name: actingFor,
  requested_percent: percent,
  start_week: "2026-12-14",
  end_week: "2026-12-20",
  reason: "合成负荷原因",
  status: "pending",
  created_at: stamp(day),
  decided_by_user_id: null,
  decided_for_user_id: null,
  decision_note: null,
  decided_at: null,
  projected_max_total_percent: percent,
  has_platform_baseline: true,
})
const patchRow = (
  id: string,
  title: string,
  day: number,
  roles: ApprovalRole[],
): PatchOut => ({
  id,
  kind: "propose",
  status: "pending",
  base_revision: 1,
  created_at: stamp(day),
  goal_title: title,
  visibility_mode: "open",
  proposed_by_name: "合成发起人",
  my_pending_roles: roles,
  impact_available: true,
  load_impact: [],
  required_approvals: [],
  displaced_projects: [],
})
const appealRow = (
  id: string,
  employeeId: string,
  name: string,
  day: number,
): AppealPublic => ({
  id,
  request_id: `request-${id}`,
  item_id: `item-${id}`,
  employee_id: employeeId,
  reason: "合成申诉原因",
  status: "open",
  created_at: stamp(day),
  resolved_at: null,
  resolution_note: null,
  employee_name: name,
  capability_name: "合成交付",
})
const reviewDetail = (id: string): ReviewDetail => ({
  id,
  revision: 3,
  items: [
    {
      before: null,
      jira_only: false,
      approvable: true,
      approval_blocked_reason: null,
      evidence: [],
      after: {
        id: `item-${id}`,
        op: "add",
        capability: {
          id: "capability-delivery",
          key: "delivery",
          name: "合成交付",
          category: null,
          description: null,
          level_rubric: {
            levels: [
              { key: "routine", label: "独立完成", description: "能独立完成" },
            ],
          },
        },
        target_claim_id: null,
        after: {
          statement: "合成交付陈述",
          level: "routine",
          assessment_status: "tentative",
        },
        explanation: null,
        uncertainty: null,
        owner_statement: null,
        objection: id === "p-feedback" ? "合成员工反馈内容" : null,
      },
    },
  ],
})

const queueIds = {
  all: [
    "profile:p-safe-1",
    "profile:p-safe-2",
    "profile:p-feedback",
    "workload:w-regular",
    "workload:w-elastic",
    "collab:c-loan",
    "collab:c-self",
    "appeal:a-other",
    "appeal:a-own",
  ],
  self_consent: ["collab:c-self"],
  appeals: ["appeal:a-other", "appeal:a-own"],
  delegated: ["profile:p-safe-2", "workload:w-elastic"],
} as const
const actingBanner = "汇报线自动代理 · 代表 合成原经理（actingFor）"

async function mountWorkbench(page: Page, request: APIRequestContext) {
  const { base, open } = await setupProjectManagers(request)
  const writes: string[] = []
  const delegationMethods: string[] = []
  const errors: string[] = []
  const dialogs: string[] = []
  const batches: unknown[] = []
  page.on("pageerror", (error) => errors.push(error.message))
  page.on("dialog", (dialog) => {
    dialogs.push(dialog.message())
    void dialog.dismiss()
  })
  page.on("request", (sent) => {
    const { pathname } = new URL(sent.url())
    if (!pathname.startsWith("/api/")) return
    if (sent.method() !== "GET") writes.push(`${sent.method()} ${pathname}`)
    if (pathname.endsWith("/me/review-delegations"))
      delegationMethods.push(sent.method())
  })
  const profiles = [
    profileRow("p-safe-1", "合成低风险甲", 1),
    profileRow("p-safe-2", "合成低风险乙", 2, {
      acting_for_name: "合成原经理",
    }),
    // Even when the server calls it eligible, employee feedback locks batching.
    profileRow("p-feedback", "合成反馈员工", 3, {
      has_employee_feedback: true,
    }),
  ]
  const workloads = [
    workloadRow("w-regular", "合成负荷甲", 40, 4),
    workloadRow("w-elastic", "合成赶工乙", 85, 5, "合成原经理"),
  ]
  const patches = [
    {
      ...patchRow("c-loan", "合成跨部门借调项目", 6, ["manager_of_person"]),
      visibility_mode: "department_scoped",
      has_redacted_cross_department: true,
      ops: [
        {
          op: "upsert_commitment",
          commitment: {
            work_id: "loan-work",
            person_id: "redacted",
            person_redacted: true,
          },
        },
      ],
      required_approvals: [
        { approval_role: "manager_of_person", decision: "pending" },
        {
          approval_role: "self_consent",
          decision: "pending",
          is_redacted: true,
        },
      ],
    },
    patchRow("c-self", "合成待确认借调", 7, ["self_consent"]),
  ]
  const appeals = [
    appealRow("a-other", "other-employee", "合成申诉员工", 8),
    appealRow("a-own", ownEmployeeId, "合成本人申诉", 9),
  ]
  const delegates: AutoDelegatePublic[] = [
    {
      user_id: "delegate-user",
      name: "合成上级",
      relations: ["reporting_line"],
    },
  ]
  const at = (path: string) => (url: URL) => url.pathname === `${base}${path}`
  await page.route(
    (url) => url.pathname === "/api/v1/me/memberships",
    async (route) => {
      const rows: { employee_id: string | null }[] = await (
        await route.fetch()
      ).json()
      await route.fulfill({
        json: rows.map((row) => ({
          ...row,
          employee_id: row.employee_id ?? ownEmployeeId,
        })),
      })
    },
  )
  await page.route(at("/reviews"), (route) =>
    route.fulfill({ json: { count: profiles.length, data: profiles } }),
  )
  await page.route(at("/capacity/workload-requests"), (route) =>
    route.fulfill({ json: { count: workloads.length, data: workloads } }),
  )
  await page.route(at("/collab/patches"), (route) =>
    route.fulfill({ json: patches }),
  )
  await page.route(at("/appeals"), (route) => route.fulfill({ json: appeals }))
  await page.route(at("/me/review-delegations"), (route) =>
    route.fulfill({
      json: { is_reviewer_role: true, auto_delegates: delegates },
    }),
  )
  await page.route(
    (url) => url.pathname.startsWith(`${base}/reviews/`),
    (route) =>
      route.fulfill({
        json: reviewDetail(
          new URL(route.request().url()).pathname.split("/").pop()!,
        ),
      }),
  )
  await page.route(at("/reviews/batch-approve"), (route) => {
    batches.push(route.request().postDataJSON())
    return route.fulfill({ json: { data: [] } })
  })
  await open(page, "admin", "/reviews")
  await expect(page.getByTestId("summary-card-all")).toBeVisible()
  await expect(page.getByTestId(/^approval-row-/)).toHaveCount(
    queueIds.all.length,
  )
  writes.length = 0
  return { base, open, writes, delegationMethods, errors, dialogs, batches }
}

async function expect420Drawer(page: Page, drawer: Locator) {
  await expectRightDrawer(page, drawer)
  const { width } = await box(drawer)
  expect(Math.round(width)).toBeGreaterThanOrEqual(418)
  expect(Math.round(width)).toBeLessThanOrEqual(422)
  await expect(page.locator('[data-slot="sheet-overlay"]')).toHaveCount(1)
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true)
}

async function closeDrawer(page: Page, drawer: Locator) {
  await page.keyboard.press("Escape")
  await expect(drawer).toBeHidden()
}

for (const viewport of [desktop, tablet]) {
  test.describe(`approval workbench ${viewport.width}×${viewport.height}`, () => {
    test.use({ viewport })
    test.describe.configure({ timeout: 120_000 })

    // A membership refetch can still be in flight when a test ends.
    test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }))

    test("four summary cards switch read-only with no dialog and no write", async ({
      page,
      request,
    }) => {
      const { writes, errors, dialogs } = await mountWorkbench(page, request)
      const cards = page.getByRole("navigation", { name: "待审批类型" })
      await expect(cards.getByRole("link")).toHaveText([
        "全部待审批8 项可决策9含 2 项低风险可安全批量",
        "待员工确认self_consent1与经理审批严格分轨",
        "申诉复核本人硬锁2SelfApprovalForbidden",
        "代理待办actingFor2汇报线自动代理（无手动入口）",
      ])
      const shown = () =>
        page
          .getByTestId(/^approval-row-/)
          .evaluateAll((rows) =>
            rows.map((row) =>
              row.getAttribute("data-testid")!.replace("approval-row-", ""),
            ),
          )
      for (const key of [
        "self_consent",
        "appeals",
        "delegated",
        "all",
      ] as const) {
        await page.getByTestId(`summary-card-${key}`).click()
        await expect(page.getByTestId(`summary-card-${key}`)).toHaveAttribute(
          "aria-current",
          "page",
        )
        await expect(page).toHaveURL(
          key === "all" ? /\/reviews\/?$/ : new RegExp(`type=${key}$`),
        )
        await expect.poll(shown).toEqual(queueIds[key])
        await expect(page.getByRole("dialog")).toHaveCount(0)
        await expectNoOverflow(page)
      }
      await page.getByTestId("summary-card-delegated").click()
      await expect(page.getByTestId("delegates-summary")).toContainText(
        "合成上级",
      )
      expect(writes).toEqual([])
      expect(dialogs).toEqual([])
      expect(errors).toEqual([])
    })

    test("safe batch, hard-locked high risk rows and the exact 420px drawer", async ({
      page,
      request,
    }) => {
      const { base, writes, errors, batches } = await mountWorkbench(
        page,
        request,
      )
      const pick = (key: string) => page.getByTestId(`batch-select-${key}`)
      for (const key of ["profile:p-safe-1", "profile:p-safe-2"])
        await expect(pick(key)).toBeEnabled()
      for (const key of [
        "profile:p-feedback",
        "workload:w-regular",
        "workload:w-elastic",
        "collab:c-loan",
        "collab:c-self",
        "appeal:a-other",
        "appeal:a-own",
      ])
        await expect(pick(key)).toBeDisabled()
      await expectNoOverflow(page)

      const drawer = page.getByRole("dialog")

      // NERE-2821: a click on a disabled high-risk checkbox ticks nothing and opens the drawer.
      await pick("workload:w-elastic").click({ force: true })
      await expect420Drawer(page, drawer)
      await expect(page.getByTestId("safe-batch-bar")).toHaveCount(0)
      await closeDrawer(page, drawer)

      // Feedback row: drawer shows the feedback, a blank reason never submits.
      await queueRow(page, "profile", "p-feedback")
        .getByRole("button")
        .first()
        .click()
      await expect420Drawer(page, drawer)
      await expect(drawer).toContainText("审批前员工反馈：合成员工反馈内容")
      await expect(drawer).toContainText("审批意见员工本人可见。")
      const submit = drawer.getByTestId("profile-decision-submit")
      await drawer.getByTestId("item-rejected").click()
      const reason = drawer.getByRole("textbox", { name: "合成交付的原因" })
      await expect(drawer.getByTestId("reject-privacy-note")).toBeVisible()
      for (const blank of ["", "   ", "\n\t "]) {
        await reason.fill(blank)
        await expect(submit).toBeDisabled()
      }
      await reason.fill("合成驳回原因")
      await expect(submit).toBeEnabled()
      await closeDrawer(page, drawer)

      // Cross-department loan row: reject needs a non-blank reason.
      await queueRow(page, "collab", "c-loan")
        .getByRole("button")
        .first()
        .click()
      await expect420Drawer(page, drawer)
      await expect(drawer.getByTestId("redacted-impact")).toContainText(
        "合成跨部门借调项目",
      )
      await expect(drawer.getByTestId("chain-row")).toHaveCount(2)
      await drawer.getByTestId("drawer-reject-toggle").click()
      const confirm = drawer.getByTestId("drawer-reject-confirm")
      await expect(drawer.getByTestId("reject-privacy-note")).toBeVisible()
      for (const blank of ["", "   ", "\n\t "]) {
        await drawer.getByRole("textbox").fill(blank)
        await expect(confirm).toBeDisabled()
      }
      await drawer.getByRole("textbox").fill("合成借调驳回原因")
      await expect(confirm).toBeEnabled()
      await closeDrawer(page, drawer)

      // Both low-risk rows form one batch that needs the explicit tick.
      await pick("profile:p-safe-1").check()
      await pick("profile:p-safe-2").check()
      const bar = page.getByTestId("safe-batch-bar")
      await expect(bar).toContainText("已选 2 项低风险能力画像")
      await expect(page.getByTestId("batch-excluded")).toContainText(
        "已自动排除 7 项高风险",
      )
      await expect(bar.getByRole("listitem")).toHaveCount(2)
      await expect(bar.getByRole("listitem").first()).toContainText(
        "合成低风险甲（合成研发部）：合成交付：",
      )
      await expect(bar.getByRole("listitem").nth(1)).toContainText(
        `${actingBanner}· 记入审计日志`,
      )
      await expect(bar).toContainText("24 小时内可在审计日志一键撤回")
      const approve = page.getByTestId("batch-submit")
      await expect(approve).toBeDisabled()
      await page.getByTestId("batch-confirm-check").check()
      await expect(approve).toBeEnabled()
      expect(writes).toEqual([])
      await approve.click()
      await expect(bar).toHaveCount(0)
      expect(writes).toEqual([`POST ${base}/reviews/batch-approve`])
      expect(batches).toEqual([
        {
          confirmed: true,
          items: [
            { request_id: "p-safe-1", revision: 3 },
            { request_id: "p-safe-2", revision: 3 },
          ],
        },
      ])
      expect(errors).toEqual([])
    })

    test("read-only acting-for delegation shows in the row, the drawer and the batch list", async ({
      page,
      request,
    }) => {
      const { writes, delegationMethods, errors } = await mountWorkbench(
        page,
        request,
      )
      await expect.poll(() => delegationMethods.length).toBeGreaterThan(0)
      expect(new Set(delegationMethods)).toEqual(new Set(["GET"]))
      await expect(page.getByRole("button", { name: /委托/ })).toHaveCount(0)

      for (const key of ["profile:p-safe-2", "workload:w-elastic"]) {
        const [kind, id] = key.split(":") as ["profile" | "workload", string]
        await expect(
          queueRow(page, kind, id).getByTestId("acting-for-badge"),
        ).toHaveText(actingBanner)
      }
      await expect(
        queueRow(page, "profile", "p-safe-1").getByTestId("acting-for-badge"),
      ).toHaveCount(0)

      await page.getByTestId("batch-select-profile:p-safe-2").check()
      await expect(
        page.getByTestId("safe-batch-bar").getByRole("listitem"),
      ).toContainText(`${actingBanner}· 记入审计日志`)

      await queueRow(page, "profile", "p-safe-2")
        .getByRole("button")
        .first()
        .click()
      const drawer = page.getByRole("dialog")
      await expect420Drawer(page, drawer)
      await expect(drawer.getByTestId("acting-for-banner")).toContainText(
        actingBanner,
      )
      await expect(drawer.getByTestId("acting-for-banner")).toContainText(
        "来自只读 GET /me/review-delegations",
      )
      await closeDrawer(page, drawer)

      await page.reload()
      await expect(page.getByTestId("summary-card-all")).toBeVisible()
      expect(new Set(delegationMethods)).toEqual(new Set(["GET"]))
      expect(writes).toEqual([])
      expect(errors).toEqual([])
    })

    test("self approval 403, plain 403 and 404 stay distinct and an own appeal is read-only", async ({
      page,
      request,
    }) => {
      const { base, writes, errors } = await mountWorkbench(page, request)
      const copies = {
        self: "本人的申请或申诉须由汇报线上级处理",
        forbidden: "你没有审批该申请的权限",
        notFound: "该申请不存在或已撤回",
      }
      for (const [id, status, headers, shownCopy] of [
        [
          "err-self",
          403,
          { "X-Error-Code": "self_approval_forbidden" },
          copies.self,
        ],
        ["err-forbidden", 403, {}, copies.forbidden],
        ["err-missing", 404, {}, copies.notFound],
      ] as const) {
        await page.route(`**${base}/reviews/${id}`, (route) =>
          route.fulfill({
            status,
            headers: {
              ...headers,
              "Access-Control-Expose-Headers": "X-Error-Code",
            },
            json: { detail: "不可用" },
          }),
        )
        await page.goto(`/reviews/${id}`)
        await expect(page.getByText(shownCopy)).toBeVisible()
        for (const other of Object.values(copies).filter(
          (c) => c !== shownCopy,
        ))
          await expect(page.getByText(other)).toHaveCount(0)
        await expect(page.getByTestId("self-approval-forbidden")).toHaveCount(
          shownCopy === copies.self ? 1 : 0,
        )
        await expect(page.getByText("SelfApprovalForbidden")).toHaveCount(
          shownCopy === copies.self ? 1 : 0,
        )
      }

      await page.goto("/reviews?type=appeals")
      await expect(page.getByTestId("appeals-admin-only")).toHaveCount(0)
      const own = queueRow(page, "appeal", "a-own")
      await expect(own).toContainText("SelfApprovalForbidden")
      await expect(own).toContainText("ownAppealNotice：本人不可自审")
      const drawer = page.getByRole("dialog")

      await queueRow(page, "appeal", "a-other")
        .getByRole("button")
        .first()
        .click()
      await expect420Drawer(page, drawer)
      await expect(
        drawer.getByRole("button", { name: "维持原决定", exact: true }),
      ).toBeVisible()
      await expect(
        drawer.getByRole("button", { name: "允许重新提交", exact: true }),
      ).toBeVisible()
      await expect(drawer.getByTestId("self-approval-forbidden")).toHaveCount(0)
      await closeDrawer(page, drawer)

      await own.getByRole("button").first().click()
      await expect420Drawer(page, drawer)
      const notice = drawer.getByTestId("self-approval-forbidden")
      await expect(notice).toContainText("SelfApprovalForbidden")
      await expect(notice).toContainText("不能处理自己提出的申诉")
      await expect(drawer.getByRole("button")).toHaveText(["关闭"])
      await expect(drawer.locator("textarea, input")).toHaveCount(0)
      expect(writes).toEqual([])
      expect(errors).toEqual([])
    })
  })
}

test("inbox keeps the employees and org chart sidebar links inside the 1440×900 first screen", async ({
  page,
  request,
}) => {
  const { open } = await setupProjectManagers(request)
  expect(page.viewportSize()).toEqual(desktop)
  await open(page, "admin", "/inbox")
  const sidebar = page.getByRole("navigation", { name: "空间导航" })
  await expect(sidebar.getByText("员工与架构", { exact: true })).toBeVisible()
  for (const name of ["员工", "组织架构"]) {
    const link = sidebar.getByRole("link", { name, exact: true })
    const { y, height } = await box(link)
    expect(y).toBeGreaterThanOrEqual(0)
    expect(y + height).toBeLessThanOrEqual(desktop.height)
    // A clipping scroll container keeps the box but hides the link.
    await expect(link).toBeInViewport({ ratio: 1 })
  }
})
