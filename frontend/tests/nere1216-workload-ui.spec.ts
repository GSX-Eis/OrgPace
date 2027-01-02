import { expect, type Request, test } from "@playwright/test"
import type {
  EmployeeAccount,
  MyWorkload,
  WorkloadList,
  WorkloadPublic,
} from "../src/client"

test.use({
  storageState: { cookies: [], origins: [] },
  viewport: { width: 1440, height: 900 },
})

test("NERE-1216：我的负荷统一网格与详情、可用上限加请假标记、逐周沿用与连续回撤", async ({
  page,
  request,
}) => {
  test.setTimeout(120000)
  const password = "synthetic-nere1216-password-2026"
  const post = async (url: string, data: object, token?: string) => {
    const response = await request.post(url, {
      data,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    expect(response.ok(), await response.text()).toBeTruthy()
    return response.json()
  }
  const setup = await post("/api/v1/private/setup-tokens", {
    purpose: "new_org",
  })
  const admin = await post("/api/v1/setup/initialize", {
    token: setup.token,
    org_name: "合成负荷体验企业",
    admin_username: `nere1216-${crypto.randomUUID()}@example.com`,
    admin_password: password,
  })
  const base = `/api/v1/orgs/${admin.org_id}`
  const headers = { Authorization: `Bearer ${admin.access_token}` }

  // 创建部门、能力词典和员工（经理 M，员工 E1/E2）
  const roster = await request.post(`${base}/roster/imports`, {
    headers,
    multipart: {
      file: {
        name: "roster.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(
          `工号,姓名,部门,上级工号,邮箱\nM,林经理,产品部,,m-${crypto.randomUUID()}@example.com\nE1,陈一,产品部,M,e1-${crypto.randomUUID()}@example.com\nE2,周二,产品部,M,e2-${crypto.randomUUID()}@example.com\nE3,钱三,产品部,M,e3-${crypto.randomUUID()}@example.com\nE4,吴四,产品部,M,e4-${crypto.randomUUID()}@example.com\n`,
        ),
      },
    },
  })
  expect(roster.ok(), await roster.text()).toBeTruthy()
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
          name: "产品交付",
          category: "产品",
          description: "产品交付能力",
          level_rubric: {
            levels: [
              { key: "routine", label: "独立完成", description: "独立完成" },
            ],
          },
        },
      ],
    },
    admin.access_token,
  )
  expect(
    (await request.post(`${base}/accounts/issue`, { headers, data: {} })).ok(),
  ).toBeTruthy()
  const accounts: EmployeeAccount[] = (
    await (await request.get(`${base}/accounts`, { headers })).json()
  ).data
  const manager = accounts.find((row) => row.employee_code === "M")!
  const emp1 = accounts.find((row) => row.employee_code === "E1")!
  const emp2 = accounts.find((row) => row.employee_code === "E2")!
  const emp3 = accounts.find((row) => row.employee_code === "E3")!
  const emp4 = accounts.find((row) => row.employee_code === "E4")!
  await post(
    `${base}/role-grants`,
    {
      user_id: manager.account!.user_id,
      role: "dept_manager",
      department_id: manager.department!.id,
    },
    admin.access_token,
  )
  expect(
    (
      await request.put(`${base}/capacity-settings`, {
        headers,
        data: { enabled: true },
      })
    ).ok(),
  ).toBeTruthy()

  const tokens = new Map<string, string>()
  for (const account of [manager, emp1, emp2]) {
    const reset = await post(
      `${base}/accounts/${account.account!.user_id}/reset-password`,
      {},
      admin.access_token,
    )
    const login = await request.post("/api/v1/login/access-token", {
      form: { username: reset.username, password: reset.initial_password },
    })
    expect(login.ok(), await login.text()).toBeTruthy()
    const changed = await request.patch("/api/v1/users/me/password", {
      headers: { Authorization: `Bearer ${(await login.json()).access_token}` },
      data: {
        current_password: reset.initial_password,
        new_password: password,
      },
    })
    expect(changed.ok(), await changed.text()).toBeTruthy()
    tokens.set(account.employee_code!, (await changed.json()).access_token)
  }

  const mgrToken = tokens.get("M")!
  const e1Token = tokens.get("E1")!
  const mgrHeaders = { Authorization: `Bearer ${mgrToken}` }
  const e1Headers = { Authorization: `Bearer ${e1Token}` }

  const myData = await (
    await request.get(`${base}/capacity/workloads/me`, { headers: e1Headers })
  ).json()
  const w0 = myData.weeks[0].week_start as string
  const w1 = myData.weeks[1].week_start as string
  const w2 = myData.weeks[2].week_start as string

  // 为陈一补充能力画像并确认本周基线
  await post(
    `${base}/employees/${emp1.id}/profile/direct-edits`,
    {
      base_revision: null,
      items: [
        {
          op: "add",
          capability_key: "delivery",
          statement: "合成产品交付",
          level: "routine",
        },
      ],
    },
    admin.access_token,
  )
  expect(
    (
      await request.put(`${base}/capacity/weeks`, {
        headers: mgrHeaders,
        data: {
          start_week: w0,
          end_week: w0,
          items: [{ employee_id: emp1.id, other_percent: 0 }],
        },
      })
    ).ok(),
  ).toBeTruthy()
  const w0Fri = new Date(`${w0}T00:00:00Z`)
  w0Fri.setUTCDate(w0Fri.getUTCDate() + 4)
  const w0FriIso = w0Fri.toISOString().slice(0, 10)
  const injectMixedAssignment = <T extends WorkloadPublic>(row: T): T => {
    const weeks = row.weeks.map((week) =>
      week.week_start === w0
        ? { ...week, platform_percent: 20, hold_percent: 0 }
        : week,
    )
    return {
      ...row,
      platform_percent: 20,
      confirmed_percent:
        row.base_percent === null || row.base_percent === undefined
          ? row.confirmed_percent
          : row.base_percent + 20,
      weeks,
      assignments: [
        ...(row.assignments ?? []),
        {
          id: "legacy-w0-assignment",
          demand_id: "legacy-w0-demand",
          title: "合成产品交付",
          capability_name: "产品交付",
          requesting_department_name: "市场部",
          kind: "committed",
          allocation_percent: 20,
          start_date: w0,
          due_date: w0FriIso,
          legacy_start: false,
        },
      ],
    }
  }
  const redactedDept = {
    department_id: crypto.randomUUID(),
    department_name: "市场部",
    department_path: ["市场中心", "市场部"],
    employee_count: 12,
    load_min_percent: 40,
    load_max_percent: 65,
    available_borrow_count: 3,
    manager_approval_required: true,
  }
  const teamWorkloadPattern = /\/capacity\/workloads(\?|$)/
  const myWorkloadPattern = /\/capacity\/workloads\/me(\?|$)/
  await page.route(teamWorkloadPattern, async (route) => {
    const response = await route.fetch()
    expect(response.ok()).toBeTruthy()
    const payload: WorkloadList = await response.json()
    payload.data = payload.data.map((row) =>
      row.employee_id === emp1.id ? injectMixedAssignment(row) : row,
    )
    payload.redacted_department_summaries = [redactedDept]
    await route.fulfill({ response, json: payload })
  })
  await page.route(myWorkloadPattern, async (route) => {
    const response = await route.fetch()
    expect(response.ok()).toBeTruthy()
    const payload: MyWorkload = await response.json()
    await route.fulfill({ response, json: injectMixedAssignment(payload) })
  })

  const open = async (token: string, path = "/capacity") => {
    await page.goto("/login")
    await page.evaluate(
      ({ token, orgId }) => {
        localStorage.setItem("access_token", token)
        localStorage.setItem("current_org_id", orgId)
      },
      { token, orgId: admin.org_id },
    )
    await page.goto(path)
  }

  // 1. 经理直接修改「可用上限」+「请假」标记（主视图无单独「不可用日期」按钮）
  await open(mgrToken, "/capacity?tab=team")
  const table = page.getByRole("table", { name: "团队负荷，按部门、姓名排序" })
  const e1Row = table.getByRole("row").filter({ hasText: "陈一" })
  await expect(e1Row.getByRole("button", { name: "不可用日期" })).toHaveCount(0)

  await e1Row.getByRole("button", { name: "设置", exact: true }).click()
  const editDrawer = page.getByRole("dialog", { name: "设置周负荷 · 陈一" })
  await editDrawer.getByLabel("其他工作占比（%）").fill("20")
  await editDrawer.getByLabel("可用上限（%）").fill("60")
  const leaveCheckbox = editDrawer.getByRole("checkbox", { name: "请假" })
  await expect(leaveCheckbox).toBeChecked()
  const weekdayPicker = editDrawer.getByRole("group", {
    name: "选择请假工作日",
  })
  await expect(weekdayPicker).toBeVisible()
  await weekdayPicker.getByRole("checkbox", { name: /^周二 / }).check()
  await weekdayPicker.getByRole("checkbox", { name: /^周四 / }).check()
  await page.screenshot({
    path: test.info().outputPath("team-manager-setting-desktop.png"),
    fullPage: true,
    animations: "disabled",
  })
  await page.setViewportSize({ width: 390, height: 844 })
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBeTruthy()
  await page.screenshot({
    path: test.info().outputPath("team-manager-setting-mobile.png"),
    fullPage: true,
    animations: "disabled",
  })
  await page.setViewportSize({ width: 1440, height: 900 })
  await editDrawer.getByRole("button", { name: "确认设置" }).click()
  await expect(editDrawer).toBeHidden()

  // 本周：其他 20% + 分配 20% = 40%，可用上限 60%，余量 20%，主视图显示「请假」标记而不展开日期
  await expect(e1Row.getByText("40% / 60%", { exact: true })).toBeVisible()
  await expect(e1Row.getByText("请假", { exact: true }).first()).toBeVisible()
  await expect(e1Row.getByRole("button", { name: /^不可用：/ })).toHaveCount(0)

  // 点开本周详情：显示选定的周二与周四具体请假日期
  const w0Tue = new Date(`${w0}T00:00:00Z`)
  w0Tue.setUTCDate(w0Tue.getUTCDate() + 1)
  const w0TueIso = w0Tue.toISOString().slice(0, 10)
  await e1Row
    .getByRole("button", { name: /40% \/ 60%.*请假，查看负荷明细/ })
    .click()
  const mgrDetails = page.getByRole("dialog", { name: "负荷明细 · 陈一" })
  await expect(mgrDetails).toContainText("20%")
  await expect(
    mgrDetails.getByRole("region", { name: "本周请假日期" }),
  ).toContainText(`${w0TueIso} 至 ${w0TueIso}`)
  await mgrDetails.press("Escape")

  // 2. 员工「我的负荷」与团队热力图一致，点一周打开详情看任务、拆解、请假与可用上限
  await open(e1Token, "/capacity")
  const overview = page.getByRole("region", { name: "每周投入" })
  // 主视图不再平铺 4 项明细
  await expect(overview.locator("dl")).toHaveCount(0)
  // 图例与团队热力图一致
  await expect(
    overview.getByRole("list", { name: "甘特图图例" }).getByRole("listitem"),
  ).toHaveText([
    "未确认",
    "有余量",
    "基本满",
    "超负荷（>100% 或超可用）",
    "已分配任务",
    "跨部门借调",
    "方案预占",
    "请假 / 不可用",
    "其他工作",
    "预测基线",
  ])
  const w0Cell = overview.getByRole("button", { name: /查看负荷明细$/ }).first()
  await expect(w0Cell).toContainText("40% / 60%")
  await expect(w0Cell).toContainText("请假")
  await w0Cell.click()
  const myDetails = page.getByRole("dialog", { name: /^负荷明细/ })
  await expect(myDetails.locator("dl dt")).toHaveText([
    "平台外工作",
    "平台内分配",
    "可用上限",
    "余量",
    "请假",
  ])
  await expect(myDetails.locator("dl dd")).toHaveText([
    "20%",
    "20%",
    "60%",
    "20%",
    "已请假",
  ])
  await expect(
    myDetails.getByRole("region", { name: "已分配任务" }),
  ).toContainText("20%")
  await expect(
    myDetails.getByRole("region", { name: "本周请假日期" }),
  ).toContainText(`${w0TueIso} 至 ${w0TueIso}`)
  await page.screenshot({
    path: test.info().outputPath("my-workload-desktop.png"),
    fullPage: true,
    animations: "disabled",
  })
  await page.setViewportSize({ width: 390, height: 844 })
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBeTruthy()
  await page.screenshot({
    path: test.info().outputPath("my-workload-mobile.png"),
    fullPage: true,
    animations: "disabled",
  })
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.unroute(teamWorkloadPattern)
  await page.unroute(myWorkloadPattern)

  // 3. 逐周沿用（基准周选择、已确认周不覆盖、连续点 3 次填 3 周、连续回撤 2 次恢复数据与审计）
  // 设陈一 W2=75%（W1 留空，最后已确认周应为 W2），周二 W0=50%、W1=80%（最后已确认周应为 W1）
  expect(
    (
      await request.put(`${base}/capacity/weeks`, {
        headers: mgrHeaders,
        data: {
          start_week: w2,
          end_week: w2,
          items: [{ employee_id: emp1.id, other_percent: 75 }],
        },
      })
    ).ok(),
  ).toBeTruthy()
  expect(
    (
      await request.put(`${base}/capacity/weeks`, {
        headers: mgrHeaders,
        data: {
          start_week: w0,
          end_week: w0,
          items: [{ employee_id: emp2.id, other_percent: 50 }],
        },
      })
    ).ok(),
  ).toBeTruthy()
  expect(
    (
      await request.put(`${base}/capacity/weeks`, {
        headers: mgrHeaders,
        data: {
          start_week: w1,
          end_week: w1,
          items: [{ employee_id: emp2.id, other_percent: 80 }],
        },
      })
    ).ok(),
  ).toBeTruthy()

  expect(
    (
      await request.put(`${base}/capacity/weeks`, {
        headers: mgrHeaders,
        data: {
          start_week: w0,
          end_week: w0,
          items: [{ employee_id: emp3.id, other_percent: 60 }],
        },
      })
    ).ok(),
  ).toBeTruthy()

  await page.route(teamWorkloadPattern, async (route) => {
    const response = await route.fetch()
    const payload: WorkloadList = await response.json()
    payload.redacted_department_summaries = [redactedDept]
    await route.fulfill({ response, json: payload })
  })
  await open(mgrToken, "/capacity?tab=team")
  const reuseBtn = page.getByRole("button", { name: "沿用上次配置" })
  const undoBtn = page.getByRole("button", { name: "回撤最近一次沿用" })
  await expect(undoBtn).toBeDisabled()

  // 连续沿用 3 次
  const teamTable = page.getByRole("table", {
    name: "团队负荷，按部门、姓名排序",
  })
  await expect(reuseBtn).toBeDisabled()
  for (let step = 0; step < 3; step++) {
    // 等上一轮结转后的表格刷新完，再全选，避免选择被刷新清掉。
    await expect(
      teamTable
        .getByRole("row")
        .filter({ hasText: "陈一" })
        .getByText("75% / 100%", { exact: true }),
    ).toHaveCount(step + 1)
    await page.getByRole("button", { name: "勾选全部可结转" }).click()
    await expect(reuseBtn).toBeEnabled()
    await reuseBtn.click()
    const dlg = page.getByRole("dialog", { name: "沿用上次配置" })
    await expect(dlg).toContainText("陈一")
    await expect(dlg).toContainText("75%")
    await expect(dlg).toContainText("周二")
    await expect(dlg).toContainText("80%")
    await expect(dlg).toContainText("钱三")
    await expect(dlg).not.toContainText("吴四")
    if (step === 0) {
      await page.screenshot({
        path: test.info().outputPath("carry-over-preview-desktop.png"),
        fullPage: true,
        animations: "disabled",
      })
    }
    const confirmBatch = dlg.getByRole("button", {
      name: /^确认批量结转（\d+ 行）$/,
    })
    await expect(confirmBatch).toBeDisabled()
    await dlg.getByRole("checkbox").check()
    await confirmBatch.click()
    await expect(dlg).toBeHidden()
  }

  // 陈一应填出 W3/W4/W5=75%（连同原 W2 共 4 周），W1 仍未确认；周二 W1 仍为 80%（未覆盖），填出 W2/W3/W4=80%（共 4 周）
  const e1AfterCarry = teamTable.getByRole("row").filter({ hasText: "陈一" })
  const e2AfterCarry = teamTable.getByRole("row").filter({ hasText: "周二" })
  await expect(
    e1AfterCarry.getByText("75% / 100%", { exact: true }),
  ).toHaveCount(4)
  await expect(
    e2AfterCarry.getByText("80% / 100%", { exact: true }),
  ).toHaveCount(4)
  await page.screenshot({
    path: test.info().outputPath("carry-over-desktop.png"),
    fullPage: true,
  })
  await page.setViewportSize({ width: 390, height: 844 })
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBeTruthy()
  await page.screenshot({
    path: test.info().outputPath("carry-over-mobile.png"),
    fullPage: true,
  })
  await page.setViewportSize({ width: 1440, height: 900 })

  // 连续回撤 2 次（先核对操作者、部门、员工和周次确认框，并验证并发批次变化保护）：陈一保留 W2+W3 共 2 周 75%，周二保留 W1+W2 共 2 周 80%
  await expect(undoBtn).toBeEnabled()
  await undoBtn.click()
  const revertDialog = page.getByRole("dialog", { name: "确认回撤沿用配置" })
  await expect(revertDialog).toContainText("林经理")
  await expect(revertDialog).toContainText("产品部")
  await expect(revertDialog).toContainText("陈一")
  await expect(revertDialog).toContainText("周二")
  await page.screenshot({
    path: test.info().outputPath("carry-over-revert-confirm-desktop.png"),
    fullPage: true,
    animations: "disabled",
  })
  await revertDialog.getByRole("button", { name: "确认回撤" }).click()
  await expect(revertDialog).toBeHidden()
  await expect(page.getByRole("status").first()).toContainText(
    "已撤回最近一次沿用",
  )

  // 第二次点击回撤打开弹窗后，模拟后台另一位经理已提前回撤该批次 -> 提交时拦截 409，点「刷新重看」更新为上一批
  await undoBtn.click()
  await expect(revertDialog).toContainText("林经理")
  expect(
    (
      await request.post(`${base}/capacity/weeks/carry-over/revert`, {
        headers: mgrHeaders,
      })
    ).ok(),
  ).toBeTruthy()
  await revertDialog.getByRole("button", { name: "确认回撤" }).click()
  await expect(revertDialog.getByRole("alert")).toContainText("已变化")
  await revertDialog.getByRole("button", { name: "刷新重看" }).click()
  await expect(revertDialog.getByRole("alert")).toHaveCount(0)
  await revertDialog.getByRole("button", { name: "取消" }).click()
  await expect(revertDialog).toBeHidden()
  await expect(
    e1AfterCarry.getByText("75% / 100%", { exact: true }),
  ).toHaveCount(2)
  await expect(
    e2AfterCarry.getByText("80% / 100%", { exact: true }),
  ).toHaveCount(2)
  await page.screenshot({
    path: test.info().outputPath("carry-over-undo-desktop.png"),
    fullPage: true,
  })

  await page.setViewportSize({ width: 390, height: 844 })
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBeTruthy()
  await page.screenshot({
    path: test.info().outputPath("carry-over-undo-mobile.png"),
    fullPage: true,
  })
  // 手机端同样可逐行勾选并出现 Dock，撤回入口吸顶
  await expect(page.getByTestId("team-workload-toolbar")).toHaveCSS(
    "position",
    "sticky",
  )
  await page.mouse.move(195, 500)
  await page.mouse.wheel(0, 1500)
  await expect
    .poll(() =>
      page.evaluate(() =>
        Math.max(
          window.scrollY,
          ...[...document.querySelectorAll("*")].map((e) => e.scrollTop),
        ),
      ),
    )
    .toBeGreaterThan(0)
  const headerBox = (await page
    .locator("div.sticky:has(> header)")
    .first()
    .boundingBox())!
  const toolbarBox = (await page
    .getByTestId("team-workload-toolbar")
    .boundingBox())!
  expect(headerBox.height).toBeGreaterThanOrEqual(40)
  expect(headerBox.y).toBeGreaterThanOrEqual(0)
  expect(toolbarBox.y).toBeGreaterThanOrEqual(
    headerBox.y + headerBox.height - 1,
  )
  await expect(
    page.locator("div.sticky:has(> header)").first(),
  ).toBeInViewport()
  await expect(undoBtn).toBeInViewport()
  await page.getByRole("checkbox", { name: "勾选结转员工 陈一" }).check()
  const mobileDock = page.getByTestId("carry-over-floating-dock")
  await expect(mobileDock).toContainText("已勾选 1 人")
  await mobileDock.getByRole("button", { name: "清空" }).click()
  await expect(mobileDock).toBeHidden()

  // 4. 勾选子集结转（NERE-2694）：只勾选周二，Dock 声明原子范围，提交 payload 仅含周二，陈一不变
  await page.setViewportSize({ width: 1440, height: 900 })
  // 只读快筛与折叠：0 弹窗、0 写请求
  const readOnlyWrites: string[] = []
  const trackWrites = (req: Request) => {
    if (!["GET", "HEAD", "OPTIONS"].includes(req.method()))
      readOnlyWrites.push(`${req.method()} ${req.url()}`)
  }
  page.on("request", trackWrites)
  for (const name of [/^只看超负荷/, /^本部门可结转/, /^全部可见分组/]) {
    await page.getByRole("button", { name }).click()
    await expect(page.getByRole("dialog")).toHaveCount(0)
  }
  await page.getByRole("button", { name: "收起分组" }).click()
  await page.getByRole("button", { name: "展开分组" }).click()
  await expect(page.getByRole("dialog")).toHaveCount(0)
  expect(readOnlyWrites).toEqual([])
  page.off("request", trackWrites)
  // 脱敏部门锁定行：仅聚合，无复选框、无个体信息
  const lockedRow = page.getByTestId("redacted-dept-row")
  await expect(lockedRow).toContainText("市场部")
  await expect(lockedRow).toContainText("区间 40%–65%")
  await expect(lockedRow).toContainText("可借调 3 人（双签审批）")
  await expect(lockedRow.getByRole("checkbox")).toHaveCount(0)
  // 无基准周员工禁用并写明原因，未勾选的可结转员工保持可勾选
  const e4Box = teamTable.getByRole("checkbox", { name: "勾选结转员工 吴四" })
  await expect(e4Box).toBeDisabled()
  await expect(e4Box).toHaveAttribute("title", "无已确认基准周，自动排除")
  const e3Box = teamTable.getByRole("checkbox", { name: "勾选结转员工 钱三" })
  await expect(e3Box).toBeEnabled()

  const snapshot = async () => {
    const res = await request.get(`${base}/capacity/workloads`, {
      headers: mgrHeaders,
      params: { weeks: 8 },
    })
    expect(res.ok()).toBeTruthy()
    const list: WorkloadList = await res.json()
    return Object.fromEntries(
      list.data.map((r) => [
        r.employee_id,
        Object.fromEntries(
          r.weeks.map((w) => [
            w.week_start,
            `${w.status}:${w.other_percent}:${w.confirmed_at ?? ""}`,
          ]),
        ),
      ]),
    )
  }
  const subsetWrites: {
    items: { employee_id: string; week_start: string }[]
  }[] = []
  page.on("request", (req) => {
    if (
      req.method() === "POST" &&
      req.url().endsWith("/capacity/weeks/carry-over")
    ) {
      subsetWrites.push(req.postDataJSON())
    }
  })
  await teamTable.getByRole("checkbox", { name: "勾选结转员工 陈一" }).check()
  await teamTable.getByRole("checkbox", { name: "勾选结转员工 周二" }).check()
  const dock = page.getByTestId("carry-over-floating-dock")
  await expect(dock).toContainText("已勾选 2 人")
  await expect(dock).toContainText("仅变更已选 2 行 CapacityWeek")
  await expect(dock).not.toContainText("钱三")
  await dock.getByRole("button", { name: "批量结转预览 →" }).click()
  const subsetDlg = page.getByRole("dialog", { name: "沿用上次配置" })
  await expect(subsetDlg).toContainText("陈一")
  await expect(subsetDlg).toContainText("周二")
  await expect(subsetDlg).not.toContainText("钱三")
  const subsetConfirm = subsetDlg.getByRole("button", {
    name: "确认批量结转（2 行）",
  })
  await expect(subsetConfirm).toBeDisabled()
  await subsetDlg.getByRole("checkbox").check()
  const before = await snapshot()
  await subsetConfirm.click()
  await expect(subsetDlg).toBeHidden()
  await expect(dock).toBeHidden()
  expect(
    subsetWrites.map((w) => w.items.map((i) => i.employee_id).sort()),
  ).toEqual([[emp1.id, emp2.id].sort()])
  const after = await snapshot()
  const written = new Set(
    subsetWrites[0].items.map((i) => `${i.employee_id}|${i.week_start}`),
  )
  expect(written.size).toBe(2)
  expect(Object.keys(before[emp4.id])).not.toHaveLength(0)
  for (const [id, weeks] of Object.entries(before)) {
    for (const [week, value] of Object.entries(weeks)) {
      if (written.has(`${id}|${week}`)) {
        expect(after[id][week]).not.toEqual(value)
        expect(after[id][week]).toMatch(/^confirmed:\d+:.+/)
      } else {
        expect(after[id][week]).toEqual(value) // 其余全部周含 confirmed_at 零重写
      }
    }
  }
  await expect(
    e1AfterCarry.getByText("75% / 100%", { exact: true }),
  ).toHaveCount(3)
  await expect(
    e2AfterCarry.getByText("80% / 100%", { exact: true }),
  ).toHaveCount(3)

  // 顶部立现操作者撤回入口，撤回后精确恢复写前快照
  await expect(undoBtn).toContainText("一键撤回上次结转（林经理）")
  await undoBtn.click()
  const subsetRevert = page.getByRole("dialog", { name: "确认回撤沿用配置" })
  await expect(subsetRevert).toContainText("林经理")
  await expect(subsetRevert).toContainText("陈一")
  await subsetRevert.getByRole("button", { name: "确认回撤" }).click()
  await expect(subsetRevert).toBeHidden()
  expect(await snapshot()).toEqual(before)

  // 借调入口只带部门级 ID 进入排期页，展示双签链与脱敏摘要
  await page.getByRole("button", { name: "发起跨部门借调" }).click()
  const borrowDlg = page.getByRole("dialog")
  await expect(borrowDlg).toContainText("manager_of_person")
  await expect(borrowDlg).toContainText("self_consent")
  await borrowDlg.getByRole("link", { name: "前往排期发起借调" }).click()
  await expect(page).toHaveURL(
    new RegExp(`/plan/schedule\\?.*borrowFrom=${redactedDept.department_id}`),
  )
  const banner = page.getByTestId("schedule-borrow-context-banner")
  await expect(banner).toContainText("市场中心 › 市场部")
  await expect(banner).toContainText("区间 40%–65%")
  await expect(banner).toContainText("manager_of_person")
  await expect(banner).not.toContainText(/陈一|周二|钱三|吴四/)
  // 收尾前等在途的 route.fetch 结束，避免 "Test ended"。
  await page.unrouteAll({ behavior: "wait" })

  // 验证审计记录存在
  const auditRes = await (
    await request.get(`${base}/audit-events`, {
      headers,
      params: { action: "capacity.workload_carry_over_reverted" },
    })
  ).json()
  expect(auditRes.count).toBe(3)
})

test("NERE-4015：visibility_mode=open 下部门经理跨部门只读查看 /capacity 与 /employees，切回 department_scoped 恢复隔离", async ({
  page,
  request,
}) => {
  test.setTimeout(120000)
  const password = "synthetic-nere4015-password-2026"
  const post = async (url: string, data: object, token?: string) => {
    const response = await request.post(url, {
      data,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    expect(response.ok(), await response.text()).toBeTruthy()
    return response.json()
  }
  const setup = await post("/api/v1/private/setup-tokens", {
    purpose: "new_org",
  })
  const admin = await post("/api/v1/setup/initialize", {
    token: setup.token,
    org_name: "合成双模式权限企业",
    admin_username: `nere4015-${crypto.randomUUID()}@example.com`,
    admin_password: password,
  })
  const base = `/api/v1/orgs/${admin.org_id}`
  const headers = { Authorization: `Bearer ${admin.access_token}` }

  // 创建两个部门：产品交付部（经理 M + 员工 P1）与研发部（跨部门员工 R1/R2）
  const roster = await request.post(`${base}/roster/imports`, {
    headers,
    multipart: {
      file: {
        name: "roster.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(
          `工号,姓名,部门,上级工号,邮箱\nM,林交付经理,产品交付部,,m-${crypto.randomUUID()}@example.com\nP1,陈产品,产品交付部,M,p1-${crypto.randomUUID()}@example.com\nR1,陆研发,研发部,,r1-${crypto.randomUUID()}@example.com\nR2,许后端,研发部,,r2-${crypto.randomUUID()}@example.com\n`,
        ),
      },
    },
  })
  expect(roster.ok(), await roster.text()).toBeTruthy()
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
          key: "backend_api",
          name: "后端接口",
          category: "研发",
          description: "后端接口开发",
          level_rubric: {
            levels: [
              { key: "routine", label: "独立完成", description: "独立完成" },
            ],
          },
        },
      ],
    },
    admin.access_token,
  )
  expect(
    (await request.post(`${base}/accounts/issue`, { headers, data: {} })).ok(),
  ).toBeTruthy()
  const accounts: EmployeeAccount[] = (
    await (await request.get(`${base}/accounts`, { headers })).json()
  ).data
  const manager = accounts.find((row) => row.employee_code === "M")!
  const otherEmp = accounts.find((row) => row.employee_code === "R1")!

  await post(
    `${base}/role-grants`,
    {
      user_id: manager.account!.user_id,
      role: "dept_manager",
      department_id: manager.department!.id,
    },
    admin.access_token,
  )
  expect(
    (
      await request.put(`${base}/capacity-settings`, {
        headers,
        data: { enabled: true },
      })
    ).ok(),
  ).toBeTruthy()
  expect(
    (
      await request.put(`${base}/collab/settings`, {
        headers,
        data: { visibility_mode: "open", approval_mode: "manager_routed" },
      })
    ).ok(),
  ).toBeTruthy()

  // 为跨部门员工陆研发发布画像并登记一条本人请假
  await post(
    `${base}/employees/${otherEmp.id}/profile/direct-edits`,
    {
      base_revision: null,
      items: [
        {
          op: "add",
          capability_key: "backend_api",
          statement: "负责核心服务开发",
          level: "routine",
        },
      ],
    },
    admin.access_token,
  )
  const loginAs = async (acc: EmployeeAccount) => {
    const reset = await post(
      `${base}/accounts/${acc.account!.user_id}/reset-password`,
      {},
      admin.access_token,
    )
    const login = await request.post("/api/v1/login/access-token", {
      form: { username: reset.username, password: reset.initial_password },
    })
    expect(login.ok(), await login.text()).toBeTruthy()
    const changed = await request.patch("/api/v1/users/me/password", {
      headers: { Authorization: `Bearer ${(await login.json()).access_token}` },
      data: {
        current_password: reset.initial_password,
        new_password: password,
      },
    })
    expect(changed.ok(), await changed.text()).toBeTruthy()
    return (await changed.json()).access_token as string
  }
  const mgrToken = await loginAs(manager)
  const otherToken = await loginAs(otherEmp)
  const myData = await (
    await request.get(`${base}/capacity/workloads/me`, {
      headers: { Authorization: `Bearer ${otherToken}` },
    })
  ).json()
  const w0 = myData.weeks[0].week_start as string
  expect(
    (
      await request.post(`${base}/capacity/unavailability`, {
        headers: { Authorization: `Bearer ${otherToken}` },
        data: {
          employee_id: otherEmp.id,
          start_date: w0,
          end_date: w0,
        },
      })
    ).ok(),
  ).toBeTruthy()

  const failed404: string[] = []
  page.on("response", (res) => {
    if (res.status() === 404 && res.url().includes("/api/v1/")) {
      failed404.push(res.url())
    }
  })

  const openAsManager = async (path: string) => {
    await page.goto("/login")
    await page.evaluate(
      ({ token, orgId }) => {
        localStorage.setItem("access_token", token)
        localStorage.setItem("current_org_id", orgId)
      },
      { token: mgrToken, orgId: admin.org_id },
    )
    await page.goto(path)
  }

  // 1. open 模式下 /capacity?tab=team 可见研发部、选中研发部无 404、无编辑按钮、点开详情抽屉无错
  await openAsManager("/capacity?tab=team")
  const table = page.getByRole("table", { name: "团队负荷，按部门、姓名排序" })
  await expect(
    table.getByRole("row").filter({ hasText: "陆研发" }),
  ).toBeVisible()
  await page.locator("#capacity-department").click()
  await expect(page.getByRole("option", { name: "研发部" })).toBeVisible()
  await page.getByRole("option", { name: "研发部" }).click()
  const r1Row = table.getByRole("row").filter({ hasText: "陆研发" })
  await expect(r1Row).toBeVisible()
  await expect(r1Row.getByRole("button", { name: "设置" })).toHaveCount(0)
  await r1Row.getByRole("button").first().click()
  const drawer = page.getByRole("dialog", { name: /陆研发/ })
  await expect(drawer).toBeVisible()
  await expect(drawer.getByRole("button", { name: "删除" })).toHaveCount(0)
  await expect(
    drawer.getByRole("button", { name: "设置本周负荷" }),
  ).toHaveCount(0)
  await expect(drawer.getByText("加载失败")).toHaveCount(0)

  // 2. open 模式下 /employees 下拉可见研发部，进入跨部门详情页无 ProfileError 且无编辑按钮
  await openAsManager("/employees")
  const empDeptSelect = page.getByRole("combobox", { name: "部门筛选" })
  await empDeptSelect.click()
  await expect(page.getByRole("option", { name: "研发部" })).toBeVisible()
  await page.getByRole("option", { name: "研发部" }).click()
  const r1Link = page.getByRole("link", { name: "陆研发" }).first()
  await expect(r1Link).toBeVisible()
  await r1Link.click()
  await expect(page).toHaveURL(new RegExp(`/employees/${otherEmp.id}`))
  await expect(page.getByRole("heading", { name: "陆研发" })).toBeVisible()
  await expect(page.getByText("负责核心服务开发")).toBeVisible()
  await expect(page.getByText("加载失败")).toHaveCount(0)
  expect(failed404).toEqual([])

  // 3. 切回 department_scoped 后恢复仅本部门下拉与外部脱敏锁行
  expect(
    (
      await request.put(`${base}/collab/settings`, {
        headers,
        data: {
          visibility_mode: "department_scoped",
          approval_mode: "manager_routed",
        },
      })
    ).ok(),
  ).toBeTruthy()
  await openAsManager("/capacity?tab=team")
  await expect(page.getByText("陆研发")).toHaveCount(0)
  await expect(page.getByText("研发部")).toBeVisible()
  await page.locator("#capacity-department").click()
  await expect(page.getByRole("option", { name: "研发部" })).toHaveCount(0)
  await page.keyboard.press("Escape")

  await openAsManager("/employees")
  await page.getByRole("combobox", { name: "部门筛选" }).click()
  await expect(page.getByRole("option", { name: "研发部" })).toHaveCount(0)
})
