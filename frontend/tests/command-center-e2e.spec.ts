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
    tue: f(1),
    wed: f(2),
    fri: f(4),
    sat: f(5),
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
  const sugFor = (pid: string, k: string) =>
    page
      .locator(
        `[data-suggestion-project="${pid}"][data-suggestion-kind="${k}"]`,
      )
      .first()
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
  await setup.open(page, "A", `/collab/project/${pOther.id}`)
  await tid(`gantt-bar-work:${wOtherId}`).click()
  const completeOtherBtn = tid("blocker-mark-complete-btn")
  await expect(completeOtherBtn).toBeVisible()
  await completeOtherBtn.click()
  await expect(completeOtherBtn).toHaveCount(0)
  await page.getByRole("dialog").getByRole("button", { name: "关闭" }).click()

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
  await expect(tid("plan-list-page")).toBeVisible()
  await expect(tid("command-center-quarter-select")).toHaveCount(0)
  await expect(tid("plan-goal-tree")).toHaveCount(0)
  await expect(tid("plan-docs-card")).toHaveCount(0)
  await tid("plan-ai-prompt-input").fill("采购协同画布试点，支持任意日期")
  await tid("plan-ai-draft-btn").click()
  const manualDlg = tid("plan-manual-create-dialog")
  await expect(tid("plan-ai-fallback-notice")).toBeVisible()
  await expect(manualDlg.getByLabel("补充说明（选填）")).toHaveValue(
    "采购协同画布试点，支持任意日期",
  )
  await manualDlg.getByRole("button", { name: "取消" }).click()
  await expect(manualDlg).toHaveCount(0)
  await expect(tid("plan-ai-prompt-input")).toHaveValue(
    "采购协同画布试点，支持任意日期",
  )
  await tid("plan-manual-create-link").click()
  await expect(manualDlg).toBeVisible()
  await fillDlg(manualDlg, "创建项目", [
    ["项目名称", "采购协同画布试点"],
    ["开始日期", d.mon],
    ["结束日期", d.fri2],
  ])
  await expect(page).toHaveURL(/\/plan\/goal\//)
  await expect(tid("plan-canvas-shell")).toBeVisible()
  await expect(tid("plan-canvas-shell")).toContainText("采购协同画布试点")
  await tid("plan-canvas-back-btn").click()
  await expect(page).toHaveURL((u) => u.pathname === "/plan")
  await expect(tid("plan-list-table")).toContainText("采购协同画布试点")

  const nsGoal = await api<{ id: string }>("POST", "/collab/plan-goals", adm, {
    kind: "north_star",
    title: "全公司协同提效北极星",
  })
  const dQuarter = `${d.mon.slice(0, 4)} Q${Math.floor((Number(d.mon.slice(5, 7)) - 1) / 3) + 1}`
  const objGoal = await api<{ id: string }>("POST", "/collab/plan-goals", adm, {
    kind: "objective",
    parent_id: nsGoal.id,
    quarter: dQuarter,
    title: "方案C指挥台上线",
    description: "规划协同闭环",
  })
  const planGoalId = objGoal.id
  const derived1 = await api<{ project: { id: string } }>(
    "POST",
    `/collab/plan-goals/${planGoalId}/derive-project`,
    adm,
    {
      title: "核心指挥台集成",
      target_start: d.mon,
      target_end: d.fri2,
      initial_work_title: "上游底座联调",
    },
  )
  const projId = derived1.project.id
  const proj2 = await api<{
    project: { id: string; owner_user_id?: string | null }
  }>("POST", `/collab/plan-goals/${planGoalId}/derive-project`, adm, {
    title: "协同压测分流",
    target_start: d.mon,
    target_end: d.fri,
    owner_user_id: empA.account.user_id,
  })
  expect(proj2.project.owner_user_id).toBe(empA.account.user_id)
  await setup.open(page, "admin", `/plan/schedule?project=${projId}`)
  await expect(page).toHaveURL(/\/plan\/schedule\?project=/)
  const [w2UpId, w2DownId] = [crypto.randomUUID(), crypto.randomUUID()]
  const proj2Patch = await api<{ id: string; status: string }>(
    "POST",
    "/collab/patches",
    setup.managerToken,
    {
      goal_id: proj2.project.id,
      kind: "propose",
      note: "短项目关键路径",
      ops: [
        wk(w2UpId, proj2.project.id, "分流上游", d.mon, d.tue),
        wk(w2DownId, proj2.project.id, "分流下游", d.wed, d.sat),
        {
          op: "add_relation",
          relation: {
            relation_id: crypto.randomUUID(),
            relation_type: "work_dependency",
            source_id: w2UpId,
            target_id: w2DownId,
            kind: "finish_to_start",
          },
        },
      ],
    },
  )
  if (proj2Patch.status === "pending") {
    await api(
      "POST",
      `/collab/patches/${proj2Patch.id}/decide`,
      setup.managerToken,
      { decision: "approved" },
    )
  }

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

  // 2. WeeklyGantt (default hidden critline + toggle + red diamond + drawer auto-scroll) and route switches + browser history.
  await setup.open(page, "admin", `/collab/project/${projId}`)
  await expect(tid("command-center-context-chip")).toContainText(
    "聚焦：项目「核心指挥台集成」",
  )
  const gantt = tid("weekly-gantt")
  await expect(gantt).toBeVisible()
  await expect(gantt.locator('[data-testid^="gantt-critline-"]')).toHaveCount(0)
  await tid("gantt-toggle-critline").click()
  await expect(
    gantt.locator(`[data-testid="gantt-critline-work:${wDownId}"]`),
  ).toBeVisible()
  await tid("gantt-toggle-critline").click()
  await expect(gantt.locator('[data-testid^="gantt-critline-"]')).toHaveCount(0)
  await expect(
    gantt.locator(`[data-testid="gantt-blocker-work:${wDownId}"]`),
  ).toBeVisible()

  const barBoxCheck = async (vp: { width: number; height: number }) => {
    await page.setViewportSize(vp)
    await expect
      .poll(async () => {
        const barBox = await tid(`gantt-bar-work:${wDownId}`).boundingBox()
        const scrollBox = await tid("gantt-timeline-scroll").boundingBox()
        const drawerBox = await page.getByRole("dialog").boundingBox()
        return Boolean(
          barBox &&
            scrollBox &&
            drawerBox &&
            barBox.x >= scrollBox.x - 2 &&
            barBox.x + barBox.width <= drawerBox.x + 2,
        )
      })
      .toBe(true)
    expect(
      await page.evaluate(
        () =>
          document.documentElement.scrollWidth <=
          document.documentElement.clientWidth,
      ),
    ).toBe(true)
  }
  await page.setViewportSize({ width: 1280, height: 800 })
  const closedToolbarBox = await tid("weekly-gantt-toolbar").boundingBox()
  expect(closedToolbarBox?.height ?? 999).toBeLessThanOrEqual(42)
  await tid(`gantt-bar-work:${wDownId}`).click()
  await expect(tid("blocker-detail-view")).toBeVisible()
  await barBoxCheck({ width: 1280, height: 800 })
  await barBoxCheck({ width: 1440, height: 900 })
  await setup.open(page, "admin", `/collab?goal=${projId}&tab=workload`)
  await expect(tid("toggle-workload-subpanel")).toHaveAttribute(
    "aria-expanded",
    "true",
  )
  await setup.open(page, "admin", `/collab?goal=${projId}&tab=dependency`)
  await expect(tid("toggle-delay-subpanel")).toHaveAttribute(
    "aria-expanded",
    "true",
  )
  await page.getByRole("dialog").getByRole("button", { name: "关闭" }).click()
  await expect(page).not.toHaveURL(/tab=/)
  await expect(tid("blocker-detail-view")).toHaveCount(0)
  await tid(`gantt-bar-work:${wDownId}`).click()

  await tid("blocker-go-plan-goal-btn").click()
  await expect(page).toHaveURL(new RegExp(`/plan/goal/${projId}`))
  await expect(tid("plan-canvas-shell")).toBeVisible()
  await expect(tid("plan-canvas-board")).toContainText("上游底座联调")
  await tid("plan-canvas-schedule-btn").click()
  await expect(page).toHaveURL(new RegExp(`/plan/schedule\\?project=${projId}`))
  await page.goto(`/plan/schedule?goal=${planGoalId}`)
  await expect(tid("command-center-context-chip")).toContainText(
    "筛选：目标「方案C指挥台上线」",
  )
  await btn("清除筛选返回全景").click()
  await expect(tid("command-center-context-chip")).toHaveCount(0)
  for (const id of [pOther.id, projId, proj2.project.id])
    await expect(tid(`gantt-lane-${id}`)).toBeVisible()
  await tid(`gantt-toggle-proj:${pOther.id}`).click()
  await expect(tid(`gantt-row-work:${wOtherChildId}`)).toHaveAttribute(
    "data-gantt-level",
    "2",
  )
  await expect(
    gantt.locator(`[data-testid="gantt-blocker-work:${wOtherChildId}"]`),
  ).toHaveCount(0)
  await tid(`gantt-bar-work:${wOtherChildId}`).click()
  await expect(tid("blocker-archive-decision-btn")).toBeDisabled()
  await tid("blocker-go-plan-goal-btn").click()
  await expect(page).toHaveURL(new RegExp(`/plan/goal/${pOther.id}`))
  await expect(tid("plan-canvas-shell")).toContainText("基座运维池")
  await page.goBack()
  await expect(page).toHaveURL(/\/plan\/schedule/)

  await page.goto("/plan")
  await expect(page).toHaveURL((u) => u.pathname === "/plan")
  await tid(`plan-list-open-${projId}`).click()
  await expect(page).toHaveURL(new RegExp(`/plan/goal/${projId}`))
  await expect(tid("plan-canvas-shell")).toBeVisible()
  await page.goto(`/plan/schedule?goal=${planGoalId}`)
  await expect(page).toHaveURL(
    new RegExp(`/plan/schedule\\?goal=${planGoalId}`),
  )
  await expect(tid(`gantt-lane-${projId}`)).toBeVisible()
  await expect(tid(`gantt-lane-${proj2.project.id}`)).toBeVisible()
  await expect(tid(`gantt-lane-${pOther.id}`)).toHaveCount(0)
  await tid("gantt-toggle-critline").click()
  for (const wid of [wDownId, w2DownId]) {
    for (const kind of ["critline", "blocker"]) {
      await expect(
        gantt.locator(`[data-testid="gantt-${kind}-work:${wid}"]`),
      ).toBeVisible()
    }
  }
  await setup.open(page, "admin", `/collab/project/${projId}`)
  await expect(page).toHaveURL(new RegExp(`/plan/schedule\\?project=${projId}`))
  await tid(`gantt-bar-work:${wDownId}`).click()
  await expect(tid("blocker-archive-decision-btn")).toBeEnabled()
  await page.getByRole("dialog").getByRole("button", { name: "关闭" }).click()
  await page.goto(`/plan/schedule?goal=${planGoalId}`)
  await page.goto(`/plan/schedule?project=${projId}`)
  await page.goBack()
  await expect(page).toHaveURL(
    new RegExp(`/plan/schedule\\?goal=${planGoalId}`),
  )
  await page.goForward()
  await expect(page).toHaveURL(new RegExp(`/plan/schedule\\?project=${projId}`))

  // 3. Agent suggestions drawer: Ignore -> reload persists same ID & count -> Restore -> Adopt staffing -> B consent & real writeback.
  await tid("collab-open-dispatch-btn").click()
  await expect(tid(`auto-execute-toggle-${projId}`)).toBeVisible()
  await expect(tid(`auto-execute-toggle-${proj2.project.id}`)).toBeVisible()
  await expect(tid(`auto-execute-toggle-${pOther.id}`)).toBeVisible()
  const critCard = sugFor(projId, "critical_path_blocker")
  const critTestId = await critCard.getAttribute("data-testid")
  await expect(critCard).toContainText("需人工采纳")
  await critCard.getByRole("button", { name: "忽略" }).click()
  await st(critCard, "ignored")
  await page.reload()
  await tid("collab-open-dispatch-btn").click()
  await expect(tid(critTestId!)).toHaveAttribute(
    "data-suggestion-status",
    "ignored",
  )
  await expect(
    page.locator(
      `[data-suggestion-project="${projId}"][data-suggestion-kind="critical_path_blocker"]`,
    ),
  ).toHaveCount(1)
  await critCard.getByRole("button", { name: "恢复" }).click()
  await st(critCard, "pending")
  await critCard.getByRole("button", { name: "采纳" }).click()
  await st(critCard, "adopted")
  await setup.open(page, "B", `/collab/project/${projId}`)
  await expect(tid(`gantt-row-work:${wUpId}`)).toBeVisible()
  await tid(`gantt-bar-work:${wUpId}`).click()
  await expect(tid("blocker-mark-complete-btn")).toHaveCount(0)
  const bPatches = await api<{ id: string; goal_id: string }[]>(
    "GET",
    `/collab/patches?goal_id=${projId}&pending_for_me=true`,
    setup.targetManagerToken,
  )
  const bPatchId = bPatches[0]!.id
  await setup.open(
    page,
    "B",
    `/collab?goal=${projId}&tab=approvals&patch=${bPatchId}`,
  )
  await expect(page).toHaveURL(
    new RegExp(
      `/plan/schedule\\?goal=${projId}&tab=approvals&patch=${bPatchId}`,
    ),
  )
  await expect(page.locator(`[data-patch-id="${bPatchId}"]`)).toBeVisible()
  await expect(page.locator(`[data-patch-id="${bPatchId}"]`)).toHaveAttribute(
    "data-highlighted",
    "true",
  )
  await btn("同意").click()
  await expect(page.getByText("已更新确认结果")).toBeVisible()
  await page
    .getByRole("dialog", { name: "待确认" })
    .getByRole("button", { name: "关闭" })
    .click()
  await expect(page).not.toHaveURL(/patch=|tab=/)
  await expect(tid("collab-approvals-drawer")).toHaveCount(0)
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
  await expect(tid(`gantt-row-work:${wDownId}`)).toBeVisible()
  await tid(`gantt-bar-work:${wDownId}`).click()
  await expect(tid("blocker-section-people")).toContainText(empB.display_name)
  await expect(tid("blocker-section-people")).toContainText("40%")
  await expect(tid("blocker-section-people")).toContainText(empC.display_name)
  await expect(tid("blocker-section-people")).toContainText("85%")

  const rebBefore = afterAdopt.commitments.filter((c) => c.work_id === wRebId)
  expect(afterAdopt.works.find((w) => w.id === wDownId)?.status).toBe("open")
  await tid("collab-open-dispatch-btn").click()
  const toggle = tid(`auto-execute-toggle-${projId}`)
  await toggle.click()
  await expect(toggle).toHaveAttribute("aria-checked", "true")
  const rebCard = sugFor(projId, "load_rebalance")
  await st(rebCard, "pending")
  await tid(`gantt-bar-work:${wUpId}`).click()
  const completeUpBtn = tid("blocker-mark-complete-btn")
  await expect(completeUpBtn).toBeVisible()
  await completeUpBtn.click()
  await expect(completeUpBtn).toHaveCount(0)
  await tid("collab-open-dispatch-btn").click()
  const wakeCard = sugFor(projId, "wake_downstream")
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
    "采购协同画布试点,全公司协同提效北极星,方案C指挥台上线,核心指挥台集成,基座运维池,协同压测分流,分流联调,分流上游,分流下游,上游底座联调,下游压测验收,次周文档整理,常规巡检,巡检复核,合成需求经理,合成研发经理,合成测试员工,合,测试,研发,管理员".split(
      ",",
    )
  for (const el of [tid("weekly-gantt"), tid("agent-suggestions-panel")]) {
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
    tid("weekly-gantt"),
    drawer,
  ]) {
    await expectEnglishCopy(el, { allow: enBizOnly })
  }
  await expect(drawer).not.toContainText(RAW_KEY_RE)
  await page.keyboard.press("Escape")
  await tid("language-switch-zh-CN").click()
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-CN")

  await tid(`gantt-bar-work:${wDownId}`).click()
  await tid("blocker-archive-decision-btn").click()
  await fillDlg(tid("archive-decision-modal"), "保存文档", [
    ["文档标题", "指挥台调度决策记录"],
    ["正文内容", "采纳跨项目增援并开启下游自动唤醒"],
  ])

  await tid("blocker-go-plan-goal-btn").click()
  await expect(page).toHaveURL(new RegExp(`/plan/goal/${projId}`))
  await expect(tid("plan-canvas-shell")).toBeVisible()
  const archivedPlan = await api<{ docs: { title: string }[] }>(
    "GET",
    `/collab/plan-goals/${planGoalId}`,
    adm,
  )
  expect(
    archivedPlan.docs.some((doc) => doc.title === "指挥台调度决策记录"),
  ).toBe(true)

  const futureYear = Number(d.mon.slice(0, 4)) + 1
  const futureProj = await api<{ id: string }>("POST", "/collab/goals", adm, {
    title: "远期协同演进",
    description: "跨季度过滤验证",
    target_start: `${futureYear}-04-10`,
    target_end: `${futureYear}-04-20`,
    priority: 5,
  })
  await setup.open(page, "admin", "/plan/schedule")
  await expect(tid(`gantt-lane-${projId}`)).toBeVisible()
  await expect(tid(`gantt-lane-${futureProj.id}`)).toBeVisible()
  await tid("command-center-quarter-select").click()
  await page
    .getByRole("option", { name: `${futureYear} Q2`, exact: true })
    .click()
  await expect(page).toHaveURL(new RegExp(`quarter=${futureYear}(?:%20|\\+)Q2`))
  await expect(tid(`gantt-lane-${futureProj.id}`)).toBeVisible()
  await expect(tid(`gantt-lane-${projId}`)).toHaveCount(0)
  await page.reload()
  await expect(tid(`gantt-lane-${futureProj.id}`)).toBeVisible()
  await expect(tid(`gantt-lane-${projId}`)).toHaveCount(0)
  await tid("command-center-quarter-select").click()
  await page.getByRole("option", { name: "全部季度", exact: true }).click()
  await expect(tid(`gantt-lane-${projId}`)).toBeVisible()
  await expect(tid(`gantt-lane-${futureProj.id}`)).toBeVisible()

  for (const [u, txts, aids] of [
    ["A", ["调度建议已采纳"], [adoptAuditId!]],
    [
      "B",
      ["调度建议已采纳", "[自动执行] 调度建议已生效"],
      [adoptAuditId!, wakeAuditId!],
    ],
    [
      "admin",
      ["[自动执行] 调度建议已生效", "调度建议已采纳"],
      [wakeAuditId!, adoptAuditId!],
    ],
  ] as const) {
    await setup.open(page, u, "/inbox")
    for (const s of [...txts, ...aids])
      await expect(page.getByText(s).first()).toBeVisible()
    await expect(page.locator("body")).not.toContainText(RAW_KEY_RE)
  }
  for (let i = 0; i < 52; i += 1) {
    await api("PUT", `/collab/projects/${futureProj.id}/auto-execute`, adm, {
      enabled: i % 2 === 0,
    })
  }
  await setup.open(page, "admin", "/inbox")
  await page
    .getByRole("listitem")
    .filter({ hasText: wakeAuditId! })
    .getByRole("button")
    .click()
  await page.getByRole("link", { name: "查看审计", exact: true }).click()
  await expect(page).toHaveURL(
    new RegExp(`/plan/schedule\\?audit=${wakeAuditId}`),
  )
  const inboxDrawer = tid("dispatch-audit-drawer")
  await expect(inboxDrawer).toBeVisible()
  const deepAudit = inboxDrawer.locator(`[data-audit-id="${wakeAuditId}"]`)
  await expect(deepAudit).toHaveAttribute("data-audit-highlighted", "true")
  await expect(deepAudit).toBeInViewport()
  await page.keyboard.press("Escape")
  await expect(inboxDrawer).toHaveCount(0)
  await expect(page).not.toHaveURL(/audit=/)
  await page.goBack()
  await expect(inboxDrawer).toBeVisible()
  await expect(deepAudit).toBeInViewport()
  await page.goto(`/collab?audit=${adoptAuditId}`)
  await expect(page).toHaveURL(
    new RegExp(`/plan/schedule\\?audit=${adoptAuditId}`),
  )
  await expect(inboxDrawer).toBeVisible()
  const cachedAudit = inboxDrawer.locator(`[data-audit-id="${adoptAuditId}"]`)
  await expect(cachedAudit).toHaveAttribute("data-audit-highlighted", "true")
  await expect(cachedAudit).toBeInViewport()
  await page.keyboard.press("Escape")
  await expect(inboxDrawer).toHaveCount(0)
  expect(errs).toEqual([])
})
