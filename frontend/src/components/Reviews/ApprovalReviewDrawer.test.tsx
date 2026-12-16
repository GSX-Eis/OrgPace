import { equal } from "node:assert/strict"
import { test } from "node:test"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import "@/i18n"
import { DrawerBody } from "./ApprovalReviewDrawer"

const noop = () => {}
const render = (props: Record<string, unknown> = {}) =>
  renderToStaticMarkup(
    createElement(DrawerBody, {
      requestKey: "a",
      onApprove: noop,
      onReject: noop,
      ...props,
    }),
  )
const disabled = (html: string, testId: string) =>
  new RegExp(`<button[^>]*data-testid="${testId}"[^>]*>`)
    .exec(html)?.[0]
    .includes(' disabled=""')

test("NERE-2781: drawer locks approval until confirmed and hard-locks >100%", () => {
  const html = render({
    load: { before: 85, after: 105, exceedsHardCap: true },
    displaced: [
      {
        goal_id: "g1",
        project_name: "账单结算",
        goal_owner_approval_missing: true,
      },
    ],
    revocable: "admin",
  })
  equal(disabled(html, "drawer-approve-btn"), true)
  for (const text of [
    "&gt;100% 禁区（不可保存）",
    "70% 常规配额",
    "批准后负荷将超过 100%",
    "24 小时内可在",
    "缺少项目负责人审批",
  ])
    equal(html.includes(text), true, text)
  equal(html.includes("drawer-reject-form"), false)
  const asked = render({ revocable: "request" })
  equal(asked.includes("联系企业管理员"), true)
  equal(asked.includes("一键撤回"), false)
})

test("NERE-2781: drawer redacts cross-department details and shows the dual-sign chain", () => {
  const html = render({
    redacted: true,
    requesterProject: "请求方项目",
    requestedPercent: 30,
    load: { before: 50, after: 70 },
    displaced: [
      {
        goal_id: "g1",
        project_name: "请求方项目",
        delay_workdays: 9,
        goal_owner_name: "SecretOwner",
        affected_employee_names: ["SecretEmp"],
      },
    ],
    chain: [
      {
        approval_role: "manager_of_person",
        decision: "approved",
        subject_employee_name: "SecretEmp",
        is_redacted: true,
      },
      {
        approval_role: "self_consent",
        decision: "pending",
        subject_employee_name: "李工",
      },
    ],
  })
  for (const leak of [
    "SecretOwner",
    "SecretEmp",
    "延误 9 天",
    "load-impact-bar",
    "账单结算",
    "50%",
  ])
    equal(html.includes(leak), false, leak)
  for (const text of [
    "请求方项目",
    "所需负荷 30%",
    "管辖经理：未达成",
    "本人确认：待本人确认",
    "单签不生效",
  ])
    equal(html.includes(text), true, text)
})

test("NERE-2781: own request and delegation banners", () => {
  const own = render({ ownRequest: true, actingForName: "王经理" })
  equal(own.includes("SelfApprovalForbidden"), true)
  equal(disabled(own, "drawer-approve-btn"), true)
  equal(disabled(own, "drawer-reject-toggle"), true)
  const acting = render({ actingForName: "王经理" })
  equal(acting.includes("汇报线自动代理 · 代表 王经理（actingFor）"), true)
  equal(disabled(acting, "drawer-reject-toggle"), false)
})
