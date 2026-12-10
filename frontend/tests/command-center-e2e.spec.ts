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
  const [empA, empB, empC] = ["A", "B", "C"].map((code) =>
    accts.find((a) => a.employee_code === code),
  )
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
  for (const dId of [empB.department.id, empC.department.id])
    await api("POST", "/role-grants", adm, {
      user_id: empA.account.user_id,
      role: "dept_manager",
      department_id: dId,
    })
  await api("PUT", "/capacity/weeks", setup.managerToken, {
    start_week: d.mon,
    end_week: d.mon2,
    items: [
      { employee_id: empB.id, other_percent: 0 },
      { employee_id: empC.id, other_percent: 40 },
    ],
  })
  const pOther = await api<{ id: string }>(
    "POST",
    "/collab/goals",
    setup.managerToken,
    {
      title: "基座运维池",
      description: "存量项目",
      target_start: d.mon,
      target_end: d.fri2,
      priority: 10,
    },
  )
  const wOtherId = crypto.randomUUID()
  const wOtherChildId = crypto.randomUUID()
  const pOtherPatch = await api<{ id: string }>(
    "POST",
    "/collab/patches",
    setup.managerToken,
    {
      goal_id: pOther.id,
      kind: "propose",
      note: "基座任务",
      ops: [
        wk(wOtherId, pOther.id, "常规巡检", d.mon, d.fri),
        {
          op: "add_work",
          work: {
            work_id: wOtherChildId,
            goal_id: pOther.id,
            parent_work_id: wOtherId,
            title: "巡检复核",
            deliverable: "巡检复核",
            window_start: d.mon2,
            window_end: d.fri2,
          },
        },
        {
          op: "add_relation",
          relation: {
            relation_id: crypto.randomUUID(),
            relation_type: "work_dependency",
            source_id: wOtherId,
            target_id: wOtherChildId,
            kind: "finish_to_start",
          },
        },
        cmt(empB.id, wOtherChildId, 10, d.mon2, d.fri2),
      ],
    },
  )
  await api(
    "POST",
    `/collab/patches/${pOtherPatch.id}/decide`,
    setup.targetManagerToken,
    { decision: "approved" },
  )
  await api("POST", `/collab/works/${wOtherId}/complete`, setup.managerToken)

  const fillDlg = async (
    dlg: Locator,
    submit: string,
    fields: [string, string][],
  ) => {
    for (const [k, v] of fields) await dlg.getByLabel(k).fill(v)
    await dlg.getByRole("button", { name: submit }).click()
    await expect(dlg).toHaveCount(0)
  }
  await setup.open(page, "admin", "/plan")
  await expect(tid("command-center-topbar")).toBeVisible()
  const goalDlg = tid("plan-goal-dialog")
  await btn("新建北极星").click()
  await fillDlg(goalDlg, "保存", [["目标标题", "全公司协同提效北极星"]])
  await btn("新建季度目标").first().click()
  await fillDlg(goalDlg, "保存", [
    ["目标标题", "方案C指挥台上线"],
    ["目标说明", "规划协同闭环"],
  ])
  await expect(page).toHaveURL(/\/plan\/goal\//)
  const planGoalId = page.url().split("/plan/goal/")[1]!.split("?")[0]!

  await page.getByLabel("新增 KR").fill("关键路径与自动唤醒全通")
  await btn("新增 KR").click()
  await expect(tid("plan-kr-card")).toContainText("关键路径与自动唤醒全通")

  await tid("plan-derive-project-btn").click()
  await fillDlg(tid("derive-project-modal"), "生成泳道并绑定", [
    ["项目名称", "核心指挥台集成"],
    ["开始日期", d.mon],
    ["结束日期", d.fri2],
    ["初始工作项（选填）", "上游底座联调"],
  ])
  await page.locator('[data-testid^="plan-project-chip-"]').first().click()
  await expect(page).toHaveURL(/\/collab\/project\//)
  const projId = page.url().split("/collab/project/")[1]!.split("?")[0]!
  const proj2 = await api<{ project: { id: string } }>(
    "POST",
    `/collab/plan-goals/${planGoalId}/derive-project`,
    adm,
    {
      title: "协同压测分流",
      target_start: d.mon,
      target_end: d.fri2,
      initial_work_title: "分流联调",
    },
  )

  const projDetail = await api<{ works: { id: string }[] }>(
    "GET",
    `/collab/goals/${projId}`,
    adm,
  )
  const [wUpId, wDownId, wRebId] = [
    crypto.randomUUID(),
    crypto.randomUUID(),
    crypto.randomUUID(),
  ]
  await api("POST", "/collab/patches", adm, {
    goal_id: projId,
    kind: "propose",
    note: "关键路径与分流工作",
    ops: [
      { op: "remove_work", work_id: projDetail.works[0]!.id },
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
  for (const t of ["critline", "blocker"])
    await expect(
      gantt.locator(`[data-testid="gantt-${t}-work:${wDownId}"]`),
    ).toBeVisible()

  await gantt.getByRole("button", { name: "← 回规划看目标" }).click()
  await expect(page).toHaveURL(new RegExp(`/plan/goal/${planGoalId}`))
  await btn("协同", true).click()
  await expect(page).toHaveURL(new RegExp(`/collab\\?goal=${planGoalId}`))
  await expect(tid("command-center-context-chip")).toContainText(
    "筛选：目标「方案C指挥台上线」",
  )
  const backBtn = (id: string) =>
    tid(`gantt-lane-${id}`).getByRole("button", { name: "← 回规划看目标" })
  await btn("清除筛选返回全景").click()
  await expect(tid("command-center-context-chip")).toHaveCount(0)
  for (const id of [pOther.id, projId, proj2.project.id])
    await expect(tid(`gantt-lane-${id}`)).toBeVisible()
  await expect(tid(`gantt-row-work:${wOtherChildId}`)).toHaveAttribute(
    "data-gantt-level",
    "2",
  )
  await expect(
    gantt.locator(`[data-testid="gantt-blocker-work:${wOtherChildId}"]`),
  ).toHaveCount(0)
  await backBtn(pOther.id).click()
  await expect(page).toHaveURL((u) => u.pathname === "/plan")
  await tid(`plan-goal-node-${planGoalId}`).click()
  await tid("plan-go-collab-btn").click()
  await expect(page).toHaveURL(new RegExp(`/collab\\?goal=${planGoalId}`))
  await expect(tid(`gantt-lane-${projId}`)).toBeVisible()
  await expect(tid(`gantt-lane-${proj2.project.id}`)).toBeVisible()
  await expect(tid(`gantt-lane-${pOther.id}`)).toHaveCount(0)
  await backBtn(proj2.project.id).click()
  await expect(page).toHaveURL(new RegExp(`/plan/goal/${planGoalId}`))
  await tid("plan-go-collab-btn").click()
  await tid(`collab-project-item-${pOther.id}`).click()
  await expect(tid("collab-archive-decision-btn")).toBeDisabled()
  await expect(tid(`gantt-row-work:${wOtherChildId}`)).toHaveAttribute(
    "data-gantt-level",
    "2",
  )
  await expect(
    gantt.locator(`[data-testid="gantt-blocker-work:${wOtherChildId}"]`),
  ).toHaveCount(0)
  await tid(`collab-project-item-${projId}`).click()
  await expect(page).toHaveURL(new RegExp(`/collab/project/${projId}`))
  await expect(tid("collab-archive-decision-btn")).toBeEnabled()
  await page.goBack()
  await expect(page).toHaveURL(
    new RegExp(`/collab\\?goal=${planGoalId}|/collab/project/${pOther.id}`),
  )
  await page.goForward()
  await expect(page).toHaveURL(new RegExp(`/collab/project/${projId}`))

  // 3. Agent suggestions: Ignore -> reload persists same ID & count -> Restore -> Adopt staffing -> B consent & real writeback.
  const critCard = sug("critical_path_blocker")
  const critTestId = await critCard.getAttribute("data-testid")
  await expect(critCard).toContainText("需人工采纳")
  await critCard.getByRole("button", { name: "忽略" }).click()
  await st(critCard, "ignored")
  await page.reload()
  await expect(tid(critTestId!)).toHaveAttribute(
    "data-suggestion-status",
    "ignored",
  )
  await expect(
    page.locator('[data-suggestion-kind="critical_path_blocker"]'),
  ).toHaveCount(1)
  await critCard.getByRole("button", { name: "恢复" }).click()
  await st(critCard, "pending")
  await critCard.getByRole("button", { name: "采纳" }).click()
  await st(critCard, "adopted")
  await setup.open(page, "B", `/collab/project/${projId}?tab=approvals`)
  await btn("同意").click()
  await expect(page.getByText("已更新确认结果")).toBeVisible()
  type GoalSnap = {
    commitments: {
      work_id: string
      employee_id: string
      allocation_percent: number
      status: string
    }[]
    works: { id: string; status: string }[]
  }
  const snap = () => api<GoalSnap>("GET", `/collab/goals/${projId}`, adm)
  const afterAdopt = await snap()
  expect(
    afterAdopt.commitments.some(
      (c) =>
        c.work_id === wDownId &&
        c.employee_id === empB.id &&
        c.allocation_percent === 30 &&
        c.status === "active",
    ),
  ).toBe(true)

  await api("PUT", "/capacity/weeks", setup.managerToken, {
    start_week: d.mon2,
    end_week: d.mon2,
    items: [{ employee_id: empC.id, other_percent: 55 }],
  })
  await setup.open(page, "admin", `/collab/project/${projId}`)
  const workCard = tid(`schedule-work-card-${wDownId}`)
  await expect(workCard).toContainText(empB.display_name)
  await expect(workCard).toContainText("30%")
  await expect(tid(`gantt-row-work:${wDownId}`)).toBeVisible()

  const rebBefore = afterAdopt.commitments.filter((c) => c.work_id === wRebId)
  expect(afterAdopt.works.find((w) => w.id === wDownId)?.status).toBe("open")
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
  const afterAuto = await snap()
  expect(afterAuto.works.find((w) => w.id === wDownId)?.status).toBe(
    "in_progress",
  )
  expect(afterAuto.commitments.filter((c) => c.work_id === wRebId)).toEqual(
    rebBefore,
  )

  const ov = await api<{
    suggestions: { suggestion_kind: string; audit_event_id?: string | null }[]
  }>("GET", "/collab/dispatch-overview", adm)
  const auditOf = (k: string) =>
    ov.suggestions.find((s) => s.suggestion_kind === k)?.audit_event_id
  const [adoptAuditId, wakeAuditId] = [
    auditOf("critical_path_blocker"),
    auditOf("wake_downstream"),
  ]
  expect(adoptAuditId && wakeAuditId).toBeTruthy()

  await tid("dispatch-audit-open-btn").click()
  const drawer = tid("dispatch-audit-drawer")
  const dd = (el: Locator, f: string) =>
    el.locator(`[data-audit-field="${f}"] dd`)
  const adoptAudit = drawer.locator(`[data-audit-id="${adoptAuditId}"]`)
  const autoAudit = drawer.locator(`[data-audit-id="${wakeAuditId}"]`)
  await expect(adoptAudit).toHaveAttribute("data-audit-mode", "suggest")
  await expect(autoAudit).toHaveAttribute("data-audit-mode", "auto")
  const chkDd = async (el: Locator, pairs: string) => {
    for (const p of pairs.split("|")) {
      const [f, v] = p.split("=")
      await expect(el.locator(`[data-audit-field="${f}"] dd`)).toContainText(v!)
    }
  }
  await chkDd(
    adoptAudit,
    `action=人工采纳|trigger=关键路径卡点|affected_projects=核心指挥台集成|affected_projects=基座运维池|affected_people=${empB.display_name} (调配成员)|mode=suggest`,
  )
  for (const f of ["actor", "timestamp"] as const)
    await expect(dd(adoptAudit, f)).not.toBeEmpty()
  await expect(
    adoptAudit.locator('[data-audit-snapshot="before"]'),
  ).toContainText("0%")
  await expect(
    adoptAudit.locator('[data-audit-snapshot="after"]'),
  ).toContainText("30%")
  await expect(
    adoptAudit.locator('[data-audit-snapshot="after"]'),
  ).toContainText("待确认")
  await expect(dd(adoptAudit, "before_after")).not.toContainText(
    /auto_execute_enabled|project_id|work_id/,
  )
  await chkDd(
    autoAudit,
    `action=自动执行|trigger=下游可唤醒|actor=agent-auto|affected_projects=核心指挥台集成|affected_people=${empB.display_name}|mode=auto`,
  )
  await expect(
    autoAudit.locator('[data-audit-snapshot="before"]'),
  ).toContainText("待开始")
  await expect(
    autoAudit.locator('[data-audit-snapshot="after"]'),
  ).toContainText("进行中")
  await expect(dd(autoAudit, "before_after")).not.toContainText(
    /in_progress|project_id|work_id/,
  )
  await expect(dd(autoAudit, "timestamp")).not.toBeEmpty()

  const zhAllow = [
    "agent",
    "auto",
    "suggest",
    empB.display_name,
    empC.display_name,
  ]
  const enBizOnly =
    "全公司协同提效北极星,方案C指挥台上线,核心指挥台集成,基座运维池,协同压测分流,分流联调,上游底座联调,下游压测验收,次周文档整理,常规巡检,巡检复核,合成需求经理,合成研发经理,合成测试员工,测试,研发,管理员".split(
      ",",
    )
  for (const el of [
    tid("project-load-list-panel"),
    tid("agent-suggestions-panel"),
  ]) {
    await expectChineseCopy(
      el,
      [empB.display_name, empC.display_name],
      enBizOnly,
    )
  }
  const drawerUuids =
    ((await drawer.textContent()) ?? "").match(
      /\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi,
    ) ?? []
  await expectChineseCopy(drawer, zhAllow, enBizOnly.concat(drawerUuids))
  await expect(drawer).not.toContainText(RAW_KEY_RE)
  await page.keyboard.press("Escape")

  await tid("language-switch-en").click()
  await expect(page.locator("html")).toHaveAttribute("lang", "en")
  await expect(tid("agent-suggestions-panel")).toContainText(
    "All 1 upstream dependency conditions are satisfied",
  )
  await tid("dispatch-audit-open-btn").click()
  await expect(autoAudit).toContainText("In Progress")
  for (const el of [
    tid("agent-suggestions-panel"),
    tid("project-load-list-panel"),
    drawer,
  ]) {
    await expectEnglishCopy(el, { allow: enBizOnly })
  }
  await expect(drawer).not.toContainText(RAW_KEY_RE)
  await page.keyboard.press("Escape")
  await tid("language-switch-zh-CN").click()
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-CN")

  await tid("collab-archive-decision-btn").click()
  await fillDlg(tid("archive-decision-modal"), "保存文档", [
    ["文档标题", "指挥台调度决策记录"],
    ["正文内容", "采纳跨项目增援并开启下游自动唤醒"],
  ])

  await gantt.getByRole("button", { name: "← 回规划看目标" }).click()
  await expect(page).toHaveURL(new RegExp(`/plan/goal/${planGoalId}`))
  await expect(tid("plan-docs-card")).toContainText("指挥台调度决策记录")

  for (const [u, txts, aids] of [
    [
      "admin",
      ["[自动执行] 调度建议已生效", "调度建议已采纳"],
      [wakeAuditId!, adoptAuditId!],
    ],
    ["A", ["调度建议已采纳"], [adoptAuditId!]],
    [
      "B",
      ["调度建议已采纳", "[自动执行] 调度建议已生效"],
      [adoptAuditId!, wakeAuditId!],
    ],
  ] as const) {
    await setup.open(page, u, "/inbox")
    for (const s of [...txts, ...aids]) {
      await expect(page.getByText(s).first()).toBeVisible()
    }
    await expect(page.locator("body")).not.toContainText(RAW_KEY_RE)
  }
  expect(errs).toEqual([])
})
