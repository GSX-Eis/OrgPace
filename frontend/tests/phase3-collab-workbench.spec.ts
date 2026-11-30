import { expect, type Page, test } from "@playwright/test"
import type { EmployeeAccount } from "../src/client"
import { expectChineseCopy, expectEnglishCopy, RAW_KEY_RE } from "./utils/copy"

test.use({ storageState: { cookies: [], origins: [] } })

const GRAPH_TERM_RE = /\b(WorldGraph|GraphPatch|RelationEdge|CommitmentEdge)\b/i

const mondayUtc = (d = new Date()) => {
  const utc = new Date(
    Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()),
  )
  utc.setUTCDate(utc.getUTCDate() - ((utc.getUTCDay() + 6) % 7))
  return utc
}

const addDays = (base: Date, days: number) =>
  new Date(base.getTime() + days * 86_400_000).toISOString().slice(0, 10)

async function assertCleanCopy(
  page: Page,
  locale: "zh-CN" | "en",
  englishAllow: string[],
) {
  // biome-ignore lint/performance/useDomNodeTextContent: Inspect visible rendered text so block boundaries stay separated.
  const visible = await page.locator("body").innerText()
  expect(visible).not.toMatch(GRAPH_TERM_RE)
  expect(visible).not.toMatch(RAW_KEY_RE)
  if (locale === "zh-CN") {
    await expectChineseCopy(page, ["Review"])
  } else {
    await expectEnglishCopy(page, { allow: englishAllow })
  }
}

test("Phase 3 双语与双可见性模式黄金闭环及 /capacity 零回归", async ({
  page,
  request,
}) => {
  test.setTimeout(180_000)
  page.setDefaultTimeout(10_000)

  const password = "synthetic-collab-password-2026"
  const post = async (url: string, data: object, token?: string) => {
    const res = await request.post(url, {
      data,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    expect(res.ok(), `POST ${url} -> HTTP ${res.status()}`).toBeTruthy()
    return res.json()
  }

  const setup = await post("/api/v1/private/setup-tokens", {
    purpose: "new_org",
  })
  const admin = await post("/api/v1/setup/initialize", {
    token: setup.token,
    org_name: "协作演示企业",
    admin_username: `e2e-leader-${crypto.randomUUID()}@example.com`,
    admin_password: password,
  })
  const base = `/api/v1/orgs/${admin.org_id}`
  const adminHeaders = { Authorization: `Bearer ${admin.access_token}` }

  const people = [
    ["A1", "产品甲", "产品部", ""],
    ["MB", "研发主管", "研发部", ""],
    ["B1", "研发乙", "研发部", "MB"],
    ["B2", "研发丙", "研发部", "MB"],
  ] as const
  const roster = await request.post(`${base}/roster/imports`, {
    headers: adminHeaders,
    multipart: {
      file: {
        name: "roster.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(
          `工号,姓名,部门,上级工号,邮箱\n${people.map((r) => `${r.join(",")},emp-${crypto.randomUUID()}@example.com`).join("\n")}\n`,
        ),
      },
    },
  })
  expect(
    roster.ok(),
    `POST roster/imports -> HTTP ${roster.status()}`,
  ).toBeTruthy()
  const preview = await roster.json()
  await post(
    `${base}/roster/imports/${preview.id}/apply`,
    { base_revision: preview.base_revision },
    admin.access_token,
  )

  await post(
    `${base}/capabilities/versions`,
    {
      expected_version: 0,
      definitions: [
        {
          key: "delivery",
          name: "交付能力",
          category: "工程",
          description: "跨部门交付与联调能力",
          level_rubric: {
            levels: [
              {
                key: "routine",
                label: "独立完成",
                description: "独立完成交付",
              },
              {
                key: "advanced",
                label: "复杂攻坚",
                description: "统筹复杂协作",
              },
            ],
          },
        },
      ],
    },
    admin.access_token,
  )

  expect(
    (
      await request.post(`${base}/accounts/issue`, {
        headers: adminHeaders,
        data: {},
      })
    ).ok(),
  ).toBeTruthy()

  const accounts: EmployeeAccount[] = (
    await (
      await request.get(`${base}/accounts`, { headers: adminHeaders })
    ).json()
  ).data
  const empA = accounts.find((r) => r.employee_code === "A1")!
  const mgrB = accounts.find((r) => r.employee_code === "MB")!
  const empB1 = accounts.find((r) => r.employee_code === "B1")!
  const empB2 = accounts.find((r) => r.employee_code === "B2")!

  await post(
    `${base}/role-grants`,
    {
      user_id: mgrB.account!.user_id,
      role: "dept_manager",
      department_id: mgrB.department!.id,
    },
    admin.access_token,
  )

  for (const person of [empB1, empB2]) {
    await post(
      `${base}/employees/${person.id}/profile/direct-edits`,
      {
        base_revision: null,
        items: [
          {
            op: "add",
            capability_key: "delivery",
            statement: "主导跨系统联调与交付",
            level: "routine",
          },
        ],
      },
      admin.access_token,
    )
  }

  const tokens = new Map<string, string>()
  for (const account of [empA, empB1, mgrB]) {
    const reset = await post(
      `${base}/accounts/${account.account!.user_id}/reset-password`,
      {},
      admin.access_token,
    )
    const login = await request.post("/api/v1/login/access-token", {
      form: { username: reset.username, password: reset.initial_password },
    })
    expect(login.ok()).toBeTruthy()
    const changed = await request.patch("/api/v1/users/me/password", {
      headers: { Authorization: `Bearer ${(await login.json()).access_token}` },
      data: {
        current_password: reset.initial_password,
        new_password: password,
      },
    })
    expect(changed.ok()).toBeTruthy()
    tokens.set(account.employee_code!, (await changed.json()).access_token)
  }

  const signIn = async (token: string) => {
    await page.goto("/login")
    await page.evaluate(
      ({ token, orgId }) => {
        localStorage.setItem("access_token", token)
        localStorage.setItem("current_org_id", orgId)
      },
      { token, orgId: admin.org_id },
    )
  }
  const mkCommit = (
    workId: string,
    start: string,
    end: string,
    percent: number,
    role: string,
  ) => ({
    op: "upsert_commitment",
    commitment: {
      commitment_id: crypto.randomUUID(),
      person_id: empB1.id,
      work_id: workId,
      allocation_percent: percent,
      start_date: start,
      end_date: end,
      role_in_work: role,
    },
  })
  const propose = (note: string, ops: object[]) =>
    post(
      `${base}/collab/patches`,
      { goal_id: goalId, kind: "propose", note, ops },
      tokens.get("A1"),
    )

  // 1. Admin enables collaboration in /admin/rules and switches visibility/approval modes.
  await signIn(admin.access_token)
  await page.goto("/admin/rules?tab=capacity")
  const capForm = page.getByRole("form", { name: "负荷与需求规则" })
  const collabForm = page.getByRole("form", { name: "协作可见范围与确认策略" })
  const summary = page.getByRole("region", { name: "当前生效摘要" })

  await capForm.getByRole("checkbox", { name: "启用规划与负荷功能" }).check()
  await capForm.getByRole("button", { name: "保存设置" }).click()
  await expect(summary).toContainText("已启用")

  await collabForm.getByLabel("跨部门可见范围").click()
  await page.getByRole("option", { name: /开放透明/ }).click()
  await collabForm.getByLabel("协作确认方式").click()
  await page.getByRole("option", { name: /员工本人直签/ }).click()
  await collabForm.getByRole("button", { name: "保存协作策略" }).click()
  await expect(collabForm.getByRole("status")).toContainText("协作策略已保存")
  await expect(summary).toContainText("开放透明")
  await expect(summary).toContainText("员工本人直签")

  await collabForm.getByLabel("跨部门可见范围").click()
  await page.getByRole("option", { name: /部门隔离/ }).click()
  await collabForm.getByRole("button", { name: "保存协作策略" }).click()
  await expect(collabForm.getByRole("status")).toContainText("协作策略已保存")
  await expect(summary).toContainText("部门隔离")

  // 2. Manual Goal + Work creation in /collab (no department required), 3 views + read-only RT simulation.
  const mon0 = mondayUtc()
  const goalStart = addDays(mon0, 0)
  const goalEnd = addDays(mon0, 13)
  const w1Start = addDays(mon0, 0)
  const w1End = addDays(mon0, 4)
  const w2Start = addDays(mon0, 5)
  const w2End = addDays(mon0, 9)

  const weeksRes = await request.put(`${base}/capacity/weeks`, {
    headers: { Authorization: `Bearer ${tokens.get("MB")}` },
    data: {
      items: [empB1, empB2].map((e) => ({
        employee_id: e.id,
        other_percent: 0,
      })),
      start_week: addDays(mon0, 0),
      end_week: addDays(mon0, 14),
    },
  })
  expect(
    weeksRes.ok(),
    `PUT capacity/weeks -> HTTP ${weeksRes.status()}`,
  ).toBeTruthy()

  await signIn(tokens.get("A1")!)
  await page.goto("/collab")
  await page.getByRole("button", { name: "新建目标" }).click()
  const goalDrawer = page.getByRole("dialog", { name: "新建目标" })
  await goalDrawer.getByLabel("目标名称").fill("跨部门联合发布")
  await goalDrawer.getByLabel("目标说明").fill("不指定部门手工创建")
  await goalDrawer.getByLabel("开始日期").fill(goalStart)
  await goalDrawer.getByLabel("结束日期").fill(goalEnd)
  await goalDrawer.getByRole("button", { name: "创建目标" }).click()
  await expect(goalDrawer).toHaveCount(0)
  await expect(
    page.getByRole("heading", { name: "跨部门联合发布" }),
  ).toBeVisible()

  await page.getByRole("button", { name: "添加工作项" }).click()
  const workDrawer = page.getByRole("dialog", { name: "添加工作项" })
  await workDrawer.getByLabel("工作项名称").fill("接口方案设计")
  await workDrawer.getByLabel("交付物说明").fill("接口契约文档")
  await workDrawer.getByLabel("协作类型").click()
  await page.getByRole("option", { name: "联合共创" }).click()
  await workDrawer.getByLabel("开始日期").fill(w1Start)
  await workDrawer.getByLabel("结束日期").fill(w1End)
  await workDrawer.getByLabel("所需人数").fill("1")
  await workDrawer.getByLabel("投入比例（%）").fill("30")
  await workDrawer.getByLabel("补充说明").fill("手工创建")
  await workDrawer.getByRole("button", { name: "提交工作项" }).click()
  await expect(workDrawer).toHaveCount(0)
  await expect(page.getByText("接口方案设计")).toBeVisible()

  const goalId = new URL(page.url()).searchParams.get("goal")!
  expect(goalId).toBeTruthy()
  const detailRes = await request.get(`${base}/collab/goals/${goalId}`, {
    headers: { Authorization: `Bearer ${tokens.get("A1")}` },
  })
  expect(detailRes.ok()).toBeTruthy()
  const work1Id = (await detailRes.json()).works[0].id as string

  const work2Id = crypto.randomUUID()
  await propose("补充联调工作与依赖", [
    {
      op: "add_work",
      work: {
        work_id: work2Id,
        goal_id: goalId,
        title: "联调集成测试",
        deliverable: "联调验收报告",
        window_start: w2Start,
        window_end: w2End,
        work_kind: "execution",
        headcount: 1,
        allocation_percent: 30,
        required_capabilities: [
          { key: "delivery", minimum_level: "routine", required: true },
        ],
      },
    },
    {
      op: "add_relation",
      relation: {
        relation_id: crypto.randomUUID(),
        relation_type: "work_dependency",
        source_id: work1Id,
        target_id: work2Id,
        kind: "finish_to_start",
      },
    },
  ])

  const commitPatch = await propose("邀请研发乙协同并建立结对关系", [
    mkCommit(work1Id, w1Start, w1End, 30, "co_design"),
    mkCommit(work2Id, w2Start, w2End, 30, "execution"),
  ])

  const rejectPatch = await propose("备选评审邀请", [
    mkCommit(work2Id, w2Start, w2End, 10, "review_mentoring"),
  ])

  // Verify 3 tabs render and read-only RT delay simulation does not mutate backend schedule.
  await page.reload()
  await expect(page.getByText("联调集成测试")).toBeVisible()
  await page.getByRole("tab", { name: "负荷" }).click()
  await expect(page.getByText("能力维度产能瓶颈")).toBeVisible()
  await page.getByRole("tab", { name: "依赖与影响" }).click()
  await expect(page.getByText("逻辑关键路径")).toBeVisible()
  await expect(page.getByText("资源受限关键路径")).toBeVisible()

  await page.getByLabel("选择工作项").click()
  await page.getByRole("option", { name: "接口方案设计" }).click()
  await page.getByLabel("延期天数").fill("3")
  await page.getByRole("button", { name: "推演影响" }).click()
  await expect(page.getByText("最大级联延期：3 天")).toBeVisible()
  await expect(page.getByText(/联调集成测试：总顺延 3 天/)).toBeVisible()
  await expect(
    page.getByText(/接口方案设计：总顺延 3 天（其中直接延期 3 天）/),
  ).toBeVisible()
  await expect(page.getByText("目标交付日变化：")).toBeVisible()
  await expect(
    page.getByText("新增逻辑阻塞链：接口方案设计 → 联调集成测试", {
      exact: true,
    }),
  ).toBeVisible()

  await page.reload()
  await expect(page.getByText("最大级联延期：3 天")).toHaveCount(0)
  await page.getByRole("tab", { name: "排期" }).click()
  await expect(page.getByText(`${w1Start} 至 ${w1End}`)).toBeVisible()
  await expect(page.getByText(`${w2Start} 至 ${w2End}`)).toBeVisible()

  // 3. Approval & private-reason rejection flow.
  await signIn(tokens.get("B1")!)
  await page.goto(`/collab?goal=${goalId}&tab=approvals`)
  const approveCard = page.locator(`[data-patch-id="${commitPatch.id}"]`)
  await expect(approveCard).toBeVisible()
  await approveCard.getByRole("button", { name: "同意" }).click()
  await expect(approveCard).toContainText("已生效")

  const rejectCard = page.locator(`[data-patch-id="${rejectPatch.id}"]`)
  await rejectCard.getByRole("button", { name: "拒绝" }).click()
  await expect(
    rejectCard.getByText("拒绝理由仅本人可见，不会写入画像或用于考核"),
  ).toBeVisible()
  const privateReason = "下周已有专项保障安排"
  await rejectCard.locator("textarea").fill(privateReason)
  await rejectCard.getByRole("button", { name: "确认拒绝" }).click()
  await expect(rejectCard).toContainText(`我的拒绝理由：${privateReason}`)

  // Proposer (A1) sees "未达成" and never sees B1's private rejection reason.
  await signIn(tokens.get("A1")!)
  await page.goto(`/collab?goal=${goalId}&tab=approvals`)
  const a1RejectCard = page.locator(`[data-patch-id="${rejectPatch.id}"]`)
  await expect(a1RejectCard).toContainText("未达成")
  await expect(page.locator("body")).not.toContainText(privateReason)

  // Add person_collaboration relation (empA -> empB1) so Dependency tab tests redacted vs open pairings.
  const relPatch = await post(
    `${base}/collab/patches`,
    {
      goal_id: goalId,
      kind: "propose",
      note: "建立产品甲与研发乙结对关系",
      ops: [
        {
          op: "add_relation",
          relation: {
            relation_id: crypto.randomUUID(),
            relation_type: "person_collaboration",
            source_id: empA.id,
            target_id: empB1.id,
            kind: "co_create",
            work_id: work1Id,
          },
        },
      ],
    },
    admin.access_token,
  )
  await post(
    `${base}/collab/patches/${relPatch.id}/decide`,
    { decision: "approved" },
    tokens.get("A1"),
  )
  await post(
    `${base}/collab/patches/${relPatch.id}/decide`,
    { decision: "approved" },
    tokens.get("B1"),
  )

  // 4. Dual visibility modes (department_scoped redacted vs open visible) across all 3 views.
  const assertNoDeptBLeak = async () => {
    const body = page.locator("body")
    for (const secret of ["研发乙", "研发丙", "研发主管", empB1.id, empB2.id]) {
      await expect(body).not.toContainText(secret)
    }
  }

  await page.getByRole("tab", { name: "排期" }).click()
  await expect(page.getByText("跨部门成员（已脱敏）").first()).toBeVisible()
  await expect(
    page.getByText("跨部门协作者阶段（明细已隐藏）").first(),
  ).toBeVisible()
  await expect(page.getByText("总计：跨部门详情已脱敏")).toBeVisible()
  await assertNoDeptBLeak()

  await page.getByRole("tab", { name: "负荷" }).click()
  await expect(page.getByText("部分跨部门汇总已按策略隐藏")).toBeVisible()
  await expect(page.getByText("已按范围隐藏").first()).toBeVisible()
  await expect(page.getByText("交付能力：已按范围隐藏")).toBeVisible()
  await assertNoDeptBLeak()

  await page.getByRole("tab", { name: "依赖与影响" }).click()
  await expect(
    page.getByText("接口方案设计 → 联调集成测试").first(),
  ).toBeVisible()
  await expect(page.getByText("产品甲 → 跨部门成员（已脱敏）")).toBeVisible()
  await expect(page.getByText("跨部门负荷已脱敏")).toBeVisible()
  await assertNoDeptBLeak()

  // Switch org visibility_mode to "open" and verify cross-department details become visible.
  const openRes = await request.put(`${base}/collab/settings`, {
    headers: adminHeaders,
    data: { visibility_mode: "open", approval_mode: "direct_consent" },
  })
  expect(
    openRes.ok(),
    `PUT collab/settings -> HTTP ${openRes.status()}`,
  ).toBeTruthy()

  await page.goto(`/collab?goal=${goalId}&tab=schedule`)
  await expect(page.getByText("研发乙").first()).toBeVisible()
  await expect(page.getByText("总计：跨部门详情已脱敏")).toHaveCount(0)

  await page.getByRole("tab", { name: "负荷" }).click()
  await expect(page.getByText("研发乙").first()).toBeVisible()
  await expect(page.getByText("研发丙").first()).toBeVisible()
  await expect(page.getByText("已按范围隐藏")).toHaveCount(0)

  await page.getByRole("tab", { name: "依赖与影响" }).click()
  await expect(page.getByText("产品甲 → 研发乙")).toBeVisible()
  await expect(page.getByText("60% / 上限 70%")).toBeVisible()
  await expect(page.getByText("跨部门负荷已脱敏")).toHaveCount(0)

  // 5. Bilingual zh-CN <-> en across all 4 tabs with zero raw i18n keys and zero internal graph terms.
  const englishAllow = [
    "Review",
    "协作演示企业",
    "跨部门联合发布",
    "不指定部门手工创建",
    "接口方案设计",
    "接口契约文档",
    "联调集成测试",
    "联调验收报告",
    "手工创建",
    "补充联调工作与依赖",
    "邀请研发乙协同并建立结对关系",
    "建立产品甲与研发乙结对关系",
    "备选评审邀请",
    "产品甲",
    "研发主管",
    "研发乙",
    "研发丙",
    "交付能力",
    "协",
    "产",
    "研",
  ]
  for (const [tabName, marker] of [
    ["排期", "预计交付日："],
    ["负荷", "能力维度产能瓶颈"],
    ["依赖与影响", "延期影响推演"],
    ["待确认", "我发起的协作提议"],
  ] as const) {
    await page.getByRole("tab", { name: tabName }).click()
    await expect(page.getByText(marker).first()).toBeVisible()
    await assertCleanCopy(page, "zh-CN", englishAllow)
  }

  await Promise.all([
    page.waitForResponse(
      (res) =>
        res.url().includes("/api/v1/users/me/preferences") &&
        res.request().method() === "PATCH" &&
        res.ok(),
    ),
    page.getByTestId("language-switch-en").click(),
  ])
  await expect(page.locator("html")).toHaveAttribute("lang", "en")
  await expect(page).toHaveTitle("Goals & Collab - OrgPace")

  for (const [tabName, marker] of [
    ["Schedule", "Projected delivery:"],
    ["Workload", "Capability Bottleneck Summary"],
    ["Dependency", "Delay Impact Simulation"],
    ["Confirmations", "Proposed by Me"],
  ] as const) {
    await page.getByRole("tab", { name: tabName }).click()
    await expect(page.getByText(marker).first()).toBeVisible()
    await assertCleanCopy(page, "en", englishAllow)
  }

  await Promise.all([
    page.waitForResponse(
      (res) =>
        res.url().includes("/api/v1/users/me/preferences") &&
        res.request().method() === "PATCH" &&
        res.ok(),
    ),
    page.getByTestId("language-switch-zh-CN").click(),
  ])
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-CN")

  // 6. Legacy /capacity zero-regression check.
  await page.goto("/capacity")
  await expect(
    page.getByRole("heading", { name: "我的负荷", exact: true }),
  ).toBeVisible()
  await expect(page.getByRole("alert")).toHaveCount(0)
  await page.goto("/capacity?tab=outgoing")
  await expect(
    page.getByRole("heading", { name: "协作需求", exact: true }),
  ).toBeVisible()
  await expect(page.getByRole("button", { name: "新建需求" })).toBeVisible()
})
