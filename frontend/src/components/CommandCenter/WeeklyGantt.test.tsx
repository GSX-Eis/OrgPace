import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { describe, test } from "node:test"

describe("CommandCenter WeeklyGantt", () => {
  test("renders, toggles critline, enforces redaction, filters SVG deps, handles keyboard focus & drawer scroll", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test";
import { deepEqual, equal } from "node:assert/strict";
import { renderToStaticMarkup } from "react-dom/server";
const realReact = await import("react");
let states = [], refs = [], effects = [], prevDeps = [], si = 0, ri = 0, ei = 0;
const sameDeps = (a, b) => Boolean(a && b && a.length === b.length && a.every((v, i) => Object.is(v, b[i])));
mock.module("react", () => ({
  ...realReact,
  useState: (init) => { const i = si++; if (!(i in states)) states[i] = typeof init === "function" ? init() : init; return [states[i], (v) => { states[i] = typeof v === "function" ? v(states[i]) : v; }]; },
  useRef: (init) => { const i = ri++; if (!(i in refs)) refs[i] = { current: init }; return refs[i]; },
  useEffect: (fn, deps) => { effects.push({ i: ei++, fn, deps }); },
}));
const i18n = (await import("./src/i18n/index.ts")).default;
await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
const { WeeklyGantt } = await import("./src/components/CommandCenter/WeeklyGantt.tsx");

const walk = (n, fn) => { if (n && typeof n === "object") { if (Array.isArray(n)) n.forEach((c) => walk(c, fn)); else { fn(n); walk(n.props?.children, fn); } } };
const byId = (n, id) => { let r = null; walk(n, (e) => { if (!r && e.props?.["data-testid"] === id) r = e; }); return r; };
const findAll = (n, p) => { const out = []; walk(n, (e) => { if (p(e)) out.push(e); }); return out; };
const txt = (n) => (n == null || typeof n === "boolean" ? "" : typeof n === "string" || typeof n === "number" ? String(n) : Array.isArray(n) ? n.map(txt).join(" ") : txt(n.props?.children));
const W0 = "2026-12-07", det = (id, title, works, ow, c = []) => ({ id, title, target_start: W0, target_end: "2026-12-25", owner_name: ow, works, commitments: c }), w = (id, title, s, e, status = "open") => ({ id, title, window_start: s, window_end: e, status }), sg = (id, end) => ({ goal_id: id, target_start: W0, target_end: "2026-12-25", milestone_start: W0, milestone_end: end, projected_delivery_date: end, works: [] });
const propsBase = {
  todayIso: "2026-12-10",
  goalDetailsById: new Map([
    ["pLate", det("pLate", "华东仓配超长项目名称需要省略显示完整标题", [w("wOld", "窗前已完成项", "2026-11-23", "2026-11-27", "done"), w("w1", "上游接口", W0, "2026-12-11"), w("wCrit", "关键规则", "2026-12-14", "2026-12-29"), w("wRed", "跨部门协作任务", "2026-12-14", "2026-12-18"), w("wRight", "靠右冲刺任务", "2027-01-18", "2027-01-29")], "周岚", [{ id: "c1", work_id: "wCrit", employee_id: "e1", employee_name: "周岚", role_in_work: "execution", person_redacted: false }, { id: "c2", work_id: "wRed", employee_id: "u-secret", employee_name: "HiddenName", role_in_work: "execution", person_redacted: true }])],
    ["pRisk", det("pRisk", "质检看板", [w("wR1", "数据接入", W0, "2026-12-18")], "苏芮")],
    ["pNorm", det("pNorm", "正常项目", [w("wN1", "常规工作", W0, "2026-12-14")], undefined)],
  ]),
  scheduleOutput: { visibility_mode: "department_scoped", person_names: { e1: "周岚", "u-secret": "HiddenName" }, goals: [sg("pLate", "2026-12-29"), sg("pRisk", "2026-12-25"), sg("pNorm", "2026-12-18")] },
  dependencyOutput: { visibility_mode: "department_scoped", person_names: { e1: "周岚", "u-secret": "HiddenName" }, project_critical_paths: { pLate: ["w1", "wCrit"], pRisk: ["wR1"] }, work_dependencies: [{ relation_id: "d1", relation_type: "work_dependency", source_id: "w1", target_id: "wCrit", kind: "finish_to_start" }, { relation_id: "d2", relation_type: "work_dependency", source_id: "redacted", target_id: "wRed", kind: "finish_to_start" }, { relation_id: "d3", relation_type: "work_dependency", source_id: "w1", target_id: "wR1", kind: "finish_to_start" }], resource_conflicts: [{ work_a: "wR1", work_b: "wN1", person_id: "redacted", week_start: W0, overloaded: true }] },
};
const render = (extra = {}) => { si = 0; ri = 0; ei = 0; effects = []; const tree = WeeklyGantt({ ...propsBase, ...extra }); for (const eff of effects) if (!sameDeps(prevDeps[eff.i], eff.deps)) { prevDeps[eff.i] = eff.deps; eff.fn(); } return tree; };

let tree = render(); const B = (id) => byId(tree, id); const clk = (id) => { B(id).props.onClick(); tree = render(); };
equal(findAll(tree, (e) => String(e.props?.["data-testid"] ?? "").startsWith("gantt-critline-")).length, 0);
clk("gantt-toggle-critline"); equal(Boolean(B("gantt-critline-work:wCrit")), true);
clk("gantt-toggle-critline"); equal(findAll(tree, (e) => String(e.props?.["data-testid"] ?? "").startsWith("gantt-critline-")).length, 0);

equal(txt(B("gantt-avatar-work:wCrit")).trim(), "周"); equal(B("gantt-avatar-work:wRed"), null);
B("gantt-bar-work:wRed").props.onFocus(); tree = render();
const redTip = txt(B("gantt-tooltip"));
equal(redTip.includes("HiddenName") || redTip.includes("u-secret") || redTip.includes("redacted") || redTip.includes("负责人"), false);
B("gantt-bar-work:wRed").props.onBlur(); tree = render(); equal(B("gantt-tooltip"), null);

deepEqual(findAll(tree, (e) => e.type === "path").map((p) => p.props["data-testid"]), ["gantt-dep-w1-wCrit"]);
clk("gantt-toggle-proj:pLate"); equal(B("gantt-row-work:wCrit"), null); equal(findAll(tree, (e) => e.type === "path").length, 0);
clk("gantt-toggle-proj:pLate"); equal(findAll(tree, (e) => e.type === "path").length, 1);

B("gantt-bar-work:w1").props.onMouseEnter(); tree = render(); equal(txt(B("gantt-tooltip")).includes("12-07 周一 至 12-11 周五"), true);
B("gantt-bar-work:w1").props.onMouseLeave();
let clickedRow = null; tree = render({ onSelectRow: (r) => { clickedRow = r.id; } }); clk("gantt-bar-work:w1");
equal(clickedRow, "work:w1"); equal(B("gantt-row-work:w1").props.className.includes("bg-red-50/70"), true);

B("gantt-bar-work:w1").props.onFocus(); tree = render(); equal(txt(B("gantt-tooltip")).includes("12-07 周一 至 12-11 周五"), true);
B("gantt-bar-work:w1").props.onKeyDown({ key: "Escape" }); tree = render(); equal(B("gantt-tooltip"), null);
equal(txt(B("gantt-bar-work:wOld")).includes("‹ 窗前已完成"), true);

clk("gantt-span-4"); equal(B("gantt-span-4").props["aria-pressed"], true);
clk("gantt-next-week"); equal(txt(tree).includes("12-14 周") && !txt(tree).includes("12-07 周"), true);
clk("gantt-today-btn"); clk("gantt-span-8"); clk("gantt-toggle-proj:pRisk"); equal(Boolean(B("gantt-row-work:wR1")), true);
B("gantt-blocker-work:wR1").props.onMouseEnter(); tree = render();
const blkTip = txt(B("gantt-tooltip")); equal(!blkTip.includes("redacted") && !blkTip.includes("u-secret") && blkTip.includes("跨部门成员"), true);
B("gantt-blocker-work:wR1").props.onMouseLeave();
clk("gantt-only-blockers"); equal(B("gantt-lane-pNorm"), null);
equal(Boolean(byId(render({ scheduleOutput: { goals: [sg("pNorm", "2026-12-18")] }, goalDetailsById: new Map([["pNorm", propsBase.goalDetailsById.get("pNorm")]]), dependencyOutput: undefined }), "gantt-empty-filtered")), true);
clk("gantt-only-blockers");
let picked = null, openedBlockers = 0; tree = render({ onSelectRow: (r) => { picked = r.id; }, onOpenBlockers: (n) => { openedBlockers = n; } });
B("gantt-blocker-work:wCrit").props.onClick(); B("gantt-open-blockers").props.onClick(); equal(picked, "work:wCrit"); equal(openedBlockers, 2);

const empty = render({ scheduleOutput: { goals: [] }, goalDetailsById: new Map(), dependencyOutput: undefined, toolbarFilterSlot: realReact.createElement("button", { "data-testid": "clear-filter" }, "Clear filter"), toolbarActionsSlot: realReact.createElement("button", { "data-testid": "open-actions" }, "Open actions"), onOpenBlockers: () => {} });
equal(Boolean(byId(empty, "gantt-empty")), true);
for (const id of ["gantt-today-btn", "clear-filter", "open-actions", "gantt-open-blockers"]) equal(Boolean(byId(empty, id)), true, id);

const endProj = { ...propsBase.goalDetailsById.get("pLate"), target_end: "2027-01-31", works: [w("wEnd", "窗口末卡点", "2027-01-25", "2027-01-31")] };
const edge = render({ goalDetailsById: new Map([["pLate", endProj]]), scheduleOutput: { goals: [{ ...sg("pLate", "2027-02-02"), target_end: "2027-01-31" }] }, dependencyOutput: { project_critical_paths: { pLate: ["wEnd"] }, work_dependencies: [], resource_conflicts: [{ work_a: "wEnd", work_b: "w1", person_id: "e1", week_start: W0, overloaded: true }] }, drawerOpenWidth: 0 });
const tgtLine = findAll(edge, (e) => e.props?.style?.left === "100%" && e.props?.className?.includes("border-dashed"))[0];
equal(Boolean(tgtLine) && tgtLine.props.className.includes("-translate-x-full") && tgtLine.props.children.props.className.includes("right-1"), true);
equal(Boolean(byId(edge, "weekly-gantt-toolbar")?.props.style), false);
equal(String(byId(edge, "gantt-blocker-work:wEnd").props.style.left).includes("calc(100% - 9px)"), true);

const scrollEl = { clientWidth: 806, scrollWidth: 1206, scrollLeft: 0, scrollTo({ left }) { this.scrollLeft = left; } };
refs[0] = { current: scrollEl };
tree = render({ selectedRowId: "work:wRight", drawerOpenWidth: 400 });
const toolbar = B("weekly-gantt-toolbar");
equal(String(toolbar.props.className).includes("md:pr-[var(--wg-drawer-w)]"), true);
equal(toolbar.props.style["--wg-drawer-w"], "400px");
const track = B("gantt-timeline-track"); equal(track.props["data-drawer-space"], 400); equal(track.props.style.paddingRight, 400);
equal(scrollEl.scrollLeft > 0 && scrollEl.scrollLeft <= 400, true);
equal((5 / 8) * 806 - scrollEl.scrollLeft >= 0 && (7.5 / 8) * 806 - scrollEl.scrollLeft <= 406, true);

await i18n.changeLanguage("en");
const html = renderToStaticMarkup(realReact.createElement(WeeklyGantt, propsBase));
equal(html.includes("Dec 7") && html.includes("‹ Done earlier") && html.includes("member(s)") && !html.includes("collab.") && !html.includes("gantt-critline-"), true);

await i18n.changeLanguage("zh-CN");
states = []; refs = []; prevDeps = [];
tree = render({ selectedRowId: "work:wR1", drawerOpenWidth: 440 });
equal(Boolean(B("gantt-row-work:wR1")), true);
equal(Boolean(B("gantt-bar-work:wR1")), true);
states = []; refs = []; prevDeps = [];
tree = render({ autoExpandProjectIds: ["pRisk"] });
equal(Boolean(B("gantt-row-work:wR1")), true);
states = []; refs = []; prevDeps = [];
tree = render();
clk("gantt-toggle-proj:pRisk");
clk("gantt-toggle-proj:pRisk");
equal(Boolean(B("gantt-row-work:wR1")), false);
tree = render({ autoExpandProjectIds: ["pRisk"] });
equal(Boolean(B("gantt-row-work:wR1")), true);
clk("gantt-toggle-proj:pRisk");
equal(Boolean(B("gantt-row-work:wR1")), false);
const emptyGoal = det("pEmpty", "空白项目", [], "Owner");
let pickedProject = null;
states = []; refs = []; prevDeps = [];
tree = render({
  goalDetailsById: new Map([["pEmpty", emptyGoal]]),
  scheduleOutput: { visibility_mode: "open", goals: [sg("pEmpty", "2026-12-25")] },
  dependencyOutput: undefined,
  onSelectRow: (r) => { pickedProject = r.id; },
});
const projectBar = findAll(tree, (e) => e.props?.title === "空白项目 · 0%")[0];
equal(typeof projectBar?.props?.onClick, "function");
projectBar.props.onClick();
equal(pickedProject, "proj:pEmpty");

// NERE-2481 CB1: overdue-only (pPast / pAfter) & mixed project bars render one clickable button
let pickedCb1 = null;
states = []; refs = []; prevDeps = [];
tree = render({
  goalDetailsById: new Map([
    ["pPast", { ...det("pPast", "窗前截止超期项目", [], "周岚"), target_start: "2026-11-23", target_end: "2026-12-04" }],
    ["pAfter", { ...det("pAfter", "延后开工超期项目", [], "苏芮"), target_end: "2026-12-11" }],
    ["pMix", { ...det("pMix", "混合段超期项目", [], "周岚"), target_end: "2026-12-18" }],
  ]),
  scheduleOutput: {
    visibility_mode: "open",
    goals: [
      { goal_id: "pPast", target_start: "2026-11-23", target_end: "2026-12-04", milestone_start: "2026-11-23", milestone_end: "2026-12-20", projected_delivery_date: "2026-12-20", works: [] },
      { goal_id: "pAfter", target_start: W0, target_end: "2026-12-11", milestone_start: "2026-12-14", milestone_end: "2026-12-18", projected_delivery_date: "2026-12-18", works: [] },
      { goal_id: "pMix", target_start: W0, target_end: "2026-12-18", milestone_start: W0, milestone_end: "2026-12-25", projected_delivery_date: "2026-12-25", works: [] },
    ],
  },
  dependencyOutput: undefined,
  onSelectRow: (r) => { pickedCb1 = r.id; },
});
const pastBar = B("gantt-bar-proj:pPast");
equal(Boolean(pastBar) && pastBar.type === "button" && pastBar.props.style.left === "0%" && pastBar.props.style.width === "25%", true);
equal(renderToStaticMarkup(pastBar).includes("repeating-linear-gradient"), true);
pastBar.props.onClick(); equal(pickedCb1, "proj:pPast");

const afterBar = B("gantt-bar-proj:pAfter");
equal(Boolean(afterBar) && afterBar.type === "button" && afterBar.props.style.left === "12.5%", true);
equal(renderToStaticMarkup(afterBar).includes("repeating-linear-gradient"), true);
afterBar.props.onClick(); equal(pickedCb1, "proj:pAfter");

const mixBars = findAll(tree, (e) => e.props?.["data-testid"] === "gantt-bar-proj:pMix");
equal(mixBars.length, 1);
const mixBar = mixBars[0];
const mixMarkup = renderToStaticMarkup(mixBar);
equal(mixBar.type === "button" && mixMarkup.includes("bg-slate-300") && mixMarkup.includes("repeating-linear-gradient"), true);
equal(mixBar.props.style.left, "0%");
equal(Math.abs(parseFloat(mixBar.props.style.width) - (19 / 56) * 100) < 1e-9, true);
mixBar.props.onClick(); equal(pickedCb1, "proj:pMix");
process.exit(0);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
