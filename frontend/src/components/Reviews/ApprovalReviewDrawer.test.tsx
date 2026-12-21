import { equal } from "node:assert/strict"
import { test } from "node:test"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import "@/i18n"
import { DrawerBody, drawerTitle } from "./ApprovalReviewDrawer"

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
  for (const leak of ["SecretOwner", "SecretEmp"])
    equal(html.includes(leak), false, leak)
  // The visible load row the host passes stays; only names of others are hidden.
  for (const text of [
    "请求方项目",
    "所需负荷 30%",
    "load-impact-bar",
    "50% → 70%",
    "预计延误 9 个工作日",
    "管辖经理：未达成",
    "本人确认：待本人确认",
    "单签不生效",
  ])
    equal(html.includes(text), true, text)
})

test("NERE-2781: own request and delegation banners", () => {
  const own = render({ ownRequest: true, actingForName: "王经理" })
  equal(own.includes("不能审批本人的请求"), true)
  equal(own.includes("SelfApprovalForbidden"), false)
  equal(disabled(own, "drawer-approve-btn"), true)
  equal(disabled(own, "drawer-reject-toggle"), true)
  const acting = render({ actingForName: "王经理" })
  equal(acting.includes("汇报线自动代理 · 代表 王经理"), true)
  equal(acting.includes("actingFor"), false)
  equal(disabled(acting, "drawer-reject-toggle"), false)
})

test("NERE-2789: redacted drawer hides children and names the exact lock when its cause is visible", () => {
  const props = {
    title: "李四的负荷申请",
    redacted: true,
    requesterProject: "请求方项目",
    requestedPercent: 30,
    actingForName: "王总",
    load: { before: 60, after: 110, exceedsHardCap: true },
    displaced: [{ goal_id: "g1", goal_owner_approval_missing: true }],
  }
  equal(drawerTitle(props, "影响"), "请求方项目")
  equal(drawerTitle({ ...props, redacted: false }, "影响"), "李四的负荷申请")
  const html = render({
    ...props,
    children: createElement("p", null, "SecretDiff"),
  })
  equal(html.includes("SecretDiff"), false)
  // The reporting-line banner stays under redaction; the visible >100% week is named exactly.
  equal(html.includes("汇报线自动代理 · 代表 王总"), true)
  equal(html.includes("actingFor"), false)
  equal(html.includes("批准后负荷将超过 100%"), true)
  equal(html.includes("你无权查看的负荷或项目影响"), false)
  equal(disabled(html, "drawer-approve-btn"), true)
  equal(render({ ...props, redacted: false }).includes("王总"), true)
  // A cap hit hidden from the viewer is the only case that says so generically.
  const hidden = render({
    ...props,
    load: { before: 60, after: 85, exceedsHardCap: true },
    displaced: [],
  })
  equal(hidden.includes("你无权查看的负荷或项目影响"), true)
  equal(disabled(hidden, "drawer-approve-btn"), true)
  // A missing goal owner is named exactly, redacted or not.
  const owner = render({ ...props, load: { before: 60, after: 85 } })
  equal(owner.includes("受波及项目缺少项目负责人确认"), true)
  equal(owner.includes("你无权查看的负荷或项目影响"), false)
})

test("NERE-2789: a configured cap below 100% is not reported as exceeding 100%", () => {
  for (const [load, cap, lock] of [
    [
      { before: 60, after: 85, exceedsHardCap: true },
      "企业设定的负荷上限",
      "超过 100%",
    ],
    [{ before: 60, after: 101 }, "超过 100%", "企业设定的负荷上限"],
  ] as const) {
    const html = render({ load })
    equal(disabled(html, "drawer-approve-btn"), true)
    equal(html.includes('role="alert"'), true)
    equal(html.includes(cap), true, cap)
    equal(html.includes(lock), false, lock)
  }
})
