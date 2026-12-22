import { expect, test } from "@playwright/test"
import { queueRow } from "./utils/approvals"
import { setupProjectManagers } from "./utils/projects"

test.use({ storageState: { cookies: [], origins: [] } })

test("待审批角标汇总、分类与旧筛选项平滑回落", async ({ page, request }) => {
  test.setTimeout(90_000)
  const { base, open } = await setupProjectManagers(request)

  await page.route(`**${base}/reviews`, (route) =>
    route.fulfill({
      json: {
        count: 1,
        data: [
          {
            id: crypto.randomUUID(),
            employee_name: "合成画像员工",
            submitted_via: "mcp",
            client_name: "合成外部客户端",
            item_count: 2,
            owner_reviewed: true,
            can_decide: true,
          },
        ],
      },
    }),
  )
  await page.route(`**${base}/capacity/workload-requests`, (route) =>
    route.fulfill({
      json: {
        count: 2,
        data: [
          {
            id: "pending",
            status: "pending",
            employee_name: "合成调整员工",
            requested_percent: 50,
          },
          { id: "done", status: "approved" },
        ],
      },
    }),
  )
  await page.route(`**${base}/me/inbox?*`, (route) =>
    route.fulfill({
      json: { data: [], count: 0, unread_count: 2, pending_count: 0 },
    }),
  )

  await open(page, "B", "/reviews")
  const sidebar = page.getByRole("navigation", { name: "空间导航" })
  const cards = page.getByRole("navigation", { name: "待审批类型" })
  const profileRow = page.getByTestId(/^approval-row-profile:/)
  const workloadRow = page.getByTestId("approval-row-workload:pending")
  await expect(
    sidebar.getByRole("link", { name: "收件箱 2", exact: true }),
  ).toBeVisible()
  await expect(
    sidebar.getByRole("link", { name: "待审批 2", exact: true }),
  ).toBeVisible()
  await expect(cards.getByRole("link")).toHaveText([
    "全部待审批2 项可决策2含 0 项低风险可安全批量",
    "待员工确认需本人确认0与经理审批严格分轨",
    "我发起的申诉本人不可自审0由企业管理员处理",
    "代理待办汇报线代理0汇报线自动代理（无手动入口）",
  ])
  await expect(page.getByTestId("summary-card-all")).toHaveAttribute(
    "aria-current",
    "page",
  )
  await expect(profileRow).toContainText("合成画像员工")
  await expect(profileRow).toContainText("外部 AI（MCP） · 合成外部客户端")
  await expect(workloadRow).toContainText("合成调整员工")

  // 旧深链按类型精准过滤，不再有对应聚合卡。
  for (const [type, shown, hidden] of [
    ["workload", workloadRow, profileRow],
    ["profile", profileRow, workloadRow],
  ] as const) {
    await page.goto(`/reviews?type=${type}`)
    await expect(shown).toBeVisible()
    await expect(hidden).toHaveCount(0)
    await expect(cards.locator("[aria-current=page]")).toHaveCount(0)
  }

  for (const legacyType of ["demand", "borrow"]) {
    await page.goto(`/reviews?type=${legacyType}`)
    await expect(page.getByTestId("summary-card-all")).toHaveAttribute(
      "aria-current",
      "page",
    )
    await expect(profileRow).toContainText("合成画像员工")
    await expect(workloadRow).toContainText("合成调整员工")
  }
})

test("普通员工冷缓存打开待审批全部与画像页展示空态且不请求画像审批接口", async ({
  page,
  request,
}) => {
  const { base, open } = await setupProjectManagers(request)
  const reviewRequests: string[] = []
  page.on("request", (req) => {
    const { pathname } = new URL(req.url())
    if (pathname === `${base}/reviews`) reviewRequests.push(req.url())
  })

  await open(page, "C", "/reviews")
  await expect(
    page.getByText("该分类暂无待审批事项", { exact: true }),
  ).toBeVisible()
  await expect(page.getByText("正在加载")).toHaveCount(0)
  expect(reviewRequests).toEqual([])

  await open(page, "C", "/reviews?type=profile")
  await expect(
    page.getByText("该分类暂无待审批事项", { exact: true }),
  ).toBeVisible()
  await expect(page.getByText("正在加载")).toHaveCount(0)
  expect(reviewRequests).toEqual([])
})

test("申诉深链：管理员进入复核，部门经理与普通员工受限且不请求申诉列表", async ({
  page,
  request,
}) => {
  test.setTimeout(90_000)
  const { base, open, accounts, adminToken, managerToken } =
    await setupProjectManagers(request)
  const appealId = crypto.randomUUID()
  const appealRequests: string[] = []
  await page.route(`**${base}/appeals`, (route) => {
    appealRequests.push(route.request().url())
    return route.fulfill({
      json: [
        {
          id: appealId,
          request_id: crypto.randomUUID(),
          item_id: crypto.randomUUID(),
          employee_id: crypto.randomUUID(),
          reason: "合成申诉原因",
          status: "open",
          created_at: new Date().toISOString(),
          resolved_at: null,
          resolution_note: null,
          employee_name: "合成申诉员工",
          capability_name: "合成能力",
          before_level: "L1",
          before_statement: "合成旧陈述",
          after_level: "L3",
          after_statement: "合成新陈述",
          employee_feedback: "合成审批前反馈",
        },
      ],
    })
  })

  await open(page, "admin", "/admin/appeals")
  await expect(page).toHaveURL("/reviews?type=appeals")
  await expect(page.getByTestId("summary-card-appeals")).toHaveAttribute(
    "aria-current",
    "page",
  )
  await expect(page.getByTestId("appeals-admin-only")).toHaveCount(0)
  await queueRow(page, "appeal", appealId)
    .getByRole("button", { name: "合成申诉员工", exact: false })
    .first()
    .click()
  const drawer = page.getByRole("dialog")
  await expect(drawer).toContainText("申诉原因：合成申诉原因")
  // Version comparison, employee feedback and the privacy boundary; the reason shows once.
  for (const text of ["合成旧陈述", "合成新陈述", "合成审批前反馈"])
    await expect(drawer).toContainText(text)
  await expect(drawer.getByTestId("appeal-privacy-note")).toBeVisible()
  await expect(drawer.getByText("申诉原因：合成申诉原因")).toHaveCount(1)
  await drawer.getByLabel("处理说明").fill("合成处理说明")
  await expect(
    drawer.getByRole("button", { name: "维持原决定", exact: true }),
  ).toBeDisabled()
  await drawer.getByTestId("appeal-confirm-check").check()
  await expect(
    drawer.getByRole("button", { name: "维持原决定", exact: true }),
  ).toBeEnabled()
  expect(appealRequests.length).toBeGreaterThan(0)

  for (const code of ["A", "C"]) {
    appealRequests.length = 0
    await open(page, code, "/admin/appeals")
    await expect(page).toHaveURL("/reviews?type=appeals")
    await expect(page.getByTestId("appeals-admin-only")).toHaveCount(0)
    await expect(page.getByTestId("my-appeals-self-lock-notice")).toContainText(
      "你不能审批自己发起的申诉，系统已自动交给企业管理员处理",
    )
    await expect(queueRow(page, "appeal", appealId)).toHaveCount(0)
    await expect(page.getByText("合成申诉原因")).toHaveCount(0)
    await expect(
      page.getByRole("button", {
        name: /批准|拒绝|裁决|维持原决定|允许重新提交/,
      }),
    ).toHaveCount(0)
    expect(appealRequests).toEqual([])
  }

  // NERE-3003 SF-6 & SF-8: seed a real appeal for manager A via the isolated fixture endpoint.
  const orgId = base.split("/").pop()!
  const post = async (url: string, token: string, data: object) => {
    const r = await request.post(url, {
      headers: { Authorization: `Bearer ${token}` },
      data,
    })
    expect(r.ok(), await r.text()).toBeTruthy()
    return r.json()
  }
  const draft = await post(`${base}/me/requests`, managerToken, {
    items: [
      { op: "add", capability_key: "delivery", statement: "合成交付陈述" },
      {
        op: "add",
        capability_key: "validation",
        statement: "合成验证陈述",
        level: "routine",
      },
    ],
  })
  const submitted = await post(
    `${base}/me/requests/${draft.id}/submit`,
    managerToken,
    { revision: draft.revision },
  )
  await post(`${base}/reviews/${draft.id}/decisions`, adminToken, {
    revision: submitted.revision,
    decisions: [
      {
        item_id: draft.items[0].id,
        decision: "rejected",
        reason: "请补充依据",
      },
      { item_id: draft.items[1].id, decision: "approved" },
    ],
  })
  const seeded = await post(
    `/api/v1/private/orgs/${orgId}/legacy-appeals`,
    adminToken,
    {
      request_id: draft.id,
      item_id: draft.items[0].id,
      reason: "本人补充证据申诉",
    },
  )
  appealRequests.length = 0
  await open(page, "A", "/reviews?type=appeals")
  await expect(page.getByTestId("summary-card-appeals")).toContainText(
    "我发起的申诉",
  )
  await expect(page.getByTestId("summary-card-appeals")).toContainText("1")
  await expect(page.getByTestId(`my-appeal-card-${seeded.id}`)).toContainText(
    "等企业管理员处理",
  )
  await expect(page.getByTestId("my-appeals-self-lock-notice")).toContainText(
    "你不能审批自己发起的申诉，系统已自动交给企业管理员处理",
  )
  for (const bad of [
    "SelfApprovalForbidden",
    "self_consent",
    "actingFor",
    "ownAppealNotice",
  ])
    await expect(page.getByText(bad)).toHaveCount(0)
  await expect(
    page.getByRole("button", {
      name: /批准|拒绝|裁决|维持原决定|允许重新提交/,
    }),
  ).toHaveCount(0)
  expect(appealRequests).toEqual([])
  const ownEmpId = accounts.find((a) => a.employee_code === "A")!.id
  await open(page, "A", `/employees/${ownEmpId}`)
  const ownPanel = page.getByTestId("own-profile-appeals-panel")
  await expect(ownPanel).toContainText("我发起的申诉（1 条等企业管理员处理）")
  await expect(ownPanel).toContainText("合成交付")
  await expect(
    ownPanel.getByRole("button", {
      name: /批准|拒绝|裁决|维持原决定|允许重新提交/,
    }),
  ).toHaveCount(0)
  const disputed = page.getByRole("article", { name: "合成交付", exact: true })
  const ordinary = page.getByRole("article", { name: "合成验证", exact: true })
  await expect(disputed).toBeVisible()
  await expect(ordinary).toBeVisible()
  const chip = page.getByRole("button", { name: /申诉中\s*1/ })
  await chip.click()
  await expect(chip).toHaveAttribute("aria-pressed", "true")
  await expect(disputed.getByText("申诉中", { exact: true })).toBeVisible()
  await expect(ordinary).toHaveCount(0)
  await ownPanel.getByRole("link", { name: "查看申诉进度" }).click()
  await expect(page).toHaveURL("/reviews?type=appeals")
})

test("审批抽屉提交：成功即移除并提示，失败保留现场且不误扣计数", async ({
  page,
  request,
}) => {
  test.setTimeout(120_000)
  const { base, open } = await setupProjectManagers(request)
  const rows = ["合成员工甲", "合成员工乙"].map((name) => ({
    id: crypto.randomUUID(),
    employee_name: name,
    department_name: "平台研发部",
    submitted_via: "web",
    submitted_at: new Date().toISOString(),
    item_count: 1,
    owner_reviewed: true,
    can_decide: true,
    revision: 1,
  }))
  const [first, second] = rows
  const pending = new Set(rows.map((row) => row.id))
  const posts: Record<string, number> = {}
  let listReads = 0
  await page.route(`**${base}/reviews`, (route) => {
    listReads += 1
    const data = rows.filter((row) => pending.has(row.id))
    return route.fulfill({ json: { count: data.length, data } })
  })
  for (const row of rows) {
    await page.route(`**${base}/reviews/${row.id}`, (route) =>
      route.fulfill({
        json: {
          id: row.id,
          revision: 1,
          submitted_via: "web",
          owner_reviewed: true,
          items: [
            {
              after: {
                id: crypto.randomUUID(),
                op: "add",
                capability: { name: "合成能力", level_rubric: null },
                after: {
                  statement: "合成陈述",
                  level: "routine",
                  assessment_status: "confirmed",
                },
              },
              approvable: true,
            },
          ],
        },
      }),
    )
    await page.route(`**${base}/reviews/${row.id}/decisions`, (route) => {
      posts[row.id] = (posts[row.id] ?? 0) + 1
      // The second request fails once, then the same decision goes through.
      if (row === second && posts[row.id] === 1)
        return route.fulfill({
          status: 500,
          json: { detail: "合成服务暂不可用" },
        })
      pending.delete(row.id)
      return route.fulfill({ json: {} })
    })
  }

  await open(page, "B", "/reviews")
  const sidebar = page.getByRole("navigation", { name: "空间导航" })
  const badge = (count: number) =>
    sidebar.getByRole("link", { name: `待审批 ${count}`, exact: true })
  const drawer = page.getByRole("dialog")
  await expect(badge(2)).toBeVisible()

  // 批准：行立即消失，卡片与侧栏同步减一，绿色提示写明动作、对象与撤回规则。
  await queueRow(page, "profile", first.id).getByRole("button").first().click()
  await drawer.getByTestId("item-approved").click()
  await drawer.getByTestId("approve-confirm-check").check()
  const readsBefore = listReads
  await drawer.getByTestId("profile-decision-submit").click()
  await expect(
    page.getByText("已批准：合成员工甲 · 合成能力 → routine"),
  ).toContainText("审计日志")
  await expect(drawer).toHaveCount(0)
  await expect(queueRow(page, "profile", first.id)).toHaveCount(0)
  await expect(page.getByTestId("summary-card-all")).toContainText(
    "全部待审批1 项可决策1",
  )
  await expect(badge(1)).toBeVisible()
  // 服务端复读后该条也不回流，且没有重复提交。
  await expect.poll(() => listReads).toBeGreaterThan(readsBefore)
  await expect(queueRow(page, "profile", first.id)).toHaveCount(0)
  expect(posts[first.id]).toBe(1)

  // 失败：红色提示说明原因，抽屉与已填理由保留，列表与计数不变。
  await queueRow(page, "profile", second.id).getByRole("button").first().click()
  await drawer.getByTestId("item-rejected").click()
  await drawer.getByLabel("合成能力的原因").fill("请补充独立完成的依据")
  await drawer.getByTestId("profile-decision-submit").click()
  await expect(page.getByText("合成服务暂不可用").first()).toBeVisible()
  await expect(drawer).toBeVisible()
  await expect(drawer.getByLabel("合成能力的原因")).toHaveValue(
    "请补充独立完成的依据",
  )
  await expect(queueRow(page, "profile", second.id)).toHaveCount(1)
  await expect(page.getByTestId("summary-card-all")).toContainText(
    "全部待审批1 项可决策1",
  )

  // 同一决定重试成功后才移除，并提示已退回修改。
  await drawer.getByTestId("profile-decision-submit").click()
  await expect(page.getByText("已拒绝：合成员工乙 · 合成能力")).toBeVisible()
  await expect(queueRow(page, "profile", second.id)).toHaveCount(0)
  expect(posts[second.id]).toBe(2)
})

test("审批详情页直达：已处理、无权、超时都有明确提示、重试与返回出口", async ({
  page,
  request,
}) => {
  test.setTimeout(120_000)
  const { base, open } = await setupProjectManagers(request)
  const id = crypto.randomUUID()
  const url = `**${base}/reviews/${id}`
  const alert = page.getByRole("alert")
  const retry = page.getByRole("button", { name: "重试", exact: true })
  const back = page.getByRole("link", { name: "返回待审批", exact: true })
  await open(page, "B", "/reviews")

  // 404 后重试得到 403：每次都换成对应提示，且都能回到队列。
  let reads = 0
  await page.route(url, (route) =>
    route.fulfill({
      status: ++reads === 1 ? 404 : 403,
      json: { detail: "不可用" },
    }),
  )
  await page.goto(`/reviews/${id}`)
  await expect(alert).toContainText("该申请不存在或已撤回")
  await expect(alert).toContainText("可能已被处理")
  await expect(back).toBeVisible()
  await retry.click()
  await expect(alert).toContainText("你没有审批该申请的权限")
  await back.click()
  await expect(page).toHaveURL("/reviews")

  await page.unroute(url)
  // 同一个拦截器挂起首个请求：超时后点重试必须真正发出第二个请求。
  let stalledReads = 0
  await page.route(url, (route) => {
    stalledReads += 1
    if (stalledReads === 1) return
    return route.fulfill({ status: 500, json: { detail: "合成故障" } })
  })
  await page.clock.install()
  await page.goto(`/reviews/${id}`)
  await expect(page.getByRole("status", { name: "正在加载" })).toBeVisible()
  await page.clock.fastForward(16_000)
  await expect(alert).toContainText("加载超时")
  expect(stalledReads).toBe(1)
  await retry.click()
  await expect.poll(() => stalledReads).toBe(2)
  await expect(alert).toContainText("审批详情加载失败")
  await expect(back).toBeVisible()
})
