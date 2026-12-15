import { deepEqual, equal, ok } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import { dirname, resolve } from "node:path"
import { describe, test } from "node:test"
import { fileURLToPath } from "node:url"
import type { RedactedDepartmentSummary } from "@/client"
import {
  employeeMatchCount,
  gotoStep,
  isImeEvent,
  isPeopleSettled,
  isTypingTarget,
  matchEntries,
  matchLegacy,
  matchRedactedSummaries,
  type PaletteRole,
  resolvePaletteRole,
  shouldShowRedactedCard,
  visibleEntries,
  workloadBadge,
} from "./commandPaletteModel"

const OWN = "00000000-0000-0000-0000-000000000001"
const ZH: Record<string, string> = {
  "common.nav.groups.orgAdmin": "企业管理",
  "common.nav.items.approvalRules": "审批规则",
}
const ids = (role: PaletteRole) =>
  visibleEntries(role, OWN, true).map((e) => e.id)
const idsOf = (role: PaletteRole, own: string | null, pending = 0) =>
  visibleEntries(role, own, true, pending).map((e) => e.id)

describe("role route matrix", () => {
  test("employee sees only own daily routes and the read-only dictionary", () => {
    deepEqual(ids("employee"), [
      "assistant",
      "inbox",
      "capacity-mine",
      "schedule",
      "goals",
      "profile",
      "settings",
      "dictionary",
    ])
  })
  test("dept_manager adds team routes but never an admin or write entry", () => {
    const r = ids("dept_manager")
    for (const id of ["reviews", "capacity-team", "employees", "org-chart"])
      ok(r.includes(id), id)
    for (const id of ["enter-admin", "approval-rules", "data-ai", "audit"])
      ok(!r.includes(id), id)
    ok(
      visibleEntries("dept_manager", undefined, true).every(
        (e) => e.id !== "profile",
      ),
    )
  })
  test("org_admin sees every daily route plus the admin shell entries", () => {
    const r = ids("org_admin")
    for (const id of [
      "assistant",
      "enter-admin",
      "data-ai",
      "audit",
      "onboarding",
    ])
      ok(r.includes(id), id)
  })
  test("admin-flavoured keywords surface only the dictionary for non-admins", () => {
    for (const role of ["employee", "dept_manager"] as const)
      for (const q of ["企业管理", "审批规则", "data-ai", "audit"])
        deepEqual(
          matchEntries(visibleEntries(role, OWN, true), q, (e) =>
            (e.keywordKeys ?? []).map((k) => ZH[k]),
          ).map((e) => e.id),
          ["dictionary"],
        )
  })
})

describe("legacy /admin/* mapping", () => {
  test("person path is isolated for non-admins and keeps the id case", () => {
    const [h] = matchLegacy("/admin/people/E099", "dept_manager")
    deepEqual(
      [h.href, h.note, h.selectable],
      ["/employees/E099", "isolated", true],
    )
  })
  test("admin config pages are unselectable for non-admins, enter shell for org_admin", () => {
    const hits = matchLegacy("/admin/model", "employee")
    deepEqual(
      hits.map((h) => [h.href, h.note, h.selectable]),
      [["/admin/data-ai?tab=model", "adminOnly", false]],
    )
    const [a] = matchLegacy("/admin/model", "org_admin")
    deepEqual([a.note, a.selectable, a.space], [null, true, "admin"])
  })
  test("plain keywords without admin never trigger legacy hits", () => {
    equal(matchLegacy("收件箱", "org_admin").length, 0)
  })
})

const key = (k: string, extra: object = {}) => ({ key: k, ...extra })
const run = (
  role: PaletteRole,
  seq: [string, number, object?][],
  canPlan = true,
) => {
  let armed: number | null = null
  let href: string | undefined
  for (const [k, at, extra] of seq) {
    const r = gotoStep(armed, key(k, extra), at, role, canPlan)
    armed = r.armedAt
    href = r.href
  }
  return href
}

describe("G-then-X", () => {
  test("maps I/L/S/E inside the 800ms window", () => {
    equal(
      run("employee", [
        ["g", 0],
        ["i", 800],
      ]),
      "/inbox",
    )
    equal(
      run("employee", [
        ["g", 0],
        ["l", 10],
      ]),
      "/capacity?tab=mine",
    )
    equal(
      run("employee", [
        ["g", 0],
        ["s", 10],
      ]),
      "/plan/schedule",
    )
    equal(
      run("org_admin", [
        ["G", 0],
        ["E", 10],
      ]),
      "/employees",
    )
  })
  test("window expiry and employee G E are ignored", () => {
    equal(
      run("employee", [
        ["g", 0],
        ["i", 801],
      ]),
      undefined,
    )
    equal(
      run("employee", [
        ["g", 0],
        ["e", 10],
      ]),
      undefined,
    )
  })
  test("typing targets and modifiers never trigger", () => {
    for (const tagName of ["INPUT", "TEXTAREA", "SELECT"])
      equal(
        run("org_admin", [
          ["g", 0, { target: { tagName } }],
          ["i", 10, { target: { tagName } }],
        ]),
        undefined,
      )
    ok(isTypingTarget({ tagName: "DIV", isContentEditable: true }))
    ok(!isTypingTarget({ tagName: "BUTTON" }))
    equal(
      run("employee", [
        ["g", 0],
        ["i", 10, { metaKey: true }],
      ]),
      undefined,
    )
    equal(
      run("employee", [
        ["g", 0, { ctrlKey: true }],
        ["i", 10],
      ]),
      undefined,
    )
  })
})

describe("cross-department redaction", () => {
  const summaries: RedactedDepartmentSummary[] = [
    {
      department_id: "d1",
      department_name: "测试部",
      department_path: ["总部", "测试部"],
      employee_count: 5,
      load_min_percent: 60,
      load_max_percent: 75,
      available_borrow_count: 2,
      manager_approval_required: true,
    },
  ]
  test("projection exposes only department aggregates (0 PII keys)", () => {
    const [c] = matchRedactedSummaries("测试部", summaries)
    deepEqual(Object.keys(c).sort(), ["borrowable", "name", "path", "range"])
    deepEqual(c, {
      name: "测试部",
      path: "总部 / 测试部",
      range: "60–75%",
      borrowable: 2,
    })
  })
  test("unmatched employee code yields no aggregate but still shows the card", () => {
    deepEqual(matchRedactedSummaries("E099", summaries), [])
    const base = {
      query: "E099",
      summaryMatches: 0,
      entryMatches: 0,
      employeeMatches: 0,
    }
    ok(shouldShowRedactedCard({ ...base, role: "dept_manager" }))
    ok(shouldShowRedactedCard({ ...base, role: "employee" }))
    ok(!shouldShowRedactedCard({ ...base, role: "org_admin" }))
    ok(!shouldShowRedactedCard({ ...base, role: "employee", entryMatches: 1 }))
    ok(!shouldShowRedactedCard({ ...base, role: "employee", query: " " }))
  })
  test("role resolution prefers the highest role", () => {
    equal(
      resolvePaletteRole(["employee", "dept_manager", "org_admin"]),
      "org_admin",
    )
    equal(resolvePaletteRole(["employee"]), "employee")
  })
})

describe("NERE-2707 gate 1 round 1 regressions", () => {
  test("legacy bookmarks keep parameters and alias keywords resolve", () => {
    const id = "00000000-0000-0000-0000-000000000001"
    for (const [query, href] of [
      ["/admin/people?tab=org-chart", "/org-chart"],
      ["/admin/accounts?filter=roles", "/employees?filter=roles"],
      [`/admin/people/${id}?tab=account`, `/employees/${id}?tab=account`],
      ["work-records", "/admin/data-ai?tab=work-records"],
    ])
      deepEqual(
        matchLegacy(query, "org_admin").map((hit) => hit.href),
        [href],
      )
    // A manager-only target stays unselectable for an employee.
    const [hit] = matchLegacy("/admin/people?tab=org-chart", "employee")
    deepEqual([hit.note, hit.selectable], ["needManager", false])
  })
  test("planning entries and L/S keys disappear when the module is off", () => {
    for (const role of ["employee", "dept_manager", "org_admin"] as const) {
      const off = visibleEntries(role, OWN, false).map((e) => e.id)
      for (const id of ["capacity-mine", "capacity-team", "schedule", "goals"])
        ok(!off.includes(id), `${role}:${id}`)
      ok(off.includes("inbox"))
    }
    equal(
      run(
        "employee",
        [
          ["g", 0],
          ["s", 10],
        ],
        false,
      ),
      undefined,
    )
    equal(
      run(
        "employee",
        [
          ["g", 0],
          ["l", 10],
        ],
        false,
      ),
      undefined,
    )
    equal(
      run(
        "employee",
        [
          ["g", 0],
          ["i", 10],
        ],
        false,
      ),
      "/inbox",
    )
  })
  test("IME composition owns Enter and arrows", () => {
    ok(isImeEvent({ key: "Enter", nativeEvent: { isComposing: true } }))
    ok(isImeEvent({ key: "Process" }))
    ok(isImeEvent({ key: "Enter", keyCode: 229 }))
    ok(!isImeEvent({ key: "Enter", nativeEvent: { isComposing: false } }))
  })
  test("employee own-name hit hides the isolation card, out-of-scope shows it", () => {
    const base = {
      role: "employee" as const,
      query: "自己",
      summaryMatches: 0,
      entryMatches: 0,
    }
    ok(
      !shouldShowRedactedCard({
        ...base,
        employeeMatches: employeeMatchCount(true, 1),
      }),
    )
    ok(
      shouldShowRedactedCard({
        ...base,
        employeeMatches: employeeMatchCount(true, 0),
      }),
    )
    // Pending lookups assume a hit so the card never flashes.
    ok(
      !shouldShowRedactedCard({
        ...base,
        employeeMatches: employeeMatchCount(false, 0),
      }),
    )
  })
})

describe("NERE-2707 gate 1 round 2 regressions", () => {
  test("legacy assistant bookmark preserves its session and migration state", () => {
    const id = "00000000-0000-0000-0000-000000000001"
    const [hit] = matchLegacy(`/admin/assistant?session=${id}`, "org_admin")
    equal(hit.href, `/assistant?session=${id}`)
    equal(hit.migratedFrom, "/admin/assistant")
    const [plain] = matchLegacy("/admin/assistant", "org_admin")
    equal(plain.href, "/assistant")
    const [person] = matchLegacy(`/admin/people/${id}`, "dept_manager")
    equal(person.migratedFrom, "/admin/people/$employeeId")
    // Unrelated parameters never leak into the assistant target.
    const [noisy] = matchLegacy("/admin/assistant?x=1&session=a", "org_admin")
    equal(noisy.href, "/assistant?session=a")
  })

  test("legacy assistant links restart without a session and keep the session otherwise", () => {
    const frontendDir = resolve(
      dirname(fileURLToPath(import.meta.url)),
      "..",
      "..",
      "..",
    )
    const script = `import { mock } from "bun:test"
import { defaultParseSearch } from "@tanstack/react-router"
import { deepEqual } from "node:assert/strict"
const destinations = []
let query = "/admin/assistant?prompt=Check+status"
const jsx = (type, props) => ({ type, props })
mock.module("react", () => ({
  useCallback: (fn) => fn, useEffect: () => {}, useMemo: (fn) => fn(),
  useRef: () => ({}), useState: (v) => [v === "" ? query : v === false ? true : v, () => {}],
}))
mock.module("react/jsx-runtime", () => ({ jsx, jsxs: jsx }))
mock.module("react/jsx-dev-runtime", () => ({ jsxDEV: jsx }))
mock.module("@tanstack/react-query", () => ({ useQuery: () => ({}) }))
mock.module("@tanstack/react-router", () => ({ defaultParseSearch, useNavigate: () => (v) => destinations.push(v) }))
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (key) => key }) }))
mock.module("lucide-react", () => ({ Search: "svg", ShieldAlert: "svg" }))
mock.module("@/client", () => ({ CapacityService: {}, EmployeesService: {} }))
mock.module("@/components/Capacity/shared", () => ({ useCapacitySettings: () => ({}) }))
mock.module("@/components/Sidebar/SpacePanel", () => ({ CMDK_OPEN_EVENT: "open", resolveCanPlan: () => false }))
mock.module("@/components/ui/dialog", () => ({ Dialog: "div", DialogContent: "div", DialogDescription: "p", DialogTitle: "h1" }))
mock.module("@/hooks/usePendingApprovals", () => ({ usePendingApprovals: () => ({ totalCount: 0 }) }))
mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ roles: ["org_admin"], employeeId: "self", managedDepartmentIds: [] }) }))
mock.module("@/lib/utils", () => ({ cn: () => "" }))
const { CommandPalette } = await import("./src/components/Navigation/CommandPalette")
const enter = () => CommandPalette().props.children.props.children[2].props.children[1].props.onKeyDown({ key: "Enter", preventDefault() {} })
enter()
deepEqual(
  [destinations[0].to, destinations[0].search.prompt, destinations[0].state.migratedFrom, destinations[0].state.assistantRestart > 0],
  ["/assistant", "Check status", "/admin/assistant", true],
)
query = "/admin/assistant?session=s-1"
enter()
deepEqual(
  [destinations[1].search.session, destinations[1].state],
  ["s-1", { migratedFrom: "/admin/assistant" }],
)
// TanStack serialises strings as JSON: the quoted session must reach the route as a bare id, like a direct visit.
query = "/admin/assistant?session=%22abc%22"
enter()
deepEqual(destinations[2].search.session, "abc")
`
    // A separate Bun process keeps the module stubs away from the other tests.
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })

  test("cached department aggregates are not rendered once the planning module is off", () => {
    const frontendDir = resolve(
      dirname(fileURLToPath(import.meta.url)),
      "..",
      "..",
      "..",
    )
    const script = `import { mock } from "bun:test"
import { defaultParseSearch } from "@tanstack/react-router"
import { equal } from "node:assert/strict"
let enabled = true
const cached = { redacted_department_summaries: [{ department_name: "Team B", load_min_percent: 60, load_max_percent: 75 }], data: [] }
mock.module("react", () => ({
  useCallback: (fn) => fn, useEffect: () => {}, useMemo: (fn) => fn(),
  useRef: () => ({}), useState: (v) => [v === "" ? "Team B" : v === false ? true : v, () => {}],
}))
const jsx = (type, props) => ({ type, props })
mock.module("react/jsx-runtime", () => ({ jsx, jsxs: jsx }))
mock.module("react/jsx-dev-runtime", () => ({ jsxDEV: jsx }))
mock.module("@tanstack/react-query", () => ({ useQuery: ({ queryKey }) => queryKey[1] === "workloads" ? { data: cached } : { isSuccess: true } }))
mock.module("@tanstack/react-router", () => ({ defaultParseSearch, useNavigate: () => () => {} }))
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (key) => key }) }))
mock.module("lucide-react", () => ({ Search: "svg", ShieldAlert: "svg" }))
mock.module("@/client", () => ({ CapacityService: {}, EmployeesService: {} }))
mock.module("@/components/Capacity/shared", () => ({ useCapacitySettings: () => ({ data: { enabled } }) }))
mock.module("@/components/Sidebar/SpacePanel", () => ({ CMDK_OPEN_EVENT: "open", resolveCanPlan: (on) => on }))
mock.module("@/components/ui/dialog", () => ({ Dialog: "div", DialogContent: "div", DialogDescription: "p", DialogTitle: "h1" }))
mock.module("@/hooks/usePendingApprovals", () => ({ usePendingApprovals: () => ({ totalCount: 0 }) }))
mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ org: { id: "org" }, roles: ["dept_manager"], managedDepartmentIds: [] }) }))
mock.module("@/lib/utils", () => ({ cn: () => "" }))
const { CommandPalette } = await import("./src/components/Navigation/CommandPalette")
equal(JSON.stringify(CommandPalette()).includes("common.nav.cmdk.redacted.range"), true)
enabled = false
equal(JSON.stringify(CommandPalette()).includes("common.nav.cmdk.redacted.range"), false)
`
    // A separate Bun process keeps the module stubs away from the other tests.
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})

describe("NERE-2743 gate 2 round 1 fixes", () => {
  // CB1/CB2: same rules as SpacePanel. Assistant = admin or bound employee, reviews = manager or a pending item,
  // my workload = bound employee.
  const visibility: [PaletteRole, string | null, number, string, boolean][] = [
    ["employee", OWN, 0, "assistant", true],
    ["employee", null, 0, "assistant", false],
    ["employee", OWN, 0, "reviews", false],
    ["employee", OWN, 2, "reviews", true],
    ["employee", OWN, 0, "capacity-mine", true],
    ["dept_manager", null, 0, "capacity-mine", false],
    ["dept_manager", null, 0, "capacity-team", true],
    ["dept_manager", null, 0, "assistant", false],
    ["dept_manager", OWN, 0, "reviews", true],
    ["org_admin", null, 0, "assistant", true],
    ["org_admin", null, 0, "capacity-mine", false],
    ["org_admin", null, 0, "capacity-team", true],
    ["org_admin", OWN, 0, "capacity-mine", true],
  ]
  for (const [role, own, pending, id, shown] of visibility)
    test(`${role} ${own ? "bound" : "unbound"} pending=${pending}: ${id} ${shown ? "visible" : "hidden"}`, () => {
      equal(idsOf(role, own, pending).includes(id), shown)
    })

  test("G L needs a bound employee while G I is unaffected", () => {
    const seq = (k: string, hasEmployee: boolean) => {
      const a = gotoStep(null, key("g"), 0, "org_admin", true, hasEmployee)
      return gotoStep(a.armedAt, key(k), 10, "org_admin", true, hasEmployee)
        .href
    }
    equal(seq("l", false), undefined)
    equal(seq("l", true), "/capacity?tab=mine")
    equal(seq("i", false), "/inbox")
  })

  // CB3: only the first `?` splits path and query; the query is never trimmed.
  const assistantQuery = (q: string) =>
    new URLSearchParams(matchLegacy(q, "employee")[0].href.split("?")[1])
  test("legacy assistant link keeps `?` and a trailing `/` inside parameter values", () => {
    const a = assistantQuery("/admin/assistant?prompt=why?now&session=abc")
    deepEqual([a.get("prompt"), a.get("session")], ["why?now", "abc"])
    equal(
      matchLegacy("/admin/assistant?prompt=why?now&session=abc", "employee")[0]
        .href,
      "/assistant?prompt=why%3Fnow&session=abc",
    )
    equal(
      assistantQuery("/admin/assistant?prompt=help/").get("prompt"),
      "help/",
    )
    // Only the path loses its trailing slash.
    equal(
      assistantQuery("/admin/assistant/?prompt=a/&session=s/").get("session"),
      "s/",
    )
    equal(matchLegacy("/admin/assistant/", "employee")[0].href, "/assistant")
  })

  // Same fragment, empty-value and JSON-quoting semantics as visiting the legacy route directly.
  for (const [input, expected] of [
    ["/admin/assistant?prompt=report/#section", "report/"],
    ["/admin/assistant?prompt=report/%23section", "report/#section"],
    ["/admin/assistant?prompt=&session=abc", ""],
  ] as const)
    test(`preserves the direct legacy route prompt for ${input}`, () => {
      const [hit] = matchLegacy(input, "employee")
      const target = new URL(hit.href, "https://example.invalid")
      equal(target.searchParams.get("prompt"), expected)
    })
  test("legacy assistant session follows the router's JSON-first parsing", () => {
    const sessionOf = (q: string) =>
      new URL(matchLegacy(q, "employee")[0].href, "https://example.invalid")
        .searchParams
    equal(sessionOf("/admin/assistant?session=%22abc%22").get("session"), "abc")
    equal(
      sessionOf("/admin/assistant?prompt=&session=abc").get("session"),
      "abc",
    )
    // A numeric prompt is not a string to the router, so the direct route drops it too.
    equal(
      sessionOf("/admin/assistant?prompt=123&session=a").has("prompt"),
      false,
    )
  })

  // CB7: nothing identifiable may stay on screen while the lookup refreshes, fails, or lags the input.
  test("employee hits show only for a fresh, successful lookup of the current query", () => {
    const fresh = { isSuccess: true, fetchStatus: "idle", isError: false }
    equal(isPeopleSettled(fresh, "Al", " Al "), true)
    equal(
      isPeopleSettled({ ...fresh, fetchStatus: "fetching" }, "Al", "Al"),
      false,
    )
    // A refresh paused by a lost connection keeps the old data but is not settled.
    equal(
      isPeopleSettled({ ...fresh, fetchStatus: "paused" }, "Al", "Al"),
      false,
    )
    equal(isPeopleSettled({ ...fresh, isError: true }, "Al", "Al"), false)
    equal(isPeopleSettled({ ...fresh, isSuccess: false }, "Al", "Al"), false)
    equal(isPeopleSettled(fresh, "A", "Al"), false)
  })

  // CB9: the same pill as the sidebar, from the week the server already returned.
  test("workload badge mirrors the sidebar tiers", () => {
    const week = (over: object) =>
      ({
        status: "confirmed",
        other_percent: 40,
        platform_percent: 25,
        capacity_percent: 100,
        ...over,
      }) as never
    deepEqual(workloadBadge(week({})), { pct: 65, tierKey: "regular" })
    deepEqual(workloadBadge(week({ platform_percent: 40 })), {
      pct: 80,
      tierKey: "elastic",
    })
    deepEqual(workloadBadge(week({ platform_percent: 70 })), {
      pct: 110,
      tierKey: "overLimit",
    })
    // Above the personal capacity counts as over the limit even below 100%.
    deepEqual(workloadBadge(week({ capacity_percent: 60 })), {
      pct: 65,
      tierKey: "overLimit",
    })
    deepEqual(workloadBadge(week({ status: "unconfirmed" })), {
      pct: null,
      tierKey: "unconfirmed",
    })
    deepEqual(workloadBadge(week({ other_percent: null })), {
      pct: null,
      tierKey: "unconfirmed",
    })
    equal(workloadBadge(undefined), null)
  })

  test("rendered palette: stale hits vanish, managed rows carry their tier, approvals follow the pending count", () => {
    const frontendDir = resolve(
      dirname(fileURLToPath(import.meta.url)),
      "..",
      "..",
      "..",
    )
    const script = `import { mock } from "bun:test"
import { defaultParseSearch } from "@tanstack/react-router"
import { equal } from "node:assert/strict"
let query = "Al"
let people = {}
let pending = 0
const hit = { id: "e1", display_name: "Alice", employee_code: "E01", department: { name: "Dev" } }
const ok = { isSuccess: true, fetchStatus: "idle", isError: false, data: { data: [hit] } }
const workloads = { data: [{ employee_id: "e1", weeks: [{ status: "confirmed", other_percent: 40, platform_percent: 25, capacity_percent: 100 }] }], redacted_department_summaries: [] }
mock.module("react", () => ({
  useCallback: (fn) => fn, useEffect: () => {}, useMemo: (fn) => fn(),
  useRef: () => ({}), useState: (v) => [v === "" ? query : v === false ? true : v, () => {}],
}))
const jsx = (type, props) => ({ type, props })
mock.module("react/jsx-runtime", () => ({ jsx, jsxs: jsx }))
mock.module("react/jsx-dev-runtime", () => ({ jsxDEV: jsx }))
mock.module("@tanstack/react-query", () => ({ useQuery: ({ queryKey }) => queryKey[1] === "workloads" ? { data: workloads } : people }))
mock.module("@tanstack/react-router", () => ({ defaultParseSearch, useNavigate: () => () => {} }))
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (key) => key }) }))
mock.module("lucide-react", () => ({ Search: "svg", ShieldAlert: "svg" }))
mock.module("@/client", () => ({ CapacityService: {}, EmployeesService: {} }))
mock.module("@/components/Capacity/shared", () => ({ useCapacitySettings: () => ({ data: { enabled: true } }) }))
mock.module("@/components/Sidebar/SpacePanel", () => ({ CMDK_OPEN_EVENT: "open", resolveCanPlan: (on) => on }))
mock.module("@/components/ui/dialog", () => ({ Dialog: "div", DialogContent: "div", DialogDescription: "p", DialogTitle: "h1" }))
mock.module("@/hooks/usePendingApprovals", () => ({ usePendingApprovals: () => ({ totalCount: pending }) }))
mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ org: { id: "org" }, roles: [globalThis.role], employeeId: "self", managedDepartmentIds: [] }) }))
mock.module("@/lib/utils", () => ({ cn: () => "" }))
const { CommandPalette } = await import("./src/components/Navigation/CommandPalette")
const html = () => JSON.stringify(CommandPalette())
globalThis.role = "dept_manager"
people = ok
equal(html().includes("E01 · Dev · 65% common.nav.workloadTier.regular"), true)
for (const stale of [{ ...ok, fetchStatus: "fetching" }, { ...ok, fetchStatus: "paused" }, { ...ok, isError: true, isSuccess: false }]) {
  people = stale
  equal(html().includes("Alice"), false)
  equal(html().includes("E01"), false)
}
query = ""
people = {}
globalThis.role = "employee"
equal(html().includes("common.nav.items.aiAssistant"), true)
equal(html().includes("common.nav.items.reviews"), false)
pending = 2
equal(html().includes("common.nav.items.reviews"), true)
`
    // A separate Bun process keeps the module stubs away from the other tests.
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
