import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { describe, test } from "node:test"

const frontendDir = path.resolve(import.meta.dirname, "../../..")

describe("CollabInvitationCard Screen 7", () => {
  test("renders stage/mentor/load details, submits self_workload_percent, adjust-request, and private reject reason cleanly", () => {
    const script = `import { mock } from "bun:test"; import { deepEqual, equal } from "node:assert/strict"; import { renderToStaticMarkup } from "react-dom/server";
const [R, RQ, CL] = await Promise.all(["react", "@tanstack/react-query", "./src/client/index.ts"].map((p) => import(p)));
const fiberMap = new Map(), calls = { decide: [], adjust: [], decidedCb: 0, refetch: 0, toasts: [] }; const okPatch = { isPending: false, isError: false, data: { load_impact: [] } }; let patchResult = okPatch; let capSetting = 70, settingsFails = false; const settingsResult = () => (settingsFails ? { isPending: false, isError: true, data: undefined } : { isPending: false, isError: false, data: { default_allocation_cap_percent: capSetting } }); let curKey = "inv";
const getF = (k) => { let f = fiberMap.get(k); if (!f) { f = { s: [], r: [], si: 0, ri: 0 }; fiberMap.set(k, f); } return f; };
mock.module("react", () => ({ ...R, useId: () => "inv-id", useEffect: () => {}, useLayoutEffect: () => {}, useSyncExternalStore: (_s, g) => g(), useRef: (init) => { const f = getF(curKey); return (f.r[f.ri++] ??= { current: init }); }, useState: (init) => { const f = getF(curKey), i = f.si++; if (!(i in f.s)) f.s[i] = typeof init === "function" ? init() : init; return [f.s[i], (v) => { f.s[i] = typeof v === "function" ? v(f.s[i]) : v; }]; } }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p), i18n }) }));
mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ employeeId: "me-emp" }) }));
mock.module("sonner", () => ({ toast: { error: (m) => calls.toasts.push(m), success: (m) => calls.toasts.push(m) } }));
const item = { id: "ib-1", kind: "capacity", target_type: "collab_patch", target_id: "p-1", title: "邀请", created_at: "2026-12-10T00:00:00Z" };
let invData = { patch_id: "p-1", goal_id: "g-1", goal_title: "采购试点", proposer_name: "陈墨", patch_status: "pending", can_decide: true, is_self_consent: true, is_manager_approval: false, allow_elastic: true, workload_unknown: true, items: [{ work_id: "w1", work_title: "后端接口", stage_index: 1, stage_title: "做出小样", stage_goal: "跑通核心接口", stage_start: "2026-12-14", stage_end: "2026-12-25", window_start: "2026-12-21", window_end: "2026-12-25", role_in_work: "execution", days_per_week: 2, allocation_percent: 40, is_own: true, mentor_name: "郑岚", mentor_days_per_week: 0.5 }] };
mock.module("@tanstack/react-query", () => ({ ...RQ, useQueryClient: () => ({ invalidateQueries: async () => {} }), useQuery: (o) => o.queryKey[0] === "capacity-settings" ? { ...settingsResult(), refetch: async () => { calls.refetch++; } } : o.queryKey[0] === "inbox-patch" ? { ...patchResult, refetch: async () => { calls.refetch++; } } : { isPending: false, isError: false, data: { item, collab_invitation: invData }, refetch: async () => {} }, useMutation: (o) => ({ isPending: false, mutate: async (arg) => { const r = await o.mutationFn(arg); await o.onSuccess?.(r, arg); } }) }));
mock.module("@/client", () => ({ ...CL, CollabService: { ...CL.CollabService, decideCollabPatch: async (req) => (calls.decide.push(req), { data: { id: "p-1" } }), requestCollabPatchAdjust: async (req) => (calls.adjust.push(req), { data: { id: "p-1" } }) } }));
const [{ CollabInvitationCard }, zhInbox, enInbox] = await Promise.all([import("./src/components/Inbox/CollabInvitationCard.tsx"), import("./src/i18n/locales/zh-CN/inbox.json"), import("./src/i18n/locales/en/inbox.json")]);
deepEqual(Object.keys(zhInbox.default.collabInvitation).sort(), Object.keys(enInbox.default.collabInvitation).sort());
const walk = (n, fn) => { if (n && typeof n === "object") { if (Array.isArray(n)) n.forEach((c) => walk(c, fn)); else { fn(n); walk(n.props?.children, fn); } } }, byId = (n, id) => { let r = null; walk(n, (e) => { if (!r && e.props?.["data-testid"] === id) r = e; }); return r; }, expandAll = (n, path = "c") => { if (!n || typeof n !== "object") return n; if (Array.isArray(n)) return n.map((c, i) => expandAll(c, path + "[" + i + "]")); if (typeof n.type === "function") { const fk = path + ":" + (n.type.name || "f"); const prev = curKey; curKey = fk; const f = getF(fk); f.si = 0; f.ri = 0; const out = n.type(n.props); curKey = prev; return expandAll(out, fk); } return n.props?.children !== undefined ? { ...n, props: { ...n.props, children: expandAll(n.props.children, path) } } : n; };
const renderCard = () => { curKey = "inv"; const f = getF(curKey); f.si = 0; f.ri = 0; return expandAll(CollabInvitationCard({ orgId: "o1", item, onDecided: () => { calls.decidedCb++; } })); };

let tree = renderCard(), html = renderToStaticMarkup(tree);
equal(["陈墨 邀请你参与「采购试点」", "第 1 阶段 · 做出小样", "阶段目标：跑通核心接口", "阶段周期：12-14 → 12-25", "12-21 → 12-25", "每周 2 天（40%）", "带教老师：郑岚（每周 0.5 天）", "你当前的忙闲度未知"].every((s) => html.includes(s)) && !html.includes("inbox."), true);
equal(Boolean(byId(tree, "invitation-approve-btn") && byId(tree, "invitation-adjust-toggle-btn") && byId(tree, "invitation-reject-toggle-btn")), true);
byId(tree, "invitation-self-workload-input").props.onChange({ target: { value: "30" } });
equal(byId(renderCard(), "invitation-approve-btn").props.disabled, true);
byId(renderCard(), "approve-confirm-check").props.onChange({ target: { checked: true } });
equal(byId(renderCard(), "invitation-approve-btn").props.disabled, false);
await byId(renderCard(), "invitation-approve-btn").props.onClick();
deepEqual(calls.decide[0], { path: { org_id: "o1", patch_id: "p-1" }, body: { decision: "approved", reason: undefined, allow_elastic: true, self_workload_percent: 30 } });
byId(renderCard(), "invitation-self-workload-input").props.onChange({ target: { value: "75" } });
equal(byId(renderCard(), "invitation-approve-btn").props.disabled, true);
byId(renderCard(), "invitation-self-workload-input").props.onChange({ target: { value: "30" } });
equal(byId(renderCard(), "invitation-approve-btn").props.disabled, true);
byId(renderCard(), "approve-confirm-check").props.onChange({ target: { checked: true } });
equal(byId(renderCard(), "invitation-approve-btn").props.disabled, false);
byId(renderCard(), "invitation-adjust-toggle-btn").props.onClick();
tree = renderCard();
byId(tree, "invitation-adjust-start").props.onChange({ target: { value: "2027-01-04" } });
byId(tree, "invitation-adjust-end").props.onChange({ target: { value: "2027-01-08" } });
byId(tree, "invitation-adjust-comment").props.onChange({ target: { value: "下周需要支援线上发布，能否延后一周" } });
await byId(renderCard(), "invitation-adjust-form").props.onSubmit({ preventDefault: () => {} });
deepEqual(calls.adjust[0], { path: { org_id: "o1", patch_id: "p-1" }, body: { message: "下周需要支援线上发布，能否延后一周", suggested_start: "2027-01-04", suggested_end: "2027-01-08" } });
byId(renderCard(), "invitation-reject-toggle-btn").props.onClick();
tree = renderCard();
equal(renderToStaticMarkup(tree).includes("拒绝理由仅本人可见，不会写入画像或用于考核") && byId(tree, "invitation-reject-reason").props.required, true);
byId(tree, "invitation-reject-reason").props.onChange({ target: { value: "  \\n\\t " } });
equal(byId(renderCard(), "invitation-reject-submit-btn").props.disabled, true);
await byId(renderCard(), "invitation-reject-form").props.onSubmit({ preventDefault: () => {} });
equal(calls.decide.length, 1);
byId(renderCard(), "invitation-reject-toggle-btn").props.onClick();
byId(renderCard(), "invitation-reject-reason").props.onChange({ target: { value: "当周已有客户驻场" } });
await byId(renderCard(), "invitation-reject-form").props.onSubmit({ preventDefault: () => {} });
deepEqual(calls.decide[1], { path: { org_id: "o1", patch_id: "p-1" }, body: { decision: "rejected", reason: "当周已有客户驻场", allow_elastic: true, self_workload_percent: undefined } });
await new Promise((r) => setTimeout(r, 10));
equal(calls.decidedCb, 3);
// NERE-2790 gate 1: projection gating, per-week sums, group-aware owner signs
const base2790 = invData, off = () => byId(renderCard(), "invitation-approve-btn").props.disabled, tick = () => byId(renderCard(), "approve-confirm-check").props.onChange({ target: { checked: true } }), setSelf = (v) => byId(renderCard(), "invitation-self-workload-input").props.onChange({ target: { value: v } }), page = () => renderToStaticMarkup(renderCard());
for (const isError of [false, true]) {
  fiberMap.clear(); patchResult = { isPending: !isError, isError, data: undefined };
  tick(); equal(off(), true);
  equal(page().includes(isError ? "无法读取签署链与负荷影响" : "正在读取签署链与负荷影响"), true);
}
byId(renderCard(), "invitation-projection-retry").props.onClick(); equal(calls.refetch, 1);
// A failed refresh keeps the last data but is no longer current: approval and confirmation lock again.
fiberMap.clear(); patchResult = okPatch; tick(); equal(off(), false);
patchResult = { ...okPatch, isError: true };
equal(page().includes("无法读取签署链与负荷影响"), true); equal(off(), true);
equal(byId(renderCard(), "approve-confirm-check").props.disabled, true);
patchResult = okPatch; equal(byId(renderCard(), "approve-confirm-check").props.disabled, false);
const item30 = { ...base2790.items[0], allocation_percent: 30, window_start: "2026-12-21", window_end: "2026-12-25" };
fiberMap.clear(); patchResult = okPatch; invData = { ...base2790, items: [item30, { ...item30, work_id: "w2", allocation_percent: 20 }] };
setSelf("60"); tick(); equal(off(), true); equal(page().includes("110%"), true);
setSelf("40"); equal(off(), true); tick(); equal(off(), false);
const wk = (week_start, before_percent, after_percent) => ({ week_start, before_percent, after_percent });
fiberMap.clear(); invData = base2790; patchResult = { ...okPatch, data: { load_impact: [wk("2026-12-14", 20, 60), wk("2026-12-21", 30, 70)].map((r) => ({ ...r, employee_id: "me-emp" })) } };
setSelf("75"); tick(); equal(off(), false);
const wkHtml = page(); equal(wkHtml.includes("2026-12-14") && wkHtml.includes("2026-12-21") && !wkHtml.includes("115%"), true);
// Rows are kept per employee and week; another person's known load is never the viewer's base.
fiberMap.clear(); patchResult = { ...okPatch, data: { load_impact: [{ employee_id: "another-employee", week_start: "2026-12-21", before_percent: 20, after_percent: 60 }] } };
setSelf("75"); tick(); equal(off(), true); equal(page().includes("115%"), true);
fiberMap.clear(); patchResult = { ...okPatch, data: { load_impact: [{ employee_id: "me-emp", week_start: "2026-12-21", before_percent: 30, after_percent: 70 }] } };
setSelf("75"); tick(); equal(off(), false); equal(page().includes("115%"), false);
fiberMap.clear(); patchResult = { ...okPatch, data: { load_impact: [{ ...wk("2026-12-21", 30, 105), employee_id: "e-a" }, { ...wk("2026-12-21", 20, 60), employee_id: "e-b" }] } };
tick(); equal(off(), true); const twoHtml = page(); equal(twoHtml.includes("105%") && twoHtml.includes("60%"), true);
// The server flags the viewer's own items (is_own): only those stack on the self-reported load.
const pr = (pct, own, extra = {}) => ({ ...base2790.items[0], allocation_percent: pct, is_own: own, subject_employee_name: own ? "员工甲" : "员工乙", ...extra });
const withItems = (items, load_impact = []) => { fiberMap.clear(); invData = { ...base2790, items, after_percent: null }; patchResult = { ...okPatch, data: { load_impact } }; };
withItems([pr(41, true), pr(40, false)]); setSelf("60"); tick(); equal(off(), true); equal(page().includes("60% → 101%"), true);
withItems([pr(41, true), pr(40, false)]); setSelf("59"); tick(); equal(off(), false);
const knownMe = [{ ...wk("2026-12-21", 20, 80), employee_id: "me-emp" }];
withItems([pr(60, true), pr(10, true, { window_start: "2026-12-28", window_end: "2026-12-31" }), pr(40, false)], knownMe); setSelf("45"); tick(); equal(off(), false);
const mixedHtml = page(); equal(mixedHtml.includes("20% → 80%") && mixedHtml.includes("45% → 55%"), true);
withItems([pr(40, true), pr(40, false)]); setSelf("75"); tick(); equal(off(), true); equal(page().includes("75% → 115%"), true);
withItems([pr(20, true), pr(40, false)]); setSelf("50"); tick(); equal(off(), false); equal(page().includes("50% → 70%"), true);
withItems([pr(40, false)]); setSelf("90"); tick(); equal(off(), false);
// A confirmation belongs to the preview it was given for: changing the self-report voids it.
withItems([pr(40, true)]); setSelf("30"); tick(); equal(off(), false);
setSelf("55"); equal(page().includes("55% → 95%"), true); equal(byId(renderCard(), "approve-confirm-check").props.checked, false); equal(off(), true);
tick(); equal(off(), false);
// The inbox load summary is part of the confirmed impact: when it refreshes first, the old confirmation is void.
const wS = { ...wk("2026-12-21", 20, 60), employee_id: "me-emp" };
withItems([pr(40, true)], [wS]);
invData = { ...invData, workload_unknown: false, current_percent: 20, after_percent: 60 };
tick(); equal(off(), false);
invData = { ...invData, current_percent: 35, after_percent: 75 };
const sumTree = renderCard(), summary = renderToStaticMarkup(byId(sumTree, "invitation-workload-comparison"));
equal(summary.includes("35%") && summary.includes("75%"), true);
equal(byId(sumTree, "approve-confirm-check").props.checked, false); equal(off(), true);
const decided = calls.decide.length; await byId(renderCard(), "invitation-approve-btn").props.onClick(); equal(calls.decide.length, decided);
// The server could not compute the projection: empty lists mean unknown, so approval stays locked.
withItems([pr(40, true)]); patchResult = { ...okPatch, data: { load_impact: [], impact_available: false } }; setSelf("30"); tick(); equal(off(), true);
equal(page().includes("无法读取签署链与负荷影响"), true); equal(byId(renderCard(), "approve-confirm-check").props.disabled, true); equal(Boolean(byId(renderCard(), "invitation-projection-retry")), true);
fiberMap.clear(); invData = base2790; patchResult = okPatch;
const lockPatch = (pending, members) => ({ ...okPatch, data: { goal_id: "g-1", my_pending_roles: pending, group_members: members, displaced_projects: ["g-1", "g-9"].map((goal_id) => ({ goal_id, project_name: goal_id, goal_owner_approval_missing: true })), load_impact: [wk("2026-12-21", 45, 60)] } });
fiberMap.clear(); patchResult = lockPatch([], []); setSelf("30"); tick(); equal(off(), true);
equal(page().includes("受波及项目缺少项目负责人确认") && !page().includes("超过 100%"), true);
fiberMap.clear(); patchResult = lockPatch(["goal_owner"], [{ goal_id: "g-1" }, { goal_id: "g-9" }]); setSelf("30"); tick(); equal(off(), false);
fiberMap.clear(); patchResult = lockPatch(["goal_owner"], [{ goal_id: "g-1" }]); setSelf("30"); tick(); equal(off(), true);
fiberMap.clear(); patchResult = okPatch; invData = base2790;
invData = { ...invData, patch_id: "p-mgr", is_self_consent: false, is_manager_approval: true, is_group: false };
fiberMap.clear();
byId(renderCard(), "invitation-reject-toggle-btn").props.onClick();
equal(renderToStaticMarkup(renderCard()).includes("对计划及提议相关方可见"), true);
invData = { ...invData, patch_id: "p-grp", is_self_consent: false, is_manager_approval: true, is_group: true };
fiberMap.clear();
byId(renderCard(), "invitation-reject-toggle-btn").props.onClick();
equal(renderToStaticMarkup(renderCard()).includes("需要所有人都同意才会生效，拒绝理由仅本人可见"), true);
invData = { patch_id: "p-2", goal_id: "g-1", goal_title: "采购试点", proposer_name: "陈墨", patch_status: "failed", fail_reason: "rejected", can_decide: false, is_self_consent: false, is_manager_approval: true, allow_elastic: false, my_decision: "rejected", my_rejection_reason: "当周另有交付", workload_unknown: false, current_percent: 40, current_days_per_week: 2, added_days_per_week: 2, after_percent: 80, after_days_per_week: 4, needs_sprint_quota: true, items: [{ work_id: "w1", work_title: "后端接口", subject_employee_name: "Secret", person_redacted: true }] };
fiberMap.clear();
await i18n.changeLanguage("en");
const enHtml = renderToStaticMarkup(renderCard());
equal(!enHtml.includes("Secret") && enHtml.includes("Declined") && enHtml.includes("当周另有交付") && enHtml.includes("40%") && enHtml.includes("80%") && !enHtml.includes("inbox."), true);
invData = { ...invData, patch_status: "committed", my_decision: "approved", my_rejection_reason: null };
equal(renderToStaticMarkup(renderCard()).includes("Approved"), true);
invData = { ...invData, patch_status: "withdrawn" };
equal(renderToStaticMarkup(renderCard()).includes("Superseded"), true);
await i18n.changeLanguage("zh-CN");
invData = { patch_id: "p-shift", goal_id: "g-1", goal_title: "采购试点", proposer_name: "陈墨", patch_status: "pending", can_decide: true, is_self_consent: true, is_manager_approval: false, allow_elastic: false, workload_unknown: false, current_percent: 20, current_days_per_week: 1, after_percent: 60, after_days_per_week: 3, items: [{ work_id: "w-sh", work_title: "联调测试", stage_index: 2, stage_title: "联调阶段", stage_goal: "跑通联调", previous_window_start: "2026-12-14", previous_window_end: "2026-12-18", window_start: "2026-12-21", window_end: "2026-12-25", role_in_work: "execution", days_per_week: 2, allocation_percent: 40 }] };
fiberMap.clear();
const shiftTree = renderCard(), shiftHtml = renderToStaticMarkup(shiftTree);
equal(["改期：12-14 → 12-18 → 12-21 → 12-25", "第 2 阶段 · 联调阶段", "阶段目标：跑通联调", "每周 2 天（40%）"].every((s) => shiftHtml.includes(s)), true);
equal(byId(shiftTree, "invitation-approve-btn").props.disabled, true);
byId(shiftTree, "approve-confirm-check").props.onChange({ target: { checked: true } });
equal(byId(renderCard(), "invitation-approve-btn").props.disabled, false);
invData = { ...invData, patch_id: "p-over", after_percent: 105 };
fiberMap.clear();
byId(renderCard(), "approve-confirm-check").props.onChange({ target: { checked: true } });
equal(byId(renderCard(), "invitation-approve-btn").props.disabled, true);

invData = { ...invData, patch_id: "p-empty", items: [] };
fiberMap.clear();
const emptyTree = renderCard();
equal(byId(emptyTree, "invitation-approve-btn").props.disabled, true);
equal(byId(emptyTree, "invitation-reject-toggle-btn").props.disabled, true);
equal(byId(emptyTree, "invitation-adjust-toggle-btn").props.disabled, true);
equal(Boolean(byId(emptyTree, "invitation-empty-details-hint")), true);
for (const [self, expected, other] of [[true, "待本人确认", "待审批"], [false, "待审批", "待本人确认"]]) {
  invData = { ...invData, patch_status: "pending", can_decide: true, is_self_consent: self, is_manager_approval: !self };
  fiberMap.clear();
  const pendingHtml = renderToStaticMarkup(renderCard());
  equal(pendingHtml.includes(expected), true, "NERE-2780 pending badge " + expected);
  equal(pendingHtml.includes(other), false, "NERE-2780 pending badge excludes " + other);
}
const beforeReadOnly = invData;
for (const [lang, ownerOk, readOnlyOk, readOnlyNo] of [["zh-CN", "待审批", "待处理", "待审批"], ["en", "Pending approval", "Pending</", "Pending approval"]]) {
  await i18n.changeLanguage(lang);
  invData = { ...beforeReadOnly, patch_status: "pending", my_decision: "approved", can_decide: false, is_self_consent: false, is_manager_approval: false };
  fiberMap.clear();
  const readOnlyHtml = renderToStaticMarkup(renderCard());
  equal(readOnlyHtml.includes(readOnlyNo), false, "NERE-2780 read-only pending excludes " + readOnlyNo + " " + lang);
  equal(readOnlyHtml.includes(readOnlyOk), true, "NERE-2780 read-only pending shows " + readOnlyOk + " " + lang);
  invData = { ...beforeReadOnly, patch_status: "pending", can_decide: true, is_self_consent: false, is_manager_approval: false };
  fiberMap.clear();
  const ownerHtml = renderToStaticMarkup(renderCard());
  equal(ownerHtml.includes(ownerOk), true, "NERE-2780 goal-owner pending shows " + ownerOk + " " + lang);
}
// NERE-2820 CB-1: same hard locks as the drawer and the panel, the delegate badge and the honest revoke note.
await i18n.changeLanguage("zh-CN");
const cap85 = { ...wk("2026-12-21", 55, 85), exceeds_effective_cap: true };
fiberMap.clear(); invData = { ...base2790, allow_elastic: false }; patchResult = { ...okPatch, data: { load_impact: [cap85], acting_for_name: "王总" } };
tick(); equal(off(), true);
const capHtml = page(); equal(capHtml.includes("批准后负荷将超过企业设定的负荷上限") && !capHtml.includes("属于禁区"), true);
for (const s of ["acting-for-badge", "汇报线自动代理 · 代表 王总", "全员签核生效后不可一键撤回"]) equal(capHtml.includes(s), true, s);
equal(capHtml.includes("actingFor"), false);
for (const s of ["24 小时内可在", "一键撤回并恢复"]) equal(capHtml.includes(s), false, s);
fiberMap.clear(); invData = { ...base2790, allow_elastic: true }; tick(); equal(off(), false);
fiberMap.clear(); invData = { ...base2790, allow_elastic: true }; patchResult = { ...okPatch, data: { load_impact: [{ week_start: "2026-12-21", is_redacted: true, after_percent: null, load_state: "over_limit" }] } };
tick(); equal(off(), true); equal(page().includes("acting-for-badge"), false);
// The tick is void once the projection of the load changes.
fiberMap.clear(); patchResult = { ...okPatch, data: { load_impact: [wk("2026-12-21", 40, 60)] } }; tick(); equal(off(), false);
patchResult = { ...okPatch, data: { load_impact: [wk("2026-12-21", 40, 65)] } }; equal(off(), true);
// Gate 1 round 1: a self-reported week is locked by the server's cap (70%, 100% with elastic load).
withItems([pr(40, true)]); invData = { ...invData, allow_elastic: false, workload_unknown: true }; setSelf("45"); tick();
equal(page().includes("45% → 85%"), true); equal(off(), true);
const decidedBefore = calls.decide.length; await byId(renderCard(), "invitation-approve-btn").props.onClick(); equal(calls.decide.length, decidedBefore);
equal(page().includes("批准后负荷将超过企业设定的负荷上限"), true);
withItems([pr(40, true)]); invData = { ...invData, allow_elastic: true, workload_unknown: true }; setSelf("45"); tick(); equal(off(), false);
// Gate 1 round 2: no own row for the week, so the organization's regular cap decides; an unknown cap locks.
withItems([pr(40, true)]); capSetting = 60; invData = { ...invData, allow_elastic: false, workload_unknown: true }; setSelf("25"); tick();
equal(page().includes("25% → 65%"), true); equal(off(), true);
const decideBefore60 = calls.decide.length; await byId(renderCard(), "invitation-approve-btn").props.onClick(); equal(calls.decide.length, decideBefore60);
capSetting = 70; withItems([pr(40, true)]); invData = { ...invData, allow_elastic: false, workload_unknown: true }; setSelf("25"); tick(); equal(off(), false);
// The cap cannot be read: nothing can be confirmed or approved, and the retry reads it again.
settingsFails = true; withItems([pr(40, true)]); invData = { ...invData, allow_elastic: false, workload_unknown: true }; setSelf("25"); tick();
equal(off(), true); equal(byId(renderCard(), "approve-confirm-check").props.disabled, true); equal(page().includes("无法读取签署链与负荷影响"), true);
const readsBefore = calls.refetch; byId(renderCard(), "invitation-projection-retry").props.onClick(); equal(calls.refetch, readsBefore + 2);
settingsFails = false; capSetting = 70;
// NERE-2824: the write gate also counts the week's known load, so 10% known + 40% invited + 11% self-reported (61% > 60%) locks and 10% (60%) passes.
const unconfirmedWeek = (extra = {}) => ({ ...wk("2026-12-21", null, null), employee_id: "me-emp", regular_cap: 60, elastic_cap: 60, load_state: "unconfirmed", ...extra });
for (const [self, disabled] of [["10", false], ["11", true]]) {
  withItems([pr(40, true)], [unconfirmedWeek({ self_report_base_percent: 10 })]); invData = { ...invData, allow_elastic: false, workload_unknown: true };
  setSelf(self); tick(); equal(off(), disabled, "known load " + self);
}
// NERE-2824: a complete own-week cap needs no organization cap, so a failing settings read does not lock the card.
settingsFails = true;
withItems([pr(40, true)], [unconfirmedWeek()]); invData = { ...invData, allow_elastic: false, workload_unknown: true };
setSelf("20"); equal(byId(renderCard(), "approve-confirm-check").props.disabled, false); tick(); equal(off(), false);
setSelf("25"); tick(); equal(off(), true);
settingsFails = false;
// NERE-2824: a same-week reschedule only moves the 40% already in the week's known load; it is not stacked again, while an upsert still is.
const moved = { previous_window_start: "2026-12-21", previous_window_end: "2026-12-25", window_start: "2026-12-22", window_end: "2026-12-26" };
withItems([pr(40, true, moved)], [unconfirmedWeek({ self_report_base_percent: 40 })]); invData = { ...invData, allow_elastic: false, workload_unknown: true };
setSelf("0"); tick(); equal(off(), false, "same-week reschedule stays at 40%");
for (const [self, disabled] of [["20", false], ["21", true]]) {
  withItems([pr(40, true, { ...moved, is_shift: false })], [unconfirmedWeek({ self_report_base_percent: 0 })]); invData = { ...invData, allow_elastic: false, workload_unknown: true };
  setSelf(self); tick(); equal(off(), disabled, "upsert with a window change " + self);
}
// Gate 1 round 3: a tick given at 70% never comes back when the organization cap returns from 60% to 70%.
withItems([pr(40, true)]); invData = { ...invData, allow_elastic: false, workload_unknown: true };
capSetting = 70; setSelf("25"); tick(); equal(off(), false);
capSetting = 60; equal(off(), true); equal(byId(renderCard(), "approve-confirm-check").props.checked, false);
capSetting = 70; equal(byId(renderCard(), "approve-confirm-check").props.checked, false); equal(off(), true);
const decidedAt70 = calls.decide.length; await byId(renderCard(), "invitation-approve-btn").props.onClick(); equal(calls.decide.length, decidedAt70);
invData = beforeReadOnly;
`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
