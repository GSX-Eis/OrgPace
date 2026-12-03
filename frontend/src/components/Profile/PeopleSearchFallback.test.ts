import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { afterEach, describe, test } from "node:test"
import i18n, { setLocale } from "@/i18n"
import {
  applyPeopleSearchFilterChange,
  buildPeopleSearchQuery,
  hasActivePeopleSearchFilters,
  INITIAL_PEOPLE_SEARCH_FILTERS,
  visibleEmployeeFilterFields,
} from "./PeopleSearchFallback"

afterEach(() => setLocale("zh-CN", { invalidate: false }))

describe("PeopleSearchFallback", () => {
  test("visibleEmployeeFilterFields, include_ungraded lifecycle, and buildPeopleSearchQuery", () => {
    deepEqual(visibleEmployeeFilterFields(), [])
    deepEqual(visibleEmployeeFilterFields(["work_location"]), ["work_location"])
    deepEqual(
      visibleEmployeeFilterFields(["hire_date", "job_family", "work_location"]),
      ["job_family", "work_location", "hire_date"],
    )

    const withCap = applyPeopleSearchFilterChange(
      INITIAL_PEOPLE_SEARCH_FILTERS,
      "capability_key",
      "backend_api",
    )
    equal(
      applyPeopleSearchFilterChange(withCap, "include_ungraded", true)
        .include_ungraded,
      undefined,
    )
    const withUngraded = applyPeopleSearchFilterChange(
      applyPeopleSearchFilterChange(withCap, "minimum_level", "routine"),
      "include_ungraded",
      true,
    )
    equal(withUngraded.include_ungraded, true)
    const clearedLevel = applyPeopleSearchFilterChange(
      withUngraded,
      "minimum_level",
      "",
    )
    deepEqual(
      [clearedLevel.minimum_level, clearedLevel.include_ungraded],
      [undefined, undefined],
    )
    const changedCap = applyPeopleSearchFilterChange(
      withUngraded,
      "capability_key",
      "ui",
    )
    deepEqual(
      [changedCap.minimum_level, changedCap.include_ungraded],
      [undefined, undefined],
    )

    const dirty = {
      capability_key: "backend_api",
      minimum_level: undefined,
      include_ungraded: true,
      statuses: [],
      job_family: "  研发  ",
      work_location: "   ",
      hire_date_from: "2024-01-01",
      hire_date_to: "2025-12-31",
    }
    const q1 = buildPeopleSearchQuery(dirty, ["work_location"])
    deepEqual(
      [
        q1.include_ungraded,
        q1.job_family,
        q1.work_location,
        q1.hire_date_from,
        q1.hire_date_to,
      ],
      [undefined, undefined, undefined, undefined, undefined],
    )
    const q2 = buildPeopleSearchQuery(
      {
        ...dirty,
        minimum_level: "independent_complex",
        work_location: " 上海 ",
        statuses: ["confirmed"],
      },
      ["job_family", "work_location", "hire_date"],
    )
    deepEqual(
      [
        q2.include_ungraded,
        q2.job_family,
        q2.work_location,
        q2.hire_date_from,
        q2.hire_date_to,
        q2.statuses,
      ],
      [true, "研发", "上海", "2024-01-01", "2025-12-31", ["confirmed"]],
    )
    equal(hasActivePeopleSearchFilters(INITIAL_PEOPLE_SEARCH_FILTERS), false)
    equal(
      hasActivePeopleSearchFilters({
        capability_key: "",
        work_location: "  ",
      }),
      false,
    )
    equal(
      hasActivePeopleSearchFilters({ capability_key: "", job_family: "技术" }),
      true,
    )
  })

  test("bilingual i18n keys and component rendering for dynamic fields, ungraded, and reset", async () => {
    for (const loc of ["zh-CN", "en"] as const) {
      await setLocale(loc, { invalidate: false })
      for (const key of [
        "people.findPeople.includeUngraded",
        "people.findPeople.jobFamily",
        "people.findPeople.workLocation",
        "people.findPeople.hireDateFrom",
        "people.findPeople.hireDateTo",
        "people.findPeople.resetFilters",
      ]) {
        const val = i18n.t(key)
        equal(Boolean(val) && val !== key, true, `${loc} missing ${key}`)
      }
    }

    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test";
import { deepEqual, equal } from "node:assert/strict";
const [R, RQ] = await Promise.all([import("react"), import("@tanstack/react-query")]);
let states = [], si = 0;
mock.module("react", () => ({ ...R, useState: (i) => { const x = si++; if (!(x in states)) states[x] = typeof i === "function" ? i() : i; return [states[x], (v) => { states[x] = typeof v === "function" ? v(states[x]) : v }]; } }));
mock.module("@tanstack/react-query", () => ({ ...RQ, useQuery: (o) => o.queryKey[0] === "capabilities" ? { isPending: false, isError: false, data: { data: [{ key: "backend_api", name: "后端开发", level_rubric: { levels: [{ key: "routine", label: "常规" }] } }] } } : o.queryKey[0] === "departments" ? { isPending: false, isError: false, data: { data: [] } } : { isPending: false, isFetching: false, isError: false, data: undefined, refetch: async () => {} } }));
const i18n = (await import("./src/i18n/index.ts")).default;
await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
const { PeopleSearchFallback } = await import("./src/components/Profile/PeopleSearchFallback.tsx");
const { Checkbox } = await import("./src/components/ui/checkbox.tsx");
const find = (n, p) => { if (!n || typeof n !== "object") return null; if (Array.isArray(n)) { for (const c of n) { const h = find(c, p); if (h) return h; } return null; } return p(n) ? n : find(n.props?.children, p); };
const base = { orgId: "o1", timezone: "Asia/Shanghai", initiallyOpen: true, isOrgAdmin: true, managedDepartmentIds: [] };
const none = PeopleSearchFallback({ ...base, employeeFields: [] });
for (const id of ["job_family", "work_location", "hire_date_from", "hire_date_to"]) equal(find(none, (e) => e.props?.id === "people-search-" + id), null);
equal(Boolean(find(none, (e) => e.type === Checkbox && e.props?.id === "people-search-include_ungraded")?.props?.disabled), true);
states = [];
const renderAll = () => { si = 0; return PeopleSearchFallback({ ...base, employeeFields: ["job_family", "work_location", "hire_date"] }); };
let tree = renderAll();
for (const id of ["job_family", "work_location", "hire_date_from", "hire_date_to"]) equal(Boolean(find(tree, (e) => e.props?.id === "people-search-" + id)), true);
find(tree, (e) => e.props?.id === "people-search-capability_key").props.onChange({ target: { value: "backend_api" } });
tree = renderAll();
find(tree, (e) => e.props?.id === "people-search-minimum_level").props.onChange({ target: { value: "routine" } });
tree = renderAll();
const cb = find(tree, (e) => e.type === Checkbox && e.props?.id === "people-search-include_ungraded");
equal(Boolean(cb.props.disabled), false);
cb.props.onCheckedChange(true);
find(tree, (e) => e.props?.id === "people-search-job_family").props.onChange({ target: { value: " 平台 " } });
find(tree, (e) => e.props?.id === "people-search-hire_date_from").props.onChange({ target: { value: "2024-01-01" } });
tree = renderAll();
find(tree, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
tree = renderAll();
deepEqual([states[1].include_ungraded, states[1].job_family, states[1].hire_date_from], [true, "平台", "2024-01-01"]);
find(tree, (e) => e.props?.type === "button" && e.props?.children === i18n.t("people.findPeople.resetFilters")).props.onClick();
deepEqual([states[0], states[1]], [{ capability_key: "" }, undefined]);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
