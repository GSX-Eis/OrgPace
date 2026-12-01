import { createServer } from "node:http"
import { networkInterfaces } from "node:os"
import { expect, test } from "@playwright/test"
import type { EmployeeAccount } from "../src/client"
import { expectChineseCopy, expectEnglishCopy, RAW_KEY_RE } from "./utils/copy"
import { setupProjectManagers } from "./utils/projects"

test.use({ storageState: { cookies: [], origins: [] } })

const GRAPH_TERM_RE = /\b(WorldGraph|GraphPatch|RelationEdge|CommitmentEdge)\b/i
const ZERO_UUID = "00000000-0000-0000-0000-000000000000"

function nextMondayDates() {
  const d = new Date()
  d.setUTCHours(0, 0, 0, 0)
  d.setUTCDate(d.getUTCDate() + ((8 - d.getUTCDay()) % 7 || 7))
  const iso = (off: number) =>
    new Date(d.getTime() + off * 86400e3).toISOString().slice(0, 10)
  return { mon: iso(0), tue: iso(1), fri: iso(4), w2Fri: iso(11) }
}

const mkWorkOps = (
  goalId: string,
  personId: string,
  title: string,
  dates: { mon: string; fri: string },
  pct: number,
  workId = crypto.randomUUID(),
) => [
  {
    op: "add_work",
    work: {
      work_id: workId,
      goal_id: goalId,
      title,
      deliverable: "OK",
      window_start: dates.mon,
      window_end: dates.fri,
      work_kind: "execution",
      headcount: 1,
      allocation_percent: pct,
    },
  },
  {
    op: "upsert_commitment",
    commitment: {
      commitment_id: crypto.randomUUID(),
      person_id: personId,
      work_id: workId,
      allocation_percent: pct,
      start_date: dates.mon,
      end_date: dates.fri,
      role_in_work: "execution",
    },
  },
]

const sseTool = (id: string, fn: string, args: Record<string, unknown>) =>
  `data: ${JSON.stringify({ id: "cm", object: "chat.completion.chunk", choices: [{ index: 0, delta: { role: "assistant", content: null, tool_calls: [{ index: 0, id, type: "function", function: { name: "coordination", arguments: JSON.stringify({ function: fn, arguments: args }) } }] }, finish_reason: "tool_calls" }] })}\n\ndata: [DONE]\n\n`
const sseText = (text: string) =>
  `data: ${JSON.stringify({ id: "cm", object: "chat.completion.chunk", choices: [{ index: 0, delta: { role: "assistant", content: text }, finish_reason: "stop" }] })}\n\ndata: [DONE]\n\n`

test("bilingual phase4 cutover: SpacePanel, new_goal card, cross-goal patch_group, legacy archive, and RT reschedule", async ({
  page,
  request,
  baseURL,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const setup = await setupProjectManagers(request)
  const call = async <T>(
    method: "GET" | "POST" | "PUT" | "PATCH",
    path: string,
    token: string,
    data?: unknown,
  ): Promise<T> => {
    const url = path.startsWith("/api") ? path : `${setup.base}${path}`
    const res = await page.request.fetch(url, {
      method,
      headers: { Authorization: `Bearer ${token}` },
      data,
    })
    expect(res.ok(), `${method} ${url} -> ${res.status()}`).toBeTruthy()
    return (await res.json()) as T
  }
  const accts = setup.accounts as EmployeeAccount[]
  const empB = accts.find((a) => a.employee_code === "B")
  const empC = accts.find((a) => a.employee_code === "C")
  if (!empB?.account || !empC?.department) throw new Error("Missing B/C")
  const dates = nextMondayDates()
  await call("PUT", "/collab/settings", setup.adminToken, {
    visibility_mode: "open",
    approval_mode: "direct_consent",
  })
  await call("POST", "/role-grants", setup.adminToken, {
    user_id: empB.account.user_id,
    role: "dept_manager",
    department_id: empC.department.id,
  })
  await call("PUT", "/capacity/weeks", setup.targetManagerToken, {
    start_week: dates.mon,
    end_week: dates.mon,
    items: [{ employee_id: empC.id, other_percent: 20 }],
  })

  const newWorkId = crypto.randomUUID()
  let activeGoalId = ""
  let shiftWorkId = ""
  const seenTools: Array<{ fn: string; args: Record<string, unknown> }> = []
  const seenUsers: string[] = []
  const llm = createServer(async (req, res) => {
    let raw = ""
    for await (const chunk of req) raw += chunk
    const msgs = JSON.parse(raw).messages as Array<{
      role: string
      content?: string | Array<{ text?: string }>
    }>
    const lastUser = msgs.filter((m) => m.role === "user").pop()?.content
    const userText = Array.isArray(lastUser)
      ? lastUser.map((p) => p.text ?? "").join(" ")
      : String(lastUser ?? "")
    seenUsers.push(userText)
    const toolCount = msgs.filter((m) => m.role === "tool").length
    res.writeHead(200, { "Content-Type": "text/event-stream" })
    if (!activeGoalId) {
      res.end(
        toolCount > 0
          ? sseText("已生成「Q1 核心网关上线」新目标与工作拆分草案。")
          : sseTool("tc_ng", "submit_patch_for_confirmation", {
              new_goal: {
                title: "Q1 核心网关上线",
                description: "对话一步拆活",
                target_start: dates.mon,
                target_end: dates.w2Fri,
                priority: 80,
              },
              note: "新建目标草案",
              ops: mkWorkOps(
                ZERO_UUID,
                empC.id,
                "网关改造",
                dates,
                25,
                newWorkId,
              ),
            }),
      )
      return
    }
    const rtTok = userText.match(/alert ref ([^\s)]+)|预警编号 ([^\s）]+)/)
    const tok = rtTok?.[1] ?? rtTok?.[2]
    if (toolCount === 0) {
      const args = {
        goal_id: activeGoalId,
        include_patches: true,
        ...(tok ? { rt_event: tok } : {}),
      }
      seenTools.push({ fn: "inspect_graph", args })
      res.end(sseTool("tc_ig", "inspect_graph", args))
    } else if (toolCount === 1) {
      const args = {
        goal_id: activeGoalId,
        note: "Shift work window by 7 days",
        ops: [
          {
            op: "shift_work_window",
            work_id: shiftWorkId,
            delta_days: 7,
            shift_commitments: true,
          },
        ],
      }
      seenTools.push({ fn: "submit_patch_for_confirmation", args })
      res.end(sseTool("tc_rt", "submit_patch_for_confirmation", args))
    } else {
      res.end(sseText("Drafted a minimal-disruption reschedule card."))
    }
  })
  await new Promise<void>((r) => llm.listen(0, "0.0.0.0", r))
  try {
    const addr = llm.address()
    if (!addr || typeof addr === "string") throw new Error("Missing LLM port")
    const ip = Object.values(networkInterfaces())
      .flat()
      .find((n) => n?.family === "IPv4" && !n.internal)?.address
    const host =
      process.env.MODEL_TEST_HOST ??
      (!baseURL || /localhost|127\.0\.0\.1/.test(baseURL)
        ? "localhost"
        : (ip ?? "playwright"))
    await call("PUT", "/model-setting", setup.adminToken, {
      enabled: true,
      kind: "openai_compatible",
      provider: "openai-compatible",
      model: "synthetic",
      base_url: `http://${host}:${addr.port}/v1`,
      api_key: "k",
    })

    // 1) SpacePanel cutover + new_goal one-shot draft card + confirmation
    await setup.open(page, "A", "/assistant")
    const spaceNav = page.getByRole("navigation", { name: "空间导航" })
    const collabLink = spaceNav.getByRole("link", { name: "目标与协作" })
    const aiLink = spaceNav.getByRole("link", { name: "AI 助手" })
    await expect(collabLink).toBeVisible()
    await expect(aiLink).toBeVisible()
    const cBox = await collabLink.boundingBox()
    const aBox = await aiLink.boundingBox()
    expect(cBox && aBox && cBox.y < aBox.y).toBeTruthy()
    const input = page.locator("textarea").first()
    await input.fill("帮我新建目标 Q1 核心网关上线 并拆出 网关改造")
    await input.press("Enter")
    await expect(page.getByText("新建目标与工作拆分")).toBeVisible({
      timeout: 20000,
    })
    await expectChineseCopy(page.locator("main"), [], ["Q1"])
    const chatText = (await page.locator("main").textContent()) ?? ""
    expect(chatText).not.toMatch(GRAPH_TERM_RE)
    expect(chatText).not.toMatch(RAW_KEY_RE)

    await page.locator('a[href*="/collab?draft="]').first().click()
    await expect(page).toHaveURL(/\/collab\?draft=/)
    const draftRegion = page.getByRole("region", { name: "助手协作方案草稿" })
    await expect(draftRegion.getByText("新建目标草稿")).toBeVisible()
    await draftRegion.getByRole("button", { name: "提交协作提议" }).click()
    await expect(page.getByText("新建目标草稿").first()).toBeVisible({
      timeout: 15000,
    })

    await setup.open(page, "C", "/collab")
    await page.getByRole("tab", { name: /待确认/ }).click()
    await expect(page.getByText("新建目标草稿")).toBeVisible()
    await page.getByRole("button", { name: "同意" }).first().click()
    await expect(
      page.getByRole("button", { name: /Q1 核心网关上线/ }),
    ).toBeVisible({ timeout: 10000 })

    // 2) Cross-Goal patch_group_id private reject rollback + atomic confirm
    const goals = await call<Array<{ id: string; title: string }>>(
      "GET",
      "/collab/goals",
      setup.managerToken,
    )
    const g1 = goals.find((g) => g.title === "Q1 核心网关上线")
    if (!g1) throw new Error("Missing goal g1")
    activeGoalId = g1.id
    const g1Detail = await call<{ works: Array<{ id: string }> }>(
      "GET",
      `/collab/goals/${g1.id}`,
      setup.managerToken,
    )
    shiftWorkId = g1Detail.works[0]?.id ?? newWorkId
    const g2 = await call<{ id: string }>(
      "POST",
      "/collab/goals",
      setup.managerToken,
      {
        title: "跨目标联调备援",
        description: "验证跨目标原子置换",
        target_start: dates.mon,
        target_end: dates.w2Fri,
        priority: 60,
      },
    )
    const mkMembers = (tag: string) => [
      {
        goal_id: g1.id,
        note: `G1-${tag}`,
        ops: mkWorkOps(g1.id, empC.id, `G1-${tag}`, dates, 10),
      },
      {
        goal_id: g2.id,
        note: `G2-${tag}`,
        ops: mkWorkOps(g2.id, empC.id, `G2-${tag}`, dates, 10),
      },
    ]

    const grpRej = await call<{ patch_group_id: string }>(
      "POST",
      "/collab/patch-groups",
      setup.managerToken,
      { members: mkMembers("回滚"), allow_elastic: false },
    )
    await setup.open(page, "C", `/collab?goal=${g1.id}`)
    await page.getByRole("tab", { name: /待确认/ }).click()
    await expect(page.getByText("联动提议组 · 2 项").first()).toBeVisible()
    await page.getByRole("button", { name: "拒绝" }).first().click()
    const privateReason = "个人私有原因：优先线上故障"
    await page.getByLabel("拒绝理由（选填）").fill(privateReason)
    await page.getByRole("button", { name: "确认拒绝" }).click()
    await expect(page.getByText("未生效").first()).toBeVisible({
      timeout: 10000,
    })
    const grpStatus = async (id: string) =>
      (
        await call<{ patches: Array<{ status: string }> }>(
          "GET",
          `/collab/patch-groups/${id}`,
          setup.managerToken,
        )
      ).patches
    expect(
      (await grpStatus(grpRej.patch_group_id)).every(
        (p) => p.status === "failed",
      ),
    ).toBeTruthy()
    await setup.open(page, "A", `/collab?goal=${g2.id}`)
    await page.getByRole("tab", { name: /待确认/ }).click()
    await expect(page.getByText("未生效").first()).toBeVisible()
    expect((await page.locator("main").textContent()) ?? "").not.toContain(
      privateReason,
    )

    const grpOk = await call<{
      patch_group_id: string
      patches: Array<{ id: string }>
    }>("POST", "/collab/patch-groups", setup.managerToken, {
      members: mkMembers("生效"),
      allow_elastic: false,
    })

    // 3) Personal workload writable (/capacity?tab=mine) & legacy read-only archive (zh-CN + en)
    await setup.open(page, "C", "/capacity?tab=mine")
    await expect(page.getByRole("button", { name: "请假" })).toBeEnabled()
    await expect(page.getByRole("button", { name: "申请调整" })).toBeEnabled()
    const cToken = await page.evaluate(
      () => localStorage.getItem("access_token") ?? "",
    )
    for (const p of grpOk.patches) {
      await call("POST", `/collab/patches/${p.id}/decide`, cToken, {
        decision: "approved",
      })
    }
    expect(
      (await grpStatus(grpOk.patch_group_id)).every(
        (p) => p.status === "committed",
      ),
    ).toBeTruthy()

    await setup.open(page, "A", "/capacity?tab=outgoing")
    await expect(page.getByText("旧版部门需求协同已归档为只读")).toBeVisible()
    await expect(
      page.getByRole("link", { name: "前往协作工作台" }),
    ).toHaveAttribute("href", /\/collab/)
    await expect(page.getByRole("button", { name: "新建需求" })).toHaveCount(0)
    await page.getByTestId("language-switch-en").click()
    await expect(page.locator("html")).toHaveAttribute("lang", "en")
    await expect(
      page.getByText("Legacy department demands are archived (read-only)"),
    ).toBeVisible()
    await expect(page.getByRole("button", { name: "New Demand" })).toHaveCount(
      0,
    )
    await page.goto("/capacity?tab=projects")
    await expect(page.getByRole("button", { name: "New Project" })).toHaveCount(
      0,
    )

    // 4) RT Feedback leave alert -> English inbox -> /assistant?collab_goal=...&rt_event=...
    await call("PATCH", "/api/v1/users/me/preferences", setup.managerToken, {
      preferred_locale: "en",
    })
    await call("POST", "/capacity/unavailability", cToken, {
      employee_id: empC.id,
      start_date: dates.mon,
      end_date: dates.tue,
    })
    await expect
      .poll(
        async () =>
          (
            await call<{ data: Array<{ id: string; message: string }> }>(
              "GET",
              "/me/inbox",
              setup.managerToken,
            )
          ).data.find((i) => i.message.includes(`collab_goal=${g1.id}`))?.id ??
          null,
        { timeout: 25000, intervals: [500, 1000, 1500] },
      )
      .not.toBeNull()

    await page.goto("/inbox")
    await page.getByTestId("language-switch-en").click()
    await expect(page.locator("html")).toHaveAttribute("lang", "en")
    await page
      .getByRole("button", { name: /Collaboration goal.*Q1 核心网关上线/i })
      .first()
      .click()
    const detailPane = page.locator('[aria-label="Message details"]')
    await expectEnglishCopy(detailPane, {
      allow: [empC.display_name, g1.title],
    })
    const inboxText = (await detailPane.textContent()) ?? ""
    expect(inboxText).not.toContain("/assistant?collab_goal=")
    expect(inboxText).not.toMatch(RAW_KEY_RE)

    await page.getByRole("link", { name: "Reschedule in Assistant" }).click()
    await expect(page).toHaveURL(/\/assistant\?collab_goal=.*rt_event=/)
    const banner = page.getByRole("region", {
      name: "Collaboration alert context",
    })
    await banner
      .getByRole("button", { name: "Start Minimal Reschedule" })
      .click()
    await expect(
      page.getByText("Drafted a minimal-disruption reschedule card"),
    ).toBeVisible({ timeout: 20000 })
    expect(
      seenTools.find((c) => c.fn === "inspect_graph")?.args.rt_event,
      `Missing rt_event; userTexts=${JSON.stringify(seenUsers)}`,
    ).toBeTruthy()
    await expect(
      page.locator('a[href*="/collab?draft="]').first(),
    ).toBeVisible()
  } finally {
    await new Promise<void>((r) => llm.close(() => r()))
  }
})
