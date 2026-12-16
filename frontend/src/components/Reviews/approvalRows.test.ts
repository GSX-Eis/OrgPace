import { deepEqual, equal } from "node:assert/strict"
import { test } from "node:test"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import type { PatchOut, ReviewSummary } from "@/client"
import "@/i18n"
import {
  buildApprovalRows,
  matchesBucket,
  parseApprovalFilter,
  summarizeRows,
  waitedDays,
} from "./approvalRows"
import {
  batchKey,
  canSubmitBatch,
  SafeBatchBar,
  syncTick,
} from "./SafeBatchBar"

const profile = (id: string, extra: Partial<ReviewSummary> = {}) =>
  ({
    id,
    employee_name: `E-${id}`,
    department_name: "研发二部",
    item_count: 1,
    can_decide: true,
    owner_reviewed: true,
    revision: 3,
    capability_preview: ["数据建模 L1→L2"],
    safe_batch_eligible: true,
    ...extra,
  }) as ReviewSummary

const patch = (id: string, extra: Partial<PatchOut> = {}) =>
  ({
    id,
    status: "pending",
    my_pending_roles: ["manager_of_person"],
    ...extra,
  }) as PatchOut

test("NERE-2782: only server-eligible profiles may enter the safe batch (6 high-risk classes locked)", () => {
  const rows = buildApprovalRows({
    profiles: [
      profile("safe"),
      profile("feedback", { has_employee_feedback: true }),
      profile("server-no", { safe_batch_eligible: false }),
      profile("server-unset", { safe_batch_eligible: undefined }),
      profile("cannot", { can_decide: false }),
    ],
    workloads: [
      { id: "w71", status: "pending", requested_percent: 71 },
      { id: "w101", status: "pending", requested_percent: 101 },
      { id: "done", status: "approved", requested_percent: 10 },
    ] as never,
    patches: [
      patch("loan"),
      patch("critical", {
        displaced_projects: [
          { goal_id: "g", project_name: "核心", is_critical_path: true },
        ],
      }),
      patch("old", { status: "committed" }),
    ],
    appeals: [
      { id: "mine", status: "open", employee_id: "me" },
      { id: "theirs", status: "open", employee_id: "other" },
      { id: "closed", status: "upheld", employee_id: "other" },
    ] as never,
    employeeId: "me",
  })
  const eligible = rows.filter((r) => r.safeBatchEligible).map((r) => r.id)
  deepEqual(eligible, ["safe"])
  const risk = Object.fromEntries(rows.map((r) => [r.id, r.risk]))
  deepEqual(risk, {
    safe: "safe",
    feedback: "feedback",
    "server-no": "blocked",
    "server-unset": "blocked",
    cannot: "blocked",
    w71: "elastic",
    w101: "overCap",
    loan: "collab",
    critical: "critical",
    mine: "ownAppeal",
    theirs: "appeal",
  })
  const own = rows.find((r) => r.id === "mine")
  equal(own?.decidable, false)
  equal(own?.isOwnAppeal, true)
  equal(rows.find((r) => r.id === "theirs")?.decidable, true)
})

test("NERE-2782: bucket counts separate self_consent, appeals and reporting-line delegation", () => {
  const rows = buildApprovalRows({
    profiles: [profile("a", { acting_for_name: "张明" }), profile("b")],
    patches: [
      patch("c", { my_pending_roles: ["self_consent"] }),
      patch("d", { acting_for_name: "李总" }),
    ],
    appeals: [{ id: "e", status: "open", employee_id: "x" }] as never,
  })
  const counts = summarizeRows(rows)
  deepEqual(
    [
      counts.all,
      counts.safe,
      counts.self_consent,
      counts.appeals,
      counts.delegated,
    ],
    [5, 2, 1, 1, 2],
  )
  equal(matchesBucket(rows.find((r) => r.id === "c")!, "self_consent"), true)
  equal(matchesBucket(rows.find((r) => r.id === "c")!, "delegated"), false)
  equal(rows.find((r) => r.id === "a")?.actingForName, "张明")
})

test("NERE-2782: legacy or unknown type values fall back safely", () => {
  deepEqual(
    ["all", "appeals", "workload", "profile", "demand", 3].map(
      parseApprovalFilter,
    ),
    [undefined, "appeals", "workload", "profile", undefined, undefined],
  )
  equal(
    waitedDays("2026-12-01T00:00:00Z", Date.parse("2026-12-04T12:00:00Z")),
    3,
  )
  equal(waitedDays(null, 0), null)
})

test("NERE-2782: batch confirm stays disabled until the exact list is ticked, and lists actingFor", () => {
  equal(canSubmitBatch(2, false), false)
  equal(canSubmitBatch(0, true), false)
  equal(canSubmitBatch(2, true), true)
  const rows = buildApprovalRows({
    profiles: [profile("a"), profile("b", { acting_for_name: "张明" })],
  })
  const html = renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: new QueryClient() },
      createElement(SafeBatchBar, {
        orgId: "o",
        rows,
        excluded: 4,
        onDone: () => {},
      }),
    ),
  )
  equal(/data-testid="batch-submit"[^>]*disabled=""/.test(html), true)
  for (const text of [
    "已选 2 项低风险能力画像",
    "已自动排除 4 项高风险",
    "汇报线自动代理 · 代表 张明（actingFor）· 记入审计日志",
    "我已逐条核对以上 2 项低风险变更清单",
    "24 小时内可在审计日志一键撤回",
    "确认安全批量通过 (2)",
  ])
    equal(html.includes(text), true, text)
  equal(html.includes("E-a（研发二部）：数据建模 L1→L2"), true)
  equal(html.includes("{{"), false)
})

test("NERE-2782: a batch tick never survives a change of the confirmed list", () => {
  const rowsOf = (...ps: ReviewSummary[]) => buildApprovalRows({ profiles: ps })
  const [a, b] = [profile("a"), profile("b")]
  const ab = batchKey("o", rowsOf(a, b))
  const onlyA = batchKey("o", rowsOf(a))
  const revised = batchKey("o", rowsOf(profile("a", { revision: 4 }), b))
  const reworded = batchKey(
    "o",
    rowsOf(profile("a", { capability_preview: ["其他"] }), b),
  )
  equal(
    new Set([ab, onlyA, revised, reworded, batchKey("p", rowsOf(a, b))]).size,
    5,
  )
  // Tick A+B, drop B, bring B back: the old tick must not return.
  let tick = syncTick({ key: ab, on: true }, ab)
  equal(tick.on, true)
  tick = syncTick(tick, onlyA)
  equal(tick.on, false)
  tick = syncTick(tick, ab)
  equal(tick.on, false)
  // A revision bump on a ticked list also clears it.
  equal(syncTick({ key: ab, on: true }, revised).on, false)
})
