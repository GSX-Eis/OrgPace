import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { test } from "node:test"
import { QueryClient, QueryObserver } from "@tanstack/react-query"
import type { WorkloadRequestPublic } from "@/client"
import {
  pendingApprovalGates,
  summarizePendingApprovals,
} from "./usePendingApprovals"

test("pendingApprovalGates prevents unauthorized fan-out queries for plain employees", () => {
  deepEqual(
    pendingApprovalGates({
      orgId: "org-1",
      capacityEnabled: true,
      canReview: false,
    }),
    {
      reviews: false,
      workloads: false,
    },
  )

  deepEqual(
    pendingApprovalGates({
      orgId: "org-1",
      capacityEnabled: true,
      canReview: true,
    }),
    {
      reviews: true,
      workloads: true,
    },
  )

  deepEqual(
    pendingApprovalGates({
      orgId: "org-1",
      capacityEnabled: false,
      canReview: true,
    }),
    {
      reviews: true,
      workloads: false,
    },
  )
})

test("summarizePendingApprovals filters pending workload requests and computes counts", () => {
  const result = summarizePendingApprovals({
    canReview: true,
    capacityEnabled: true,
    profileCount: 2,
    workloads: [
      { id: "w1", status: "pending" } as WorkloadRequestPublic,
      { id: "w2", status: "approved" } as WorkloadRequestPublic,
    ],
  })

  equal(result.pendingWorkloads.length, 1)
  deepEqual(result.counts, {
    profile: 2,
    workload: 1,
  })
  equal(result.totalCount, 3)
})

test("disabled QueryObserver stays pending/idle so gated-off profile must be omitted from section queries", () => {
  const client = new QueryClient()
  const profile = new QueryObserver(client, {
    queryKey: ["reviews", "org-test"],
    queryFn: async () => ({ count: 0, data: [] }),
    enabled: false,
  }).getCurrentResult()
  equal(profile.fetchStatus, "idle")
  equal(profile.isPending, true)
  equal(profile.isSuccess, false)

  const gates = pendingApprovalGates({
    orgId: "org-test",
    capacityEnabled: true,
    canReview: false,
  })
  const sectionQueries = gates.reviews ? [profile] : []
  equal(
    sectionQueries.some((q) => q.isPending),
    false,
  )
  equal(
    sectionQueries.every((q) => q.isSuccess),
    true,
  )
  client.clear()
})

test("usePendingApprovals keeps section query array references stable across fresh useQuery result wrappers and respects gates", () => {
  const frontendDir = path.resolve(import.meta.dirname, "../..")
  const script = `
    import { mock } from "bun:test"
    import { equal } from "node:assert/strict"

    const memoSlots = []
    let slotIndex = 0
    mock.module("react", () => ({
      useMemo: (factory, deps) => {
        const idx = slotIndex++
        const prev = memoSlots[idx]
        if (
          prev &&
          prev.deps.length === deps.length &&
          deps.every((dep, i) => Object.is(dep, prev.deps[i]))
        ) {
          return prev.value
        }
        const value = factory()
        memoSlots[idx] = { deps, value }
        return value
      },
    }))

    const state = {
      org: { id: "org-1" },
      canReview: true,
      capacityEnabled: true,
      queries: {
        profile: { isPending: false, isError: false, isSuccess: true, data: { count: 1 }, refetch: async () => {} },
        workloads: { isPending: false, isError: false, isSuccess: true, data: { data: [] }, refetch: async () => {} },
      },
    }

    const wrap = (entry) => ({ ...entry })
    mock.module("@tanstack/react-query", () => ({
      queryOptions: (opts) => opts,
      useQuery: () => wrap(state.queries.workloads),
    }))
    mock.module("@/hooks/useOrg", () => ({
      useOrg: () => ({
        org: state.org,
        canReview: state.canReview,
      }),
    }))
    mock.module("@/hooks/useReviews", () => ({
      useReviews: () => wrap(state.queries.profile),
    }))
    mock.module("@/components/Capacity/shared", () => ({
      useCapacitySettings: () => ({ data: { enabled: state.capacityEnabled } }),
    }))

    const { usePendingApprovals } = await import("./src/hooks/usePendingApprovals.ts")
    const render = () => {
      slotIndex = 0
      return usePendingApprovals()
    }

    const first = render()
    const second = render()
    equal(first.profileQueries === second.profileQueries, true)
    equal(first.workloadQueries === second.workloadQueries, true)
    equal(first.workloadQueries.length, 1)

    state.queries.workloads = {
      ...state.queries.workloads,
      isPending: true,
      isSuccess: false,
    }
    const third = render()
    equal(third.profileQueries === second.profileQueries, true)
    equal(third.workloadQueries !== second.workloadQueries, true)
    equal(third.workloadQueries[0].isPending, true)

    state.canReview = false
    const fourth = render()
    const fifth = render()
    equal(fourth.profileQueries.length, 0)
    equal(fourth.workloadQueries.length, 0)
    equal(fourth.profileQueries === fifth.profileQueries, true)
    equal(fourth.workloadQueries === fifth.workloadQueries, true)
  `
  const result = spawnSync(process.execPath, ["-e", script], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(result.status, 0, result.stderr || result.stdout)
})

test("NERE-2782: /reviews renders the 4 cards, 6 columns and locks every high-risk batch checkbox", () => {
  const frontendDir = path.resolve(import.meta.dirname, "../..")
  const script = `
    import { mock } from "bun:test"
    import { deepEqual, equal } from "node:assert/strict"
    import { createElement } from "react"
    import { renderToStaticMarkup } from "react-dom/server"
    import { QueryClient, QueryClientProvider } from "@tanstack/react-query"

    const real = await import("@tanstack/react-router")
    let search = {}
    mock.module("@tanstack/react-router", () => ({
      ...real,
      createFileRoute: () => (opts) => ({ options: opts, useSearch: () => search }),
      Link: ({ children }) => createElement("a", null, children),
    }))
    mock.module("@/hooks/useOrg", () => ({
      useOrg: () => ({ org: { id: "org-1" }, roles: ["org_admin"], employeeId: "emp-1" }),
    }))
    const { buildApprovalRows, summarizeRows } = await import("./src/components/Reviews/approvalRows.ts")
    const profile = (id, extra = {}) => ({
      id, employee_name: "员工" + id, department_name: "研发二部", item_count: 1, can_decide: true,
      owner_reviewed: true, revision: 1, capability_preview: ["数据建模 L1→L2"], ...extra,
    })
    const rows = buildApprovalRows({
      profiles: [
        profile("safe", { safe_batch_eligible: true, acting_for_name: "张明", submitted_at: "2026-12-01T00:00:00Z" }),
        profile("fb", { safe_batch_eligible: true, has_employee_feedback: true }),
        profile("blocked", { safe_batch_eligible: false, batch_block_reasons: ["server-reason"] }),
      ],
      workloads: [{ id: "w1", status: "pending", employee_name: "负荷员工", requested_percent: 85, created_at: "2026-12-02T00:00:00Z" }],
      patches: [{ id: "p1", status: "pending", goal_title: "请求方项目", visibility_mode: "department_scoped", my_pending_roles: ["self_consent"], displaced_projects: [{ goal_id: "g", project_name: "核心", is_critical_path: true }], created_at: "2026-12-03T00:00:00Z" }],
      appeals: [{ id: "a1", status: "open", employee_id: "emp-1", reason: "本人申诉", created_at: "2026-12-04T00:00:00Z" }],
      employeeId: "emp-1",
    })
    mock.module("@/hooks/usePendingApprovals", () => ({
      useApprovalWorkbench: () => ({
        rows, counts: summarizeRows(rows), delegates: [],
        queries: [{ isPending: false, isError: false, isSuccess: true, refetch: async () => {} }],
      }),
    }))
    const i18n = (await import("./src/i18n/index.ts")).default
    await i18n.changeLanguage("zh-CN")
    const { Route } = await import("./src/routes/_layout/reviews.index.tsx")
    deepEqual(Route.options.validateSearch({ type: "demand" }), { type: undefined })
    deepEqual(Route.options.validateSearch({ type: "appeals" }), { type: "appeals" })
    deepEqual(Route.options.validateSearch({ type: "workload" }), { type: "workload" })
    const page = () => renderToStaticMarkup(createElement(QueryClientProvider, { client: new QueryClient() }, createElement(Route.options.component)))

    const html = page()
    for (const text of ["全部待审批", "待员工确认", "申诉复核", "代理待办", "批量", "事项与对象", "影响摘要与风控", "权限与代理", "等待时长", "操作",
      "含 1 项低风险可安全批量", "汇报线自动代理 · 代表 张明（actingFor）", "SelfApprovalForbidden", "查看只读", "已锁定", "逐条审阅"])
      equal(html.includes(text), true, text)
    // 6 rows: only the server-eligible, feedback-free profile has an enabled checkbox.
    const boxes = html.match(/<input[^>]*type="checkbox"[^>]*>/g)
    equal(boxes.length, 6)
    equal(boxes.filter((b) => !b.includes('disabled=""')).length, 1)
    equal(html.includes("safe-batch-bar"), false)
    equal(/新建委托|取消委托|撤销委托|待确认|争议|送审|档案|异议/.test(html), false)
    // Cross-department rows expose the requester project only.
    equal(html.includes("请求方项目"), true)

    search = { type: "appeals" }
    const appeals = page()
    equal(appeals.includes("本人申诉"), true)
    equal(appeals.includes("员工safe"), false)
  `
  const result = spawnSync(process.execPath, ["-e", script], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(result.status, 0, result.stderr || result.stdout)
})
