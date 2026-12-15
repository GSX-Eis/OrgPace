import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import { dirname, resolve } from "node:path"
import { describe, test } from "node:test"
import { fileURLToPath } from "node:url"

const frontendDir = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "..",
  "..",
  "..",
)

describe("PublishPlanModal elastic_reason payload contract", () => {
  test("NERE-2708: forwards trimmed elastic_reason only when sprint quota confirmation is required", () => {
    const script = `import { mock } from "bun:test";
import { deepEqual, equal } from "node:assert/strict";
const [R, RQ, CL] = await Promise.all(["react", "@tanstack/react-query", "./src/client/index.ts"].map((p) => import(p)));
const fiberMap = new Map(), publishCalls = [];
let curKey = "root";
const getF = (k) => { let f = fiberMap.get(k); if (!f) { f = { s: [], r: [], si: 0, ri: 0 }; fiberMap.set(k, f); } return f; };
mock.module("react", () => ({ ...R, useId: () => "ppm-id", useEffect: () => {}, useLayoutEffect: () => {}, useSyncExternalStore: (_s, g) => g(), useRef: (init) => { const f = getF(curKey); return (f.r[f.ri++] ??= { current: init }); }, useState: (init) => { const f = getF(curKey), i = f.si++; if (!(i in f.s)) f.s[i] = typeof init === "function" ? init() : init; return [f.s[i], (v) => { f.s[i] = typeof v === "function" ? v(f.s[i]) : v; }]; } }));
const i18n = (await import("./src/i18n/index.ts")).default;
await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
mock.module("sonner", () => ({ toast: { error: () => {}, success: () => {} } }));
mock.module("@/components/ui/dialog", () => ({ Dialog: ({ open, children }) => (open ? children : null), DialogContent: ({ children, ...p }) => R.createElement("div", p, children), DialogHeader: ({ children }) => R.createElement("div", null, children), DialogTitle: ({ children }) => R.createElement("h2", null, children), DialogDescription: ({ children }) => R.createElement("p", null, children), DialogFooter: ({ children }) => R.createElement("div", null, children) }));
let previewData = { goal_id: "g-el", goal_title: "大客户交付", rejection_mode: "vacate_one", can_publish: true, blocked_over_100: false, needs_elastic_confirm: true, has_sprint_quota: true, blocking_reasons: [], invitations: [{ work_id: "w1", work_title: "核心联调", stage_title: "阶段1", stage_index: 1, employee_id: "e1", employee_name: "程野", role_in_work: "execution", cross_department: false, allocation_percent: 40, days_per_week: 2, window_start: "2026-12-21", window_end: "2026-12-25", requires_manager_approval: false, needs_sprint_quota: true }], unassigned_works: [] };
mock.module("@tanstack/react-query", () => ({ ...RQ, useQueryClient: () => ({ invalidateQueries: async () => {} }), useQuery: () => ({ isPending: false, isError: false, data: previewData, refetch: async () => {} }), useMutation: (o) => ({ isPending: false, mutate: async (arg) => { const r = await o.mutationFn(arg); await o.onSuccess?.(r, arg); } }) }));
mock.module("@/client", () => ({ ...CL, CollabService: { ...CL.CollabService, previewCollabGoalPublish: async () => ({ data: previewData }), publishCollabGoal: async (req) => (publishCalls.push(req), { data: { goal: { id: previewData.goal_id, status: "active" }, patches: [{ id: "p1" }], rejection_mode: req.body.rejection_mode, unassigned_work_ids: [] } }) } }));
const { PublishPlanModal } = await import("./src/components/PlanCanvas/PublishPlanModal.tsx");
const walk = (n, fn) => { if (n && typeof n === "object") { if (Array.isArray(n)) n.forEach((c) => walk(c, fn)); else { fn(n); walk(n.props?.children, fn); } } };
const byId = (n, id) => { let r = null; walk(n, (e) => { if (!r && e.props?.["data-testid"] === id) r = e; }); return r; };
const expandAll = (n, path = "m") => { if (!n || typeof n !== "object") return n; if (Array.isArray(n)) return n.map((c, i) => expandAll(c, path + "[" + i + "]")); if (typeof n.type === "function") { const fk = path + ":" + (n.type.name || "f"); const prev = curKey; curKey = fk; const f = getF(fk); f.si = 0; f.ri = 0; const out = n.type(n.props); curKey = prev; return expandAll(out, fk); } return n.props?.children !== undefined ? { ...n, props: { ...n.props, children: expandAll(n.props.children, path) } } : n; };
const renderModal = (goalId = "g-el", rev = 7) => { curKey = "root"; const f = getF(curKey); f.si = 0; f.ri = 0; return expandAll(PublishPlanModal({ orgId: "o1", goalId, goalTitle: "大客户交付", expectedRevision: rev, open: true, onOpenChange: () => {}, onPublished: () => {} })); };

// 1. Whitespace-only reason keeps submit disabled even when elastic checkbox is checked
byId(renderModal(), "publish-plan-sprint-checkbox").props.onChange({ target: { checked: true } });
byId(renderModal(), "publish-plan-elastic-reason").props.onChange({ target: { value: "   " } });
equal(byId(renderModal(), "publish-plan-submit-btn").props.disabled, true);

// 1b. Backend caps elastic_reason at 500 characters after trimming
const setReason = (value) => byId(renderModal(), "publish-plan-elastic-reason").props.onChange({ target: { value } });
setReason("赶".repeat(500));
equal(byId(renderModal(), "publish-plan-submit-btn").props.disabled, false);
equal(byId(renderModal(), "publish-plan-elastic-reason-error"), null);
setReason("赶".repeat(501));
equal(byId(renderModal(), "publish-plan-submit-btn").props.disabled, true);
equal(byId(renderModal(), "publish-plan-elastic-reason-error") !== null, true);
setReason("  " + "赶".repeat(500) + "  ");
equal(byId(renderModal(), "publish-plan-submit-btn").props.disabled, false);

// 2. Spec-First #4: padded elastic reason is trimmed and forwarded in publishCollabGoal body
byId(renderModal(), "publish-plan-elastic-reason").props.onChange({ target: { value: "  大客户交付赶工  " } });
const readyTree = renderModal();
equal(byId(readyTree, "publish-plan-submit-btn").props.disabled, false);
await byId(readyTree, "publish-plan-submit-btn").props.onClick();
deepEqual(publishCalls[0], {
  path: { org_id: "o1", goal_id: "g-el" },
  body: {
    rejection_mode: "vacate_one",
    allow_elastic: true,
    elastic_reason: "大客户交付赶工",
    expected_revision: 7,
  },
});

// 3. Regular quota (no elastic confirm needed) omits elastic_reason from request body
previewData = { ...previewData, goal_id: "g-reg", needs_elastic_confirm: false, has_sprint_quota: false, invitations: [{ ...previewData.invitations[0], needs_sprint_quota: false }] };
const regTree = renderModal("g-reg", 3);
equal(byId(regTree, "publish-plan-submit-btn").props.disabled, false);
await byId(regTree, "publish-plan-submit-btn").props.onClick();
deepEqual(publishCalls[1], {
  path: { org_id: "o1", goal_id: "g-reg" },
  body: {
    rejection_mode: "vacate_one",
    allow_elastic: false,
    expected_revision: 3,
  },
});
equal("elastic_reason" in publishCalls[1].body, false);
`
    const r = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(r.status, 0, r.stderr || r.stdout)
  })
})
