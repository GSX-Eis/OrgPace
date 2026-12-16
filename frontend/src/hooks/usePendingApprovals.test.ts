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

test("ReviewsPage workload tab renders generic emptyAll when capacity is disabled, specific empty states when enabled, and falls back legacy type params", () => {
  const frontendDir = path.resolve(import.meta.dirname, "../..")
  const script = `
    import { mock } from "bun:test"
    import { deepEqual, equal } from "node:assert/strict"
    import { createElement } from "react"
    import { renderToStaticMarkup } from "react-dom/server"

    const state = { capacityEnabled: false }
    const countOccurrences = (haystack, needle) =>
      needle ? haystack.split(needle).length - 1 : 0

    mock.module("@tanstack/react-router", () => ({
      createFileRoute: () => (opts) => ({
        options: opts,
        useSearch: () => ({ type: "workload" }),
      }),
      Link: ({ children }) => createElement("a", null, children),
    }))
    mock.module("@/hooks/useOrg", () => ({
      useOrg: () => ({ org: { id: "org-1" }, employeeId: "emp-1" }),
    }))
    mock.module("@/hooks/usePendingApprovals", () => ({
      usePendingApprovals: () => ({
        capacity: {
          isLoading: false,
          isError: false,
          isSuccess: true,
          data: { enabled: state.capacityEnabled },
          refetch: async () => {},
        },
        profileData: undefined,
        profileQueries: [],
        pendingWorkloads: [],
        counts: { profile: 0, workload: 0 },
        totalCount: 0,
        workloadQueries: state.capacityEnabled
          ? [{ isPending: false, isError: false, isSuccess: true, refetch: async () => {} }]
          : [],
      }),
    }))

    const i18n = (await import("./src/i18n/index.ts")).default
    await i18n.changeLanguage("zh-CN")
    const { Route } = await import("./src/routes/_layout/reviews.index.tsx")
    const ReviewsPage = Route.options.component

    deepEqual(Route.options.validateSearch({ type: "demand" }), { type: undefined })
    deepEqual(Route.options.validateSearch({ type: "borrow" }), { type: undefined })
    deepEqual(Route.options.validateSearch({ type: "workload" }), { type: "workload" })

    const emptyAll = i18n.t("reviews.list.emptyAll")
    const approvalsEmpty = i18n.t("capacity.approvals.empty")

    state.capacityEnabled = false
    const disabledHtml = renderToStaticMarkup(createElement(ReviewsPage))
    equal(countOccurrences(disabledHtml, emptyAll), 1)
    equal(countOccurrences(disabledHtml, approvalsEmpty), 0)

    state.capacityEnabled = true
    const enabledHtml = renderToStaticMarkup(createElement(ReviewsPage))
    equal(countOccurrences(enabledHtml, emptyAll), 0)
    equal(countOccurrences(enabledHtml, approvalsEmpty), 1)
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
    mock.module("@tanstack/react-query", () => ({
      queryOptions: (o) => o,
      useQuery: (opts) => {
        seen.push(opts)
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
    deepEqual(employee, ["collab.listCollabPatches"])
    const manager = await run(["dept_manager"], true)
    deepEqual(manager, ["capacity.listWorkloadRequests", "collab.listCollabPatches", "delegations.delegationsReadDelegations"])
    const admin = await run(["org_admin"], true)
    equal(admin.includes("appeals.listDisputes"), true)
    equal(admin.some((c) => /create|delete|revoke/i.test(c)), false)
    // Planning and load off: the server 404s collaboration, so it is neither asked nor aggregated.
    capacity.enabled = false
    const off = await run(["dept_manager"], true)
    deepEqual(off, ["delegations.delegationsReadDelegations"])
    const result = useApprovalWorkbench()
    equal(seen.some((o) => o.queryKey[0] === "collab" && o.enabled), false)
    equal(result.queries.some((q) => q.isError || q.isPending), false)
    deepEqual(result.rows.map((r) => r.id), ["p"])
  `
  const result = spawnSync(process.execPath, ["-e", script], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(result.status, 0, result.stderr || result.stdout)
})
