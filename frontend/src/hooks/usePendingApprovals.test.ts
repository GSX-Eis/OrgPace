import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { test } from "node:test"
import { QueryClient, QueryObserver } from "@tanstack/react-query"
import type {
  PatchOut,
  PendingReviews,
  ReviewSummary,
  WorkloadRequestList,
  WorkloadRequestPublic,
} from "@/client"
import {
  buildApprovalRows,
  summarizeRows,
} from "@/components/Reviews/approvalRows"
import { settleDecision } from "@/components/Reviews/decisionFeedback"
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

test("NERE-2805: /reviews renders the 4 cards, 6 columns, locks high-risk batch boxes and filters by type", () => {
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
      Link: ({ children, "data-testid": testId }) => createElement("a", { "data-testid": testId }, children),
    }))
    mock.module("@/hooks/useOrg", () => ({
      useOrg: () => ({ org: { id: "org-1" }, roles, employeeId: "emp-1" }),
    }))
    let roles = ["org_admin"]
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
    const query = (isPending, isError) => ({
      isPending, isError, isSuccess: !isPending && !isError, refetch: async () => {},
    })
    const queries = { profile: [query(false, false)], workload: [query(false, false)], collab: [query(false, false)], appeal: [query(false, false)] }
    let myAppeals = []
    mock.module("@/hooks/usePendingApprovals", () => ({
      useApprovalWorkbench: () => ({
        rows,
        counts: summarizeRows(rows),
        delegates: [],
        queries,
        myAppeals,
        myOpenAppealsCount: myAppeals.filter((a) => a.status === "open").length,
        isOrgAdmin: roles.includes("org_admin"),
      }),
    }))
    const i18n = (await import("./src/i18n/index.ts")).default
    await i18n.changeLanguage("zh-CN")
    const { Route } = await import("./src/routes/_layout/reviews.index.tsx")
    deepEqual(Route.options.validateSearch({ type: "demand" }), { type: undefined })
    deepEqual(Route.options.validateSearch({ type: "borrow" }), { type: undefined })
    deepEqual(Route.options.validateSearch({ type: "appeals" }), { type: "appeals" })
    deepEqual(Route.options.validateSearch({ type: "profile" }), { type: "profile" })
    deepEqual(Route.options.validateSearch({ type: "workload" }), { type: "workload" })
    const page = () => renderToStaticMarkup(createElement(QueryClientProvider, { client: new QueryClient() }, createElement(Route.options.component)))
    const boxes = (h) => h.match(/<input[^>]*type="checkbox"[^>]*>/g) ?? []

    const html = page()
    for (const text of ["全部待审批", "待员工确认", "申诉复核", "代理待办", "批量", "事项与对象", "影响摘要与风控", "权限与代理", "等待时长", "操作",
      "含 1 项低风险可安全批量", "本人不可自审", "查看只读", "已锁定", "逐条审阅", "请求方项目"])
      equal(html.includes(text), true, text)
    // 6 rows: only the server-eligible, feedback-free profile has an enabled checkbox.
    equal(boxes(html).length, 6)
    equal(boxes(html).filter((b) => !b.includes('disabled=""')).length, 1)
    equal(html.includes("safe-batch-bar"), false)

    // Legacy deep links filter by kind; an own appeal stays visible but read-only.
    search = { type: "workload" }
    const workload = page()
    equal(boxes(workload).length, 1)
    equal(workload.includes("负荷员工"), true)
    equal(workload.includes("员工safe"), false)
    search = { type: "appeals" }
    const appeals = page()
    equal(boxes(appeals).length, 1)
    equal(appeals.includes("查看只读"), true)
    equal(appeals.includes("负荷员工"), false)

    // Non-admins see their own read-only appeals panel instead of the old admin-only dead end.
    for (const other of [["dept_manager"], []]) {
      roles = other
      myAppeals = []
      const emptyOwn = page()
      equal(emptyOwn.includes('data-testid="appeals-admin-only"'), false)
      equal(emptyOwn.includes('data-testid="my-appeals-panel"'), true)
      equal(emptyOwn.includes('data-testid="my-appeals-self-lock-notice"'), true)
      equal(emptyOwn.includes('data-testid="my-appeals-empty"'), true)
      equal(emptyOwn.includes("我发起的申诉"), true)
      equal(emptyOwn.includes("本人申诉"), false)
      equal(boxes(emptyOwn).length, 0)
    }
    roles = ["org_admin"]
    equal(page().includes("appeals-admin-only"), false)

    // NERE-3003 Gate 1 Blocker 1 & NERE-3040: non-admin my-appeals never blocks empty pending queue
    // and never reports a fake 0 while loading or failing.
    const savedRows = [...rows]
    roles = ["dept_manager"]
    rows.length = 0
    search = {}
    queries.profile = [query(false, false)]
    queries.workload = [query(false, false)]
    queries.collab = [query(false, false)]
    for (const [state, subCopy] of [
      [query(true, false), "正在加载申诉状态…"],
      [query(false, true), "加载失败，点击查看并重试"],
    ]) {
      queries.appeal = [state]
      const html = page()
      equal(html.includes("该分类暂无待审批事项"), true)
      equal(html.includes('aria-label="正在加载"'), false)
      equal(html.includes('role="alert"'), false)
      const cardMatch = html.match(/data-testid="summary-card-appeals"[\\s\\S]*?<\\/a>/)
      const cardHtml = cardMatch ? cardMatch[0] : ""
      equal(cardHtml.includes(">0<"), false, subCopy)
      equal(cardHtml.includes(">—<"), true, subCopy)
      equal(cardHtml.includes(subCopy), true, subCopy)
    }
    search = { type: "appeals" }
    queries.appeal = [query(false, true)]
    const failedAppeals = page()
    equal(failedAppeals.includes('role="alert"'), true)
    const failedCardMatch = failedAppeals.match(/data-testid="summary-card-appeals"[\\s\\S]*?<\\/a>/)
    const failedCardHtml = failedCardMatch ? failedCardMatch[0] : ""
    equal(failedCardHtml.includes(">0<"), false)
    equal(failedCardHtml.includes(">—<"), true)
    equal(failedCardHtml.includes("加载失败，点击查看并重试"), true)
    roles = ["org_admin"]
    rows.push(...savedRows)

    // A pending or failed source only affects the filters that read it.
    const row = (kind, id) => 'data-testid="approval-row-' + kind + ":" + id + '"'
    for (const unrelated of [query(true, false), query(false, true)]) {
      queries.workload = [unrelated]
      queries.collab = [unrelated]
      queries.appeal = [unrelated]
      search = { type: "profile" }
      equal(page().includes(row("profile", "safe")), true)
      equal(page().includes('role="alert"'), false)
      // The full view keeps rows of the sources that loaded.
      search = {}
      equal(page().includes(row("profile", "safe")), true)
    }
    queries.workload = [query(false, true)]
    search = { type: "workload" }
    const failedWorkload = page()
    equal(failedWorkload.includes(row("workload", "w1")), true)
    equal(failedWorkload.includes('role="alert"'), true)
    queries.profile = [query(true, false)]
    search = { type: "profile" }
    equal(page().includes(row("profile", "safe")), true)

    // NERE-2821 CB-6: a pick that lost eligibility is dropped, and never comes back after a refresh.
    const React = await import("react")
    let slot = 0, state = []
    mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (key) => key }) }))
    mock.module("@tanstack/react-query", () => ({ useQueryClient: () => ({}) }))
    mock.module("react", () => ({ ...React, useState(init) {
      const i = slot++
      if (!(i in state)) state[i] = typeof init === "function" ? init() : init
      return [state[i], (next) => { state[i] = typeof next === "function" ? next(state[i]) : next }]
    } }))
    const { sharesBatchEmployee } = await import("./src/components/Reviews/approvalRows.ts")
    const refresh = (eligible) => rows.splice(0, rows.length, ...buildApprovalRows({ profiles:
      ["a", "b"].map((id) => profile(id, { subject_employee_id: "E", safe_batch_eligible: id === "b" || eligible })),
    }))
    search = {}
    const renderQueue = () => { slot = 0; return Route.options.component().props.children }
    const toggle = (id) => {
      const { props } = renderQueue()[3]
      const row = props.rows.find((r) => r.id === id)
      if (!row.safeBatchEligible || sharesBatchEmployee(row, props.rows, props.selected)) throw Error("Cannot pick " + id)
      props.onToggle(row.key)
    }
    refresh(true); toggle("a")
    refresh(false); renderQueue(); toggle("b")
    refresh(true)
    deepEqual(renderQueue()[4].props.rows.map((r) => r.id), ["b"])

    // NERE-3003 Gate 1 Blocker 2: returning to personal appeals closes any open approval drawer.
    refresh(true)
    roles = ["dept_manager"]
    search = {}
    state = [new Set(), "profile:a", Date.now()]
    const openRow = renderQueue().at(-1).props.row
    equal(openRow?.key, "profile:a")
    equal(openRow?.decidable, true)
    search = { type: "appeals" }
    const drawer = renderQueue().find((child) => child?.props?.onDecided)
    equal(drawer?.props.row ?? null, null)
  `
  const result = spawnSync(process.execPath, ["-e", script], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(result.status, 0, result.stderr || result.stdout)
})

test("NERE-3003: own profile appeals panel distinguishes loading, error and empty state", () => {
  const frontendDir = path.resolve(import.meta.dirname, "../..")
  const script = `
    import { mock } from "bun:test"; import { equal } from "node:assert/strict"
    import { createElement } from "react"; import { renderToStaticMarkup } from "react-dom/server"
    import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
    const router = await import("@tanstack/react-router")
    mock.module("@tanstack/react-router", () => ({ ...router, Link: ({ to, search, children }) => createElement("a", { href: search?.type ? to + "?type=" + search.type : to }, children) }))
    mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ org: { id: "org-1" }, roles: ["dept_manager"], employeeId: "emp-1" }) }))
    mock.module("@/components/Profile/ProfileVisibility", () => ({ ProfileVisibility: () => null }))
    let query = { isPending: true, isError: false, isSuccess: false }
    mock.module("@/hooks/usePendingApprovals", () => ({ useMyAppeals: () => query }))
    const i18n = (await import("@/i18n")).default; await i18n.changeLanguage("zh-CN")
    const { EmployeeDetailTabs } = await import("@/components/Profile/EmployeeDetailTabs")
    const employee = { id: "emp-1", display_name: "合成经理", employment_status: "active" }
    for (query of [{ isPending: true, isError: false, isSuccess: false }, { isPending: false, isError: true, isSuccess: false, refetch: () => {} }]) {
      const html = renderToStaticMarkup(createElement(QueryClientProvider, { client: new QueryClient() }, createElement(EmployeeDetailTabs, { employee, tab: "appeals", onTabChange: () => {}, children: null, evidence: null })))
      equal(html.includes("你目前没有发起中的申诉"), false); equal(html.includes("0 条"), false)
    }
    // NERE-3040: default own profile (no tab=appeals) keeps retry & progress link on error, hides when empty success.
    query = { isPending: false, isError: true, isSuccess: false, refetch: () => {} }
    const defaultErrorHtml = renderToStaticMarkup(createElement(QueryClientProvider, { client: new QueryClient() }, createElement(EmployeeDetailTabs, { employee, onTabChange: () => {}, children: null, evidence: null })))
    equal(defaultErrorHtml.includes('data-testid="own-profile-appeals-panel"'), true)
    equal(defaultErrorHtml.includes('role="alert"'), true)
    equal(defaultErrorHtml.includes('href="/reviews?type=appeals"'), true)
    equal(defaultErrorHtml.includes("<button"), true) // retry button only, no approve/reject
    equal(defaultErrorHtml.includes("批准"), false)
    equal(defaultErrorHtml.includes("拒绝"), false)
    query = { isPending: false, isError: false, isSuccess: true, data: [], refetch: () => {} }
    const defaultEmptyHtml = renderToStaticMarkup(createElement(QueryClientProvider, { client: new QueryClient() }, createElement(EmployeeDetailTabs, { employee, onTabChange: () => {}, children: null, evidence: null })))
    equal(defaultEmptyHtml.includes('data-testid="own-profile-appeals-panel"'), false)
  `
  const result = spawnSync(process.execPath, ["-e", script], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(result.status, 0, result.stderr || result.stdout)
})

test("NERE-2782: useApprovalWorkbench gates appeals to org admins and only reads delegations", () => {
  const frontendDir = path.resolve(import.meta.dirname, "../..")
  const script = `
    import { mock } from "bun:test"
    import { deepEqual, equal } from "node:assert/strict"

    mock.module("react", () => ({ useMemo: (factory) => factory() }))
    const calls = []
    const seen = []
    const service = (name) =>
      new Proxy({}, { get: (_t, fn) => async (args) => { calls.push(name + "." + String(fn)); return { data: Array.isArray(args?.query) ? [] : [] } } })
    const realClient = await import("@/client")
    mock.module("@/client", () => ({
      ...realClient,
      AppealsService: service("appeals"),
      CapacityService: service("capacity"),
      CollabService: service("collab"),
      ReviewDelegationsService: service("delegations"),
    }))
    // Like TanStack Query: a disabled query stays pending and may still hold cached data.
    const capacity = { enabled: true }
    const myAppealsResult = { isPending: false, isError: false, isSuccess: true, data: undefined, refetch: async () => {} }
    mock.module("@tanstack/react-query", () => ({
      queryOptions: (o) => o,
      useQuery: (opts) => {
        seen.push(opts)
        if (opts.queryKey[0] === "my-appeals") return myAppealsResult
        if (opts.queryKey[0] === "collab")
          return {
            isPending: !opts.enabled,
            isError: Boolean(opts.enabled && !capacity.enabled),
            isSuccess: Boolean(opts.enabled && capacity.enabled),
            data: opts.enabled ? [] : [{ id: "stale-collab", status: "pending" }],
            refetch: async () => {},
          }
        return { isPending: false, isError: false, isSuccess: true, data: undefined, refetch: async () => {} }
      },
    }))
    const user = { roles: [], canReview: false }
    mock.module("@/hooks/useOrg", () => ({
      useOrg: () => ({ org: { id: "org-1" }, roles: user.roles, canReview: user.canReview, employeeId: "e1" }),
    }))
    mock.module("@/hooks/useReviews", () => ({
      useReviews: () => ({ isPending: false, isError: false, isSuccess: true, data: { data: [{ id: "p", can_decide: true }], count: 1 }, refetch: async () => {} }),
    }))
    mock.module("@/components/Capacity/shared", () => ({
      useCapacitySettings: () => ({ isPending: false, isError: false, isSuccess: true, data: { enabled: capacity.enabled }, refetch: async () => {} }),
    }))
    const { useApprovalWorkbench } = await import("./src/hooks/usePendingApprovals.ts")
    const run = async (roles, canReview) => {
      user.roles = roles
      user.canReview = canReview
      seen.length = 0
      calls.length = 0
      useApprovalWorkbench()
      for (const o of seen) if (o.enabled) await o.queryFn({ signal: undefined })
      return [...calls].sort()
    }
    const employee = await run([], false)
    deepEqual(employee, ["appeals.listMyAppeals", "collab.listCollabPatches"])
    const manager = await run(["dept_manager"], true)
    deepEqual(manager, ["appeals.listMyAppeals", "capacity.listWorkloadRequests", "collab.listCollabPatches", "delegations.delegationsReadDelegations"])
    const admin = await run(["org_admin"], true)
    equal(admin.includes("appeals.listDisputes"), true)
    equal(admin.includes("appeals.listMyAppeals"), false)
    equal(admin.some((c) => /create|delete|revoke/i.test(c)), false)
    // Planning and load off: the server 404s collaboration, so it is neither asked nor aggregated.
    capacity.enabled = false
    const off = await run(["dept_manager"], true)
    deepEqual(off, ["appeals.listMyAppeals", "delegations.delegationsReadDelegations"])
    const result = useApprovalWorkbench()
    equal(seen.some((o) => o.queryKey[0] === "collab" && o.enabled), false)
    equal(Object.values(result.queries).flat().some((q) => q.isError || q.isPending), false)
    deepEqual(result.rows.map((r) => r.id), ["p"])
    equal(result.myAppealsStatus, "ready")
    // NERE-3040: direct myAppealsStatus assertions for non-admin loading, error, cached-error, and admin.
    Object.assign(myAppealsResult, { isPending: true, isError: false, isSuccess: false, data: undefined })
    equal(useApprovalWorkbench().myAppealsStatus, "loading")
    Object.assign(myAppealsResult, { isPending: false, isError: true, isSuccess: false, data: undefined })
    equal(useApprovalWorkbench().myAppealsStatus, "error")
    Object.assign(myAppealsResult, { isPending: false, isError: true, isSuccess: false, data: [{ id: "a1", status: "open" }] })
    equal(useApprovalWorkbench().myAppealsStatus, "ready")
    user.roles = ["org_admin"]
    Object.assign(myAppealsResult, { isPending: false, isError: true, isSuccess: false, data: undefined })
    equal(useApprovalWorkbench().myAppealsStatus, "ready")
  `
  const result = spawnSync(process.execPath, ["-e", script], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(result.status, 0, result.stderr || result.stdout)
})

// NERE-2879 SF-1/SF-2: a decided row leaves every pending source at once, so the
// summary cards and the sidebar badge drop together and a slow poll cannot undo it.
test("NERE-2879: settleDecision drops the row and both counts, even over a slow in-flight poll", async () => {
  const client = new QueryClient()
  const profileKey = ["reviews", "org-1"]
  const workloadKey = ["capacity", "org-1", "requests"]
  const collabKey = ["collab", "org-1", "pending-for-me", "workbench"]
  const profiles = ["r1", "r2"].map((id) => ({
    id,
    can_decide: true,
  })) as ReviewSummary[]
  const stale: PendingReviews = { data: profiles, count: 2 }
  client.setQueryData(profileKey, stale)
  client.setQueryData<WorkloadRequestList>(workloadKey, {
    count: 2,
    data: ["w1", "w2"].map((id) => ({
      id,
      status: "pending",
    })) as WorkloadRequestPublic[],
  })
  client.setQueryData<PatchOut[]>(collabKey, [
    { id: "p1", status: "pending" },
    { id: "p2", status: "pending" },
  ] as PatchOut[])
  const view = () => {
    const reviews = client.getQueryData<PendingReviews>(profileKey)
    const requests = client.getQueryData<WorkloadRequestList>(workloadKey)
    const summary = summarizePendingApprovals({
      canReview: true,
      capacityEnabled: true,
      profileCount: reviews?.count ?? 0,
      workloads: requests?.data,
    })
    const rows = buildApprovalRows({
      profiles: reviews?.data,
      workloads: summary.pendingWorkloads,
      patches: client.getQueryData<PatchOut[]>(collabKey),
    })
    return { badge: summary.totalCount, all: summarizeRows(rows).all }
  }
  deepEqual(view(), { badge: 4, all: 6 })

  // The 30s poll is mid-flight with the old list when the decision is saved.
  let answer!: (value: PendingReviews) => void
  const poll = client
    .fetchQuery({
      queryKey: profileKey,
      staleTime: 0,
      queryFn: () =>
        new Promise<PendingReviews>((resolve) => (answer = resolve)),
    })
    .catch(() => undefined)
  await settleDecision(
    client,
    "org-1",
    { kind: "profile", id: "r1" },
    "approved",
  )
  answer(stale)
  await poll
  deepEqual(
    client.getQueryData<PendingReviews>(profileKey)?.data.map((r) => r.id),
    ["r2"],
  )
  deepEqual(view(), { badge: 3, all: 5 })

  // Workload: the request stays cached for the capacity pages but is no longer pending.
  await settleDecision(
    client,
    "org-1",
    { kind: "workload", id: "w1" },
    "rejected",
  )
  deepEqual(
    client
      .getQueryData<WorkloadRequestList>(workloadKey)
      ?.data.map((r) => r.status),
    ["returned", "pending"],
  )
  deepEqual(view(), { badge: 2, all: 4 })

  // Collaboration is in the cards only, never in the badge.
  await settleDecision(
    client,
    "org-1",
    { kind: "collab", id: "p1" },
    "approved",
  )
  deepEqual(view(), { badge: 2, all: 3 })

  client.clear()
})

// NERE-2879 SF-4/SF-5: a direct or reloaded detail page is never blank or an endless skeleton.
test("NERE-2879: /reviews/$requestId tells loading, failure and no-org apart, with retry and a way back", () => {
  const frontendDir = path.resolve(import.meta.dirname, "../..")
  const script = `import { mock } from "bun:test"; import { equal } from "node:assert/strict"; import { createElement } from "react"; import { renderToStaticMarkup } from "react-dom/server"; import { AxiosError } from "axios";
const real = await import("@tanstack/react-router"), React = await import("react"), { QueryClient, QueryObserver } = await import("@tanstack/query-core");
mock.module("@tanstack/react-router", () => ({ ...real, createFileRoute: () => (opts) => ({ options: opts, useParams: () => ({ requestId: "r1" }) }), Link: ({ to, children }) => createElement("a", { href: to }, children) }));
let orgState = { org: undefined, isPending: true, isError: false, refetch: async () => {}, roles: [] }, query = { isPending: true }, detailOptions, cache = {}, retryClick, forceStalled = false;
mock.module("@/hooks/useOrg", () => ({ useOrg: () => orgState }));
mock.module("@/hooks/useReviews", () => ({ useReviews: () => ({ data: undefined }) }));
mock.module("react", () => ({ ...React, useState: (v) => [typeof v === "boolean" && forceStalled ? true : v, () => {}] }));
mock.module("@/components/ui/button", () => ({ Button: ({ onClick, children }) => { if (onClick) retryClick = onClick; return children } }));
mock.module("@tanstack/react-query", () => ({ useQuery: (options) => (detailOptions = options, query), useMutation: () => ({ isSuccess: false }), useQueryClient: () => cache }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
const { Route } = await import("./src/routes/_layout/reviews.$requestId.tsx");
const page = () => renderToStaticMarkup(createElement(Route.options.component));
const back = (h) => /<a href="\\/reviews"[^>]*>返回待审批<\\/a>/.test(h);
const failed = (status, headers = {}) => ({ isPending: false, isError: true, error: new AxiosError("x", "ERR", {}, {}, { status, headers, data: {}, statusText: "", config: {} }) });
let h = page(); equal(h.length > 0 && h.includes('role="status"'), true);
orgState = { ...orgState, org: undefined, isPending: false, isError: true };
h = page(); equal(h.includes('role="alert"') && h.includes("重试") && back(h), true);
orgState = { ...orgState, isError: false }; h = page(); equal(h.includes("<h1"), true);
orgState = { org: { id: "o1" }, isPending: false, isError: false, refetch: async () => {}, roles: [] };
h = page(); equal(h.includes('role="status"'), true); equal(h.includes('role="alert"'), false);
for (const [status, copy] of [[403, "你没有审批该申请的权限"], [404, "该申请不存在或已撤回"], [500, "审批详情加载失败"]]) {
  query = failed(status); h = page();
  equal(h.includes(copy), true, String(status)); equal(h.includes("重试"), true, String(status)); equal(back(h), true, String(status));
  equal(h.includes("self-approval-forbidden"), false);
}
query = failed(403); equal(page().includes("可能已被处理"), true);
query = failed(500); equal(page().includes("可能已被处理"), false);
query = failed(403, { "x-error-code": "self_approval_forbidden" }); h = page();
equal(h.includes('data-testid="self-approval-forbidden"') && h.includes("不能审批本人的请求"), true);
equal(h.includes("SelfApprovalForbidden"), false);
equal(back(h), true); equal(h.includes("重试"), false); equal(h.includes("border-destructive/50"), true);
forceStalled = true;
let attempts = 0; cache = new QueryClient();
const obs = new QueryObserver(cache, { queryKey: ["review", "o1", "r1"], retry: false, queryFn: () => ++attempts === 1 ? new Promise(() => {}) : Promise.resolve("fresh") });
const unsub = obs.subscribe(() => {});
try { query = obs.getCurrentResult(); equal(page().includes("加载超时"), true); await retryClick(); equal(attempts, 2); } finally { unsub(); cache.clear(); }
const sdk = await import("@/client");
let reads = 0, aborted = false;
mock.module("@/client", () => ({ ...sdk, ReviewsService: { getReview: ({ signal }) => ++reads === 1 ? new Promise((_, reject) => signal?.addEventListener("abort", () => { aborted = true; reject(new Error("cancelled")); })) : Promise.resolve({ data: { id: "r1" } }) } }));
orgState = { org: { id: "o1" }, isPending: false, isError: false, roles: [] };
query = { isPending: true }; page();
cache = new QueryClient();
const transport = new QueryObserver(cache, detailOptions);
const dispose = transport.subscribe(() => {});
try { query = transport.getCurrentResult(); equal(page().includes("加载超时"), true); await retryClick(); equal(reads, 2); equal(aborted, true); equal(transport.getCurrentResult().data?.id, "r1"); } finally { dispose(); cache.clear(); }`
  const result = spawnSync(process.execPath, ["-e", script], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(result.status, 0, result.stderr || result.stdout)
  // Real useOrg memberships query must abort the stalled HTTP request on retry.
  const orgScript = `import { mock } from "bun:test"; import { equal } from "node:assert/strict";
const React = await import("react"), { QueryClient, QueryObserver } = await import("@tanstack/query-core"), sdk = await import("@/client");
let orgReads = 0, orgAborted = false, membershipOpts;
mock.module("react", () => ({ ...React, useEffect: () => {} }));
mock.module("@/hooks/useAuth", () => ({ default: () => ({ user: { id: "u1" } }) }));
mock.module("@tanstack/react-query", () => ({ useQueryClient: () => ({}), useQuery: (o) => { if (o.queryKey?.[0] === "memberships") membershipOpts = o; return { data: undefined, isPending: true, isSuccess: false }; } }));
mock.module("@/client", () => ({ ...sdk, MeService: { readMemberships: ({ signal }) => ++orgReads === 1 ? new Promise((_, reject) => signal?.addEventListener("abort", () => { orgAborted = true; reject(new Error("cancelled")); })) : Promise.resolve({ data: [{ org: { id: "o2" }, roles: [] }] }) } }));
const { useOrg } = await import("./src/hooks/useOrg.ts"); useOrg();
const cache = new QueryClient(), obs = new QueryObserver(cache, membershipOpts), unsub = obs.subscribe(() => {});
try { await cache.cancelQueries({ queryKey: ["memberships"] }); await obs.getCurrentResult().refetch(); equal(orgReads, 2); equal(orgAborted, true); equal(obs.getCurrentResult().data?.[0]?.org?.id, "o2"); } finally { unsub(); cache.clear(); }`
  const orgRun = spawnSync(process.execPath, ["-e", orgScript], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(orgRun.status, 0, orgRun.stderr || orgRun.stdout)
})
