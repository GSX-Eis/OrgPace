import { expect, type Page, test } from "@playwright/test"
import type { EmployeeAccount } from "../src/client"
import { expectChineseCopy, expectEnglishCopy, RAW_KEY_RE } from "./utils/copy"
import { setupProjectManagers } from "./utils/projects"

const expectNoOverflow = async (page: Page) => {
  await expect
    .poll(() =>
      page.evaluate(() =>
        Math.max(
          document.documentElement.scrollWidth,
          document.body.scrollWidth,
        ),
      ),
    )
    .toBeLessThanOrEqual(page.viewportSize()!.width)
}

test.use({ storageState: { cookies: [], origins: [] } })

const FORBIDDEN_JARGON_RE =
  /泳道|关键路径|临界虚线|调度指挥台|目标与协作|基线承诺|软预占|提交门|待确认补丁|瓶颈识别|能力缺口|变更集|北极星|战略规划视角|swimlane|critical path|command center|soft reservation|commit gate|changeset|north star/i

const nextMondayIso = () => {
  const d = new Date()
  d.setUTCHours(0, 0, 0, 0)
  d.setUTCDate(d.getUTCDate() + ((8 - d.getUTCDay()) % 7 || 7))
  return d.toISOString().slice(0, 10)
}

const addDaysIso = (iso: string, days: number) =>
  new Date(Date.parse(`${iso}T00:00:00Z`) + days * 86_400_000)
    .toISOString()
    .slice(0, 10)

test("NERE-2530 golden flow 2: active canvas view switch + ScheduleOverview timeline/heatmap/conflict AI + C3 + bilingual", async ({
  page,
  request,
}) => {
  test.setTimeout(150_000)
  page.setDefaultTimeout(12_000)
  await page.setViewportSize({ width: 1440, height: 900 })

  const setup = await setupProjectManagers(request)
  const { base, adminToken, managerToken, targetManagerToken, accounts, open } =
    setup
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

  const accts = accounts as EmployeeAccount[]
  const empC = accts.find((a) => a.employee_code === "C")!
  const empD = accts.find((a) => a.employee_code === "D")!
  const resetD = await api(
    "POST",
    `/accounts/${empD.account!.user_id}/reset-password`,
    adminToken,
    {},
  )
  const loginD = await request.post("/api/v1/login/access-token", {
    form: { username: resetD.username, password: resetD.initial_password },
  })
  expect(loginD.ok()).toBeTruthy()
  const dTempTok = (await loginD.json()).access_token as string
  const chgD = await request.patch("/api/v1/users/me/password", {
    headers: { Authorization: `Bearer ${dTempTok}` },
    data: {
      current_password: resetD.initial_password,
      new_password: "synthetic-project-password-2026",
    },
  })
  expect(chgD.ok()).toBeTruthy()
  const dToken = ((await chgD.json()) as { access_token: string }).access_token

  const wStart = nextMondayIso()
  const wEnd = addDaysIso(wStart, 4)
  const gEnd = addDaysIso(wStart, 18)

  await api("PUT", "/capacity/weeks", targetManagerToken, {
    items: [{ employee_id: empD.id, other_percent: 40 }],
    start_week: wStart,
    end_week: wStart,
  })

  const createActive = async (
    title: string,
    workTitle: string,
    allocation: number,
    withC = false,
  ) => {
    const g = await api("POST", "/collab/goals", managerToken, {
      title,
      description: "",
      target_start: wStart,
      target_end: gEnd,
      priority: 0,
      context_department_id: null,
      origin: "web",
    })
    const stageId = crypto.randomUUID()
    const works: Record<string, unknown>[] = [
      {
        id: crypto.randomUUID(),
        parent_work_id: stageId,
        title: workTitle,
        window_start: wStart,
        window_end: wEnd,
        work_kind: "execution",
        allocation_percent: allocation,
        draft_spec: { candidate_id: empD.id },
      },
    ]
    if (withC) {
      works.push({
        id: crypto.randomUUID(),
        parent_work_id: stageId,
        title: "隐藏跨部门工作项",
        window_start: wStart,
        window_end: wEnd,
        work_kind: "execution",
        allocation_percent: 20,
        draft_spec: { candidate_id: empC.id },
      })
    }
    const upd = await api("PATCH", `/collab/goals/${g.id}`, managerToken, {
      expected_revision: g.revision,
      upsert_stages: [
        {
          id: stageId,
          title: "核心阶段",
          window_start: wStart,
          window_end: gEnd,
        },
      ],
      upsert_works: works,
    })
    await api("POST", `/collab/goals/${g.id}/publish`, managerToken, {
      rejection_mode: "vacate_one",
      allow_elastic: true,
      expected_revision: upd.revision,
    })
    return g.id as string
  }

  const g1Id = await createActive("门户升级", "后端联调", 40, true)
  await createActive("数据看板", "接口迁移", 20, false)

  // A (owner) & D (assignee) approve invitations so D reaches 40+40+20=100% across 2 projects while C remains 忙闲未知
  for (const tk of [dToken, managerToken]) {
    const inbox = (await api("GET", "/me/inbox", tk)) as {
      data: { target_id: string | null }[]
    }
    for (const item of inbox.data) {
      if (item.target_id) {
        await request.fetch(`${base}/collab/patches/${item.target_id}/decide`, {
          method: "POST",
          headers: { Authorization: `Bearer ${tk}` },
          data: { decision: "approved", allow_elastic: true },
        })
      }
    }
  }

  await open(page, "A", `/plan/goal/${g1Id}`)
  await expect(page.getByTestId("plan-canvas-board")).toBeVisible()
  await page.getByTestId("plan-view-toggle-btn").click()
  await expect(page.getByTestId("plan-timeline-view")).toBeVisible()
  await page.getByTestId("plan-view-toggle-btn").click()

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
  await expect(timeline).toContainText("门户升级")
  await expect(heatmap).toContainText("100%")
  await expect(
    heatmap.locator('[data-load-state="full"]').first(),
  ).toContainText("100%")
  await expect(
    heatmap.locator('[data-load-state="unknown"]').first(),
  ).toHaveText("忙闲未知")
  await expect(heatmap).toContainText("「忙闲未知」不算有空")

  await page.getByRole("button", { name: "按项目", exact: true }).click()
  await expect(heatmap).toHaveCount(0)
  await page.getByRole("button", { name: "按人", exact: true }).click()
  await expect(timeline).toHaveCount(0)
  await page.getByRole("button", { name: "全部", exact: true }).click()

  await page.getByTestId("schedule-conflict-preview").first().click()
  await expect(
    page.locator('[data-testid^="plan-diff-card-"]').first(),
  ).toBeVisible()

  await expectChineseCopy(page, ["AI"])
  const zhText = (await page.locator("body").textContent()) ?? ""
  expect(zhText).not.toMatch(FORBIDDEN_JARGON_RE)
  expect(zhText).not.toMatch(RAW_KEY_RE)
  await expectNoOverflow(page)
  await page.setViewportSize({ width: 1280, height: 720 })
  await expectNoOverflow(page)

  await page.getByTestId("language-switch-en").click()
  await expect(
    page.getByRole("heading", { name: "Schedule Overview", level: 1 }),
  ).toBeVisible()
  await expectEnglishCopy(page, {
    allow: [
      "门户升级",
      "数据看板",
      "后端联调",
      "接口迁移",
      "核心阶段",
      "合成研发经理",
      "合成测试员工",
      "合成需求经理",
      "合成研发员工",
      "合成项目企业",
      "合",
    ],
  })
  const enText = (await page.locator("body").textContent()) ?? ""
  expect(enText).not.toMatch(FORBIDDEN_JARGON_RE)
  expect(enText).not.toMatch(RAW_KEY_RE)

  await page.getByTestId("language-switch-zh-CN").click()
  await api("PUT", "/collab/settings", adminToken, {
    visibility_mode: "department_scoped",
    approval_mode: "direct_consent",
  })
  await open(page, "B", "/plan/schedule")
  await expect(heatmap).toContainText("其他部门成员（细节已隐藏）")
  await expect(page.locator("body")).not.toContainText("合成测试员工")
  await expect(page.locator("body")).not.toContainText("隐藏跨部门工作项")
})
