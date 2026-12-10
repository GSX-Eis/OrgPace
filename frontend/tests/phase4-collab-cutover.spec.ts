import { createServer } from "node:http"
import { networkInterfaces } from "node:os"
import { expect, test } from "@playwright/test"
import { defaultParseSearch } from "@tanstack/react-router"
import type { EmployeeAccount } from "../src/client"
import { readRtEvent } from "../src/components/Bot/assistantSearch"
import { expectChineseCopy, expectEnglishCopy, RAW_KEY_RE } from "./utils/copy"
import { setupProjectManagers } from "./utils/projects"

test.use({ storageState: { cookies: [], origins: [] } })
const GRAPH_RE = /\b(WorldGraph|GraphPatch|RelationEdge|CommitmentEdge)\b/i
const Z = "00000000-0000-0000-0000-000000000000"
type GD = {
  works: {
    id: string
    title: string
    window_start: string
    window_end: string
  }[]
  commitments: Record<string, unknown>[]
}
const snapshot = (g: GD) => ({
  works: g.works
    .map((w) => ({
      id: w.id,
      title: w.title,
      window_start: w.window_start,
      window_end: w.window_end,
    }))
    .sort((a, b) => a.id.localeCompare(b.id)),
  commitments: g.commitments
    .map((c) => ({
      id: c.id,
      work_id: c.work_id,
      employee_id: c.employee_id,
      start_date: c.start_date,
      end_date: c.end_date,
      allocation_percent: c.allocation_percent,
      status: c.status,
    }))
    .sort((a, b) => String(a.id).localeCompare(String(b.id))),
})
function mondays() {
  const d = new Date()
  d.setUTCHours(0, 0, 0, 0)
  d.setUTCDate(d.getUTCDate() + ((8 - d.getUTCDay()) % 7 || 7))
  const f = (n: number) =>
    new Date(d.getTime() + n * 864e5).toISOString().slice(0, 10)
  return { mon: f(0), tue: f(1), fri: f(4), w2: f(11) }
}
const sse = (d: object, f: string) =>
  `data: ${JSON.stringify({ id: "c", object: "chat.completion.chunk", choices: [{ index: 0, delta: d, finish_reason: f }] })}\n\ndata: [DONE]\n\n`
const say = (c: string) => sse({ role: "assistant", content: c }, "stop")
const subTc = (id: string, a: object, fn = "submit_patch_for_confirmation") => {
  const f = {
    name: "coordination",
    arguments: JSON.stringify({ function: fn, arguments: a }),
  }
  const c = { index: 0, id, type: "function", function: f }
  return sse(
    { role: "assistant", content: null, tool_calls: [c] },
    "tool_calls",
  )
}

test("phase4 collab cutover B1-B6", async ({ page, request, baseURL }) => {
  test.setTimeout(150000)
  await page.setViewportSize({ width: 1440, height: 900 })
  const errs: string[] = []
  page.on("pageerror", (e) => errs.push(e.message))
  const setup = await setupProjectManagers(request)
  const orgId = setup.base.split("/").pop() ?? ""
  const reqJ = async <T>(m: string, p: string, t: string, data?: unknown) => {
    const r = await page.request.fetch(
      p.startsWith("/api") ? p : `${setup.base}${p}`,
      { method: m, headers: { Authorization: `Bearer ${t}` }, data },
    )
    expect(r.ok(), `${m} ${p}->${r.status()}`).toBeTruthy()
    return (await r.json()) as T
  }
  const [adm, mgr, d] = [setup.adminToken, setup.managerToken, mondays()]
  const accts = setup.accounts as EmployeeAccount[]
  const [empB, empC] = [
    accts.find((a) => a.employee_code === "B"),
    accts.find((a) => a.employee_code === "C"),
  ]
  if (!empB?.account || !empC?.department) throw new Error("Missing B/C")
  const wOps = (
    gid: string,
    title: string,
    pct: number,
    wid = crypto.randomUUID(),
  ) => [
    {
      op: "add_work",
      work: {
        work_id: wid,
        goal_id: gid,
        title,
        deliverable: "OK",
        window_start: d.mon,
        window_end: d.fri,
      },
    },
    {
      op: "upsert_commitment",
      commitment: {
        commitment_id: crypto.randomUUID(),
        person_id: empC.id,
        work_id: wid,
        allocation_percent: pct,
        start_date: d.mon,
        end_date: d.fri,
      },
    },
  ]
  const win = { target_start: d.mon, target_end: d.w2 }
  await reqJ("PUT", "/collab/settings", adm, {
    visibility_mode: "open",
    approval_mode: "direct_consent",
  })
  const grant = {
    user_id: empB.account.user_id,
    role: "dept_manager",
    department_id: empC.department.id,
  }
  await reqJ("POST", "/role-grants", adm, grant)
  await reqJ("PUT", "/capacity/weeks", setup.targetManagerToken, {
    start_week: d.mon,
    end_week: d.mon,
    items: [{ employee_id: empC.id, other_percent: 20 }],
  })
  const g2 = await reqJ<{ id: string }>("POST", "/collab/goals", mgr, {
    title: "低优存量",
    description: "B",
    ...win,
    priority: 20,
  })
  const seed = await reqJ<{ id: string }>("POST", "/collab/patches", mgr, {
    goal_id: g2.id,
    kind: "propose",
    note: "S",
    ops: wOps(g2.id, "旧模块", 15),
  })
  await setup.open(page, "C", `/collab?goal=${g2.id}`)
  const cTok = await page.evaluate(
    () => localStorage.getItem("access_token") ?? "",
  )
  await reqJ("POST", `/collab/patches/${seed.id}/decide`, cTok, {
    decision: "approved",
  })
  const cLowId = String(
    (await reqJ<GD>("GET", `/collab/goals/${g2.id}`, mgr)).commitments[0]?.id ??
      "",
  )

  const newWorkId = crypto.randomUUID()
  let g1Id = ""
  let shiftWorkIds: string[] = []
  const seen: { fn: string; args: Record<string, unknown> }[] = []
  let rtTool = null as { rt_feedback_context?: Record<string, unknown> } | null
  let [holdRt, releaseRt, notifyStarted] = [
    null as Promise<void> | null,
    () => {},
    () => {},
  ]
  const armHold = () => {
    holdRt = new Promise<void>((r) => {
      releaseRt = r
    })
    return new Promise<void>((r) => {
      notifyStarted = r
    })
  }
  let [failNextRt, rtTurns] = [false, 0]
  const llm = createServer(async (req, res) => {
    let raw = ""
    for await (const c of req) raw += c
    const msgs = JSON.parse(raw).messages as {
      role: string
      content?: string | { text?: string }[]
    }[]
    const li = msgs.map((m) => m.role).lastIndexOf("user")
    const uc = msgs[li]?.content
    const txt = Array.isArray(uc)
      ? uc.map((p) => p.text ?? "").join(" ")
      : String(uc ?? "")
    const tools = msgs.slice(li + 1).filter((m) => m.role === "tool")
    const gm = txt.match(
      /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i,
    )
    const rm = txt.match(/alert ref ([^\s)]+)|预警编号 ([^\s）]+)/)
    if (gm && rm && !tools.length) rtTurns += 1
    if (txt.includes("__ERR__") || failNextRt) {
      res.writeHead(500)
      return void res.end("fail")
    }
    if (holdRt && gm && rm && !tools.length) {
      const wait = holdRt
      holdRt = null
      notifyStarted()
      await wait
    }
    res.writeHead(200, { "Content-Type": "text/event-stream" })
    if (txt.includes("跨目标")) {
      const m = [
        {
          goal_id: g2.id,
          note: "释放",
          ops: [{ op: "remove_commitment", commitment_id: cLowId }],
        },
        { goal_id: g1Id, note: "补位", ops: wOps(g1Id, "联调补位", 15) },
      ]
      return void res.end(
        tools.length
          ? say("跨目标已起草。")
          : subTc("cg", { note: "跨目标置换", members: m }),
      )
    }
    if (gm && rm) {
      const [gid, tok] = [gm[0], rm[1] ?? rm[2]]
      if (!tools.length) {
        const a = { goal_id: gid, include_patches: true, rt_event: tok }
        seen.push({ fn: "inspect_graph", args: a })
        return void res.end(subTc("ig", a, "inspect_graph"))
      }
      if (tools.length === 1) {
        rtTool = JSON.parse(String(tools[0]?.content ?? "{}"))
        const ops = shiftWorkIds.map((work_id) => ({
          op: "shift_work_window",
          work_id,
          delta_days: 7,
          shift_commitments: true,
        }))
        return void res.end(subTc("rt", { goal_id: gid, note: "Shift", ops }))
      }
      return void res.end(say("Drafted reschedule card."))
    }
    res.end(
      tools.length
        ? say("已生成草案。")
        : subTc("ng", {
            new_goal: {
              title: "Q1 核心网关",
              description: "拆",
              ...win,
              priority: 80,
            },
            note: "新目标",
            ops: wOps(Z, "网关改造", 25, newWorkId),
          }),
    )
  })
  await new Promise<void>((r) => llm.listen(0, "0.0.0.0", r))
  try {
    const addr = llm.address()
    if (!addr || typeof addr === "string") throw new Error("No LLM")
    const ip = Object.values(networkInterfaces())
      .flat()
      .find((n) => n?.family === "IPv4" && !n.internal)?.address
    const h =
      process.env.MODEL_TEST_HOST ??
      (!baseURL || /localhost|127\.0\.0\.1/.test(baseURL)
        ? "localhost"
        : (ip ?? "playwright"))
    await reqJ("PUT", "/model-setting", adm, {
      enabled: true,
      kind: "openai_compatible",
      provider: "openai-compatible",
      model: "synthetic",
      base_url: `http://${h}:${addr.port}/v1`,
      api_key: "k",
    })

    const t20 = { timeout: 20000 }
    const main = page.locator("main")
    const btn = (n: string | RegExp) =>
      page.getByRole("button", { name: n }).first()
    const lnk = (n: string | RegExp) =>
      page.getByRole("link", { name: n }).first()
    const see = (t: string | RegExp, o?: { timeout: number }) =>
      expect(page.getByText(t).first()).toBeVisible(o)
    const noB = async (...ns: string[]) => {
      for (const n of ns) await expect(btn(n)).toHaveCount(0)
    }
    const getG = (id: string) => reqJ<GD>("GET", `/collab/goals/${id}`, mgr)
    const goals = () =>
      reqJ<{ id: string; title: string }[]>("GET", "/collab/goals", mgr)
    const lang = (l: "en" | "zh-CN") =>
      page.getByTestId(`language-switch-${l}`).click()
    const ask = async (q: string) => {
      const box = page.getByLabel("发给助手的消息")
      await box.fill(q)
      await box.press("Enter")
    }
    const approve = async (c: string, u: string) => {
      await setup.open(page, c, u)
      await page.getByTestId("collab-open-approvals-btn").click()
      await btn("同意").click()
      await see("已更新确认结果")
    }
    const sendDraft = async (q: string, m: string | RegExp, n = 1) => {
      const drafts = page.locator('a[href*="draft="]')
      await ask(q)
      await expect(drafts).toHaveCount(n, t20)
      await see(m)
      if (n === 1)
        expect(
          (await goals()).some((g) => g.title === "Q1 核心网关"),
        ).toBeFalsy()
      await drafts.last().click()
      await expect(page).toHaveURL(/\/plan\/schedule\?draft=/)
      const fix =
        "Q1 核心网关|网关改造|低优存量|旧模块|联调补位|合成测试员工|合成需求经理|新目标|拆|协作方案确认|释放|补位|跨目标置换"
      if (n !== 1) await see("联动提议组 · 2 项")
      if (n !== 2) {
        await lang("en")
        await expectEnglishCopy(main, { allow: fix.split("|") })
        await lang("zh-CN")
      }
      await btn("提交协作提议").click()
      await see("已提交协作提议")
    }

    const railLink = (name: string) =>
      page.getByTestId("app-rail").getByRole("link", { name, exact: true })
    await setup.open(page, "A", "/")
    await expect(page).toHaveURL(/\/assistant/)
    const collabNav = await page
      .locator("#workspace-navigation a")
      .allTextContents()
    expect(collabNav.some((t) => t.includes("AI 助手"))).toBeTruthy()
    expect(collabNav.some((t) => t.includes("目标与协作"))).toBeFalsy()
    await page.goto("/inbox")
    await railLink("规划").click()
    await expect(page).toHaveURL(/\/plan\/schedule/)
    const planNav = await page
      .locator("#workspace-navigation a")
      .allTextContents()
    expect(planNav.findIndex((t) => t.includes("排期"))).toBeLessThan(
      planNav.findIndex((t) => t.includes("目标")),
    )
    await railLink("协同").click()
    await expect(page).toHaveURL(/\/assistant/)
    await sendDraft("规划 Q1 核心网关", "新建目标与工作拆分", 1)
    await approve("C", "/collab")
    const g1 = (await goals()).find((g) => g.title === "Q1 核心网关")
    if (!g1) throw new Error("Missing g1")
    g1Id = g1.id
    const g1i = await getG(g1Id)
    shiftWorkIds = g1i.works.map((w) => w.id)
    expect(g1i.works.some((w) => w.title === "网关改造")).toBeTruthy()
    const hasC25 = (c: Record<string, unknown>) =>
      c.employee_id === empC.id &&
      c.allocation_percent === 25 &&
      c.status === "active"
    expect(g1i.commitments.some(hasC25)).toBeTruthy()

    await setup.open(page, "A", "/assistant")
    await sendDraft("跨目标置换", /跨目标联动置换/, 2)
    await setup.open(page, "C", `/collab?goal=${g1Id}`)
    await page.getByTestId("collab-open-approvals-btn").click()
    await btn("拒绝").click()
    const priv = "私有原因：优先故障"
    await page.getByLabel("拒绝理由（选填）").fill(priv)
    await btn("确认拒绝").click()
    await see("未生效", t20)
    expect(
      (await getG(g1Id)).works.some((w) => w.title === "联调补位"),
    ).toBeFalsy()
    const hasLow = async () =>
      (await getG(g2.id)).commitments.some(
        (c) => c.id === cLowId && c.status === "active",
      )
    expect(await hasLow()).toBeTruthy()
    await setup.open(page, "A", `/collab?goal=${g2.id}`)
    await page.getByTestId("collab-open-approvals-btn").click()
    await see("未生效")
    await expect(main).not.toContainText(priv)

    await setup.open(page, "A", "/assistant")
    await sendDraft("再次跨目标", /跨目标联动置换/, 3)
    // R3-B6: verify collaboration approval card renders cleanly in English without raw i18n keys.
    await setup.open(page, "C", `/collab?goal=${g1Id}`)
    await lang("en")
    await page.getByTestId("collab-open-approvals-btn").click()
    await expect(
      page.getByRole("heading", { name: "Pending My Confirmation" }),
    ).toBeVisible()
    const enApprovalCard = page.locator("[data-patch-id]").first()
    await expect(enApprovalCard).toBeVisible()
    await expect(
      enApprovalCard.getByRole("button", { name: "Approve", exact: true }),
    ).toBeVisible()
    await expect(
      enApprovalCard.getByRole("button", { name: "Reject", exact: true }),
    ).toBeVisible()
    await expect(enApprovalCard).not.toContainText(RAW_KEY_RE)
    await expectEnglishCopy(enApprovalCard, {
      allow: [
        empB.display_name,
        empC.display_name,
        "合成需求经理",
        "合成测试员工",
        "Q1 核心网关",
        "低优存量",
        "旧模块",
        "联调补位",
        "释放",
        "补位",
        "跨目标置换",
      ],
    })
    const zhSaved = page.waitForResponse(
      (r) =>
        r.url().includes("/users/me/preferences") &&
        r.request().method() === "PATCH" &&
        r.ok(),
    )
    await lang("zh-CN")
    await zhSaved
    await expect(page.getByTestId("collab-open-approvals-btn")).toBeVisible()
    await btn("同意").click()
    await see("已更新确认结果")
    expect(
      (await getG(g1Id)).works.some((w) => w.title === "联调补位"),
    ).toBeFalsy()
    expect(await hasLow()).toBeTruthy()
    await approve("C", `/collab?goal=${g2.id}`)
    const g1Done = await getG(g1Id)
    shiftWorkIds = g1Done.works.map((w) => w.id)
    expect(g1Done.works.some((w) => w.title === "联调补位")).toBeTruthy()
    expect(await hasLow()).toBeFalsy()

    await setup.open(page, "C", "/capacity?tab=mine")
    await expect(btn("请假")).toBeEnabled()
    await expect(btn("申请调整")).toBeEnabled()
    await setup.open(page, "A", "/capacity?tab=outgoing")
    await expect(page).toHaveURL(/\/plan\/schedule/)
    await expectChineseCopy(main, [
      "Q1",
      "API",
      empB.display_name,
      empC.display_name,
    ])
    for (const legacyUrl of [
      "/capacity?tab=incoming",
      "/capacity?tab=projects",
      "/capacity?tab=borrows",
    ]) {
      await page.goto(legacyUrl)
      await expect(page).toHaveURL(/\/plan\/schedule/)
    }
    await page.goto("/reviews?type=demand")
    await expect(page.getByRole("link", { name: /^全部/ })).toHaveAttribute(
      "aria-current",
      "page",
    )
    await page.goto("/reviews?type=borrow")
    await expect(page.getByRole("link", { name: /^全部/ })).toHaveAttribute(
      "aria-current",
      "page",
    )
    await page.goto("/reviews?type=workload")
    await expect(page.getByRole("link", { name: /^负荷调整/ })).toHaveAttribute(
      "aria-current",
      "page",
    )

    await reqJ("PATCH", "/api/v1/users/me/preferences", mgr, {
      preferred_locale: "en",
    })
    await reqJ("POST", "/capacity/unavailability", cTok, {
      employee_id: empC.id,
      start_date: d.mon,
      end_date: d.fri,
    })
    type Ib = { data: { id: string; message: string }[] }
    const poll = () =>
      reqJ<Ib>("GET", "/me/inbox", mgr).then(
        (r) =>
          r.data.find((i) => i.message.includes(`collab_goal=${g1Id}`)) ?? null,
      )
    let expectedTok = ""
    await expect
      .poll(
        async () => {
          const hit = await poll()
          expectedTok = hit?.message.match(/rt_event=([^\s]+)/)?.[1] ?? ""
          return expectedTok
        },
        { timeout: 25000 },
      )
      .not.toBe("")
    expect(expectedTok).toMatch(/^[0-9a-f]{16}$/i)
    await page.goto("/inbox")
    await lang("en")
    await btn(/Collaboration goal.*Q1 核心网关/i).click()
    const pane = page.locator('[aria-label="Message details"]')
    const iAllow = [empC.display_name, "Q1 核心网关", "网关改造", "联调补位"]
    await expectEnglishCopy(pane, { allow: iAllow })
    await expect(pane).not.toContainText("/assistant?collab_goal=")
    await lnk("Reschedule in Assistant").click()
    await expect(page).toHaveURL(/\/assistant\?collab_goal=.*rt_event=/)
    const u = new URL(page.url())
    const pRt = (defaultParseSearch(u.search) as Record<string, unknown>)
      .rt_event
    const tok = readRtEvent(pRt, u.search) ?? ""
    expect(tok).toBe(expectedTok)
    await expectEnglishCopy(
      page.getByRole("region", { name: "Collaboration alert context" }),
    )
    const beforeRt = snapshot(await getG(g1Id))
    const beforeTurns = rtTurns
    const waitStarted = armHold()
    await btn("Start Minimal Reschedule").click()
    await waitStarted
    await expect(btn("Start Minimal Reschedule")).toBeDisabled()
    await lnk("AI Assistant").click()
    await expect(page).not.toHaveURL(/collab_goal=/)
    await page.goBack()
    await expect(page).toHaveURL(/\/assistant\?collab_goal=.*rt_event=/)
    await expect(btn("Start Minimal Reschedule")).toBeDisabled()
    releaseRt()
    await see("Drafted reschedule card", t20)
    await expect(btn("Start Minimal Reschedule")).toBeEnabled(t20)
    expect(rtTurns).toBe(beforeTurns + 1)
    await expectEnglishCopy(
      page.getByRole("region", {
        name: "Collaboration Plan Confirmation: Q1 核心网关",
      }),
      { allow: [empC.display_name, "Q1 核心网关", "网关改造", "联调补位"] },
    )
    expect(seen[0]?.args).toEqual({
      goal_id: g1Id,
      include_patches: true,
      rt_event: expectedTok,
    })
    expect(rtTool?.rt_feedback_context).toMatchObject({
      goal_id: g1Id,
      rt_event: expectedTok,
      read_only: true,
    })
    expect(snapshot(await getG(g1Id))).toEqual(beforeRt)

    await lang("zh-CN")
    await expectChineseCopy(
      page.getByRole("region", { name: "协作排期预警上下文" }),
    )
    await expect(btn("一键发起最小扰动重排")).toBeEnabled(t20)
    failNextRt = true
    await btn("一键发起最小扰动重排").click()
    await see("模型服务暂时不可用", t20)

    await page.evaluate(
      ([t, i]) =>
        Object.assign(localStorage, { access_token: t, current_org_id: i }),
      [adm, orgId],
    )
    await page.goto(`/assistant?collab_goal=${g1Id}&rt_event=${tok}`)
    await see(/当前管理员账号未绑定员工档案/)
    await expect(lnk("前往目标与协作")).toHaveAttribute(
      "href",
      /\/plan\/schedule/,
    )
    await noB("一键发起最小扰动重排")
    await expect(page.getByLabel("发给管理助手的消息")).toHaveValue("")
    await expect(page.locator("body")).not.toContainText(GRAPH_RE)
    await expect(page.locator("body")).not.toContainText(RAW_KEY_RE)
    expect(errs).toEqual([])
  } finally {
    await new Promise<void>((r) => llm.close(() => r()))
  }
})
