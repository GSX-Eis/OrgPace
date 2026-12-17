import { equal } from "node:assert/strict"
import { test } from "node:test"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import "@/i18n"
import { ApprovalChain, ImpactPreview } from "./ImpactPreview"

const displaced = [
  {
    goal_id: "g1",
    project_name: "账单结算",
    is_critical_path: true,
    delay_workdays: 5,
    goal_owner_name: "SecretOwner",
    goal_owner_approval_missing: true,
    affected_employee_names: ["SecretEmp"],
  },
]
const render = (props: Record<string, unknown>) =>
  renderToStaticMarkup(createElement(ImpactPreview, props))

test("NERE-2781: ImpactPreview shows load and affected projects when not redacted", () => {
  const html = render({ load: { before: 55, after: 85 }, displaced })
  for (const text of [
    "55% → 85%",
    "赶工额度（71–100%）",
    "70% 常规配额",
    "账单结算",
    "关键路径",
    "预计延误 5 个工作日",
    "缺少项目负责人审批",
  ])
    equal(html.includes(text), true, text)
  equal(html.includes("redacted-impact"), false)
})

test("NERE-2781: redacted ImpactPreview shows the requester project, required percent, hint and only the visible rows", () => {
  const html = render({
    load: { before: 55, after: 105 },
    displaced,
    redacted: true,
    requesterProject: "请求方项目",
    requestedPercent: 30,
  })
  for (const text of [
    "请求方项目",
    "所需负荷 30%",
    "跨部门隐私保护",
    "55% → 105%",
    "账单结算",
    "关键路径",
    "预计延误 5 个工作日",
    "缺少项目负责人审批",
  ])
    equal(html.includes(text), true, text)
  for (const leak of ["SecretOwner", "SecretEmp"])
    equal(html.includes(leak), false, leak)
  // Without any visible load row no bar is drawn.
  equal(
    render({ redacted: true, requesterProject: "请求方项目" }).includes(
      "load-impact-bar",
    ),
    false,
  )
})

test("NERE-2781: ApprovalChain lists every signer and says a single signature is not enough", () => {
  const html = renderToStaticMarkup(
    createElement(ApprovalChain, {
      chain: [
        { approval_role: "manager_of_person", decision: "pending" },
        { approval_role: "self_consent", decision: "approved" },
        {
          approval_role: "goal_owner",
          decision: "rejected",
          is_redacted: true,
        },
      ],
    }),
  )
  equal(html.split("chain-row").length - 1, 3)
  equal(html.includes("单签不生效"), true)
  equal(html.includes("项目负责人：未达成"), true)
  equal(renderToStaticMarkup(createElement(ApprovalChain, { chain: [] })), "")
})
