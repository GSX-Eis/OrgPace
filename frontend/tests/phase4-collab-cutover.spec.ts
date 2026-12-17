import { expect, type Page, test } from "@playwright/test"
import type { EmployeeAccount } from "../src/client"
import { expectChineseCopy, expectEnglishCopy, RAW_KEY_RE } from "./utils/copy"
import { setupProjectManagers } from "./utils/projects"

test.use({ storageState: { cookies: [], origins: [] } })

const FORBIDDEN_JARGON_RE =
  /泳道|临界虚线|调度指挥台|目标与协作|基线承诺|软预占|提交门|待确认补丁|脱敏|瓶颈识别|能力缺口|变更集|北极星|战略规划视角|swimlane|command center|soft reservation|commit gate|redacted|bottleneck|capability gap|changeset|north star/i

const addDays = (d: Date, n: number) =>
  new Date(d.getTime() + n * 86_400_000).toISOString().slice(0, 10)
const expectNoOverflow = (page: Page) =>
  expect
    .poll(() =>
      page.evaluate(() =>
        Math.max(
          document.documentElement.scrollWidth,
          document.body.scrollWidth,
        ),
      ),
    )
    .toBeLessThanOrEqual(page.viewportSize()!.width)

test("NERE-2530 golden flow 2: active stuck delay confirm + ScheduleOverview draft/overlap/3-tier/conflict/C3/bilingual", async ({
  page,
  request,
}) => {
  test.setTimeout(150_000)
  page.setDefaultTimeout(12_000)
  await page.setViewportSize({ width: 1440, height: 900 })

  const setup = await setupProjectManagers(request)
  const { base, adminToken, managerToken, targetManagerToken, accounts, open } =
    setup
  const [empB, empC, empD] = ["B", "C", "D"].map(
    (c) => (accounts as EmployeeAccount[]).find((a) => a.employee_code === c)!,
  )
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
  const empTok = async (emp: EmployeeAccount) => {
    const r = await api(
      "POST",
      `/accounts/${emp.account!.user_id}/reset-password`,
      adminToken,
      {},
    )
    const lg = await (
      await request.post("/api/v1/login/access-token", {
        form: { username: r.username, password: r.initial_password },
      })
    ).json()
    const chg = await (
      await request.patch("/api/v1/users/me/password", {
        headers: { Authorization: `Bearer ${lg.access_token}` },
        data: {
          current_password: r.initial_password,
          new_password: "synthetic-project-password-2026",
        },
      })
    ).json()
    return (chg as { access_token: string }).access_token
  }
  const [cToken, dToken] = await Promise.all([empC, empD].map(empTok))

  const td = new Date()
  td.setUTCHours(0, 0, 0, 0)
  const nm = new Date(td.getTime() + 7 * 86_400_000)
  nm.setUTCDate(nm.getUTCDate() - ((nm.getUTCDay() + 6) % 7))
  const [wNextStart, wNextEnd, w2Start, w3Start] = [0, 4, 7, 14].map((n) =>
    addDays(nm, n),
  )
  const [pastStart, pastEnd, gEnd] = [
    addDays(td, -6),
    addDays(td, -1),
    addDays(nm, 21),
  ]

  for (const [start_week, end_week, other_percent] of [
    [wNextStart, wNextStart, 40],
    [w2Start, w2Start, 0],
    [w3Start, w3Start, 85],
  ] as const) {
    await api("PUT", "/capacity/weeks", targetManagerToken, {
      items: [{ employee_id: empD.id, other_percent }],
      start_week,
      end_week,
    })
  }

  const mkGoal = async (
    title: string,
    start: string,
    stages: [string, string, string, string, number][],
    works: [string, string, string, string, number, string][],
    publish = true,
  ) => {
    const g = await api("POST", "/collab/goals", managerToken, {
      title,
      description: "",
      target_start: start,
      target_end: gEnd,
      priority: 0,
      context_department_id: null,
      origin: "web",
    })
    const upd = await api("PATCH", `/collab/goals/${g.id}`, managerToken, {
      expected_revision: g.revision,
      upsert_stages: stages.map(([id, st, ws, we, so]) => ({
        id,
        title: st,
        window_start: ws,
        window_end: we,
        sort_order: so,
      })),
      upsert_works: works.map(([pid, wt, ws, we, pct, cid]) => ({
        id: crypto.randomUUID(),
        parent_work_id: pid,
        title: wt,
        window_start: ws,
        window_end: we,
        work_kind: "execution",
        allocation_percent: pct,
        draft_spec: { candidate_id: cid },
      })),
    })
    if (publish) {
      await api("POST", `/collab/goals/${g.id}/publish`, managerToken, {
        rejection_mode: "vacate_one",
        allow_elastic: true,
        elastic_reason: "Milestone delivery",
        expected_revision: upd.revision,
      })
    }
    return g
  }

  const [s1Id, s2Id, g2s, d1, d2] = [1, 2, 3, 4, 5].map(() =>
    crypto.randomUUID(),
  )
  const g1 = await mkGoal(
    "门户升级",
    pastStart,
    [
      [s1Id, "一期卡点阶段", pastStart, pastEnd, 0],
      [s2Id, "二期上线阶段", wNextStart, wNextEnd, 1],
    ],
    [
      [s1Id, "逾期联调", pastStart, pastEnd, 40, empB.id],
      [s2Id, "联调测试", wNextStart, wNextEnd, 20, empD.id],
      [s2Id, "隐藏跨部门工作项", wNextStart, wNextEnd, 20, empC.id],
    ],
  )
  await mkGoal(
    "数据看板",
    wNextStart,
    [[g2s, "接口迁移阶段", wNextStart, wNextEnd, 0]],
    [[g2s, "接口迁移", wNextStart, wNextEnd, 40, empD.id]],
  )
  await mkGoal(
    "草稿多阶段",
    wNextStart,
    [
      [d1, "草稿并行甲", wNextStart, wNextEnd, 0],
      [d2, "草稿并行乙", wNextStart, wNextEnd, 1],
    ],
    [],
    false,
  )

  for (const tk of [cToken, dToken, targetManagerToken, managerToken]) {
    const inbox = (await api("GET", "/me/inbox", tk)) as {
      data: { target_id: string | null }[]
    }
    for (const { target_id } of inbox.data) {
      if (!target_id) continue
      await request.fetch(`${base}/collab/patches/${target_id}/decide`, {
        method: "POST",
        headers: { Authorization: `Bearer ${tk}` },
        data: { decision: "approved", allow_elastic: true },
      })
    }
  }

  // Active canvas: board/timeline switch -> navigate to /plan/schedule -> verify & confirm shift_week -> return for stuck delay confirm
  await open(page, "A", `/plan/goal/${g1.id}`)
  await expect(page.getByTestId("plan-canvas-board")).toBeVisible()
  await page.getByTestId("plan-view-toggle-btn").click()
  await expect(page.getByTestId("plan-timeline-view")).toBeVisible()
  await page.getByTestId("plan-view-toggle-btn").click()
  await expect(page.getByTestId("plan-side-stuck-delay").first()).toBeVisible()

  const planNav = await page
    .locator("#workspace-navigation a")
    .allTextContents()
  expect(planNav.findIndex((t) => t.includes("项目计划"))).toBeLessThan(
    planNav.findIndex((t) => t.includes("排期总览")),
  )
  await page.locator("#workspace-navigation a", { hasText: "排期总览" }).click()
  await expect(page).toHaveURL(/\/plan\/schedule/)
  await expect(
    page.getByRole("heading", { name: "排期总览", level: 1 }),
  ).toBeVisible()

  const timeline = page.getByTestId("schedule-project-timeline")
  const heatmap = page.getByTestId("schedule-person-heatmap")
  await expect(timeline).toContainText("草稿并行甲")
  await expect(timeline).toContainText("草稿并行乙")
  for (const [st, txt] of [
    ["elastic", "100%"],
    ["elastic", "85%"],
    ["unconfirmed", "未确认"],
  ] as const) {
    await expect(
      heatmap
        .locator(`[data-load-state="${st}"]`)
        .filter({ hasText: txt })
        .first(),
    ).toBeVisible()
  }
  await expect(heatmap).toContainText("「忙闲未知」不算有空")

  for (const [label, missing] of [
    ["按项目", heatmap],
    ["按人", timeline],
    ["全部", null],
  ] as const) {
    await page.getByRole("button", { name: label, exact: true }).click()
    if (missing) await expect(missing).toHaveCount(0)
  }

  const assertNoJargon = async () => {
    const txt = (await page.locator("body").textContent()) ?? ""
    expect(txt).not.toMatch(FORBIDDEN_JARGON_RE)
    expect(txt).not.toMatch(RAW_KEY_RE)
  }
  await expectChineseCopy(page, ["AI"])
  await assertNoJargon()
  await expectNoOverflow(page)
  await page.setViewportSize({ width: 1280, height: 720 })
  await expectNoOverflow(page)

  await page.getByTestId("language-switch-en").click()
  await expect(
    page.getByRole("heading", { name: "Schedule Overview", level: 1 }),
  ).toBeVisible()
  const allowEn =
    "门户升级 数据看板 草稿多阶段 一期卡点阶段 二期上线阶段 联调测试 接口迁移阶段 接口迁移 草稿并行甲 草稿并行乙 合成研发经理 合成研发员工 合成测试员工 合成需求经理 合成项目企业 合 客户 测试 研发".split(
      " ",
    )
  await expectEnglishCopy(page, { allow: allowEn })
  await assertNoJargon()

  await page.getByTestId("language-switch-zh-CN").click()
  await page.getByRole("heading", { name: "排期总览", level: 1 }).waitFor()

  const confirmDiff = async () => {
    const b = page.locator('[data-testid^="plan-diff-confirm-"]').first()
    const el = page.locator('[data-testid^="plan-diff-elastic-"]').first()
    await expect(b).toBeVisible()
    await b.click()
    await Promise.race([
      b.waitFor({ state: "detached" }),
      el.waitFor({ state: "visible" }),
    ])
    if (await el.isVisible()) {
      await el.check()
      await b.click()
    }
    await expect(b).toHaveCount(0)
  }
  await page.getByTestId("schedule-conflict-preview").first().click()
  await confirmDiff()
  await page.goto(`/plan/goal/${g1.id}`)
  await page.getByTestId("plan-side-stuck-delay").first().click()
  await confirmDiff()

  await api("PUT", "/collab/settings", adminToken, {
    visibility_mode: "department_scoped",
    approval_mode: "direct_consent",
  })
  await open(page, "B", "/plan/schedule")
  const lockedRows = heatmap.locator(
    '[data-testid^="schedule-redacted-dept-row-"]',
  )
  await expect(lockedRows).toHaveCount(2)
  await expect(lockedRows.first()).toContainText("隐私锁定")
  await expect(heatmap).not.toContainText("合成需求经理")
  await expect(heatmap).not.toContainText("合成测试员工")
  await expect(page.locator("body")).not.toContainText("隐藏跨部门工作项")
})
