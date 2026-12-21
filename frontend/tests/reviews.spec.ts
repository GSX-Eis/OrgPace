import { expect, test } from "@playwright/test"
import type {
  EmployeeAccount,
  PendingReviews,
  ReviewDetail,
} from "../src/client"
import { openProfileReview, queueRow } from "./utils/approvals"
import { expectChineseCopy } from "./utils/copy"
import { logInUser } from "./utils/user"

test.use({ storageState: { cookies: [], origins: [] } })

for (const reviewer of ["manager", "admin", "delegate"]) {
  const tag = reviewer === "manager" ? " @external-mcp" : ""
  test(`${reviewer}: mixed decisions, returned draft and timelines on mobile${tag}`, async ({
    page,
    request,
  }, info) => {
    test.setTimeout(120000)
    const password = "synthetic-review-password-2026"
    const token = await request.post("/api/v1/private/setup-tokens", {
      data: { purpose: "new_org" },
    })
    const initialized = await request.post("/api/v1/setup/initialize", {
      data: {
        token: (await token.json()).token,
        org_name: "合成审批企业",
        admin_username: `review-${crypto.randomUUID()}@example.com`,
        admin_password: password,
        admin_full_name: "合成管理员",
      },
    })
    expect(initialized.ok()).toBeTruthy()
    const admin = await initialized.json()
    const base = `/api/v1/orgs/${admin.org_id}`
    const headers = { Authorization: `Bearer ${admin.access_token}` }
    const roster = await request.post(`${base}/roster/imports`, {
      headers,
      multipart: {
        file: {
          name: "roster.csv",
          mimeType: "text/csv",
          buffer: Buffer.from(
            reviewer === "delegate"
              ? `工号,姓名,部门,职位,上级工号,邮箱\nS,合成上级,总公司,总监,,supervisor-${crypto.randomUUID()}@example.com\nM,合成经理,总公司/研发部,经理,S,manager-${crypto.randomUUID()}@example.com\nE,合成员工,总公司/研发部,工程师,M,employee-${crypto.randomUUID()}@example.com\n`
              : `工号,姓名,部门,职位,上级工号,邮箱\nM,合成经理,研发部,经理,,manager-${crypto.randomUUID()}@example.com\nE,合成员工,研发部,工程师,M,employee-${crypto.randomUUID()}@example.com\n`,
          ),
        },
      },
    })
    const preview = await roster.json()
    expect(
      (
        await request.post(`${base}/roster/imports/${preview.id}/apply`, {
          headers,
          data: { base_revision: preview.base_revision },
        })
      ).ok(),
    ).toBeTruthy()
    expect(
      (
        await request.post(`${base}/capabilities/versions`, {
          headers,
          data: {
            expected_version: 0,
            definitions: [1, 2, 3].map((number) => ({
              key: `skill_${number}`,
              name: `合成能力${number}`,
              category: "合成能力",
              description: "审批测试",
              level_rubric: {
                levels: [
                  {
                    key: "routine",
                    label: "独立完成",
                    description: "能独立完成",
                  },
                ],
              },
            })),
          },
        })
      ).ok(),
    ).toBeTruthy()
    expect(
      (
        await request.post(`${base}/accounts/issue`, { headers, data: {} })
      ).ok(),
    ).toBeTruthy()
    const accounts: EmployeeAccount[] = (
      await (await request.get(`${base}/accounts`, { headers })).json()
    ).data
    const subject = accounts.find((value) => value.employee_code === "E")!
    const manager = accounts.find((value) => value.employee_code === "M")!
    const supervisor = accounts.find((value) => value.employee_code === "S")
    expect(
      (
        await request.post(`${base}/role-grants`, {
          headers,
          data: {
            user_id: manager.account!.user_id,
            role: "dept_manager",
            department_id: manager.department!.id,
          },
        })
      ).ok(),
    ).toBeTruthy()
    if (supervisor) {
      expect(
        (
          await request.post(`${base}/role-grants`, {
            headers,
            data: {
              user_id: supervisor.account!.user_id,
              role: "dept_manager",
              department_id: supervisor.department!.id,
            },
          })
        ).ok(),
      ).toBeTruthy()
    }
    const login = async (account: EmployeeAccount) => {
      const reset = await (
        await request.post(
          `${base}/accounts/${account.account!.user_id}/reset-password`,
          { headers },
        )
      ).json()
      const result = await (
        await request.post("/api/v1/login/access-token", {
          form: { username: reset.username, password: reset.initial_password },
        })
      ).json()
      return (
        await (
          await request.patch("/api/v1/users/me/password", {
            headers: { Authorization: `Bearer ${result.access_token}` },
            data: {
              current_password: reset.initial_password,
              new_password: password,
            },
          })
        ).json()
      ).access_token
    }
    const ownerToken = await login(subject)
    const reviewerToken =
      reviewer === "manager"
        ? await login(manager)
        : reviewer === "delegate"
          ? await login(supervisor!)
          : admin.access_token
    const enter = async (accessToken: string, path: string) => {
      await page.goto("/login")
      await page.evaluate(
        ({ accessToken, orgId }) => {
          localStorage.setItem("access_token", accessToken)
          localStorage.setItem("current_org_id", orgId)
        },
        { accessToken, orgId: admin.org_id },
      )
      await page.goto(path)
    }
    if (reviewer === "delegate") {
      await enter(await login(manager), "/settings")
      await page.getByRole("link", { name: "偏好与代理", exact: true }).click()
      await expect(
        page.getByRole("region", { name: "代理审批" }),
      ).toContainText("代理审批已改为按组织架构自动设置")
      const list = page.getByRole("region", { name: "自动代审上级" })
      await expect(list).toContainText("合成上级")
      await expect(list).toContainText("直属上级")
      await expect(list).toContainText("上级部门经理（总公司）")
      await expect(page.getByLabel("代理人")).toHaveCount(0)
      await expect(
        page.getByRole("button", { name: "保存代理", exact: true }),
      ).toHaveCount(0)
      await expect(
        page.getByRole("button", { name: "撤销代理", exact: true }),
      ).toHaveCount(0)
      await expectChineseCopy(page)
    }
    const ownerHeaders = { Authorization: `Bearer ${ownerToken}` }
    if (reviewer === "admin") {
      const grants = await (
        await request.get(`${base}/role-grants`, { headers })
      ).json()
      for (const grant of grants.filter(
        (value: { role: string }) => value.role === "dept_manager",
      ))
        expect(
          (
            await request.delete(`${base}/role-grants/${grant.id}`, { headers })
          ).ok(),
        ).toBeTruthy()
    }
    const draft = await (
      await request.post(`${base}/me/requests`, {
        headers: ownerHeaders,
        data: {
          items: [1, 2, 3].map((number) => ({
            op: "add",
            capability_key: `skill_${number}`,
            statement: `合成陈述${number}`,
            level: "routine",
            owner_statement: "本人确认的合成依据",
          })),
        },
      })
    ).json()
    const source =
      reviewer === "manager" ? "外部助手（MCP） · 合成客户端" : "网页"
    if (reviewer === "manager") {
      const setting = await request.put(`${base}/mcp-setting`, {
        headers,
        data: { enabled: true },
      })
      expect(setting.ok()).toBeTruthy()
      const pat = await request.post(`${base}/me/access-tokens`, {
        headers: ownerHeaders,
        data: { name: "合成令牌" },
      })
      expect(pat.ok()).toBeTruthy()
      const mcpHeaders = {
        Authorization: `Bearer ${(await pat.json()).token}`,
        Accept: "application/json, text/event-stream",
      }
      const init = await request.post("/mcp", {
        headers: mcpHeaders,
        data: {
          jsonrpc: "2.0",
          id: 1,
          method: "initialize",
          params: {
            protocolVersion: "2025-11-25",
            capabilities: {},
            clientInfo: { name: "合成客户端", version: "1" },
          },
        },
      })
      expect(init.ok()).toBeTruthy()
      const submitted = await request.post("/mcp", {
        headers: {
          ...mcpHeaders,
          "Mcp-Session-Id": init.headers()["mcp-session-id"],
          "MCP-Protocol-Version": "2025-11-25",
        },
        data: {
          jsonrpc: "2.0",
          id: 2,
          method: "tools/call",
          params: {
            name: "submit_request",
            arguments: { request_id: draft.id, revision: draft.revision },
          },
        },
      })
      expect(submitted.ok()).toBeTruthy()
      expect((await submitted.json()).result.structuredContent.status).toBe(
        "pending_review",
      )
    } else {
      const submitted = await request.post(
        `${base}/me/requests/${draft.id}/submit`,
        { headers: ownerHeaders, data: { revision: draft.revision } },
      )
      expect(submitted.ok()).toBeTruthy()
    }
    await enter(ownerToken, `/employees/${subject.id}`)
    await page.locator("summary", { hasText: /^其他待处理请求/ }).click()
    const pendingCard = page.locator(`[id="request-${draft.id}"]`)
    await expect(pendingCard).toContainText(
      reviewer === "admin"
        ? "待经理审批：合成管理员（企业管理员）"
        : reviewer === "delegate"
          ? "待经理审批：合成经理（直属上级）、合成上级（代理审批）"
          : "待经理审批：合成经理（直属上级）",
    )
    await expect(pendingCard.getByText(source, { exact: true })).toBeVisible()
    await expect(pendingCard).toContainText("合成陈述1")
    await expect(pendingCard).toContainText("独立完成")
    await pendingCard.getByRole("button", { name: "展开全文" }).first().click()
    await expect(
      pendingCard.getByRole("button", { name: "收起" }),
    ).toBeVisible()
    await enter(ownerToken, `/reviews/${draft.id}`)
    await expect(page.getByTestId("self-approval-forbidden")).toContainText(
      "不能审批本人的请求",
    )
    await expect(page.getByText("SelfApprovalForbidden")).toHaveCount(0)
    await expect(page.getByRole("link", { name: /^待审批/ })).toHaveCount(0)
    const unpublished = await (
      await request.get(`${base}/employees/${subject.id}/profile`, { headers })
    ).json()
    expect(unpublished.latest_published).toBeNull()
    if (reviewer === "delegate") {
      await enter(reviewerToken, "/reviews")
      await openProfileReview(page, draft.id)
    } else {
      await enter(reviewerToken, "/inbox")
      await page
        .getByRole("listitem")
        .filter({ hasText: "画像待审批" })
        .getByRole("button")
        .click()
      await page.getByRole("link", { name: "查看并审批", exact: true }).click()
    }
    await expect(page.getByRole("heading", { name: "画像审批" })).toBeVisible()
    if (reviewer === "delegate")
      await expect(
        page.getByText("汇报线自动代理 · 代表 合成经理", {
          exact: true,
        }),
      ).toBeVisible()
    if (reviewer === "manager") {
      await page.route(`**/orgs/${admin.org_id}/reviews`, async (route) => {
        const data = await (await route.fetch()).json()
        data.data[0].can_decide = false
        data.data[0].unavailable_reason = "没有可用的审批人"
        await route.fulfill({ json: data })
      })
      await page.goto("/reviews")
      await expect(
        page.getByText("没有可用的审批人", { exact: true }),
      ).toBeVisible()
      await expect(
        page.getByRole("link", { name: "查看并审批", exact: true }),
      ).toHaveCount(0)
      await queueRow(page, "profile", draft.id)
        .getByRole("button")
        .first()
        .click()
      await expect(page.getByRole("dialog")).toContainText("没有可用的审批人")
      await expect(
        page.getByRole("link", { name: "查看并审批", exact: true }),
      ).toHaveCount(0)
      await page.keyboard.press("Escape")
      await page.unroute(`**/orgs/${admin.org_id}/reviews`)
    }
    let nextId: string | undefined
    if (reviewer === "manager") {
      const nextDraft = await (
        await request.post(`${base}/me/requests`, {
          headers: ownerHeaders,
          data: {
            items: [
              {
                op: "add",
                capability_key: "skill_3",
                statement: "下一条合成陈述",
                level: "routine",
              },
            ],
          },
        })
      ).json()
      expect(
        (
          await request.post(`${base}/me/requests/${nextDraft.id}/submit`, {
            headers: ownerHeaders,
            data: { revision: nextDraft.revision },
          })
        ).ok(),
      ).toBeTruthy()
      nextId = nextDraft.id
    }
    await page.goto("/reviews")
    await expect(queueRow(page, "profile", draft.id)).toContainText(
      reviewer === "manager"
        ? /3 项改动.*外部 AI（MCP） · 合成客户端/
        : /3 项改动.*网页提交/,
    )
    await openProfileReview(page, draft.id)
    await page.setViewportSize({ width: 390, height: 844 })
    const changes = page.getByRole("region", { name: "待审批变更项" })
    const promotionHint = "批准后将由「暂定」发布为「已确认」"
    await expect(changes.getByText(source, { exact: true })).toBeVisible()
    await expect(changes.getByText(promotionHint, { exact: true })).toHaveCount(
      3,
    )
    const decision = (number: number, name: string) =>
      page
        .getByRole("group", { name: `合成能力${number}的审批意见` })
        .getByRole("button", { name, exact: true })
    const choose = async () => {
      await expect(page.getByLabel("合成能力2的原因")).toHaveCount(0)
      await decision(1, "批准").click()
      await expect(decision(1, "批准")).toHaveAttribute("aria-pressed", "true")
      await expect(page.getByLabel("合成能力1的原因")).toHaveCount(0)
      await decision(2, "拒绝").click()
      await decision(3, "拒绝").click()
      await expect(
        page.getByRole("button", { name: "提交审批" }),
      ).toBeDisabled()
      await page.getByLabel("合成能力2的原因").fill("请补充独立完成的依据")
      await page.getByLabel("合成能力3的原因").fill("依据与陈述不符")
    }
    if (reviewer === "manager") {
      const pattern = `**/api/v1/orgs/${admin.org_id}/reviews/${draft.id}`
      await page.route(pattern, async (route) => {
        const response = await route.fetch()
        const data = await response.json()
        data.owner_reviewed = false
        data.items[0].jira_only = true
        data.items[1].approvable = false
        data.items[1].approval_blocked_reason = "目标判断已被其他请求取代"
        await route.fulfill({ json: data })
      })
      await page.reload()
      await expect(
        page.getByText("仅来自 Jira，批准后为「暂定」"),
      ).toBeVisible()
      await expect(page.getByText("员工未确认", { exact: true })).toBeVisible()
      await expect(decision(2, "批准")).toBeDisabled()
      await expect(
        page.getByText("不能批准：目标判断已被其他请求取代"),
      ).toBeVisible()
      await expect(page.getByText("暂无说明")).toHaveCount(0)
      await expectChineseCopy(page, [], [source])
      await page.unroute(pattern)
      await page.reload()
    }
    await choose()
    for (const button of await page
      .getByRole("button", { name: "员工依据说明", exact: true })
      .all()) {
      await button.click()
      await expect(page.getByRole("dialog")).toContainText("本人确认的合成依据")
      await page
        .getByRole("dialog")
        .getByRole("button", { name: "关闭", exact: true })
        .click()
    }
    // A 409 followed by a failed re-read: the latest read decides the copy.
    for (const [status, copy] of [
      [403, "你没有审批该申请的权限"],
      [404, "该申请不存在或已撤回"],
    ] as const) {
      await page.route(
        `**/reviews/${draft.id}/decisions`,
        (route) =>
          route.fulfill({
            status: 409,
            json: { detail: "内容已更新，请刷新查看" },
          }),
        { times: 1 },
      )
      await page.route(
        `**/api/v1/orgs/${admin.org_id}/reviews/${draft.id}`,
        (route) => route.fulfill({ status, json: { detail: "不可用" } }),
        { times: 1 },
      )
      await page.getByRole("button", { name: "提交审批" }).click()
      await expect(
        page.getByRole("button", { name: "确认提交" }),
      ).toBeDisabled()
      await page
        .getByRole("checkbox", { name: "我已核对影响预览，确认批准" })
        .check()
      await page.getByRole("button", { name: "确认提交" }).click()
      await expect(page.getByRole("alert")).toHaveText(new RegExp(`^${copy}`))
      await expect(decision(1, "批准")).toHaveCount(0)
      await page.reload()
      await expect(decision(1, "批准")).toHaveAttribute("aria-pressed", "false")
      await choose()
    }
    await page.getByRole("button", { name: "提交审批" }).click()
    await expect(
      page.getByRole("dialog").getByText(promotionHint, { exact: true }),
    ).toHaveCount(1)
    await expect(page.getByRole("dialog")).toContainText("合成能力2：拒绝")
    await expect(page.getByRole("dialog")).toContainText("请补充独立完成的依据")
    let releaseList = () => {}
    const listGate = new Promise<void>((resolve) => {
      releaseList = resolve
    })
    const listPattern = `**/orgs/${admin.org_id}/reviews`
    if (nextId)
      await page.route(listPattern, async (route) => {
        const response = await route.fetch()
        await listGate
        await route.fulfill({ response })
      })
    await expect(page.getByRole("button", { name: "确认提交" })).toBeDisabled()
    await page
      .getByRole("checkbox", { name: "我已核对影响预览，确认批准" })
      .check()
    await page.getByRole("button", { name: "确认提交" }).click()
    await expect(page.getByRole("status")).toContainText("审批已提交")
    if (nextId) {
      try {
        await page
          .getByRole("link", { name: "返回待审批", exact: true })
          .click()
        await expect(queueRow(page, "profile", nextId)).toBeVisible()
        await expect(queueRow(page, "profile", draft.id)).toHaveCount(0, {
          timeout: 1000,
        })
        await openProfileReview(page, nextId)
        await expect(
          page.getByRole("heading", { name: "画像审批" }),
        ).toBeVisible()
        await expect(
          page.getByText("下一条合成陈述", { exact: true }),
        ).toBeVisible()
      } finally {
        releaseList()
      }
      await page.unrouteAll({ behavior: "wait" })
    }
    if (reviewer === "admin") {
      await page.setViewportSize({ width: 1280, height: 900 })
      await page.getByRole("link", { name: "员工", exact: true }).click()
      await page.getByRole("link", { name: "合成员工", exact: true }).click()
      await page.getByRole("tab", { name: "证据与历史", exact: true }).click()
      await page.getByRole("button", { name: "来源请求", exact: true }).click()
      await expect(page).toHaveURL(/tab=capabilities$/)
      await expect(page.locator(`[id="request-${draft.id}"]`)).toBeVisible()
      await page.getByRole("tab", { name: "证据与历史", exact: true }).click()
      await page.getByLabel("证据类型").selectOption("self_report")
      let release = () => {}
      const gate = new Promise<void>((resolve) => {
        release = resolve
      })
      const pattern = `**/api/v1/orgs/${admin.org_id}/evidence/*`
      await page.route(pattern, async (route) => {
        await gate
        await route.continue()
      })
      const fetched = page.waitForRequest((url) =>
        url.url().includes(`${base}/evidence/`),
      )
      await page
        .getByRole("region", { name: "证据", exact: true })
        .getByRole("button")
        .first()
        .click()
      await fetched
      try {
        expect(
          await page
            .getByRole("dialog")
            .getByText("本人确认的合成依据", { exact: true })
            .count(),
        ).toBe(0)
      } finally {
        release()
      }
      await expect(page.getByRole("dialog")).toContainText(
        "受限内容：仅本人和管辖该部门的经理可见",
      )
      await page
        .getByRole("dialog")
        .getByRole("button", { name: "关闭", exact: true })
        .click()
      await page.unroute(pattern)
      await page.setViewportSize({ width: 390, height: 844 })
    }
    await enter(ownerToken, `/employees/${subject.id}`)
    await page.locator("summary", { hasText: /^其他待处理请求/ }).click()
    await page.locator("summary", { hasText: /^已处理请求/ }).click()
    const card = page.locator(`[id="request-${draft.id}"]`)
    await expect(card).toContainText("合成能力1：批准")
    await expect(card).toContainText("合成能力2：被拒绝")
    await expect(
      card.getByText("原因：请补充独立完成的依据", { exact: true }),
    ).toBeVisible()
    await expect(card).toContainText("合成能力3：被拒绝")
    await expect(
      card.getByText("原因：依据与陈述不符", { exact: true }),
    ).toBeVisible()
    await expect(card.getByText("请求时间线", { exact: true })).toHaveCount(0)
    const timeline = await request.get(
      `${base}/employees/${subject.id}/change-requests/${draft.id}/timeline`,
      { headers: ownerHeaders },
    )
    expect(timeline.ok()).toBeTruthy()
    expect(await timeline.json()).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ action: "published", version: 1 }),
        expect.objectContaining({
          action: "decided",
          reviewer:
            reviewer === "manager"
              ? "合成经理"
              : reviewer === "delegate"
                ? "合成上级"
                : "合成管理员",
        }),
        expect.objectContaining({ action: "returned" }),
      ]),
    )
    await expectChineseCopy(page, [], [source])
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
    ).toBeTruthy()
    await page.screenshot({
      path: info.outputPath("review-results-mobile.png"),
      fullPage: true,
    })
    await expect(
      page.getByRole("tab", { name: "证据与历史", exact: true }),
    ).toHaveCount(0)
    const versions = await request.get(
      `${base}/employees/${subject.id}/profile-versions`,
      { headers: ownerHeaders },
    )
    expect(versions.ok()).toBeTruthy()
    expect((await versions.json()).data).toEqual(
      expect.arrayContaining([expect.objectContaining({ revision: 1 })]),
    )
    await page.getByRole("button", { name: "继续修改" }).click()
    const editor = page.getByRole("dialog")
    await editor
      .getByRole("textbox", { name: "补充说明", exact: true })
      .first()
      .fill("本人补充了独立完成的合成依据")
    await editor
      .getByRole("button", { name: "预览并提交", exact: true })
      .click()
    await expect(editor).toContainText(
      reviewer === "admin"
        ? "提交后由 合成管理员（企业管理员）审批"
        : reviewer === "delegate"
          ? "提交后由 合成经理（直属上级）、合成上级（代理审批）审批"
          : "提交后由 合成经理（直属上级）审批",
    )
    await editor.getByRole("button", { name: "确认提交", exact: true }).click()
    await expect(editor).toBeHidden()
    expect(
      (
        await (
          await request.get(`${base}/me/requests`, { headers: ownerHeaders })
        ).json()
      ).data.some(
        (value: { parent_request_id: string; status: string }) =>
          value.parent_request_id === draft.id &&
          value.status === "pending_review",
      ),
    ).toBeTruthy()
    if (reviewer === "delegate") {
      await enter(await login(manager), "/inbox")
      await expect(page.locator("body")).toContainText(
        "员工 合成员工 的画像请求已由上级 合成上级 代为审批",
      )
      await enter(reviewerToken, "/settings")
      await page.getByRole("button", { name: "打开空间导航" }).click()
      await page
        .getByRole("dialog", { name: "空间导航", exact: true })
        .getByRole("link", { name: "偏好与代理", exact: true })
        .click()
      await expect(
        page.getByRole("region", { name: "代理审批" }),
      ).toContainText("当前暂无上级自动代审人")
    }
  })
}

test("historical mcp requests stay readable on review detail", async ({
  page,
  request,
}) => {
  await logInUser(
    page,
    "admin@demo.example.com",
    process.env.DEMO_USER_PASSWORD!,
  )
  const token = await page.evaluate(() => localStorage.getItem("access_token"))
  expect(token).toBeTruthy()
  const membershipsRes = await request.get("/api/v1/me/memberships", {
    headers: { Authorization: `Bearer ${token}` },
  })
  expect(membershipsRes.ok()).toBeTruthy()
  const memberships = (await membershipsRes.json()) as Array<{
    org: { id: string }
  }>
  const base = `/api/v1/orgs/${memberships[0].org.id}`
  const requestId = crypto.randomUUID()
  const ownerId = crypto.randomUUID()
  const reviewsPayload = {
    count: 1,
    data: [
      {
        id: requestId,
        subject_employee_id: ownerId,
        employee_name: "合成员工",
        department_name: "平台研发部",
        submitted_at: new Date().toISOString(),
        submitted_via: "mcp",
        client_name: "合成历史客户端",
        owner_reviewed: true,
        item_count: 1,
        can_decide: true,
        revision: 1,
      },
    ],
  } satisfies PendingReviews
  const detailPayload = {
    id: requestId,
    revision: 1,
    submitted_via: "mcp",
    client_name: "合成历史客户端",
    owner_reviewed: true,
    assignment_reason: "由直属上级审批",
    items: [
      {
        before: null,
        after: {
          id: crypto.randomUUID(),
          op: "add",
          capability: {
            id: crypto.randomUUID(),
            key: "skill_1",
            name: "合成能力1",
            category: null,
            description: null,
            level_rubric: null,
          },
          target_claim_id: null,
          after: {
            statement: "历史 MCP 提交陈述",
            level: "routine",
            assessment_status: "tentative",
          },
          explanation: null,
          uncertainty: null,
          owner_statement: "历史自述",
        },
        evidence: [],
        jira_only: false,
        approvable: true,
        approval_blocked_reason: null,
      },
    ],
  } satisfies ReviewDetail
  await page.route(`**${base}/reviews`, (route) =>
    route.fulfill({ json: reviewsPayload }),
  )
  await page.route(`**${base}/reviews/${requestId}`, (route) =>
    route.fulfill({ json: detailPayload }),
  )
  await page.route(`**${base}/requests/${requestId}/timeline`, (route) =>
    route.fulfill({ json: [] }),
  )
  await page.goto("/reviews")
  await expect(page.getByText(/外部 AI（MCP）/)).toBeVisible()
  await expect(page.getByText(/合成历史客户端/)).toBeVisible()
  await openProfileReview(page, requestId)
  await expect(page.getByText(/外部助手（MCP）/)).toBeVisible()
  await expect(page.getByText(/合成历史客户端/)).toBeVisible()
})

test("delegate evidence drawer scopes claims to current request across dictionary versions", async ({
  page,
  request,
}) => {
  test.setTimeout(120000)
  const password = "synthetic-review-password-2026"
  const token = await request.post("/api/v1/private/setup-tokens", {
    data: { purpose: "new_org" },
  })
  const initialized = await request.post("/api/v1/setup/initialize", {
    data: {
      token: (await token.json()).token,
      org_name: "合成跨版本代审企业",
      admin_username: `review-d087-${crypto.randomUUID()}@example.com`,
      admin_password: password,
      admin_full_name: "合成管理员",
    },
  })
  expect(initialized.ok()).toBeTruthy()
  const admin = await initialized.json()
  const base = `/api/v1/orgs/${admin.org_id}`
  const headers = { Authorization: `Bearer ${admin.access_token}` }
  const roster = await request.post(`${base}/roster/imports`, {
    headers,
    multipart: {
      file: {
        name: "roster.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(
          `工号,姓名,部门,职位,上级工号,邮箱\nS,合成上级,总公司,总监,,supervisor-${crypto.randomUUID()}@example.com\nM,合成经理,总公司/研发部,经理,S,manager-${crypto.randomUUID()}@example.com\nE,合成员工,总公司/研发部,工程师,M,employee-${crypto.randomUUID()}@example.com\n`,
        ),
      },
    },
  })
  const preview = await roster.json()
  expect(
    (
      await request.post(`${base}/roster/imports/${preview.id}/apply`, {
        headers,
        data: { base_revision: preview.base_revision },
      })
    ).ok(),
  ).toBeTruthy()
  const definitions = [1, 2].map((number) => ({
    key: `skill_${number}`,
    name: `合成能力${number}`,
    category: "合成能力",
    description: "跨版本代审测试",
    level_rubric: {
      levels: [
        {
          key: "routine",
          label: "独立完成",
          description: "能独立完成",
        },
      ],
    },
  }))
  expect(
    (
      await request.post(`${base}/capabilities/versions`, {
        headers,
        data: { expected_version: 0, definitions },
      })
    ).ok(),
  ).toBeTruthy()
  expect(
    (await request.post(`${base}/accounts/issue`, { headers, data: {} })).ok(),
  ).toBeTruthy()
  const accounts: EmployeeAccount[] = (
    await (await request.get(`${base}/accounts`, { headers })).json()
  ).data
  const subject = accounts.find((value) => value.employee_code === "E")!
  const manager = accounts.find((value) => value.employee_code === "M")!
  const supervisor = accounts.find((value) => value.employee_code === "S")!
  // Only M gets dept_manager; S stays a pure reporting-line delegate without routine scope.
  expect(
    (
      await request.post(`${base}/role-grants`, {
        headers,
        data: {
          user_id: manager.account!.user_id,
          role: "dept_manager",
          department_id: manager.department!.id,
        },
      })
    ).ok(),
  ).toBeTruthy()

  const login = async (account: EmployeeAccount) => {
    const reset = await (
      await request.post(
        `${base}/accounts/${account.account!.user_id}/reset-password`,
        { headers },
      )
    ).json()
    const result = await (
      await request.post("/api/v1/login/access-token", {
        form: { username: reset.username, password: reset.initial_password },
      })
    ).json()
    return (
      await (
        await request.patch("/api/v1/users/me/password", {
          headers: { Authorization: `Bearer ${result.access_token}` },
          data: {
            current_password: reset.initial_password,
            new_password: password,
          },
        })
      ).json()
    ).access_token as string
  }
  const ownerToken = await login(subject)
  const managerToken = await login(manager)
  const delegateToken = await login(supervisor)
  const ownerHeaders = { Authorization: `Bearer ${ownerToken}` }
  const managerHeaders = { Authorization: `Bearer ${managerToken}` }

  // 1. Publish two v1 claims sharing the same restricted self-report evidence.
  const init1 = await (
    await request.post(`${base}/me/requests`, {
      headers: ownerHeaders,
      data: {
        items: [
          {
            op: "add",
            capability_key: "skill_1",
            statement: "初始能力1陈述",
            level: "routine",
            owner_statement: "跨版本共享自述证据正文",
          },
        ],
      },
    })
  ).json()
  const sub1 = await (
    await request.post(`${base}/me/requests/${init1.id}/submit`, {
      headers: ownerHeaders,
      data: { revision: init1.revision },
    })
  ).json()
  expect(
    (
      await request.post(`${base}/reviews/${init1.id}/decisions`, {
        headers: managerHeaders,
        data: {
          revision: sub1.revision,
          decisions: [{ item_id: init1.items[0].id, decision: "approved" }],
        },
      })
    ).ok(),
  ).toBeTruthy()

  const evList = await (
    await request.get(`${base}/me/evidence?kind=self_report`, {
      headers: ownerHeaders,
    })
  ).json()
  const sharedEvidence = evList.data[0]
  expect(sharedEvidence).toBeTruthy()

  const init2 = await (
    await request.post(`${base}/me/requests`, {
      headers: ownerHeaders,
      data: {
        items: [
          {
            op: "add",
            capability_key: "skill_2",
            statement: "初始能力2陈述",
            level: "routine",
            evidence_ids: [sharedEvidence.id],
          },
        ],
      },
    })
  ).json()
  const sub2 = await (
    await request.post(`${base}/me/requests/${init2.id}/submit`, {
      headers: ownerHeaders,
      data: { revision: init2.revision },
    })
  ).json()
  expect(
    (
      await request.post(`${base}/reviews/${init2.id}/decisions`, {
        headers: managerHeaders,
        data: {
          revision: sub2.revision,
          decisions: [{ item_id: init2.items[0].id, decision: "approved" }],
        },
      })
    ).ok(),
  ).toBeTruthy()

  // 2. Bump capability dictionary version so new requests use new definition IDs.
  expect(
    (
      await request.post(`${base}/capabilities/versions`, {
        headers,
        data: { expected_version: 1, definitions },
      })
    ).ok(),
  ).toBeTruthy()

  // 3. Submit two separate pending requests sharing the same evidence.
  const submitModify = async (capabilityKey: string, statement: string) => {
    const draft = await (
      await request.post(`${base}/me/requests`, {
        headers: ownerHeaders,
        data: {
          items: [
            {
              op: "modify",
              capability_key: capabilityKey,
              statement,
              level: "routine",
              evidence_ids: [sharedEvidence.id],
            },
          ],
        },
      })
    ).json()
    expect(
      (
        await request.post(`${base}/me/requests/${draft.id}/submit`, {
          headers: ownerHeaders,
          data: { revision: draft.revision },
        })
      ).ok(),
    ).toBeTruthy()
    return draft.id as string
  }
  const req1Id = await submitModify("skill_1", "换版后能力1修改陈述")
  const req2Id = await submitModify("skill_2", "换版后能力2修改陈述")

  const enter = async (accessToken: string, url: string) => {
    await page.goto("/login")
    await page.evaluate(
      (value) => localStorage.setItem("access_token", value),
      accessToken,
    )
    await page.goto(url)
  }

  // 4. Delegate opens req1 -> drawer shows only skill_1; opens req2 -> drawer shows only skill_2.
  await enter(delegateToken, `/reviews/${req1Id}`)
  const changes = page.getByRole("region", { name: "待审批变更项" })
  await changes.getByRole("button", { name: sharedEvidence.title }).click()
  const drawer = page.getByRole("dialog")
  await expect(drawer).toContainText("跨版本共享自述证据正文")
  await expect(drawer).toContainText("合成能力1 · 支持")
  await expect(drawer).not.toContainText("合成能力2")
  await drawer.getByRole("button", { name: "关闭", exact: true }).click()

  await page.goto(`/reviews/${req2Id}`)
  await changes.getByRole("button", { name: sharedEvidence.title }).click()
  await expect(drawer).toContainText("跨版本共享自述证据正文")
  await expect(drawer).toContainText("合成能力2 · 支持")
  await expect(drawer).not.toContainText("合成能力1")
  await drawer.getByRole("button", { name: "关闭", exact: true }).click()

  // 5. Routine manager retains full visibility of both linked claims in the drawer.
  await enter(managerToken, `/reviews/${req1Id}`)
  await changes.getByRole("button", { name: sharedEvidence.title }).click()
  await expect(drawer).toContainText("合成能力1 · 支持")
  await expect(drawer).toContainText("合成能力2 · 支持")
  await drawer.getByRole("button", { name: "关闭", exact: true }).click()
})
