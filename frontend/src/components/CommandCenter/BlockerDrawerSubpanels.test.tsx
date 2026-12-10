import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { describe, test } from "node:test"

const frontendDir = path.resolve(import.meta.dirname, "../../..")

describe("BlockerDrawerSubpanels", () => {
  test("validates delay_days, migrates dependency analysis & idle capacity, enforces strict redaction, and locks scope/elastic queries", () => {
    const script = `import { mock } from "bun:test";
import { deepEqual, equal } from "node:assert/strict";
import { renderToStaticMarkup } from "react-dom/server";
const [R, RQ, CL] = await Promise.all([import("react"), import("@tanstack/react-query"), import("./src/client/index.ts")]);
const qOk = (data) => ({ isPending: false, isSuccess: true, isError: false, error: null, data, refetch: async () => {} });
let states = [], si = 0, depCalls = [], wlCalls = [], depData, wlData;
mock.module("react", () => ({
  ...R,
  useId: () => "f-id",
  useState: (i) => { const x = si++; if (!(x in states)) states[x] = typeof i === "function" ? i() : i; return [states[x], (v) => { states[x] = typeof v === "function" ? v(states[x]) : v; }]; },
}));
const i18n = (await import("./src/i18n/index.ts")).default;
await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));

const depRed = {
  visibility_mode: "department_scoped",
  has_redacted_cross_department: true,
  has_cycle: true,
  logic_critical_path: ["w1", "redacted:w9"],
  logic_critical_path_days: 10,
  resource_constrained_critical_path: ["w1", "redacted:w9"],
  resource_constrained_critical_path_days: 12,
  work_titles: { w1: "核心排期", "redacted:w9": "隐身任务" },
  person_names: { u1: "王明", "redacted:u9": "隐身张三" },
  goal_titles: { g1: "目标A", "redacted:g9": "隐身目标" },
  work_goal_ids: { w1: "g1" },
  work_dependencies: [{ relation_id: "r1", source_id: "redacted:w9", target_id: "w1", kind: "finish_to_start" }],
  person_collaborations: [{ relation_id: "r2", source_id: "u1", target_id: "redacted:u9", kind: "co_create", work_id: "w1" }],
  resource_conflicts: [{ work_a: "w1", work_b: "redacted:w9", person_id: "redacted:u9", week_start: "2026-05-04", combined_load_percent: null, cap_percent: null, overloaded: true }],
};
const depOpen = {
  visibility_mode: "open",
  has_redacted_cross_department: false,
  has_cycle: false,
  logic_critical_path: ["w1", "w2"],
  logic_critical_path_days: 10,
  resource_constrained_critical_path: ["w1", "w2"],
  resource_constrained_critical_path_days: 12,
  work_titles: { w1: "核心排期", w2: "联调任务" },
  person_names: { u1: "王明", u2: "李四" },
  goal_titles: { g1: "目标A", g2: "目标B" },
  work_goal_ids: { w1: "g1", w2: "g2" },
  work_dependencies: [{ relation_id: "r1", source_id: "w1", target_id: "w2", kind: "finish_to_start" }],
  person_collaborations: [{ relation_id: "r2", source_id: "u1", target_id: "u2", kind: "co_create", work_id: "w1" }],
  resource_conflicts: [{ work_a: "w1", work_b: "w2", person_id: "u1", week_start: "2026-05-04", combined_load_percent: 60, cap_percent: 70, overloaded: false }],
};
const depSim = {
  ...depRed,
  diff_impact: {
    max_cascade_delay_days: 5,
    goal_impacts: [
      { goal_id: "g1", before_delivery_date: "2026-05-01", after_effective_delivery_date: "2026-05-06", delay_days: 5 },
      { goal_id: "redacted:g9", before_delivery_date: "2026-05-10", after_effective_delivery_date: "2026-05-12", delay_days: 2 },
    ],
    work_impacts: [
      { work_id: "w1", direct_delay_days: 5, cascade_delay_days: 5, after_effective_end: "2026-05-06", blocked_by_work_ids: ["redacted:w9"] },
      { work_id: "redacted:w9", direct_delay_days: 0, cascade_delay_days: 3, after_effective_end: "2026-05-04", blocked_by_work_ids: [] },
    ],
    new_resource_conflict_chains: [{ person_id: "redacted:u9", week_start: "2026-05-04", work_ids: ["w1", "redacted:w9"] }],
    new_overloaded_weeks: [["redacted:u9", "2026-05-04"]],
    new_insufficient_data_weeks: [["u1", "2026-05-11"]],
    new_dependency_cycles: [["w1", "redacted:w9"]],
    new_logic_blocking_chains: [["w1", "redacted:w9"]],
  },
};
const wlRedData = {
  visibility_mode: "department_scoped",
  has_redacted_cross_department: true,
  total_committed_work_percent_weeks: null,
  total_platform_load_percent_weeks: null,
  person_names: { u1: "王明" },
  person_summaries: [
    { person_id: "u1", weeks: [{ week_start: "2026-05-04", regular_used_percent: 60, regular_cap_percent: 70, elastic_used_percent: 0, elastic_cap_percent: 0, committed_work_percent: 60, total_load_percent: 60, is_overloaded: false, is_insufficient_data: false, used_forecast: false }] },
    { person_id: "uuid-secret-999", weeks: [{ week_start: "2026-05-04", regular_used_percent: 80, regular_cap_percent: 70, elastic_used_percent: 10, elastic_cap_percent: 30, committed_work_percent: 90, total_load_percent: 90, is_overloaded: true, is_insufficient_data: false, used_forecast: true }] },
  ],
  capability_bottlenecks: [
    { capability_key: "cap_sec", withheld: true, nominal_demand_percent_weeks: 40, demand_percent_weeks: null, available_regular_percent_weeks: null, shortage_percent_weeks: null, is_bottleneck: false },
    { capability_key: "cap_be", withheld: false, nominal_demand_percent_weeks: 120, demand_percent_weeks: 120, available_regular_percent_weeks: 80, shortage_percent_weeks: 40, is_bottleneck: true },
  ],
  idle_capabilities: [
    { capability_key: "cap_sec", withheld: true, total_free_regular_percent_weeks: null },
    { capability_key: "cap_be", withheld: false, total_free_regular_percent_weeks: 80 },
  ],
  visible_idle_people: [
    { person_id: "redacted:u8", capability_keys: ["cap_sec"], total_free_regular_percent_weeks: 99, free_windows: [["2026-05-11", 99]] },
    { person_id: "u1", capability_keys: ["cap_be"], capability_statuses: [["cap_be", "confirmed"], ["cap_sec", "tentative"]], total_free_regular_percent_weeks: 80, free_windows: [["2026-12-28", 20]] },
  ],
};

mock.module("@/client", () => ({
  ...CL,
  CollabService: {
    readDependencyOutput: (p) => { depCalls.push(p.query); return Promise.resolve({ data: p.query.delay_work_id ? depSim : depData }); },
    readWorkloadOutput: (p) => { wlCalls.push(p.query); return Promise.resolve({ data: wlData }); },
  },
  CapabilitiesService: { readCapabilities: () => Promise.resolve({ data: { data: [{ key: "cap_sec", name: "安全架构" }] } }) },
}));
mock.module("@tanstack/react-query", () => ({
  ...RQ,
  useQuery: (o) => {
    if (o.enabled === false) return { isPending: false, isSuccess: false, isError: false, data: undefined, refetch: async () => {} };
    void o.queryFn();
    if (o.queryKey[4] === "dependency-sim") return qOk(depSim);
    if (o.queryKey[4] === "dependency") return qOk(depData);
    if (o.queryKey[0] === "assignment-feedback-capabilities") return qOk([{ key: "cap_sec", name: "安全架构" }]);
    return qOk(wlData);
  },
}));

const find = (n, p) => { if (!n || typeof n !== "object") return null; if (Array.isArray(n)) { for (const c of n) { const h = find(c, p); if (h) return h; } return null; } return p(n) ? n : find(n.props?.children, p); };
const { BlockerDelayPanel, BlockerWorkloadPanel } = await import("./src/components/CommandCenter/BlockerDrawerSubpanels.tsx");
const renDelay = () => { si = 0; return BlockerDelayPanel({ orgId: "o1", projectId: "g1", workId: "w1", goalDetail: { works: [{ id: "w1", title: "核心排期" }, { id: "redacted:w9", title: "隐身任务" }] } }); };
const renWl = (projectId = "g1") => { si = 0; return BlockerWorkloadPanel({ orgId: "o1", projectId }); };

// B1 + CE2: critical paths, relations, cross-goal conflict & redaction without leaking redacted tokens
depData = depRed;
let dTree = renDelay();
const dRedHtml = renderToStaticMarkup(dTree);
for (const s of [i18n.t("collab.redactedNotice"), i18n.t("collab.d.cycle"), i18n.t("collab.d.logicPath"), i18n.t("collab.d.resPath"), i18n.t("collab.d.workDeps"), i18n.t("collab.d.personCollab"), i18n.t("collab.d.conflicts"), i18n.t("collab.d.days", { days: 10 }), i18n.t("collab.d.days", { days: 12 }), i18n.t("collab.redactedWork") + " → 核心排期", "王明 → " + i18n.t("collab.redactedPerson"), i18n.t("collab.d.redactedLoad"), i18n.t("collab.d.crossGoalTag")]) {
  equal(dRedHtml.includes(s), true, "missing dep string: " + s);
}
equal(dRedHtml.includes("redacted"), false);
equal(dRedHtml.includes("隐身"), false);

depData = depOpen;
const dOpenHtml = renderToStaticMarkup(renDelay());
equal(dOpenHtml.includes("核心排期 → 联调任务"), true);
equal(dOpenHtml.includes("王明 → 李四"), true);
equal(dOpenHtml.includes("60% / 上限 70%"), true);

// CE1 invalid blocked + valid simMax exact + simClear + scope toggle
depData = depRed;
for (const bad of ["0", "-3", "1.5", "181", "NaN"]) {
  find(dTree, (e) => e.props?.type === "number").props.onChange({ target: { value: bad } });
  dTree = renDelay();
  find(dTree, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
  dTree = renDelay();
  equal(renderToStaticMarkup(dTree).includes(i18n.t("collab.blockerDrawer.simInvalidDays")), true, "alert for " + bad);
  equal(depCalls.some((q) => q.delay_work_id !== undefined), false, "no sim for " + bad);
}
find(dTree, (e) => e.props?.type === "number").props.onChange({ target: { value: "5" } });
dTree = renDelay();
find(dTree, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
dTree = renDelay();
deepEqual(depCalls.find((q) => q.delay_work_id === "w1"), { goal_ids: ["g1"], delay_work_id: "w1", delay_days: 5 });
const simHtml = renderToStaticMarkup(dTree);
equal(simHtml.includes(i18n.t("collab.d.simMax", { days: 5 })), true);
equal(simHtml.includes("redacted"), false);
equal(simHtml.includes("隐身"), false);
find(dTree, (e) => e.props?.type === "button" && e.props?.children === i18n.t("collab.d.simClear")).props.onClick();
dTree = renDelay();
equal(renderToStaticMarkup(dTree).includes(i18n.t("collab.d.simMax", { days: 5 })), false);
depCalls = [];
find(dTree, (e) => e.props?.type === "button" && e.props?.children === i18n.t("collab.d.scopeGlobal")).props.onClick();
renDelay();
deepEqual(depCalls, [{}]);

// B2 + B3 + B4: workload redaction (no weekly bars for redacted placeholder, no idle window leak), idle capacity, exact query sequences, EN empty state
states = []; wlCalls = []; wlData = wlRedData;
let wTree = renWl("g1");
const wHtml = renderToStaticMarkup(wTree);
for (const s of [i18n.t("collab.redactedNotice"), i18n.t("collab.redactedPerson"), i18n.t("collab.w.redactedSum"), i18n.t("collab.w.withheld"), i18n.t("collab.w.withheldHint", { demand: 40 }), i18n.t("collab.w.shortage"), i18n.t("collab.w.bnStats", { demand: 120, avail: 80, shortage: 40 }), i18n.t("collab.w.idle"), i18n.t("collab.w.idleWithheld", { cap: "安全架构" }), i18n.t("collab.w.idleFree", { cap: "cap_be", free: 80 }), i18n.t("collab.w.idleTotal", { free: 80 }), "2026-12-28: 20%", i18n.t("collab.w.capStatus.confirmed"), i18n.t("collab.w.capStatus.tentative")]) {
  equal(wHtml.includes(s), true, "missing wl string: " + s);
}
for (const bad of ["uuid-secret-999", "redacted", "90%", "99%"]) equal(wHtml.includes(bad), false, "leaked: " + bad);

wlCalls = [];
find(wTree, (e) => typeof e.props?.onCheckedChange === "function").props.onCheckedChange(true);
wTree = renWl("g1");
deepEqual(wlCalls, [{ allow_elastic: true }, { goal_ids: ["g1"], allow_elastic: true }]);
wlCalls = [];
find(wTree, (e) => e.props?.children === i18n.t("collab.w.scopeGlobal")).props.onClick();
wTree = renWl("g1");
deepEqual(wlCalls, [{ allow_elastic: true }]);
wlCalls = [];
find(wTree, (e) => e.props?.children === i18n.t("collab.w.scopeGoal")).props.onClick();
renWl("g1");
deepEqual(wlCalls, [{ allow_elastic: true }, { goal_ids: ["g1"], allow_elastic: true }]);

wlData = { visibility_mode: "open", has_redacted_cross_department: false, total_committed_work_percent_weeks: 0, total_platform_load_percent_weeks: 0, person_summaries: [], capability_bottlenecks: [], idle_capabilities: [], visible_idle_people: [] };
await i18n.changeLanguage("en");
const enEmpty = renderToStaticMarkup(renWl(undefined));
for (const s of [i18n.t("collab.w.noPeople"), i18n.t("collab.w.noBottlenecks"), i18n.t("collab.w.noIdle")]) equal(enEmpty.includes(s), true);
equal(enEmpty.includes("collab."), false);
`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, `${res.stdout}\n${res.stderr}`)
  })
})
