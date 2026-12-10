import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { describe, test } from "node:test"

const frontendDir = path.resolve(import.meta.dirname, "../../..")

describe("BlockerDrawerSubpanels", () => {
  test("validates invalid delay_days client-side, switches scopes, toggles elastic, and enforces department_scoped redaction", () => {
    const script = `import { mock } from "bun:test";
import { deepEqual, equal } from "node:assert/strict";
import { renderToStaticMarkup } from "react-dom/server";
const [R, RQ, CL] = await Promise.all([import("react"), import("@tanstack/react-query"), import("./src/client/index.ts")]);
const qOk = (data) => ({ isPending: false, isSuccess: true, isError: false, error: null, data, refetch: async () => {} });
let states = [], si = 0, depCalls = [], wlCalls = [];
mock.module("react", () => ({
  ...R,
  useId: () => "f-id",
  useState: (i) => { const x = si++; if (!(x in states)) states[x] = typeof i === "function" ? i() : i; return [states[x], (v) => { states[x] = typeof v === "function" ? v(states[x]) : v; }]; },
}));
const i18n = (await import("./src/i18n/index.ts")).default;
await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));

const depBase = {
  visibility_mode: "department_scoped",
  has_redacted_cross_department: true,
  has_cycle: true,
  work_titles: { w1: "核心排期", "redacted:w9": "隐身任务" },
  person_names: { u1: "王明", "redacted:u9": "隐身张三" },
  goal_titles: { g1: "目标A", "redacted:g9": "隐身目标" },
  work_goal_ids: { w1: "g1" },
  work_dependencies: [{ relation_id: "r1", source_id: "redacted:w9", target_id: "w1", kind: "blocks" }],
  person_collaborations: [],
  resource_conflicts: [],
};
const depSim = {
  ...depBase,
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
const wlData = {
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
  visible_idle_people: [{ person_id: "redacted:u8" }],
};

mock.module("@/client", () => ({
  ...CL,
  CollabService: {
    readDependencyOutput: (p) => { depCalls.push(p.query); return Promise.resolve({ data: p.query.delay_work_id ? depSim : depBase }); },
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
    if (o.queryKey[4] === "dependency") return qOk(depBase);
    if (o.queryKey[0] === "assignment-feedback-capabilities") return qOk([{ key: "cap_sec", name: "安全架构" }]);
    return qOk(wlData);
  },
}));

const find = (n, p) => { if (!n || typeof n !== "object") return null; if (Array.isArray(n)) { for (const c of n) { const h = find(c, p); if (h) return h; } return null; } return p(n) ? n : find(n.props?.children, p); };
const { BlockerDelayPanel, BlockerWorkloadPanel } = await import("./src/components/CommandCenter/BlockerDrawerSubpanels.tsx");
const renDelay = () => { si = 0; return BlockerDelayPanel({ orgId: "o1", projectId: "g1", workId: "w1", goalDetail: { works: [{ id: "w1", title: "核心排期" }, { id: "redacted:w9", title: "隐身任务" }] } }); };
const renWl = (projectId = "g1") => { si = 0; return BlockerWorkloadPanel({ orgId: "o1", projectId }); };

// CE1 + CE2: invalid delay_days blocked client-side with zero simulation requests; redaction + cycle shown without leaking redacted tokens
let dTree = renDelay();
const dBaseHtml = renderToStaticMarkup(dTree);
equal(dBaseHtml.includes(i18n.t("collab.redactedNotice")), true);
equal(dBaseHtml.includes(i18n.t("collab.d.cycle")), true);
equal(dBaseHtml.includes("redacted"), false);
equal(dBaseHtml.includes("隐身"), false);
for (const bad of ["0", "-3", "1.5", "181", "NaN"]) {
  find(dTree, (e) => e.props?.type === "number").props.onChange({ target: { value: bad } });
  dTree = renDelay();
  find(dTree, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
  dTree = renDelay();
  const h = renderToStaticMarkup(dTree);
  equal(h.includes(i18n.t("collab.blockerDrawer.simInvalidDays")), true, "expected invalid alert for " + bad);
  equal(depCalls.some((q) => q.delay_work_id !== undefined), false, "no network sim call for " + bad);
}

// CE1 valid + simClear + CE4 scope toggle
equal(find(dTree, (e) => e.type === "select").props.children.length, 1);
find(dTree, (e) => e.props?.type === "number").props.onChange({ target: { value: "5" } });
dTree = renDelay();
find(dTree, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
dTree = renDelay();
const simCall = depCalls.find((q) => q.delay_work_id === "w1");
deepEqual(simCall, { goal_ids: ["g1"], delay_work_id: "w1", delay_days: 5 });
const simHtml = renderToStaticMarkup(dTree);
equal(simHtml.includes("5"), true);
equal(simHtml.includes("redacted"), false);
equal(simHtml.includes("隐身"), false);
find(dTree, (e) => e.props?.type === "button" && e.props?.children === i18n.t("collab.d.simClear")).props.onClick();
dTree = renDelay();
equal(renderToStaticMarkup(dTree).includes(i18n.t("collab.d.simMax", { days: 5 })), false);

depCalls = [];
find(dTree, (e) => e.props?.type === "button" && e.props?.children === i18n.t("collab.d.scopeGlobal")).props.onClick();
dTree = renDelay();
equal(depCalls.some((q) => !("goal_ids" in q)), true);

// CE3 + CE4: Workload redaction (no UUID/hidden leaks, withheld without shortage) + scope + allow_elastic toggle + EN locale
states = []; wlCalls = [];
let wTree = renWl("g1");
const wHtml = renderToStaticMarkup(wTree);
equal(wHtml.includes(i18n.t("collab.redactedNotice")), true);
equal(wHtml.includes(i18n.t("collab.redactedPerson")), true);
equal(wHtml.includes(i18n.t("collab.w.redactedSum")), true);
equal(wHtml.includes(i18n.t("collab.w.withheld")), true);
equal(wHtml.includes(i18n.t("collab.w.withheldHint", { demand: 40 })), true);
equal(wHtml.includes(i18n.t("collab.w.shortage")), true);
equal(wHtml.includes(i18n.t("collab.w.bnStats", { demand: 120, avail: 80, shortage: 40 })), true);
equal(wHtml.includes("uuid-secret-999"), false);
equal(wHtml.includes("redacted"), false);

wlCalls = [];
find(wTree, (e) => typeof e.props?.onCheckedChange === "function").props.onCheckedChange(true);
wTree = renWl("g1");
equal(wlCalls.some((q) => q.allow_elastic === true), true);
find(wTree, (e) => e.props?.type === "button" && e.props?.children === i18n.t("collab.w.scopeGlobal")).props.onClick();
wTree = renWl("g1");
equal(wlCalls.some((q) => !("goal_ids" in q) && q.allow_elastic === true), true);

await i18n.changeLanguage("en");
const enHtml = renderToStaticMarkup(renWl(undefined));
equal(enHtml.includes(i18n.t("collab.redactedNotice")), true);
equal(enHtml.includes("collab."), false);
`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, `${res.stdout}\n${res.stderr}`)
  })
})
