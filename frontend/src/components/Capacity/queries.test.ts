import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { test } from "node:test"
import { AxiosError, AxiosHeaders } from "axios"
import type { WorkloadPublic } from "@/client"
import i18n from "@/i18n"
import { createLocaleQueryClient } from "@/i18n/localeQuerySync"
import { capacityKeys, invalidateWorkloadMutation } from "./queries"
import { shouldRetryCapacitySettings } from "./shared"
import { taskSegmentsFor } from "./WorkloadGanttShared"

test("capacityKeys keeps prefix structure for workload queries", () => {
  const teamKey = capacityKeys.workloadTeam("org-1", "2027-01-04")
  deepEqual(teamKey.slice(0, 2), capacityKeys.all("org-1"))
  deepEqual(teamKey.slice(0, 3), ["capacity", "org-1", "team"])
})

test("taskSegmentsFor updates borrow/hold copy when locale changes across identical QueryClient structural-sharing refetches", async () => {
  const makeRow = (): WorkloadPublic => ({
    employee_id: "e",
    employee_name: "Alice",
    department_id: "d",
    department_name: "Eng",
    jira_task_count: 0,
    base_percent: 0,
    platform_percent: 35,
    confirmed_percent: 35,
    band: "available",
    correction_pending: {},
    last_confirmed: null,
    weeks: [],
    unavailabilities: [],
    assignments: [
      {
        id: "a1",
        demand_id: "dem-1",
        title: "Synthetic",
        capability_name: "Delivery",
        requesting_department_name: "Sales",
        kind: "borrow",
        allocation_percent: 25,
        start_date: "2027-01-04",
        due_date: "2027-01-08",
        legacy_start: true,
      },
    ],
    holds: [
      {
        proposal_id: "p",
        demand_id: "dem-2",
        title: "Synthetic hold",
        capability_name: "Delivery",
        requesting_department_name: "Ops",
        is_borrow: false,
        allocation_percent: 10,
        start_date: "2027-01-04",
        end_date: "2027-01-08",
        expires_at: "2027-01-08T10:00:00Z",
      },
    ],
  })
  const { queryClient } = createLocaleQueryClient(() => {})
  const key = capacityKeys.workloadTeam("org-1")
  const previous = i18n.language
  try {
    await i18n.changeLanguage("zh-CN")
    queryClient.setQueryData(key, makeRow())
    const before = queryClient.getQueryData<WorkloadPublic>(key)!
    const zhSegs = taskSegmentsFor(before, i18n.getFixedT("zh-CN"))
    equal(zhSegs[0].label, "借调 · Synthetic · 25%")
    equal(zhSegs[0].note, "开始日期未确认")
    equal(zhSegs[1].label, "暂留 · Synthetic hold · 10%")
    equal(zhSegs[1].note?.startsWith("待确认，到期："), true)

    await i18n.changeLanguage("en")
    queryClient.setQueryData(key, makeRow())
    const afterEn = queryClient.getQueryData<WorkloadPublic>(key)!
    equal(before === afterEn, true)
    const enSegs = taskSegmentsFor(afterEn, i18n.getFixedT("en"))
    equal(enSegs[0].label, "Borrow · Synthetic · 25%")
    equal(enSegs[0].note, "Start date unconfirmed")
    equal(enSegs[1].label, "Hold · Synthetic hold · 10%")
    equal(enSegs[1].note?.startsWith("Pending confirmation, expires:"), true)

    await i18n.changeLanguage("zh-CN")
    queryClient.setQueryData(key, makeRow())
    const afterZh = queryClient.getQueryData<WorkloadPublic>(key)!
    equal(before === afterZh, true)
    const zhAgain = taskSegmentsFor(afterZh, i18n.getFixedT("zh-CN"))
    equal(zhAgain[0].label, "借调 · Synthetic · 25%")
    equal(zhAgain[1].label, "暂留 · Synthetic hold · 10%")
  } finally {
    await i18n.changeLanguage(previous)
    queryClient.clear()
  }
})

test("invalidateWorkloadMutation refreshes workload and inbox caches while preserving static metadata and cross-org caches", async () => {
  const { queryClient } = createLocaleQueryClient(() => {})
  try {
    const invalidatedKeys = [
      capacityKeys.workloadTeam("org-1"),
      capacityKeys.workloadMe("org-1"),
      capacityKeys.workloadRequests("org-1"),
      capacityKeys.carryOverPreview("org-1", "all"),
      ["inbox", "org-1"] as const,
    ]
    const preservedKeys = [
      capacityKeys.orgDepartments("org-1"),
      capacityKeys.settings("org-1"),
      capacityKeys.workloadTeam("org-2"),
      capacityKeys.forecastPolicies("org-1"),
    ]
    for (const key of [...invalidatedKeys, ...preservedKeys]) {
      queryClient.setQueryData(key, { ok: true })
    }

    await invalidateWorkloadMutation(queryClient, "org-1", { inbox: true })

    for (const key of invalidatedKeys) {
      equal(
        queryClient.getQueryState(key)?.isInvalidated,
        true,
        `expected ${JSON.stringify(key)} to be invalidated`,
      )
    }
    for (const key of preservedKeys) {
      equal(
        queryClient.getQueryState(key)?.isInvalidated,
        false,
        `expected ${JSON.stringify(key)} not to be invalidated`,
      )
    }
  } finally {
    queryClient.clear()
  }
})

test("shouldRetryCapacitySettings fails fast on 403/404 and retries transient errors", () => {
  const err = (status: number) =>
    new AxiosError("err", undefined, undefined, undefined, {
      status,
      statusText: "",
      headers: {},
      config: { headers: new AxiosHeaders() },
      data: {},
    })
  equal(shouldRetryCapacitySettings(0, err(403)), false)
  equal(shouldRetryCapacitySettings(0, err(404)), false)
  equal(shouldRetryCapacitySettings(0, err(500)), true)
  equal(shouldRetryCapacitySettings(2, new Error("network")), true)
  equal(shouldRetryCapacitySettings(3, new Error("network")), false)
})

test("capacity route redirects legacy tabs cleanly without throwing unhandled errors", () => {
  const frontendDir = path.resolve(import.meta.dirname, "../../..")
  const script = `
    import { mock } from "bun:test"
    import { deepEqual, equal } from "node:assert/strict"

    const router = await import("@tanstack/react-router")
    mock.module("@tanstack/react-router", () => ({
      ...router,
      createFileRoute: () => (opts) => ({ options: opts }),
      redirect: (opts) => ({ __redirect: opts }),
    }))

    const { Route } = await import("./src/routes/_layout/capacity.tsx")
    const runBeforeLoad = (search) => {
      try {
        Route.options.beforeLoad({ search })
        return null
      } catch (err) {
        return err.__redirect ?? err
      }
    }

    for (const tab of ["outgoing", "incoming", "projects", "borrows"]) {
      deepEqual(runBeforeLoad({ tab }), { to: "/plan/schedule", replace: true })
    }
    deepEqual(runBeforeLoad({ tab: "assignments" }), {
      to: "/capacity",
      search: { tab: "mine" },
      replace: true,
    })
    deepEqual(runBeforeLoad({ tab: "approvals" }), {
      to: "/reviews",
      search: { type: "workload" },
      replace: true,
    })
    equal(runBeforeLoad({ tab: "team" }), null)
    equal(runBeforeLoad({ tab: "mine" }), null)
  `
  const result = spawnSync(process.execPath, ["-e", script], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(result.status, 0, result.stderr || result.stdout)
})
