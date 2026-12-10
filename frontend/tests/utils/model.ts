import { createServer } from "node:http"
import { networkInterfaces } from "node:os"
import { test as base, expect, type Page } from "@playwright/test"

export { expect } from "@playwright/test"
export const jiraTestUrl =
  process.env.JIRA_TEST_URL ?? "http://mock-jira:8080/demo-org"

export const dictionaryDefinitions = [
  {
    key: "synthetic",
    name: "合成能力",
    category: "工程",
    description: "合成能力说明",
    level_rubric: {
      levels: [{ key: "basic", label: "基础", description: "在指导下完成" }],
    },
  },
]

const COPILOT_ANSWERS: ReadonlyArray<[string, string]> = [
  [
    "E8 部门经理可见范围",
    "部门经理（E8）仅可查看获授权部门及其全部下级部门成员的画像与证据，restricted 受限自述按服务端 Principal 权限计算隔离。",
  ],
  [
    "绩效、薪酬或晋升",
    "正式画像仅用于跨部门协同找人，严禁用于绩效考核、薪酬定级或晋升判断。",
  ],
  [
    "无需审批 (E51)",
    "免经理确认由本人确认后发布为「暂定」；无需审批（E51）仅按显式开启的类别生效并触发高风险二次确认。",
  ],
]

function onboardingCopilotReply(lastRaw: string): string | undefined {
  return COPILOT_ANSWERS.find(([needle]) => lastRaw.includes(needle))?.[1]
}

function onboardingChangeSetItems(lastRaw: string) {
  if (
    lastRaw.includes("apply_capability_template") &&
    lastRaw.includes("tech-rnd")
  ) {
    return [
      {
        function: "apply_capability_template",
        args: { template_id: "tech-rnd" },
      },
      {
        function: "update_employee_fields",
        args: { fields: ["job_family", "work_location"] },
      },
    ]
  }
  if (lastRaw.includes("最小试点团队")) {
    return [
      {
        function: "draft_roster_from_material",
        args: {
          materials: [{ attachment_id: null, label: "试点团队花名册" }],
          rows: [
            {
              action: "onboard",
              employee_code: "PT001",
              display_name: "试点研发一",
              department: "研发部",
              email: `pt1-${crypto.randomUUID()}@example.com`,
            },
            {
              action: "onboard",
              employee_code: "PT002",
              display_name: "试点研发二",
              department: "研发部",
              email: `pt2-${crypto.randomUUID()}@example.com`,
            },
            {
              action: "onboard",
              employee_code: "PT003",
              display_name: "试点交付一",
              department: "产品交付部",
              email: `pt3-${crypto.randomUUID()}@example.com`,
            },
            {
              action: "onboard",
              employee_code: "PT004",
              display_name: "试点交付二",
              department: "产品交付部",
              email: `pt4-${crypto.randomUUID()}@example.com`,
            },
          ],
        },
      },
    ]
  }
  if (lastRaw.includes("签发首批账号")) {
    return [{ function: "issue_accounts", args: { regenerate_pending: false } }]
  }
  if (lastRaw.includes("轻量敏捷协作")) {
    return [
      {
        function: "update_approval_policy",
        args: { require_manager: false, owner_review_days: 7 },
      },
      {
        function: "update_capacity_settings",
        args: { enabled: true, default_allocation_cap_percent: 75 },
      },
      {
        function: "update_collab_settings",
        args: {
          visibility_mode: "open",
          approval_mode: "direct_consent",
        },
      },
    ]
  }
  return undefined
}

// The worker calls this local transport; no external model is used in E2E.
export const test = base.extend<{ modelUrl: string }>({
  modelUrl: async ({ baseURL }, use) => {
    let botRequestId: string | undefined
    const server = createServer(async (req, res) => {
      let raw = ""
      for await (const chunk of req) raw += chunk
      const request = JSON.parse(raw)
      const last = request.messages.at(-1)
      if (
        request.tools?.some(
          (tool: { function: { name: string } }) =>
            tool.function.name === "get_my_requests",
        ) &&
        last?.role === "user" &&
        JSON.stringify(last).includes("工作总结")
      ) {
        expect(raw).toContain("我独立完成订单接口设计与联调")
      }
      const toolNames: string[] =
        request.tools?.map(
          (tool: { function: { name: string } }) => tool.function.name,
        ) ?? []
      const admin = toolNames.includes("propose_changes")
      const chat = toolNames.includes("get_my_requests") || admin
      const drafting = toolNames.includes("submit_draft")
      const departmentDefaults = toolNames.includes(
        "submit_department_capabilities",
      )
      if (toolNames.length && !chat && !drafting && !departmentDefaults) {
        res.writeHead(400).end("Unsupported fake model tool")
        return
      }
      if (chat && !admin && last?.role === "tool") {
        const result = JSON.parse(last.content)
        if (result.data) {
          botRequestId = result.data.find(
            (row: { status: string }) =>
              row.status === "draft" || row.status === "pending_owner",
          )?.id
        }
      }
      const toolResult = last?.role === "tool" || !toolNames.length
      const jiraRequest =
        admin &&
        request.messages.some(
          (message: { role: string; content: unknown }) =>
            message.role === "user" &&
            JSON.stringify(message.content).includes("修改 Jira 站点"),
        )
      const jiraSecret =
        jiraRequest &&
        toolResult &&
        JSON.stringify(last.content).includes("changes")
      if (jiraRequest) expect(raw).not.toContain("mock-cloud-token")
      const previewId =
        chat && !admin && last?.role === "tool"
          ? JSON.parse(last.content).status === "draft"
            ? JSON.parse(last.content).id
            : undefined
          : undefined
      const lastRaw = JSON.stringify(last)
      const copilotReply =
        admin && !toolResult ? onboardingCopilotReply(lastRaw) : undefined
      const finish =
        (toolResult && !jiraSecret && !previewId) || copilotReply !== undefined
      const content = request.messages.find(
        (m: { role: string }) => m.role === "user",
      ).content
      const body = (
        drafting
          ? JSON.parse(typeof content === "string" ? content : content[0].text)
          : { capabilities: [], records: [] }
      ) as {
        capabilities: { key: string; levels: { key: string }[] }[]
        records: { ref: string }[]
      }
      const items =
        body.records.length && body.capabilities[0]?.levels.length
          ? [
              {
                capability_key: body.capabilities[0].key,
                statement: "合成模型能力建议",
                level: body.capabilities[0].levels[0].key,
                evidence: body.records.map((r) => r.ref),
                explanation: "合成工作记录",
                uncertainty: "需要本人确认",
              },
            ]
          : []
      res.writeHead(200, { "Content-Type": "text/event-stream" })
      const chunk = {
        id: "synthetic-completion",
        object: "chat.completion.chunk",
        created: 1,
        model: request.model,
        choices: [
          {
            index: 0,
            delta: finish
              ? {
                  role: "assistant",
                  content:
                    copilotReply ??
                    (admin
                      ? "请核对确认卡，点击后才生效。"
                      : chat
                        ? "已提交"
                        : "已完成"),
                }
              : {
                  role: "assistant",
                  tool_calls: [
                    {
                      index: 0,
                      id: `synthetic-${crypto.randomUUID()}`,
                      type: "function",
                      function: {
                        name: admin
                          ? "propose_changes"
                          : chat
                            ? previewId
                              ? "preview_request"
                              : JSON.stringify(last).includes("补充")
                                ? "draft_update_request"
                                : "get_my_requests"
                            : departmentDefaults
                              ? "submit_department_capabilities"
                              : "submit_draft",
                        arguments: JSON.stringify(
                          admin
                            ? {
                                items: [
                                  {
                                    function: JSON.stringify(last).includes(
                                      "重置密码",
                                    )
                                      ? "reset_password"
                                      : JSON.stringify(last).includes(
                                            "办理离职",
                                          )
                                        ? "offboard_employees"
                                        : JSON.stringify(last).includes(
                                              "打开自动起草",
                                            )
                                          ? "set_auto_drafting"
                                          : JSON.stringify(last).includes(
                                                "关闭经理确认",
                                              )
                                            ? "update_approval_policy"
                                            : JSON.stringify(last).includes(
                                                  "修改能力说明",
                                                )
                                              ? "update_capability_dictionary"
                                              : "update_update_settings",
                                    args: JSON.stringify(last).includes(
                                      "重置密码",
                                    )
                                      ? {
                                          user_id: JSON.stringify(last).match(
                                            /[0-9a-f]{8}-[0-9a-f-]{27,}/,
                                          )?.[0],
                                        }
                                      : JSON.stringify(last).includes(
                                            "办理离职",
                                          )
                                        ? {
                                            employee_ids: [
                                              JSON.stringify(last).match(
                                                /[0-9a-f]{8}-[0-9a-f-]{27,}/,
                                              )?.[0],
                                            ],
                                          }
                                        : JSON.stringify(last).includes(
                                              "打开自动起草",
                                            )
                                          ? {
                                              enabled: true,
                                            }
                                          : JSON.stringify(last).includes(
                                                "关闭经理确认",
                                              )
                                            ? { require_manager: false }
                                            : JSON.stringify(last).includes(
                                                  "修改能力说明",
                                                )
                                              ? {
                                                  definitions:
                                                    dictionaryDefinitions.map(
                                                      (definition) => ({
                                                        ...definition,
                                                        description:
                                                          "助手修改后的能力说明",
                                                      }),
                                                    ),
                                                  expected_version: 1,
                                                  redraft: false,
                                                }
                                              : {
                                                  reminder_schedule: "yearly",
                                                  stale_after_months: 36,
                                                },
                                  },
                                ],
                              }
                            : chat
                              ? previewId
                                ? { request_id: previewId }
                                : JSON.stringify(last).includes("补充")
                                  ? {
                                      ...(botRequestId
                                        ? { request_id: botRequestId }
                                        : {}),
                                      items: [
                                        {
                                          op: "add",
                                          capability_key: "automated_testing",
                                          statement: "我补充了一段合成项目经历",
                                          owner_statement:
                                            "本人完成了合成项目的验证",
                                        },
                                      ],
                                    }
                                  : {}
                              : departmentDefaults
                                ? { capability_keys: [] }
                                : { items },
                        ),
                      },
                    },
                  ],
                },
            finish_reason: null as string | null,
          },
        ],
      }
      const calls = chunk.choices[0].delta.tool_calls
      const onboardingItems =
        admin && !toolResult ? onboardingChangeSetItems(lastRaw) : undefined
      if (onboardingItems && calls?.[0]) {
        calls[0].function = {
          name: "propose_changes",
          arguments: JSON.stringify({ items: onboardingItems }),
        }
      }
      if (admin && !toolResult && JSON.stringify(last).includes("换模型")) {
        const tool = calls?.[0]
        if (tool) {
          tool.function = {
            name: "propose_changes",
            arguments: JSON.stringify({
              items: [
                {
                  function: "update_model_setting",
                  args: {
                    enabled: true,
                    kind: "openai_compatible",
                    provider: "openai-compatible",
                    model: "synthetic-updated",
                    base_url: `http://${req.headers.host}/v1`,
                  },
                },
              ],
            }),
          }
        }
      }
      if (jiraRequest && calls) {
        calls[0].id = jiraSecret ? "synthetic-secret" : "synthetic-jira"
        calls[0].function = {
          name: jiraSecret ? "request_secret_input" : "propose_changes",
          arguments: JSON.stringify(
            jiraSecret
              ? { function: "update_jira_connection", field: "secret" }
              : {
                  items: [
                    {
                      function: "update_jira_connection",
                      args: {
                        deployment: "cloud",
                        base_url: jiraTestUrl,
                        auth_type: "api_token",
                        username: "jira-admin@example.com",
                        start_date: "2026-01-01",
                      },
                    },
                  ],
                },
          ),
        }
      }
      if (
        admin &&
        !toolResult &&
        JSON.stringify(last).includes("导入工作记录")
      ) {
        const tool = chunk.choices[0].delta.tool_calls?.[0]
        if (tool) {
          tool.function.name = "request_file"
          tool.function.arguments = JSON.stringify({ kind: "work_csv" })
        }
      }
      if (
        admin &&
        !toolResult &&
        JSON.stringify(last).includes("导入能力词典")
      ) {
        const tool = chunk.choices[0].delta.tool_calls?.[0]
        if (tool) {
          const { level_rubric, ...definition } = dictionaryDefinitions[0]
          tool.function.name = "propose_changes"
          tool.function.arguments = JSON.stringify({
            items: [
              {
                function: "draft_dictionary_from_material",
                args: {
                  materials: [{ attachment_id: null, label: "词典材料.txt" }],
                  mode: "merge",
                  capabilities: [
                    { ...definition, levels: level_rubric.levels },
                  ],
                },
              },
            ],
          })
        }
      }
      if (admin && !toolResult && JSON.stringify(last).includes("导入名单")) {
        const tool = chunk.choices[0].delta.tool_calls?.[0]
        if (tool) {
          tool.function.name = "propose_changes"
          tool.function.arguments = JSON.stringify({
            items: [
              {
                function: "draft_roster_from_material",
                args: {
                  materials: [{ attachment_id: null, label: "人员材料" }],
                  rows: [1, 2, 3].map((n) => ({
                    action: "onboard",
                    employee_code: `34000${n}`,
                    display_name: `合成新人${n}`,
                    department: "研发/平台组",
                    email: `roster-${crypto.randomUUID()}@example.com`,
                  })),
                },
              },
            ],
          })
        }
      }
      const feishuRequest =
        admin &&
        request.messages.some(
          (message: { role: string; content: unknown }) =>
            message.role === "user" &&
            JSON.stringify(message.content).includes("连接飞书"),
        )
      if (feishuRequest) {
        expect(raw).not.toContain("sk-e2e-feishu-canary-283")
        if (!toolResult) {
          chunk.choices[0].delta.tool_calls = [
            {
              index: 0,
              id: "feishu-draft",
              type: "function",
              function: {
                name: "propose_changes",
                arguments: JSON.stringify({
                  items: [
                    {
                      function: "update_im_setting",
                      args: { enabled: true, email_auto_bind: false },
                    },
                  ],
                }),
              },
            },
            ...["app_id", "app_secret"].map((field, index) => ({
              index: index + 1,
              id: `feishu-${field}`,
              type: "function",
              function: {
                name: "request_secret_input",
                arguments: JSON.stringify({
                  function: "update_im_setting",
                  field,
                }),
              },
            })),
          ]
        }
      }
      res.write(`data: ${JSON.stringify(chunk)}\n\n`)
      const finished = {
        ...chunk,
        choices: [
          {
            index: 0,
            delta: {},
            finish_reason: finish ? "stop" : "tool_calls",
          },
        ],
      }
      res.end(`data: ${JSON.stringify(finished)}\n\ndata: [DONE]\n\n`)
    })
    await new Promise<void>((resolve) => server.listen(0, "0.0.0.0", resolve))
    const address = server.address()
    if (!address || typeof address === "string")
      throw new Error("Missing mock address")
    const host =
      process.env.MODEL_TEST_HOST ??
      (baseURL?.includes("backend:")
        ? Object.values(networkInterfaces())
            .flat()
            .find((network) => network?.family === "IPv4" && !network.internal)
            ?.address
        : "localhost")
    try {
      await use(`http://${host}:${address.port}/v1`)
    } finally {
      server.closeAllConnections()
      await new Promise<void>((resolve, reject) =>
        server.close((error) => (error ? reject(error) : resolve())),
      )
    }
  },
})

export async function configureModel(page: Page, modelUrl: string) {
  await page.getByLabel("模型类型").selectOption("openai_compatible")
  await page.getByLabel("启用模型").check()
  await page.getByLabel("模型名称", { exact: true }).fill("synthetic")
  await page.getByLabel(/base URL/).fill(modelUrl)
  await page.getByLabel("密钥", { exact: false }).first().fill("synthetic-key")
  await page.getByRole("button", { name: "保存", exact: true }).click()
  await expect(
    page.getByText("模型设置已保存。", { exact: true }),
  ).toBeVisible()
  await enableAutoDrafting(page)
}

export async function enableAutoDrafting(page: Page) {
  const token = await page.evaluate(() => localStorage.getItem("access_token"))
  const headers = { Authorization: `Bearer ${token}` }
  const memberships = await (
    await page.request.get("/api/v1/me/memberships", { headers })
  ).json()
  const current = await page.evaluate(() =>
    localStorage.getItem("current_org_id"),
  )
  const orgId = current ?? memberships[0].org.id
  expect(
    (
      await page.request.put(`/api/v1/orgs/${orgId}/drafting-settings`, {
        headers,
        data: { enabled: true },
      })
    ).ok(),
  ).toBeTruthy()
}
