import { equal } from "node:assert/strict"
import { test } from "node:test"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import type { WorkloadPublic } from "@/client"
import { TooltipProvider } from "@/components/ui/tooltip"
import i18n from "@/i18n"
import {
  resolveWorkloadRingState,
  WorkloadRingBadge,
} from "./WorkloadRingBadge"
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

test("WorkloadRingBadge encodes 70%, 100%, 105%, hold=20%, and unconfirmed states per Option B", async () => {
  const prev = i18n.language
  try {
    await i18n.changeLanguage("zh-CN")
    const cases: [
      Parameters<typeof WorkloadRingBadge>[0],
      string,
      string[],
      string[],
    ][] = [
      [{ percent: 70 }, "regular", ["#0d9488", "常规配额"], ["不可保存"]],
      [{ percent: 100 }, "elastic", ["#f59e0b", "赶工额度"], ["不可保存"]],
      [{ percent: 105 }, "over_limit", ["#dc2626", "不可保存"], ["赶工额度"]],
      [
        { percent: 80, holdPercent: 20 },
        "elastic",
        ['stroke-dasharray="4 2"', "#0284c7", "60+20% 预占"],
        [],
      ],
      [
        { percent: null, previewLabel: "→ 预览 65%" },
        "unconfirmed",
        ["→ 预览 65%"],
        [],
      ],
    ]
    for (const [props, expectedState, mustHave, mustNotHave] of cases) {
      equal(resolveWorkloadRingState(props.percent), expectedState)
      const html = renderToStaticMarkup(createElement(WorkloadRingBadge, props))
      equal(html.includes(`data-load-state="${expectedState}"`), true)
      for (const s of mustHave) equal(html.includes(s), true, `missing ${s}`)
      for (const s of mustNotHave)
        equal(html.includes(s), false, `unexpected ${s}`)
    }
    const previewHtml = renderToStaticMarkup(
      createElement(WorkloadRingBadge, {
        percent: 40,
        loadState: "unconfirmed",
        previewLabel: "→ 预览 40%",
      }),
    )
    equal(previewHtml.includes("#0d9488"), true)
    equal(previewHtml.includes(">40%</span>"), true)
    equal(previewHtml.includes("→ 预览 40%"), true)
  } finally {
    await i18n.changeLanguage(prev)
  }
})

test("stale self-report is excluded from the known overload", async () => {
  const prev = i18n.language
  try {
    await i18n.changeLanguage("zh-CN")
    const html = renderToStaticMarkup(
      createElement(
        TooltipProvider,
        null,
        createElement(Timeline, {
          row: makeWorkloadRow({
            weeks: [
              {
                week_start: "2027-01-11",
                status: "stale",
                capacity_percent: 60,
                other_percent: 40,
                platform_percent: 70,
                load_state: "unconfirmed",
                hold_percent: 0,
                holds: [],
                legacy_start: false,
                confirmed_at: "2026-11-02T00:00:00Z",
              },
            ],
          }),
          onSelect: () => {},
        }),
      ),
    )
    equal(html.includes('data-load-state="over_limit"'), true)
    equal(html.includes("70% / 60%"), true)
    equal(html.includes("需重新确认"), true)
    equal(html.includes("110%"), false)
  } finally {
    await i18n.changeLanguage(prev)
  }
})

test("unconfirmed overload does not add a cell element", () => {
  const render = (platform_percent: number) =>
    renderToStaticMarkup(
      createElement(
        TooltipProvider,
        null,
        createElement(Timeline, {
          row: makeWorkloadRow({
            weeks: [
              {
                week_start: "2027-01-11",
                status: "unconfirmed",
                capacity_percent: 60,
                other_percent: null,
                platform_percent,
                hold_percent: 0,
                holds: [],
                confirmed_at: null,
                legacy_start: false,
              },
            ],
          }),
          onSelect: () => {},
        }),
      ),
    )
  const count = (html: string) =>
    (html.match(/<[a-z][a-z0-9-]*(?=[\s>])/g) ?? []).length
  equal(count(render(70)), count(render(60)))
})

test("NERE-2883 C5 an unconfirmed week over its leave cap renders red with the real percentage", async () => {
  const prev = i18n.language
  try {
    await i18n.changeLanguage("zh-CN")
    const html = renderToStaticMarkup(
      createElement(
        TooltipProvider,
        null,
        createElement(Timeline, {
          row: makeWorkloadRow({
            weeks: [
              {
                week_start: "2027-01-11",
                capacity_percent: 60,
                other_percent: null,
                platform_percent: 70,
                hold_percent: 0,
                holds: [],
                status: "unconfirmed",
                confirmed_at: null,
                legacy_start: false,
                forecast_other_percent: 20,
              },
            ],
          }),
          onSelect: () => {},
        }),
      ),
    )
    equal(html.includes("70% / 60%"), true)
    equal(html.includes("border-red-600/30"), true) // red surface beats the forecast stripes
    equal(html.includes("border-dashed border-sky-500/50"), false)
  } finally {
    await i18n.changeLanguage(prev)
  }
})
