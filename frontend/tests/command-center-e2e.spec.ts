import { expect, type Locator, test } from "@playwright/test"
import type { EmployeeAccount } from "../src/client"
import { expectChineseCopy, expectEnglishCopy, RAW_KEY_RE } from "./utils/copy"
import { setupProjectManagers } from "./utils/projects"

test.use({ storageState: { cookies: [], origins: [] } })

function dates() {
  const d = new Date()
  d.setUTCHours(0, 0, 0, 0)
  d.setUTCDate(d.getUTCDate() + ((8 - d.getUTCDay()) % 7 || 7))
  const f = (n: number) =>
    new Date(d.getTime() + n * 864e5).toISOString().slice(0, 10)
  return {
    mon: f(0),
    fri: f(4),
    mon2: f(7),
    tue2: f(8),
    fri2: f(11),
    endOver: f(12),
  }
}

test("command center scheme C end-to-end golden loop", async ({
  page,
  request,
}) => {
  test.setTimeout(120000)
  await page.setViewportSize({ width: 1440, height: 900 })
  const errs: string[] = []
  page.on("pageerror", (e) => errs.push(e.message))

  const setup = await setupProjectManagers(request)
  const adm = setup.adminToken
  const d = dates()
  const accts = setup.accounts as EmployeeAccount[]
  const empA = accts.find((a) => a.employee_code === "A")
  const empB = accts.find((a) => a.employee_code === "B")
  const empC = accts.find((a) => a.employee_code === "C")
  if (!empA?.account || !empB?.department || !empC?.department)
    throw new Error("Missing A/B/C accounts")

  const api = async <T>(
    m: string,
    p: string,
    tok: string,
    data?: unknown,
  ): Promise<T> => {
    const r = await request.fetch(`${setup.base}${p}`, {
      method: m,
      headers: { Authorization: `Bearer ${tok}` },
      data,
    })
    expect(r.ok(), `${m} ${p} -> ${r.status()} ${await r.text()}`).toBeTruthy()
    return (await r.json()) as T
  }
  const wk = (
    id: string,
    gid: string,
    title: string,
    ws: string,
    we: string,
  ) => ({
    op: "add_work",
    work: {
      work_id: id,
      goal_id: gid,
      title,
      deliverable: title,
      window_start: ws,
      window_end: we,
    },
  })
  const cmt = (
    eid: string,
    wid: string,
    pct: number,
    s: string,
    e: string,
  ) => ({
    op: "upsert_commitment",
    commitment: {
      commitment_id: crypto.randomUUID(),
      person_id: eid,
      work_id: wid,
      allocation_percent: pct,
      start_date: s,
      end_date: e,
    },
  })
  const btn = (n: string, exact = false) =>
    page.getByRole("button", { name: n, exact })
  const tid = (id: string) => page.getByTestId(id)
  const sug = (k: string) =>
    page.locator(`[data-suggestion-kind="${k}"]`).first()
  const st = (l: Locator, v: string) =>
    expect(l).toHaveAttribute("data-suggestion-status", v)

  await api("PUT", "/collab/settings", adm, {
    visibility_mode: "open",
    approval_mode: "direct_consent",
  })
  for (const deptId of [empB.department.id, empC.department.id]) {
    await api("POST", "/role-grants", adm, {
      user_id: empA.account.user_id,
      role: "dept_manager",
      department_id: deptId,
    })
  }
  await api("PUT", "/capacity/weeks", setup.managerToken, {
    start_week: d.mon,
    end_week: d.mon2,
    items: [
      { employee_id: empB.id, other_percent: 0 },
      { employee_id: empC.id, other_percent: 40 },
    ],
  })

  // Seed secondary project P_other with B committed so B qualifies for cross-project rebalance.
  const pOther = await api<{ id: string }>("POST", "/collab/goals", adm, {
    title: "基座运维池",
    description: "存量项目",
    target_start: d.mon,
    target_end: d.fri2,
    priority: 10,
  })
  const wOtherId = crypto.randomUUID()
  const pOtherPatch = await api<{ id: string }>(
    "POST",
    "/collab/patches",
    adm,
    {
      goal_id: pOther.id,
      kind: "propose",
      note: "基座任务",
      ops: [
        wk(wOtherId, pOther.id, "常规巡检", d.mon, d.fri2),
        cmt(empB.id, wOtherId, 10, d.mon, d.fri2),
      ],
    },
  )
  await api(
    "POST",
    `/collab/patches/${pOtherPatch.id}/decide`,
    setup.targetManagerToken,
    { decision: "approved" },
  )

  // 1. /plan: Create North Star -> Objective -> KR -> Derive Project -> /collab/project/:id
  await setup.open(page, "admin", "/plan")
  await expect(tid("command-center-topbar")).toBeVisible()
  await btn("新建北极星").click()
  const goalDlg = tid("plan-goal-dialog")
  await goalDlg.getByLabel("目标标题").fill("全公司协同提效北极星")
  await goalDlg.getByRole("button", { name: "保存" }).click()
  await expect(goalDlg).toHaveCount(0)

  await btn("新建季度目标").first().click()
  await goalDlg.getByLabel("目标标题").fill("方案C指挥台上线")
  await goalDlg.getByLabel("目标说明").fill("规划协同闭环")
  await goalDlg.getByRole("button", { name: "保存" }).click()
  await expect(goalDlg).toHaveCount(0)
  await expect(page).toHaveURL(/\/plan\/goal\//)
  const planGoalId = page.url().split("/plan/goal/")[1]!.split("?")[0]!

  await page.getByLabel("新增 KR").fill("关键路径与自动唤醒全通")
  await btn("新增 KR").click()
  await expect(tid("plan-kr-card")).toContainText("关键路径与自动唤醒全通")

  await tid("plan-derive-project-btn").click()
  const deriveDlg = tid("derive-project-modal")
  await deriveDlg.getByLabel("项目名称").fill("核心指挥台集成")
  await deriveDlg.getByLabel("开始日期").fill(d.mon)
  await deriveDlg.getByLabel("结束日期").fill(d.fri2)
  await deriveDlg.getByLabel("初始工作项（选填）").fill("上游底座联调")
  await deriveDlg.getByRole("button", { name: "生成泳道并绑定" }).click()
  await expect(deriveDlg).toHaveCount(0)
  await page.locator('[data-testid^="plan-project-chip-"]').first().click()
  await expect(page).toHaveURL(/\/collab\/project\//)
  const projId = page.url().split("/collab/project/")[1]!.split("?")[0]!

  // Seed downstream work (overdue + finish_to_start) & week-2 rebalance work on derived project.
  const projDetail = await api<{ works: { id: string }[] }>(
    "GET",
    `/collab/goals/${projId}`,
    adm,
  )
  const wInitId = projDetail.works[0]!.id
  const wUpId = crypto.randomUUID()
  const wDownId = crypto.randomUUID()
  const wRebId = crypto.randomUUID()
  await api("POST", "/collab/patches", adm, {
    goal_id: projId,
    kind: "propose",
    note: "关键路径与分流工作",
    ops: [
      { op: "remove_work", work_id: wInitId },
      wk(wUpId, projId, "上游底座联调", d.mon, d.fri),
      wk(wDownId, projId, "下游压测验收", d.mon2, d.endOver),
      wk(wRebId, projId, "次周文档整理", d.mon2, d.tue2),
      {
        op: "add_relation",
        relation: {
          relation_id: crypto.randomUUID(),
          relation_type: "work_dependency",
          source_id: wUpId,
          target_id: wDownId,
          kind: "finish_to_start",
        },
      },
      cmt(empC.id, wUpId, 30, d.mon, d.fri),
      cmt(empC.id, wRebId, 30, d.mon2, d.tue2),
    ],
  })
  await setup.open(page, "C", `/collab/project/${projId}?tab=approvals`)
  await btn("同意").click()
  await expect(page.getByText("已更新确认结果")).toBeVisible()

  // 2. DailyGantt (critical path + red diamond) and 4 route switches + browser history.
  await setup.open(page, "admin", `/collab/project/${projId}`)
  await expect(tid("command-center-context-chip")).toContainText(
    "聚焦：项目「核心指挥台集成」",
  )
  await expect(tid(`collab-project-item-${projId}`)).toHaveAttribute(
    "aria-current",
    "true",
  )
  const gantt = tid("daily-gantt")
  await expect(
    gantt.locator(`[data-testid="gantt-critline-work:${wDownId}"]`),
  ).toBeVisible()
  await expect(
    gantt.locator(`[data-testid="gantt-blocker-work:${wDownId}"]`),
  ).toBeVisible()

  await gantt.getByRole("button", { name: "← 回规划看目标" }).click()
  await expect(page).toHaveURL(new RegExp(`/plan/goal/${planGoalId}`))
  await btn("协同", true).click()
  await expect(page).toHaveURL(new RegExp(`/collab\\?goal=${planGoalId}`))
  await expect(tid("command-center-context-chip")).toContainText(
    "筛选：目标「方案C指挥台上线」",
  )
  await btn("清除筛选返回全景").click()
  await expect(tid("command-center-context-chip")).toHaveCount(0)
  await btn("规划", true).click()
  await expect(page).toHaveURL(/\/plan/)
  await tid("plan-go-collab-btn").click()
  await expect(page).toHaveURL(new RegExp(`/collab\\?goal=${planGoalId}`))
  await tid(`collab-project-item-${projId}`).click()
  await expect(page).toHaveURL(new RegExp(`/collab/project/${projId}`))
  await page.goBack()
  await expect(page).toHaveURL(new RegExp(`/collab\\?goal=${planGoalId}`))
  await page.goForward()
  await expect(page).toHaveURL(new RegExp(`/collab/project/${projId}`))

  // 3. Agent suggestions: Ignore -> reload persists -> Restore -> Adopt staffing (mode=suggest).
  const critCard = sug("critical_path_blocker")
  await expect(critCard).toContainText("需人工采纳")
  await critCard.getByRole("button", { name: "忽略" }).click()
  await st(critCard, "ignored")
  await page.reload()
  await st(critCard, "ignored")
  await critCard.getByRole("button", { name: "恢复" }).click()
  await st(critCard, "pending")
  await critCard.getByRole("button", { name: "采纳" }).click()
  await st(critCard, "adopted")
  await expect(page.getByText(empB.display_name).first()).toBeVisible()

  // Trigger week-2 overload (85% > 70% regular cap) after adopting critCard so allow_elastic=False accepts it.
  await api("PUT", "/capacity/weeks", setup.managerToken, {
    start_week: d.mon2,
    end_week: d.mon2,
    items: [{ employee_id: empC.id, other_percent: 55 }],
  })
  await page.reload()

  // 4. Per-project auto-execute: wake_downstream auto-executes; non-whitelist load_rebalance stays pending.
  const toggle = tid(`auto-execute-toggle-${projId}`)
  await toggle.click()
  await expect(toggle).toHaveAttribute("aria-checked", "true")
  const rebCard = sug("load_rebalance")
  await st(rebCard, "pending")

  await api("POST", `/collab/works/${wUpId}/complete`, adm)
  await page.reload()
  const wakeCard = sug("wake_downstream")
  await st(wakeCard, "auto_executed")
  await expect(wakeCard).toContainText("已自动执行 · 已强制通知 + 审计")
  await st(rebCard, "pending")

  // 5. Audit drawer (8 fields), ZH/EN bilingual checks, archive decision -> /plan/goal/:id, /inbox.
  await tid("dispatch-audit-open-btn").click()
  const drawer = tid("dispatch-audit-drawer")
  const autoAudit = drawer.locator('[data-audit-mode="auto"]').first()
  await expect(autoAudit).toBeVisible()
  await expect(
    drawer.locator('[data-audit-mode="suggest"]').first(),
  ).toBeVisible()
  await expect(autoAudit.locator('[data-audit-field="actor"]')).toContainText(
    "agent-auto",
  )
  for (const f of "action,trigger,actor,affected_projects,affected_people,before_after,timestamp,mode".split(
    ",",
  )) {
    await expect(autoAudit.locator(`[data-audit-field="${f}"]`)).not.toBeEmpty()
  }

  const zhAllow = [
    ...["agent", "auto", "suggest", "finish", "start"],
    empB.display_name,
    empC.display_name,
  ]
  const enAllow =
    "全公司协同提效北极星,方案C指挥台上线,核心指挥台集成,基座运维池,上游底座联调,下游压测验收,次周文档整理,常规巡检,合成研发经理,合成测试员工,测试,研发,管理员".split(
      ",",
    )
  await expectChineseCopy(tid("project-load-list-panel"), zhAllow, enAllow)
  await expectChineseCopy(tid("agent-suggestions-panel"), zhAllow, [
    ...enAllow,
    ..."唤醒下游工作项,分流至,增派协助成员,关键路径,峰值负荷,预计,前置,消除等待".split(
      ",",
    ),
  ])
  await expect(drawer).not.toContainText(RAW_KEY_RE)
  await page.keyboard.press("Escape")

  await tid("language-switch-en").click()
  await expect(page.locator("html")).toHaveAttribute("lang", "en")
  await tid("dispatch-audit-open-btn").click()
  await expectEnglishCopy(drawer, {
    allow: [
      ...enAllow,
      ..."工作项,已推进为进行中,跨项目人员调度方案,已提交".split(","),
    ],
  })
  await expect(drawer).not.toContainText(RAW_KEY_RE)
  await page.keyboard.press("Escape")
  await expectEnglishCopy(tid("project-load-list-panel"), { allow: enAllow })
  await tid("language-switch-zh-CN").click()
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-CN")

  await tid("collab-archive-decision-btn").click()
  const archDlg = tid("archive-decision-modal")
  await archDlg.getByLabel("文档标题").fill("指挥台调度决策记录")
  await archDlg.getByLabel("正文内容").fill("采纳跨项目增援并开启下游自动唤醒")
  await archDlg.getByRole("button", { name: "保存文档" }).click()
  await expect(archDlg).toHaveCount(0)

  await gantt.getByRole("button", { name: "← 回规划看目标" }).click()
  await expect(page).toHaveURL(new RegExp(`/plan/goal/${planGoalId}`))
  await expect(tid("plan-docs-card")).toContainText("指挥台调度决策记录")

  await page.goto("/inbox")
  await expect(
    page.getByText("[自动执行] 调度建议已生效").first(),
  ).toBeVisible()
  await expect(page.getByText("调度建议已采纳").first()).toBeVisible()
  await expect(page.locator("body")).not.toContainText(RAW_KEY_RE)
  expect(errs).toEqual([])
})
