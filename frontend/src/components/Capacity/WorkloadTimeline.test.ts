import { equal } from "node:assert/strict"
import { test } from "node:test"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import type { WorkloadPublic } from "@/client"
import { TooltipProvider } from "@/components/ui/tooltip"
import i18n from "@/i18n"
import { Approvals } from "./Approvals"
import { Timeline } from "./WorkloadTimeline"

function makeWorkloadRow(overrides?: Partial<WorkloadPublic>): WorkloadPublic {
  return {
    employee_id: "emp-1",
    employee_name: "Alice",
    department_id: "dept-1",
    department_name: "Engineering",
    jira_task_count: 0,
    base_percent: 0,
    platform_percent: 0,
    confirmed_percent: 0,
    band: "available",
    correction_pending: {},
    last_confirmed: null,
    weeks: [],
    unavailabilities: [],
    assignments: [],
    holds: [],
    ...overrides,
  }
}

test("Timeline safely renders null when weeks is empty without throwing", () => {
  const emptyHtml = renderToStaticMarkup(
    createElement(
      TooltipProvider,
      null,
      createElement(Timeline, {
        row: makeWorkloadRow({ weeks: [] }),
        onSelect: () => {},
      }),
    ),
  )
  equal(emptyHtml, "")

  const withSegmentsHtml = renderToStaticMarkup(
    createElement(
      TooltipProvider,
      null,
      createElement(Timeline, {
        row: makeWorkloadRow({
          weeks: [],
          assignments: [
            {
              id: "a1",
              demand_id: "d1",
              title: "Task",
              capability_name: "Backend",
              requesting_department_name: "Product",
              kind: "committed",
              allocation_percent: 40,
              start_date: "2027-01-04",
              due_date: "2027-01-08",
              legacy_start: false,
            },
          ],
        }),
        onSelect: () => {},
      }),
    ),
  )
  equal(withSegmentsHtml, "")
})

test("Timeline renders week buttons when weeks are present", () => {
  const html = renderToStaticMarkup(
    createElement(
      TooltipProvider,
      null,
      createElement(Timeline, {
        row: makeWorkloadRow({
          weeks: [
            {
              week_start: "2027-01-04",
              capacity_percent: 100,
              other_percent: 10,
              platform_percent: 30,
              hold_percent: 0,
              holds: [],
              status: "confirmed",
              confirmed_at: "2027-01-04T00:00:00Z",
              legacy_start: false,
            },
          ],
        }),
        onSelect: () => {},
      }),
    ),
  )
  equal(html.includes("<button"), true)
})

test("Approvals empty state renders workload and extension empty messages cleanly without duplicates", async () => {
  const prev = i18n.language
  try {
    await i18n.changeLanguage("zh-CN")
    const html = renderToStaticMarkup(
      createElement(Approvals, {
        orgId: "org-1",
        pendingWorkloads: [],
        pendingExtensions: [],
      }),
    )
    equal(html.includes(i18n.t("capacity.approvals.empty")), true)
    equal(html.includes(i18n.t("capacity.extensions.empty")), true)
    equal(html.includes(i18n.t("reviews.list.emptyAll")), false)
  } finally {
    await i18n.changeLanguage(prev)
  }
})
