import { createServer } from "node:http"
import { networkInterfaces } from "node:os"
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
  baseURL,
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
  for (const account of [empA, empB1, empB2, mgrB]) {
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
  const proposeFor = (gid: string, note: string, ops: object[]) =>
    post(
      `${base}/collab/patches`,
      { goal_id: gid, kind: "propose", note, ops },
      tokens.get("A1"),
    )
  const submitUiInvite = async (opts: {
    work: string
    person: string
    role: string
    start: string
    end: string
    allocation: string
    elastic?: boolean
    note: string
  }) => {
    await page.getByRole("button", { name: "邀请协作成员" }).click()
    const drawer = page.getByRole("dialog", { name: "邀请协作成员" })
    await drawer.getByLabel("选择工作项").selectOption({ label: opts.work })
    await expect(drawer.getByLabel("协作成员")).toBeEnabled()
    await drawer.getByLabel("协作成员").selectOption({ label: opts.person })
    await drawer.getByLabel("协作角色").selectOption({ label: opts.role })
    await drawer.getByLabel("开始日期").fill(opts.start)
    await drawer.getByLabel("结束日期").fill(opts.end)
    await drawer.getByLabel("投入比例（%）").fill(opts.allocation)
    if (opts.elastic) {
      await drawer.getByLabel("使用 30% 弹性配额").check()
    }
    await drawer.getByLabel("补充说明").fill(opts.note)
    await drawer.getByRole("button", { name: "发送协作邀请" }).click()
    await expect(drawer).toHaveCount(0)
  }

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
  // Workload global view is directly accessible before any goal exists.
  await page.getByRole("tab", { name: "负荷" }).click()
  await expect(page.getByText("能力维度产能瓶颈")).toBeVisible()
  await expect(
    page.getByText("统计口径：企业全局（跨全部协作目标）").first(),
  ).toBeVisible()
  await expect(page.getByRole("button", { name: "企业全局" })).toHaveAttribute(
    "aria-pressed",
    "true",
  )
  await expect(page.getByRole("button", { name: "当前目标" })).toBeDisabled()
  await page.getByRole("tab", { name: "排期" }).click()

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
  await proposeFor(goalId, "补充联调工作与依赖", [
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
        allocation_percent: 80,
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

  // Second Goal competing for the same "delivery" capability across w2Start..w2End (CB6).
  await page.getByRole("button", { name: "新建目标" }).click()
  const goal2Drawer = page.getByRole("dialog", { name: "新建目标" })
  await goal2Drawer.getByLabel("目标名称").fill("全球合规冲刺")
  await goal2Drawer.getByLabel("目标说明").fill("跨目标产能竞争验证")
  await goal2Drawer.getByLabel("开始日期").fill(w2Start)
  await goal2Drawer.getByLabel("结束日期").fill(w2End)
  await goal2Drawer.getByRole("button", { name: "创建目标" }).click()
  await expect(goal2Drawer).toHaveCount(0)
  const goal2Id = new URL(page.url()).searchParams.get("goal")!
  expect(goal2Id && goal2Id !== goalId).toBeTruthy()
  await proposeFor(goal2Id, "新增合规基线梳理工作", [
    {
      op: "add_work",
      work: {
        work_id: crypto.randomUUID(),
        goal_id: goal2Id,
        title: "合规基线梳理",
        deliverable: "合规清单",
        window_start: w2Start,
        window_end: w2End,
        work_kind: "execution",
        headcount: 1,
        allocation_percent: 80,
        required_capabilities: [
          { key: "delivery", minimum_level: "routine", required: true },
        ],
      },
    },
  ])

  // Manager B submits regular UI collaboration invitations (+ rejection candidate).
  await signIn(tokens.get("MB")!)
  await page.goto(`/collab?goal=${goalId}`)
  await submitUiInvite({
    work: "接口方案设计",
    person: "研发乙",
    role: "联合共创",
    start: w1Start,
    end: w1End,
    allocation: "30",
    note: "邀请研发乙协同方案设计",
  })
  await submitUiInvite({
    work: "联调集成测试",
    person: "研发乙",
    role: "独立负责",
    start: w2Start,
    end: w2End,
    allocation: "30",
    note: "邀请研发乙负责联调测试",
  })
  await submitUiInvite({
    work: "接口方案设计",
    person: "研发丙",
    role: "指导 Review",
    start: w1Start,
    end: w1End,
    allocation: "10",
    note: "备选评审邀请",
  })

  // Verify 3 tabs render and read-only RT delay simulation does not mutate backend schedule.
  await signIn(tokens.get("A1")!)
  await page.goto(`/collab?goal=${goalId}`)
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

  // 3. Approval fact verification (CB4), elastic quota (CB7), & private-reason rejection flow.
  const b1Summary1 = `邀请 研发乙 参与「接口方案设计」（联合共创 · 投入 30% · ${w1Start} 至 ${w1End}）`
  const b1Summary2 = `邀请 研发乙 参与「联调集成测试」（独立负责 · 投入 30% · ${w2Start} 至 ${w2End}）`
  const b2RejectSummary = `邀请 研发丙 参与「接口方案设计」（指导 Review · 投入 10% · ${w1Start} 至 ${w1End}）`
  const b2ElasticSummary = `邀请 研发丙 参与「接口方案设计」（独立负责 · 投入 80% · ${w1Start} 至 ${w1End}）`

  await signIn(tokens.get("B1")!)
  await page.goto(`/collab?goal=${goalId}&tab=approvals`)
  for (const summaryText of [b1Summary1, b1Summary2]) {
    const card = page.locator("[data-patch-id]", { hasText: summaryText })
    await expect(card).toBeVisible()
    await card.getByRole("button", { name: "同意" }).click()
    await expect(card).toContainText("本人确认（研发乙）：已同意")
  }

  await signIn(tokens.get("B2")!)
  await page.goto(`/collab?goal=${goalId}&tab=approvals`)
  const rejectCard = page.locator("[data-patch-id]", {
    hasText: b2RejectSummary,
  })
  await expect(rejectCard).toBeVisible()
  await rejectCard.getByRole("button", { name: "拒绝" }).click()
  await expect(
    rejectCard.getByText("拒绝理由仅本人可见，不会写入画像或用于考核"),
  ).toBeVisible()
  const privateReason = "下周已有专项保障安排"
  await rejectCard.locator("textarea").fill(privateReason)
  await rejectCard.getByRole("button", { name: "确认拒绝" }).click()
  await expect(rejectCard).toContainText(`我的拒绝理由：${privateReason}`)

  // Goal owner (A1) in department_scoped mode sees redacted cross-department proposals, "未达成" without private reason, and approves regular invites.
  await signIn(tokens.get("A1")!)
  await page.goto(`/collab?goal=${goalId}&tab=approvals`)
  const a1RejectCard = page
    .locator("[data-patch-id]", { hasText: "未达成" })
    .filter({ hasText: "接口方案设计" })
  await expect(a1RejectCard).toContainText("未生效")
  await expect(page.locator("body")).not.toContainText(privateReason)
  const pendingCards = page
    .locator("section", { hasText: "待我确认的协作提议" })
    .locator("[data-patch-id]")
  await expect(pendingCards).toHaveCount(2)
  for (let i = 0; i < 2; i++) {
    await pendingCards.first().getByRole("button", { name: "同意" }).click()
    await expect(pendingCards).toHaveCount(1 - i)
  }
  await expect(page.getByText("暂无待你确认的协作提议。")).toBeVisible()

  // Add person_collaboration relation (empA -> empB1) before elastic 80% commitment so non-elastic validation stays within regular cap.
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

  // CB7: Manager B submits 80% elastic invitation via UI, B2 and A1 approve with elastic pass-through.
  await signIn(tokens.get("MB")!)
  await page.goto(`/collab?goal=${goalId}`)
  await submitUiInvite({
    work: "接口方案设计",
    person: "研发丙",
    role: "独立负责",
    start: w1Start,
    end: w1End,
    allocation: "80",
    elastic: true,
    note: "弹性配额攻坚邀请",
  })

  await signIn(tokens.get("B2")!)
  await page.goto(`/collab?goal=${goalId}&tab=approvals`)
  const elasticCard = page.locator("[data-patch-id]", {
    hasText: b2ElasticSummary,
  })
  await expect(elasticCard).toBeVisible()
  await expect(elasticCard).toContainText("使用 30% 弹性配额")
  await expect(elasticCard).toContainText("本方案将动用 30% 弹性配额")
  await elasticCard.getByRole("button", { name: "同意" }).click()
  await expect(elasticCard).toContainText("本人确认（研发丙）：已同意")

  await signIn(tokens.get("A1")!)
  await page.goto(`/collab?goal=${goalId}&tab=approvals`)
  await expect(pendingCards).toHaveCount(1)
  await expect(
    pendingCards.filter({ hasText: "使用 30% 弹性配额" }),
  ).toHaveCount(1)
  await pendingCards.first().getByRole("button", { name: "同意" }).click()
  await expect(page.getByText("暂无待你确认的协作提议。")).toBeVisible()
  await expect(
    page
      .locator("section", { hasText: "本目标其他协作记录" })
      .locator("[data-patch-id]", { hasText: "已生效" }),
  ).toHaveCount(4)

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
  // C3: Switching to enterprise-wide global view in department_scoped mode still leaks zero cross-department names/IDs.
  await page.getByRole("button", { name: "企业全局" }).click()
  await expect(page.getByRole("button", { name: "企业全局" })).toHaveAttribute(
    "aria-pressed",
    "true",
  )
  await expect(page.getByText("交付能力：已按范围隐藏")).toBeVisible()
  await assertNoDeptBLeak()

  await page.getByRole("tab", { name: "依赖与影响" }).click()
  await expect(
    page.getByText("接口方案设计 → 联调集成测试").first(),
  ).toBeVisible()
  await expect(page.getByText("产品甲 → 跨部门成员（已脱敏）")).toBeVisible()
  await expect(page.getByText("跨部门负荷已脱敏")).toBeVisible()
  await assertNoDeptBLeak()

  // Switch org visibility_mode to "open" and verify cross-department details & CB6 global bottleneck become visible.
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
  await expect(page.getByText("当前目标投入：")).toBeVisible()
  await expect(
    page.getByText("统计口径：企业全局（跨全部协作目标）").first(),
  ).toBeVisible()
  await expect(
    page.getByText(
      "需求 320 百分点·周 · 可用 280 百分点·周 · 缺口 40 百分点·周",
    ),
  ).toBeVisible()
  await expect(page.getByText("存在缺口").first()).toBeVisible()
  await page.getByRole("button", { name: "企业全局" }).click()
  await expect(page.getByText("全局协作投入：")).toBeVisible()
  await expect(page.getByText("研发乙").first()).toBeVisible()
  await expect(page.getByText("研发丙").first()).toBeVisible()
  await expect(page.getByText("已按范围隐藏")).toHaveCount(0)
  await page.getByRole("button", { name: "当前目标" }).click()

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
    "全球合规冲刺",
    "合规基线梳理",
    "手工创建",
    "补充联调工作与依赖",
    "邀请研发乙协同方案设计",
    "邀请研发乙负责联调测试",
    "弹性配额攻坚邀请",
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

  // 6. Reporting manager marks commitment completed and immediately submits completion feedback (CB8).
  await signIn(tokens.get("MB")!)
  await page.goto(`/collab?goal=${goalId}&tab=approvals`)
  const cmtCard = page.locator("[data-commitment-id]", {
    hasText: "研发乙 · 联调集成测试",
  })
  await expect(cmtCard).toBeVisible()
  await cmtCard.getByRole("button", { name: "标记完工" }).click()
  await expect(cmtCard.getByRole("button", { name: "标记完工" })).toHaveCount(0)
  const fbBtn = cmtCard.getByRole("button", { name: "填写完工反馈" })
  await expect(fbBtn).toBeVisible()
  await fbBtn.click()
  await cmtCard
    .locator("textarea")
    .fill("交付联调按期高质量完成，跨部门协作沟通顺畅，产研对齐及时。")
  await expect(cmtCard.getByLabel("交付能力")).toBeChecked()
  await cmtCard.getByRole("button", { name: "提交反馈" }).click()
  await expect(cmtCard).toContainText("已提交完工反馈")

  // 6b. R2-B1: Bot draft deep-link in department_scoped mode previews & submits cleanly with zero leak.
  const reqText = async (
    m: "get" | "put" | "post",
    u: string,
    tok: string,
    data?: unknown,
  ) => {
    const r = await request[m](u, {
      headers: { Authorization: `Bearer ${tok}` },
      data,
    })
    expect(r.ok(), u).toBeTruthy()
    return r.text()
  }
  const [mbTok, a1Tok] = [tokens.get("MB")!, tokens.get("A1")!]
  for (const bTok of [tokens.get("B1")!, tokens.get("B2")!]) {
    const s0 = await post(
      `${base}/me/requests`,
      {
        items: [
          {
            op: "modify",
            capability_key: "delivery",
            statement: "自述",
            owner_statement: "独立自述证据",
            level: "routine",
          },
        ],
      },
      bTok,
    )
    const pv0 = JSON.parse(
      await reqText("get", `${base}/me/requests/${s0.id}/preview`, bTok),
    )
    const sb0 = await post(
      `${base}/me/requests/${s0.id}/submit`,
      {
        revision: s0.revision,
        base_revision: s0.base_revision,
        policy_version: pv0.policy_version,
      },
      bTok,
    )
    const rv0 = JSON.parse(
      await reqText("get", `${base}/reviews/${sb0.id}`, mbTok),
    )
    await post(
      `${base}/reviews/${sb0.id}/decisions`,
      {
        revision: rv0.revision,
        decisions: [{ item_id: rv0.items[0].after.id, decision: "approved" }],
        comment: "独立复核",
      },
      mbTok,
    )
  }
  await reqText("put", `${base}/collab/settings`, admin.access_token, {
    visibility_mode: "department_scoped",
    approval_mode: "direct_consent",
  })
  const g2WorkId = JSON.parse(
    await reqText("get", `${base}/collab/goals/${goal2Id}`, a1Tok),
  ).works[0].id as string
  const noLeak = (s: string) => {
    for (const k of [
      empB1.id,
      empB2.id,
      "研发乙",
      "研发丙",
      "collab_draft_payloads",
    ])
      expect(s).not.toContain(k)
  }
  let lastTool = ""
  const llm = createServer(async (req, res) => {
    let raw = ""
    for await (const c of req) raw += c
    const last = JSON.parse(raw).messages.at(-1)
    const done = last.role === "tool"
    if (done) lastTool = String(last.content)
    const ops = [empB1.id, empB2.id].map((pid) => ({
      op: "upsert_commitment",
      commitment: {
        commitment_id: crypto.randomUUID(),
        person_id: pid,
        work_id: g2WorkId,
        allocation_percent: 20,
        start_date: addDays(mon0, 7),
        end_date: w2End,
        role_in_work: "execution",
      },
    }))
    const args = JSON.stringify({
      function: "submit_patch_for_confirmation",
      arguments: {
        goal_id: goal2Id,
        note: "跨部门草稿",
        allow_elastic: true,
        ops,
      },
    })
    const delta = done
      ? { role: "assistant", content: "ok" }
      : {
          role: "assistant",
          tool_calls: [
            {
              index: 0,
              id: "c1",
              type: "function",
              function: { name: "coordination", arguments: args },
            },
          ],
        }
    res.writeHead(200, { "Content-Type": "text/event-stream" })
    res.end(
      `data: ${JSON.stringify({ id: "cd", object: "chat.completion.chunk", choices: [{ index: 0, delta, finish_reason: done ? "stop" : "tool_calls" }] })}\n\ndata: [DONE]\n\n`,
    )
  })
  await new Promise<void>((r) => llm.listen(0, "0.0.0.0", r))
  try {
    const addr = llm.address()
    if (!addr || typeof addr === "string") throw new Error("Missing LLM addr")
    const host =
      process.env.MODEL_TEST_HOST ??
      (baseURL?.includes("backend:")
        ? Object.values(networkInterfaces())
            .flat()
            .find((n) => n?.family === "IPv4" && !n.internal)?.address
        : "localhost")
    await reqText("put", `${base}/model-setting`, admin.access_token, {
      enabled: true,
      kind: "openai_compatible",
      provider: "openai-compatible",
      model: "synthetic",
      base_url: `http://${host}:${addr.port}/v1`,
      api_key: "synthetic-key",
    })
    const botUrl = (p: string) =>
      `/api/v1/bot/sessions${p}?org_id=${admin.org_id}`
    const bs = await post(botUrl(""), {}, a1Tok)
    const tUrl = botUrl(`/${bs.session_id}/turns`)
    const trText = await reqText("post", tUrl, a1Tok, { text: "草稿" })
    noLeak(trText)
    const mt = await reqText("get", botUrl(`/${bs.session_id}/messages`), a1Tok)
    noLeak(mt)
    const cidM = mt.match(/draft=([0-9a-f-]{36})/i)
    expect(cidM, `tr=${trText}\ntool=${lastTool}\nmt=${mt}`).not.toBeNull()
    const cid = cidM![1]
    noLeak(await reqText("get", `${base}/collab/draft-cards/${cid}`, a1Tok))
    await signIn(a1Tok)
    const waitPost = (part: string, act: () => Promise<unknown>) =>
      Promise.all([
        page.waitForResponse(
          (r) => r.url().includes(part) && r.request().method() === "POST",
        ),
        act(),
      ])
    const [pvR] = await waitPost(`/collab/draft-cards/${cid}/preview`, () =>
      page.goto(`/collab?goal=${goal2Id}&draft=${cid}`),
    )
    expect(pvR.status()).toBe(200)
    noLeak(await pvR.text())
    const box = page.locator(`[data-draft-card-id="${cid}"]`)
    await expect(box).toContainText("跨部门成员已脱敏")
    await expect(box).toContainText("沙盒校验通过")
    await assertNoDeptBLeak()
    const btn = box.getByRole("button", { name: "提交协作提议" })
    await expect(btn).toBeEnabled()
    const [subR] = await waitPost(`/collab/draft-cards/${cid}/submit`, () =>
      btn.click(),
    )
    const sj = await subR.json()
    expect([subR.status(), sj.status]).toEqual([201, "pending"])
    await expect(page).toHaveURL(new RegExp(`tab=approvals.*patch=${sj.id}`))
    await expect(page.locator(`[data-patch-id="${sj.id}"]`)).toContainText(
      "等待确认",
    )
    await assertNoDeptBLeak()
  } finally {
    await new Promise<void>((r) => llm.close(() => r()))
  }

  // 7. Legacy /capacity zero-regression check.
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
