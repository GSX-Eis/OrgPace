import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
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
  SAFE_BATCH_MAX,
  sharesBatchEmployee,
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
      {
        id: "w71",
        status: "pending",
        requested_percent: 71,
        projected_max_total_percent: 71,
      },
      {
        id: "w101",
        status: "pending",
        requested_percent: 101,
        projected_max_total_percent: 101,
      },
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

// NERE-2821: tier by the worst-week total (requested + platform load), as the drawer does.
test("NERE-2821: workload rows tier by projected total; over 100% is not decidable; no baseline is unverified", () => {
  const w = (id: string, requested: number, extra: object) => ({
    id,
    status: "pending",
    requested_percent: requested,
    ...extra,
  })
  const rows = buildApprovalRows({
    workloads: [
      w("small-plus-platform", 40, { projected_max_total_percent: 115 }),
      w("edge100", 40, { projected_max_total_percent: 100 }),
      w("edge70", 70, { projected_max_total_percent: 70 }),
      w("big-but-low", 85, { projected_max_total_percent: 60 }),
      w("no-total", 40, { projected_max_total_percent: null }),
      w("no-baseline", 40, {
        projected_max_total_percent: 60,
        has_platform_baseline: false,
      }),
      w("no-baseline-over", 40, {
        projected_max_total_percent: 105,
        has_platform_baseline: false,
      }),
    ] as never,
  })
  deepEqual(
    rows.map((r) => [r.id, r.risk, r.decidable]),
    [
      ["small-plus-platform", "overCap", false],
      ["edge100", "elastic", true],
      ["edge70", "workload", true],
      ["big-but-low", "workload", true],
      ["no-total", "unverified", true],
      ["no-baseline", "unverified", true],
      ["no-baseline-over", "overCap", false],
    ].sort(([a], [b]) => String(a).localeCompare(String(b))),
  )
})

test("NERE-2821: a ticked employee locks that employee's other tickable rows only", () => {
  const rows = buildApprovalRows({
    profiles: [
      profile("a1", { subject_employee_id: "emp-a" }),
      profile("a2", { subject_employee_id: "emp-a" }),
      profile("b1", { subject_employee_id: "emp-b" }),
      profile("a3", {
        subject_employee_id: "emp-a",
        has_employee_feedback: true,
      }),
    ],
  })
  const locked = (...keys: string[]) =>
    rows
      .filter((r) => sharesBatchEmployee(r, rows, new Set(keys)))
      .map((r) => r.id)
  deepEqual(locked(), [])
  deepEqual(locked("profile:a1"), ["a2"])
  deepEqual(locked("profile:a2"), ["a1"])
  deepEqual(locked("profile:b1"), [])
  deepEqual(locked("profile:a1", "profile:b1"), ["a2"])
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

test("NERE-2825: safe batch can confirm up to 50 requests, never 51", () => {
  equal(SAFE_BATCH_MAX, 50)
  equal(canSubmitBatch(50, true), true)
  equal(canSubmitBatch(51, true), false) // B4
  equal(canSubmitBatch(51, false), false)
  const rows = (n: number) =>
    buildApprovalRows({
      profiles: Array.from({ length: n }, (_, i) => profile(`r${i}`)),
    })
  const note = (n: number) =>
    renderToStaticMarkup(
      createElement(
        QueryClientProvider,
        { client: new QueryClient() },
        createElement(SafeBatchBar, {
          orgId: "o",
          rows: rows(n),
          excluded: 0,
          isOrgAdmin: true,
          onDone: () => {},
        }),
      ),
    )
  equal(note(49).includes("batch-limit-note"), false)
  equal(note(50).includes("单次安全批量最多 50 项"), true)
  equal(note(51).includes("单次安全批量最多 50 项"), true)
})

test("NERE-2782: batch confirm stays disabled until the exact list is ticked, and lists actingFor", () => {
  equal(canSubmitBatch(2, false), false)
  equal(canSubmitBatch(0, true), false)
  equal(canSubmitBatch(2, true), true)
  const rows = buildApprovalRows({
    profiles: [profile("a"), profile("b", { acting_for_name: "张明" })],
  })
  const bar = (isOrgAdmin: boolean) =>
    renderToStaticMarkup(
      createElement(
        QueryClientProvider,
        { client: new QueryClient() },
        createElement(SafeBatchBar, {
          orgId: "o",
          rows,
          excluded: 4,
          isOrgAdmin,
          onDone: () => {},
        }),
      ),
    )
  const html = bar(true)
  const asked = bar(false)
  equal(asked.includes("24 小时内可联系企业管理员在审计日志一键撤回"), true)
  equal(asked.includes("24 小时内可在审计日志一键撤回"), false)
  equal(html.includes("联系企业管理员"), false)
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
  const keys = [
    batchKey("o", rowsOf(a, b)),
    batchKey("o", rowsOf(a)),
    batchKey("o", rowsOf(profile("a", { revision: 4 }), b)),
    batchKey("o", rowsOf(profile("a", { capability_preview: ["其他"] }), b)),
    batchKey("p", rowsOf(a, b)),
  ]
  equal(new Set(keys).size, 5)
  equal(syncTick({ key: keys[0], on: true }, keys[2]).on, false)
})

// Drives the real component through renders with state kept across them.
test("NERE-2782: SafeBatchBar drops the tick when a list returns or a revision changes", () => {
  const script = `import { mock } from "bun:test"; import { deepEqual } from "node:assert/strict";
const R = await import("react"); let si = 0; const st = [];
mock.module("react", () => ({ ...R, useState: (v) => { const i = si++; if (!(i in st)) st[i] = typeof v === "function" ? v() : v; return [st[i], (n) => { st[i] = n; }]; } }));
const RI = await import("react-i18next"); mock.module("react-i18next", () => ({ ...RI, useTranslation: () => ({ t: (k) => k }) }));
const Q = await import("@tanstack/react-query");
mock.module("@tanstack/react-query", () => ({ ...Q, useQueryClient: () => ({ invalidateQueries: async () => {} }), useMutation: () => ({ isPending: false, error: null, mutate: () => {} }) }));
const { SafeBatchBar } = await import("./src/components/Reviews/SafeBatchBar.tsx");
const { buildApprovalRows } = await import("./src/components/Reviews/approvalRows.ts");
const p = (id, revision = 3) => ({ id, revision, can_decide: true, safe_batch_eligible: true, employee_name: id, capability_preview: ["L" + revision] });
const find = (n, pred) => { if (!n || typeof n !== "object") return null; if (Array.isArray(n)) { for (const c of n) { const r = find(c, pred); if (r) return r; } return null; } if (pred(n)) return n; return find(n.props?.children, pred); };
const byId = (t, id) => find(t, (n) => n.props?.["data-testid"] === id);
const render = (...ps) => { si = 0; return SafeBatchBar({ orgId: "o", rows: buildApprovalRows({ profiles: ps }), excluded: 0, isOrgAdmin: true, onDone: () => {} }); };
const disabled = (...ps) => byId(render(...ps), "batch-submit").props.disabled;
const tick = (...ps) => byId(render(...ps), "batch-confirm-check").props.onChange({ target: { checked: true } });
const out = [];
tick(p("a"), p("b")); out.push(disabled(p("a"), p("b")));
out.push(disabled(p("a")));
out.push(disabled(p("a"), p("b")));
tick(p("a"), p("b")); out.push(disabled(p("a"), p("b")));
out.push(disabled(p("a", 4), p("b")));
deepEqual(out, [false, true, true, false, true]);`
  const res = spawnSync(process.execPath, ["-e", script], {
    cwd: path.resolve(import.meta.dirname, "../../.."),
    encoding: "utf8",
  })
  equal(res.status, 0, res.stderr || res.stdout)
})
