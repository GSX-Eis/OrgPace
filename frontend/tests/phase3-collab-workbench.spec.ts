import { createServer } from "node:http"
import { networkInterfaces } from "node:os"
import { expect, type Page, test } from "@playwright/test"
import type { EmployeeAccount } from "../src/client"
import { expectChineseCopy, expectEnglishCopy, RAW_KEY_RE } from "./utils/copy"
import { setupProjectManagers } from "./utils/projects"

test.use({ storageState: { cookies: [], origins: [] } })

const FORBIDDEN_RE =
  /泳道|关键路径|临界虚线|调度指挥台|目标与协作|基线承诺|软预占|提交门|待确认补丁|脱敏|瓶颈识别|能力缺口|变更集|北极星|战略规划视角|swimlane|critical path|command center|soft reservation|commit gate|redacted|bottleneck|capability gap|changeset|north star/i

const sseChunk = (delta: object, finish_reason: string) =>
  `data: ${JSON.stringify({ id: "c", object: "chat.completion.chunk", choices: [{ index: 0, delta, finish_reason }] })}\n\ndata: [DONE]\n\n`

async function checkBilingualClean(
  page: Page,
  allowZh: string[],
  allowEn: string[],
) {
  const clean = async () => {
    const txt = (await page.locator("body").textContent()) ?? ""
    for (const re of [FORBIDDEN_RE, RAW_KEY_RE]) expect(txt).not.toMatch(re)
  }
  const sw = async (loc: "en" | "zh-CN") =>
    Promise.all([
      page.waitForResponse(
        (r) => r.url().includes("/users/me/preferences") && r.status() === 200,
      ),
      page.getByTestId(`language-switch-${loc}`).click(),
    ])
  await expectChineseCopy(page, allowZh)
  await clean()
  await sw("en")
  await expectEnglishCopy(page, { allow: allowEn })
  await clean()
  await sw("zh-CN")
  await expect(page.getByTestId("language-switch-zh-CN")).toHaveAttribute(
    "aria-pressed",
    "true",
  )
}

test("NERE-2530 golden flow 1: AI draft -> side-chat confirm & undo -> mentor toggle -> vacate_one reject/accept -> C4 4 surfaces", async ({
  page,
  request,
  baseURL,
}) => {
  test.setTimeout(180_000)
  page.setDefaultTimeout(12_000)
  const setup = await setupProjectManagers(request)
  const { base, adminToken, accounts, open } = setup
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
  const [empA, empB, empC, empD] = ["A", "B", "C", "D"].map(
    (c) => (accounts as EmployeeAccount[]).find((a) => a.employee_code === c)!,
  )
  await api("POST", "/role-grants", adminToken, {
    user_id: empA.account!.user_id,
    role: "dept_manager",
    department_id: setup.departments.C,
  })
  await api("POST", `/employees/${empD.id}/profile/direct-edits`, adminToken, {
    base_revision: null,
    items: [
      {
        op: "add",
        capability_key: "delivery",
        statement: "主导跨系统交付",
        level: "routine",
      },
    ],
  })

  const d0 = new Date()
  d0.setUTCDate(d0.getUTCDate() + ((8 - d0.getUTCDay()) % 7 || 7))
  const startIso = d0.toISOString().slice(0, 10)
  const endIso = new Date(d0.getTime() + 11 * 86_400_000)
    .toISOString()
    .slice(0, 10)
  let capturedGoalId = ""
  const llm = createServer(async (req, res) => {
    let raw = ""
    for await (const ch of req) raw += ch
    const msgs = JSON.parse(raw).messages as {
      role: string
      content?: string | { text?: string }[]
    }[]
    const li = msgs.map((m) => m.role).lastIndexOf("user")
    const uc = msgs[li]?.content
    const txt = Array.isArray(uc)
      ? uc.map((p) => p.text ?? "").join(" ")
      : String(uc ?? "")
    const tools = msgs.slice(li + 1).filter((m) => m.role === "tool")
    try {
      const toolOut = JSON.parse(String(tools[0]?.content ?? "{}"))
      if (toolOut.goal_id && toolOut.title !== "助手联动草稿")
        capturedGoalId = toolOut.goal_id
    } catch {}
    res.writeHead(200, { "Content-Type": "text/event-stream" })
    if (tools.length)
      return void res.end(
        sseChunk(
          { role: "assistant", content: "已按要求生成或调整计划。" },
          "stop",
        ),
      )
    const sendTool = (id: string, args: object) =>
      res.end(
        sseChunk(
          {
            role: "assistant",
            content: null,
            tool_calls: [
              {
                index: 0,
                id,
                type: "function",
                function: {
                  name: "plan_canvas_ai",
                  arguments: JSON.stringify(args),
                },
              },
            ],
          },
          "tool_calls",
        ),
      )
    const mkW = (title: string, allocation_percent: number, extra = {}) => ({
      title,
      window_start: startIso,
      window_end: endIso,
      allocation_percent,
      ...extra,
    })
    if (txt.includes("助手联动草稿")) {
      return void sendTool("draft-bot-1", {
        action: "draft_staged_plan",
        title: "助手联动草稿",
        description: "来自助手起草",
        target_start: startIso,
        target_end: endIso,
        stages: [
          {
            title: "调研阶段",
            window_start: startIso,
            window_end: endIso,
            works: [mkW("需求梳理", 20)],
          },
        ],
      })
    }
    if (txt.includes("起草")) {
      return void sendTool("draft-1", {
        action: "draft_staged_plan",
        title: "AI采购协作试点",
        description: "跨部门试点",
        target_start: startIso,
        target_end: endIso,
        stages: [
          {
            title: "阶段一",
            window_start: startIso,
            window_end: endIso,
            works: [
              mkW("接口联调", 40, {
                required_capabilities: [{ key: "delivery" }],
              }),
              mkW("后端开发", 40),
            ],
          },
        ],
      })
    }
    const gid = capturedGoalId || (txt.match(/[0-9a-f-]{36}/i)?.[0] ?? "")
    sendTool("chg-1", {
      action: "propose_plan_changes",
      goal_id: gid,
      summary: "新增集成验证",
      upsert_works: [{ stage_index: 1, ...mkW("集成验证", 20) }],
    })
  })
  await new Promise<void>((r) => llm.listen(0, "0.0.0.0", r))
  try {
    const addr = llm.address() as { port: number }
    const ip = Object.values(networkInterfaces())
      .flat()
      .find((n) => n?.family === "IPv4" && !n.internal)?.address
    const h =
      process.env.MODEL_TEST_HOST ??
      (!baseURL || /localhost|127\.0\.0\.1/.test(baseURL)
        ? "localhost"
        : (ip ?? "playwright"))
    await api("PUT", "/model-setting", adminToken, {
      enabled: true,
      kind: "openai_compatible",
      provider: "openai-compatible",
      model: "synthetic",
      base_url: `http://${h}:${addr.port}/v1`,
      api_key: "k",
    })

    await open(page, "A", "/plan")
    await checkBilingualClean(
      page,
      ["AI", "DOCX", "PPTX"],
      ["合成项目企业", "合成需求经理", "合"],
    )

    // Parent acceptance #7: draft from /assistant appears as unsent bot draft in /plan and opens target canvas
    await page.goto("/assistant")
    const botPanel = page.getByRole("region", { name: "助手", exact: true })
    await botPanel.getByLabel("发给助手的消息").fill("请起草 助手联动草稿")
    await botPanel.getByRole("button", { name: "发送", exact: true }).click()
    await expect(botPanel.getByText("1 个阶段，1 项工作")).toBeVisible({
      timeout: 20_000,
    })
    await page.goto("/plan")
    const draftRow = page.locator('[data-testid^="plan-list-row-"]', {
      hasText: "助手联动草稿",
    })
    await expect(draftRow).toContainText("草稿 · 助手起草，未发出")
    await draftRow.locator('[data-testid^="plan-list-open-"]').click()
    await expect(page).toHaveURL(/\/plan\/goal\/[^/]+$/, { timeout: 20_000 })
    await expect(page.getByText("调研阶段")).toBeVisible()
    await page.getByTestId("plan-canvas-back-btn").click()
    await expect(page).toHaveURL(/\/plan$/)

    await page.getByTestId("plan-ai-prompt-input").fill("请起草 AI采购协作试点")
    await page.getByTestId("plan-ai-draft-btn").click()
    await expect(page).toHaveURL(/\/plan\/goal\/[^/]+$/, { timeout: 25_000 })
    const goalId = page.url().split("/").pop() ?? ""
    capturedGoalId = goalId
    await expect(page.getByText("AI采购协作试点").first()).toBeVisible()

    // Side-chat add work -> diff confirm -> AI highlight -> Undo
    const side = page.getByTestId("plan-side-chat")
    const sideInput = side.getByRole("textbox").first()
    await sideInput.fill("加一个集成验证")
    await sideInput.press("Enter")
    const confirmBtn = side
      .locator('[data-testid^="plan-diff-confirm-"]')
      .first()
    await expect(confirmBtn).toBeVisible({ timeout: 20_000 })
    await confirmBtn.click()
    await expect(page.getByText("集成验证", { exact: true })).toBeVisible()
    await page.getByTestId("plan-undo-btn").click()
    await expect(page.getByText("集成验证", { exact: true })).toHaveCount(0)

    // Assign C (needs_mentoring -> default mentor B toggled off & back on) + assign B
    const assignWork = async (idx: number, empId: string) => {
      const drawer = page.getByTestId("plan-candidate-drawer")
      await page.locator('[data-testid^="plan-work-select-"]').nth(idx).click()
      await drawer.getByTestId("plan-drawer-toggle-all").click()
      const waitAvail = page.waitForResponse(
        (r) => r.url().includes("/available-people") && r.status() === 200,
      )
      await drawer.getByTestId(`plan-candidate-select-${empId}`).click()
      await waitAvail
      await drawer.getByTestId("plan-candidate-drawer-close").click()
    }
    await assignWork(0, empC.id)
    const mentorChk = page
      .locator('[data-testid^="plan-work-mentor-toggle-"]')
      .first()
    await expect(mentorChk).toBeChecked()
    await mentorChk.click()
    await expect(mentorChk).not.toBeChecked()
    await mentorChk.click()
    await expect(mentorChk).toBeChecked()
    await assignWork(1, empB.id)

    const c4 =
      "AI采购协作试点 阶段一 接口联调 后端开发 合成研发经理 合成研发员工 合成测试员工 合成需求经理 合成项目企业 合".split(
        " ",
      )
    const hist =
      "跨部门试点 请起草 已按要求生成或调整计划 项目时间 阶段与工作 个阶段 项工作 加一个集成验证 集成验证".split(
        " ",
      )
    await checkBilingualClean(page, ["AI"], [...c4, ...hist])

    const modal = page.getByTestId("publish-plan-modal")
    await expect(async () => {
      await page.getByTestId("plan-check-send-btn").click()
      await expect(modal).toBeVisible({ timeout: 1000 })
    }).toPass()
    await modal.getByTestId("publish-plan-submit-btn").click()
    await expect(modal).toHaveCount(0)

    const clk = (n: string) =>
      page.getByRole("button", { name: n, exact: true }).first().click()
    await open(page, "B", "/inbox")
    await clk("拒绝")
    await page
      .getByPlaceholder("请填写拒绝理由（必填，留空无法提交）")
      .first()
      .fill("另有紧急任务")
    await clk("确认拒绝")
    await expect(page.getByText("已拒绝").first()).toBeVisible()

    await open(page, "C", "/inbox")
    await checkBilingualClean(page, ["AI"], c4)
    await page
      .getByRole("checkbox", { name: "我已核对影响预览，确认批准" })
      .first()
      .check()
    await clk("同意")
    await expect(
      page.getByText("已同意", { exact: true }).first(),
    ).toBeVisible()

    // Verify independent survival under vacate_one and C3 department_scoped isolation
    const detail = await api(
      "GET",
      `/collab/goals/${goalId}`,
      setup.managerToken,
    )
    expect(detail.status).toBe("active")
    expect(
      (detail.commitments as { employee_id: string; status: string }[]).some(
        (c) => c.employee_id === empC.id && c.status === "active",
      ),
    ).toBeTruthy()
    await api("PUT", "/collab/settings", adminToken, {
      visibility_mode: "department_scoped",
      approval_mode: "direct_consent",
    })
    await open(page, "B", `/plan/goal/${goalId}`)
    await expect(page.getByTestId("plan-canvas-board")).toBeVisible()
    await expect(page.locator("body")).toContainText(
      "其他部门员工（细节已隐藏）",
    )
    await expect(page.locator("body")).not.toContainText("合成测试员工")
  } finally {
    await new Promise<void>((r) => llm.close(() => r()))
  }
})

test("NERE-2710 approval card front-surfaces displaced impact, locks double-click with Idempotency-Key, redacts cross-dept, and only withdraws own pending patch", async ({
  page,
  request,
}) => {
  test.setTimeout(90_000)
  page.setDefaultTimeout(12_000)
  const { accounts, open } = await setupProjectManagers(request)
  const userId = (accounts as EmployeeAccount[]).find(
    (a) => a.employee_code === "A",
  )!.account!.user_id
  const ids = ["2710", "2712", "2711"].map(
    (n) => `00000000-0000-0000-0000-00000000${n}`,
  )
  const [theirsId, hardId, mineId] = ids
  const mk = (id: string, extra: string) =>
    JSON.parse(
      `{"id":"${id}","goal_id":null,"kind":"propose","allow_elastic":true,"base_revision":1,"created_at":"2026-12-15T00:00:00Z","visibility_mode":"department_scoped","approvals":[],"my_pending_roles":[],"status":"pending","proposed_by_user_id":"00000000-0000-0000-0000-0000000027a0","proposed_by_name":"合成需求经理",${extra}}`,
    ) as Record<string, unknown>
  const chain = `[{"approval_role":"goal_owner","decision":"pending"},{"approval_role":"manager_of_person","decision":"pending","is_redacted":true},{"approval_role":"self_consent","decision":"pending","is_redacted":true}]`
  const theirs = mk(
    theirsId,
    `"goal_title":"跨项目借调试点","my_pending_roles":["goal_owner"],"has_redacted_cross_department":true,"required_approvals":${chain},"load_impact":[{"employee_name":"合成员工甲","week_start":"2026-12-21","before_percent":95,"after_percent":100,"load_state":"elastic"}],"ops":[{"op":"add_work","work":{"title":"核心架构迁移","window_start":"2026-12-16","window_end":"2026-12-23"}}]`,
  )
  const hard = mk(
    hardId,
    `"goal_title":"超负荷硬阻断试点","has_redacted_cross_department":true,"required_approvals":${chain},"load_impact":[{"employee_name":"合成员工乙","week_start":"2026-12-21","before_percent":95,"after_percent":105,"load_state":"over_limit","exceeds_hard_cap":true},{"week_start":"2026-12-28","load_state":"over_limit","exceeds_hard_cap":true,"is_redacted":true}],"displaced_projects":[{"goal_id":"00000000-0000-0000-0000-000000009999","project_name":"账单结算 v2","is_critical_path":true,"delay_workdays":5,"goal_owner_name":"SecretGoalOwner","goal_owner_approval_missing":true,"affected_employee_names":["SecretDisplacedEmp"]}],"safe_alternatives":[{"kind":"redacted_department_borrow","employee_name":"SecretBorrowEmp","department_name":"平台研发部","available_borrow_count":2,"delay_workdays":0,"manager_approval_required":true}]`,
  )
  const mine = mk(
    mineId,
    `"goal_title":"我发起的借调","proposed_by_user_id":"${userId}"`,
  )
  const decideHeaders: (string | undefined)[] = []
  let releaseDecide: () => void = () => {}
  let withdrawCount = 0
  await page.route("**/collab/patches**", async (route) => {
    const req = route.request()
    const json = (body: unknown) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(body),
      })
    if (req.url().endsWith("/decide") && req.method() === "POST") {
      decideHeaders.push(req.headers()["idempotency-key"])
      await new Promise<void>((r) => {
        releaseDecide = r
      })
      // Real service: one of three signatures keeps the patch pending.
      Object.assign(theirs, {
        my_pending_roles: [],
        required_approvals: [
          { approval_role: "goal_owner", decision: "approved" },
          ...(theirs.required_approvals as unknown[]).slice(1),
        ],
        approvals: [
          { id: "a-1", approval_role: "goal_owner", decision: "approved" },
        ],
      })
      return json(theirs)
    }
    if (req.url().endsWith("/withdraw") && req.method() === "POST") {
      withdrawCount += 1
      return json({ ...mine, status: "withdrawn" })
    }
    if (req.method() !== "GET") return route.continue()
    const all = withdrawCount ? [theirs, hard] : [theirs, hard, mine]
    return json(
      req.url().includes("pending_for_me")
        ? all.filter((p) => (p.my_pending_roles as string[]).length)
        : all,
    )
  })
  await open(page, "A", "/plan/schedule?tab=approvals")
  const [card, hardCard, myCard] = ids.map((id) =>
    page.locator(`[data-patch-id="${id}"]`).first(),
  )
  await expect(card).toBeVisible()
  await expect(card.locator("details")).toHaveCount(0)
  await expect(hardCard.locator("details")).toHaveCount(0)
  for (const s of "审批链状态|项目负责人：待审批|95% → 100%（赶工额度）".split(
    "|",
  ))
    await expect(card).toContainText(s)
  await expect(card).not.toContainText("超过 100%")
  for (const s of "账单结算 v2|关键路径|预计延误 5 个工作日|95% → 105%（超过 100%，不可保存）|2026-12-28 起一周：超出个人可用上限，不可保存（数值已隐藏）|存在超过 100% 超负荷阻断|平台研发部 可借调 2 名员工".split(
    "|",
  ))
    await expect(hardCard).toContainText(s)
  for (const s of "SecretGoalOwner|SecretDisplacedEmp|SecretBorrowEmp|auto-execute|自动执行".split(
    "|",
  ))
    await expect(hardCard).not.toContainText(s)
  await expect(
    hardCard.getByRole("button", { name: "同意", exact: true }),
  ).toHaveCount(0)
  const [approveBtn, rejectBtn] = ["同意", "拒绝"].map((n) =>
    card.getByRole("button", { name: n, exact: true }),
  )
  await expect(card.getByRole("button", { name: "撤回" })).toHaveCount(0)
  const decisions = () =>
    (theirs.required_approvals as Array<{ decision: string }>).map(
      (a) => a.decision,
    )
  expect(decisions()).toEqual(["pending", "pending", "pending"])
  await card
    .getByRole("checkbox", { name: "我已核对影响预览，确认批准" })
    .check()
  await approveBtn.dblclick()
  await expect(
    card.getByTestId(`approval-submitting-${theirsId}`),
  ).toBeVisible()
  await expect(rejectBtn).toBeDisabled()
  await expect(myCard.getByRole("button", { name: "撤回" })).toBeDisabled()
  await expect.poll(() => decideHeaders.length).toBe(1)
  expect(decideHeaders[0]).toBeTruthy()
  releaseDecide()
  await expect(card).toContainText("项目负责人：已同意")
  expect(theirs.status).toBe("pending")
  expect(decisions()).toEqual(["approved", "pending", "pending"])
  await expect(card).toContainText("管辖经理：未达成")
  await expect(card.getByRole("button", { name: "撤回" })).toHaveCount(0)
  await myCard.getByRole("button", { name: "撤回" }).click()
  await expect.poll(() => withdrawCount).toBe(1)
})
