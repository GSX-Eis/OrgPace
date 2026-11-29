import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { test } from "node:test"
import { QueryClient, QueryObserver } from "@tanstack/react-query"
import type {
  BorrowRequest,
  DemandPublic,
  ExtensionPublic,
  WorkloadRequestPublic,
} from "@/client"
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
      manages: false,
      hasEmployee: true,
    }),
    {
      reviews: false,
      workloads: false,
      extensions: false,
      incoming: false,
      selection: false,
      consent: true,
    },
  )

  // Pure reporting-line delegate without dept_manager role can review profiles/workloads/extensions.
  deepEqual(
    pendingApprovalGates({
      orgId: "org-1",
      capacityEnabled: true,
      canReview: true,
      manages: false,
      hasEmployee: true,
    }),
    {
      reviews: true,
      workloads: true,
      extensions: true,
      incoming: false,
      selection: false,
      consent: true,
    },
  )

  deepEqual(
    pendingApprovalGates({
      orgId: "org-1",
      capacityEnabled: false,
      canReview: true,
      manages: true,
      hasEmployee: true,
    }),
    {
      reviews: true,
      workloads: false,
      extensions: false,
      incoming: false,
      selection: false,
      consent: false,
    },
  )
})

test("summarizePendingApprovals filters pending items, non-actionable demands, and computes counts", () => {
  const result = summarizePendingApprovals({
    canReview: true,
    manages: true,
    capacityEnabled: true,
    hasEmployee: true,
    profileCount: 2,
    workloads: [
      { id: "w1", status: "pending" } as WorkloadRequestPublic,
      { id: "w2", status: "approved" } as WorkloadRequestPublic,
    ],
    extensions: [
      { id: "e1", status: "pending" } as ExtensionPublic,
      { id: "e3", status: "returned" } as ExtensionPublic,
    ],
    incomingData: {
      count: 1,
      data: [
        { id: "d1", can_reply: true } as DemandPublic,
        { id: "d2", can_reply: false } as DemandPublic,
      ],
    },
    selectionBorrows: [
      { id: "b1", status: "pending_selection" } as BorrowRequest,
      { id: "b2", status: "selected" } as BorrowRequest,
    ],
    consentBorrows: [
      { id: "b3", status: "pending_consent" } as BorrowRequest,
      { id: "b4", status: "waiting_commitment" } as BorrowRequest,
    ],
  })

  equal(result.pendingWorkloads.length, 1)
  equal(result.pendingExtensions.length, 1)
  equal(result.pendingExtensions[0].id, "e1")
  equal(result.demands.length, 1)
  equal(result.borrows.length, 2)
  deepEqual(result.counts, {
    profile: 2,
    workload: 2,
    demand: 1,
    borrow: 2,
  })
  equal(result.totalCount, 7)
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
    manages: false,
    hasEmployee: true,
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
      roles: ["dept_manager"],
      canReview: true,
      employeeId: "emp-1",
      capacityEnabled: true,
      queries: {
        profile: { isPending: false, isError: false, isSuccess: true, data: { count: 1 }, refetch: async () => {} },
        workloads: { isPending: false, isError: false, isSuccess: true, data: { data: [] }, refetch: async () => {} },
        extensions: { isPending: false, isError: false, isSuccess: true, data: { data: [] }, refetch: async () => {} },
        incoming: { isPending: false, isError: false, isSuccess: true, data: { count: 0, data: [] }, refetch: async () => {} },
        selection: { isPending: false, isError: false, isSuccess: true, data: [], refetch: async () => {} },
        consent: { isPending: false, isError: false, isSuccess: true, data: [], refetch: async () => {} },
      },
    }

    const wrap = (entry) => ({ ...entry })
    mock.module("@tanstack/react-query", () => ({
      queryOptions: (opts) => opts,
      useQuery: (opts) => {
        const key = opts.queryKey?.[2]
        if (key === "requests") return wrap(state.queries.workloads)
        if (key === "demands") return wrap(state.queries.incoming)
        if (key === "borrows") return wrap(opts.queryKey?.[3] ? state.queries.consent : state.queries.selection)
        return wrap(state.queries.workloads)
      },
    }))
    mock.module("@/hooks/useOrg", () => ({
      useOrg: () => ({
        org: state.org,
        roles: state.roles,
        canReview: state.canReview,
        employeeId: state.employeeId,
      }),
    }))
    mock.module("@/hooks/useReviews", () => ({
      useReviews: () => wrap(state.queries.profile),
    }))
    mock.module("@/components/Capacity/AssignmentFields", () => ({
      useExtensions: () => wrap(state.queries.extensions),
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
    equal(first.demandQueries === second.demandQueries, true)
    equal(first.borrowQueries === second.borrowQueries, true)
    equal(first.workloadQueries.length, 2)
    equal(first.borrowQueries.length, 2)

    state.queries.workloads = {
      ...state.queries.workloads,
      isPending: true,
      isSuccess: false,
    }
    const third = render()
    equal(third.profileQueries === second.profileQueries, true)
    equal(third.demandQueries === second.demandQueries, true)
    equal(third.borrowQueries === second.borrowQueries, true)
    equal(third.workloadQueries !== second.workloadQueries, true)
    equal(third.workloadQueries[0].isPending, true)

    state.canReview = false
    state.roles = []
    const fourth = render()
    const fifth = render()
    equal(fourth.profileQueries.length, 0)
    equal(fourth.workloadQueries.length, 0)
    equal(fourth.demandQueries.length, 0)
    equal(fourth.borrowQueries.length, 1)
    equal(fourth.profileQueries === fifth.profileQueries, true)
    equal(fourth.workloadQueries === fifth.workloadQueries, true)
    equal(fourth.demandQueries === fifth.demandQueries, true)
    equal(fourth.borrowQueries === fifth.borrowQueries, true)

    state.capacityEnabled = false
    const sixth = render()
    equal(sixth.borrowQueries.length, 0)
    equal(sixth.workloadQueries === fifth.workloadQueries, true)
  `
  const result = spawnSync(process.execPath, ["-e", script], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(result.status, 0, result.stderr || result.stdout)
})

test("ReviewsPage workload tab renders generic emptyAll when capacity is disabled and specific empty states when enabled", () => {
  const frontendDir = path.resolve(import.meta.dirname, "../..")
  const script = `
    import { mock } from "bun:test"
    import { equal } from "node:assert/strict"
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
      PENDING_DEMAND_PAGE_SIZE: 100,
      pendingDemandPageOptions: () => ({}),
      useBorrowRequests: () => ({}),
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
        pendingExtensions: [],
        demands: [],
        borrows: [],
        counts: { profile: 0, workload: 0, demand: 0, borrow: 0 },
        totalCount: 0,
        workloadQueries: state.capacityEnabled
          ? [{ isPending: false, isError: false, isSuccess: true, refetch: async () => {} }]
          : [],
        demandQueries: [],
        borrowQueries: [],
      }),
    }))

    const i18n = (await import("./src/i18n/index.ts")).default
    await i18n.changeLanguage("zh-CN")
    const { Route } = await import("./src/routes/_layout/reviews.index.tsx")
    const ReviewsPage = Route.options.component

    const emptyAll = i18n.t("reviews.list.emptyAll")
    const approvalsEmpty = i18n.t("capacity.approvals.empty")
    const extensionsEmpty = i18n.t("capacity.extensions.empty")

    state.capacityEnabled = false
    const disabledHtml = renderToStaticMarkup(createElement(ReviewsPage))
    equal(countOccurrences(disabledHtml, emptyAll), 1)
    equal(countOccurrences(disabledHtml, approvalsEmpty), 0)
    equal(countOccurrences(disabledHtml, extensionsEmpty), 0)

    state.capacityEnabled = true
    const enabledHtml = renderToStaticMarkup(createElement(ReviewsPage))
    equal(countOccurrences(enabledHtml, emptyAll), 0)
    equal(countOccurrences(enabledHtml, approvalsEmpty), 1)
    equal(countOccurrences(enabledHtml, extensionsEmpty), 1)
  `
  const result = spawnSync(process.execPath, ["-e", script], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(result.status, 0, result.stderr || result.stdout)
})
