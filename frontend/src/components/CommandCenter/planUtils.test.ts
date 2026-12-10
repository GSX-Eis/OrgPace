import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { describe, test } from "node:test"
import type { PlanGoalNodeOut } from "@/client"
import {
  consumeCollabReturnFlag,
  currentQuarter,
  deriveQuarterOptions,
  filterPlanTree,
  mergeQuarterOptions,
  partitionPlanTree,
  quartersFromRange,
  resolveSelectedPlanGoal,
  summarizeObjectiveProgress,
  validateDeriveProjectForm,
  workloadDotClass,
} from "./planUtils"

const mk = (
  id: string,
  kind: PlanGoalNodeOut["kind"],
  title: string,
  quarter: string | null,
  ex?: Partial<PlanGoalNodeOut>,
): PlanGoalNodeOut => ({
  id,
  kind,
  quarter,
  title,
  progress_percent: 0,
  created_at: "2026-12-01T00:00:00Z",
  ...ex,
})
const kr = (id: string, title: string, achieved = false, quarter = "2026 Q4") =>
  mk(id, "key_result", title, quarter, {
    achieved,
    progress_percent: achieved ? 100 : 0,
  })
const obj = (
  id: string,
  t: string,
  q: string,
  children: PlanGoalNodeOut[] = [],
) =>
  mk(id, "objective", t, q, { linked_project_count: 1, doc_count: 2, children })
const ns = (id: string, title: string, children: PlanGoalNodeOut[]) =>
  mk(id, "north_star", title, null, { progress_percent: 50, children })
const expSel = (
  items: PlanGoalNodeOut[],
  goalId: string | undefined,
  opts: Parameters<typeof resolveSelectedPlanGoal>[2],
  selectedId: string | undefined,
  requestedMissing = false,
) =>
  deepEqual(resolveSelectedPlanGoal(items, goalId, opts), {
    selectedId,
    requestedMissing,
  })

describe("CommandCenter planUtils", () => {
  test("empty tree, objective-only tree, overview mode, and invalid goalId fallback", () => {
    deepEqual(partitionPlanTree([]), { northStars: [], objectives: [] })
    expSel([], undefined, undefined, undefined)
    expSel([], "missing", undefined, undefined, true)
    const onlyObjs = [
      obj("o1", "Q4 IA", "2026 Q4", [kr("k1", "Routes", true)]),
      obj("o2", "Q1 Scale", "2027 Q1"),
    ]
    const part = partitionPlanTree(onlyObjs)
    deepEqual(
      [part.northStars.length, part.objectives.map((o) => o.id)],
      [0, ["o1", "o2"]],
    )
    expSel(onlyObjs, undefined, undefined, "o1")
    expSel(onlyObjs, undefined, { overview: true }, undefined)
    expSel(onlyObjs, "o1", { fallbackItems: [] }, "o1")
    expSel(onlyObjs, "bad-id", undefined, "o1", true)
    expSel(onlyObjs, "k1", undefined, "o1")
  })

  test("quarter and search filtering across north star, objectives, and KRs", () => {
    const tree = [
      ns("ns1", "Unified", [
        obj("o1", "Planning View", "2026 Q4", [kr("k1", "Deep link", true)]),
        obj("o2", "Agent", "2027 Q1", [
          kr("k2", "Auto wake", false, "2027 Q1"),
        ]),
      ]),
    ]
    const q4 = filterPlanTree(tree, { quarter: "2026 Q4" })
    deepEqual([q4.length, q4[0].children?.map((c) => c.id)], [1, ["o1"]])
    deepEqual(
      filterPlanTree(tree, { q: "wake" })[0].children?.map((c) => c.id),
      ["o2"],
    )
    deepEqual(filterPlanTree(tree, { quarter: "2026 Q1", q: "wake" }), [])
  })

  test("north star & KR progress, date validation, and lastView consumption", () => {
    const sum = summarizeObjectiveProgress
    const child = { ...obj("o", "Q4", "2026 Q4"), progress_percent: 50 }
    equal(sum({ progress_percent: 50 }, [child]).progressPercent, 50)
    const krs8 = Array.from({ length: 8 }, (_, i) => kr(`k${i}`, "KR", i === 0))
    equal(sum({ progress_percent: 12 }, krs8).progressPercent, 12)
    const krs = [kr("k1", "A", true), kr("k2", "B"), kr("k3", "C")]
    deepEqual(sum({ progress_percent: 33 }, krs), {
      achievedCount: 1,
      totalCount: 3,
      progressPercent: 33,
    })
    const chk = (
      title: string,
      targetStart: string,
      targetEnd: string,
      exp: string | null,
    ) =>
      equal(validateDeriveProjectForm({ title, targetStart, targetEnd }), exp)
    chk("P", "2026-12-10", "2026-12-05", "collab.errDateOrder")
    chk(" ", "2026-12-01", "2026-12-10", "collab.plan.errTitleRequired")
    chk("P", "2026-12-01", "2026-12-10", null)
    equal(mergeQuarterOptions(["2025 Q4", "2026 Q4"]).includes("2025 Q4"), true)
    const nov = new Date(2026, 10, 15)
    equal(currentQuarter(nov), "2026 Q4")
    deepEqual(deriveQuarterOptions({ now: nov }), ["2026 Q4"])
    deepEqual(quartersFromRange("2026-12-20", "2027-04-02"), [
      "2026 Q4",
      "2027 Q1",
      "2027 Q2",
    ])
    deepEqual(
      deriveQuarterOptions({
        availableQuarters: ["2028 Q1"],
        projects: [
          {
            plan_goal_quarter: "2026 Q3",
            target_start: "2026-12-15",
            target_end: "2027-01-10",
          },
        ],
        now: nov,
      }),
      ["2026 Q3", "2026 Q4", "2027 Q1", "2028 Q1"],
    )
    equal(workloadDotClass("blocked"), "bg-amber-500")
    const bag = new Map<string, string>([["orgpace:cc:lastView", "collab"]])
    const storage = {
      getItem: (k: string) => bag.get(k) ?? null,
      setItem: (k: string, v: string) => void bag.set(k, v),
    }
    equal(consumeCollabReturnFlag(storage, "g1"), true)
    equal(consumeCollabReturnFlag(storage, "g2"), false)
  })

  test("includes every quarter of a legal multi-year project", () => {
    const project = {
      target_start: "2021-01-01",
      target_end: "2026-12-31",
    }
    const options = deriveQuarterOptions({
      projects: [project],
      now: new Date(2026, 11, 10),
    })
    equal(options.includes("2026 Q2"), true)
  })

  test("PlanWorkspace keeps topbar mounted, preserves north-star parent across filters, and drops planning q on collab links", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const s = [
      'import { mock } from "bun:test"; import { deepEqual, equal } from "node:assert/strict"; const R = await import("react"), RQ = await import("@tanstack/react-query"); let stS = [], si = 0; const cr = [], nv = [], sr = [];',
      'mock.module("react", () => ({ ...R, useState: (i) => { const x = si++; if (!(x in stS)) stS[x] = typeof i === "function" ? i() : i; return [stS[x], (v) => { stS[x] = typeof v === "function" ? v(stS[x]) : v }]; }, useEffect: () => {}, useId: () => "id" }));',
      'const oq4 = { id: "oq4", kind: "objective", quarter: "2026 Q4", title: "Q4", progress_percent: 0, linked_project_count: 1, doc_count: 1, created_at: "2026-12-01T00:00:00Z", children: [] }, d = { base: { items: [{ id: "ns1", kind: "north_star", quarter: null, title: "NS", progress_percent: 50, created_at: "2026-12-01T00:00:00Z", children: [oq4] }], available_quarters: ["2026 Q4"] }, fp: false, filt: { items: [], available_quarters: ["2026 Q4"] }, det: { ...oq4, key_results: [], projects: [{ id: "p1", title: "Exec", status: "active", target_start: "2026-12-01", target_end: "2026-12-10", workload_summary: { status: "free" } }], docs: [] } };',
      'mock.module("@tanstack/react-query", () => ({ ...RQ, keepPreviousData: () => {}, useQueryClient: () => ({ invalidateQueries: async () => {} }), useQuery: (o) => { const k = o.queryKey; if (k[2] === "plan-goals" && !k[3] && !k[4]) return { isPending: false, isError: false, data: d.base }; if (k[2] === "plan-goals") return d.fp ? { isPending: true, isError: false, data: undefined } : { isPending: false, isError: false, data: d.filt }; return k[2] === "plan-goal" ? { isPending: false, isError: false, data: d.det } : { isPending: false, isError: false, data: undefined }; }, useMutation: (o) => ({ isPending: false, error: null, mutate: async (v) => { const r = await o.mutationFn(v); await o.onSuccess?.(r, v); } }) }));',
      'const C = await import("./src/client/index.ts"); C.CollabService.createPlanGoal = async (o) => { cr.push(o.body); return { data: { id: "new-q1", ...o.body, progress_percent: 0, created_at: "2026-12-01T00:00:00Z" } }; }; const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN"); mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));',
      'const [{ PlanWorkspace }, { CommandCenterTopbar }, { GoalTreePanel }, { GoalDetailPanel }, { PlanFormDialog }, { Select }] = await Promise.all(["PlanWorkspace.tsx", "CommandCenterTopbar.tsx", "GoalTreePanel.tsx", "GoalDetailPanel.tsx", "ArchiveDecisionModal.tsx"].map((f) => import("./src/components/CommandCenter/" + f)).concat(import("./src/components/ui/select.tsx")));',
      'const walk = (n, fn) => { if (!n || typeof n !== "object") return; if (Array.isArray(n)) return n.forEach((c) => walk(c, fn)); fn(n); walk(n.props?.children, fn); }; const find = (n, p) => { let h = null; walk(n, (e) => { if (!h && p(e)) h = e; }); return h; }; const run = (p) => { si = 0; return PlanWorkspace({ orgId: "o1", onUpdateSearch: (x) => sr.push(x), onNavigate: (x) => nv.push(x), ...p }); };',
      'd.fp = true; const pTree = run({ quarter: "2026 Q1", q: "uncached" }); const top = find(pTree, (e) => e.type === CommandCenterTopbar); equal(Boolean(top) && top.props.searchQuery === "uncached", true); const sel = find(CommandCenterTopbar({ activeView: "plan", quarter: undefined, onSwitchView: () => {}, onQuarterChange: (v) => sr.push({ quarter: v }) }), (e) => e.type === Select); equal(sel.props.value, "__all__"); sel.props.onValueChange("2026 Q4"); sel.props.onValueChange("__all__"); deepEqual(sr.slice(-2), [{ quarter: "2026 Q4" }, { quarter: undefined }]);',
      'd.fp = false; stS = []; const noMatch = run({ quarter: "2026 Q1", q: "ADR" }); equal(find(noMatch, (e) => e.type === CommandCenterTopbar).props.contextChip, null); equal(find(noMatch, (e) => e.type === GoalDetailPanel), null);',
      'stS = []; const fTree = run({ goalId: "oq4", quarter: "2026 Q1", q: "ADR" }); equal(find(fTree, (e) => e.props?.["data-testid"] === "plan-goal-not-found"), null); deepEqual(find(fTree, (e) => e.type === GoalTreePanel).props.northStars.map((x) => x.id), ["ns1"]);',
      'const fTop = find(fTree, (e) => e.type === CommandCenterTopbar), dp = find(fTree, (e) => e.type === GoalDetailPanel); dp.props.onGoToCollab("oq4"); dp.props.onOpenProject("p1"); fTop.props.onSwitchView("collab"); deepEqual([nv[0].href, nv[1].href, nv[2].href], ["/collab?goal=oq4&quarter=2026+Q1", "/collab/project/p1?quarter=2026+Q1", "/collab?goal=oq4&quarter=2026+Q1"]); fTop.props.onClearContext(); equal(nv[3].search?.overview, "1"); const ov = run({ overview: true }); equal(find(ov, (e) => e.type === CommandCenterTopbar).props.contextChip, null); find(ov, (e) => e.type === CommandCenterTopbar).props.onSwitchView("collab"); equal(nv[4].href, "/collab");',
      'const fd = new FormData(); fd.set("title", "New Q1"); fd.set("quarter", "2026 Q1"); await find(fTree, (e) => e.type === PlanFormDialog).props.onSubmit(fd); await new Promise((r) => setTimeout(r, 10)); deepEqual([cr[0].parent_id, nv.at(-1)?.href], ["ns1", "/plan/goal/new-q1?quarter=2026+Q1"]);',
    ].join("\n")
    const res = spawnSync(process.execPath, ["-e", s], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
