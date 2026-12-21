import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { test } from "node:test"

const frontendDir = path.resolve(import.meta.dirname, "../../..")

// The drawer needs live hooks, so the cases run in a bun subprocess with the
// query layer, router link and shared drawer frame replaced by recorders. The
// confirmation tick is forced on, so a disabled approve button can only come
// from a hard lock or `approveDisabled`, never from a missing tick.
const script = `import { mock } from "bun:test"; import { equal } from "node:assert/strict"; import { createElement } from "react"; import { renderToStaticMarkup } from "react-dom/server";
const [R, RQ, CL, AD, SN] = await Promise.all(["react", "@tanstack/react-query", "./src/client/index.ts", "./src/components/Reviews/ApprovalReviewDrawer.tsx", "sonner"].map((p) => import(p)));
const i18n = (await import("./src/i18n/index.ts")).default, RI = await import("react-i18next");
mock.module("sonner", () => ({ ...SN, toast: { success: (_t, o) => (order.push("toast"), toasts.push(["ok", o.description])), error: (_t, o) => (order.push("toast"), toasts.push(["err", o.description])) } }));
mock.module("react-i18next", () => ({ ...RI, useTranslation: () => ({ t: (k, p) => i18n.t(k, p), i18n }) }));
let q = { isPending: true, isError: false, data: undefined }, lastDrawerProps, rejecting = false, persist = false, si = 0; const st = []; const cancelled = [], writes = [], order = [], toasts = []; const mutations = [], decides = [], queries = [], reviewCalls = []; let refetches = 0, pendingMutation = false, runInvalidation = async () => {};
mock.module("react", () => ({ ...R, useState: (init) => { const v = typeof init === "function" ? init() : init; if (persist) { const i = si++; if (!(i in st)) st[i] = v; return [st[i], (n) => { st[i] = typeof n === "function" ? n(st[i]) : n; }]; } return [v && typeof v === "object" && "confirmed" in v ? { ...v, confirmed: true, rejecting } : v, () => {}]; } }));
mock.module("@tanstack/react-query", () => ({ ...RQ, useQuery: (o) => (queries.push(o), q), useQueryClient: () => ({ cancelQueries: async (f) => { cancelled.push(f); order.push("cancel"); }, setQueryData: (k, u) => { writes.push([k, u]); order.push("set"); }, invalidateQueries: (...a) => (order.push("invalidate"), runInvalidation(...a)) }), useMutation: (o) => { const m = { opts: o, isPending: pendingMutation, error: null, calls: [], mutate: (v) => { m.calls.push(v); } }; mutations.push(m); return m; } }));
mock.module("@tanstack/react-router", () => ({ Link: (p) => createElement("a", { href: p.to.replace("$requestId", p.params?.requestId ?? ""), className: p.className }, p.children) }));
mock.module("@/client", () => ({ ...CL, ReviewsService: { getReview: async (r) => (reviewCalls.push(["get", r]), { data: { id: "r9" } }), decide: async (r) => (reviewCalls.push(["decide", r]), { data: {} }) }, CollabService: { ...CL.CollabService, decideCollabPatch: async (r) => (decides.push(r), { data: {} }) } }));
mock.module("@/components/Reviews/ApprovalReviewDrawer", () => ({ ...AD, ApprovalReviewDrawer: ({ open, onOpenChange, title, ...body }) => (lastDrawerProps = body, createElement("div", null, createElement("h2", { "data-testid": "title" }, AD.drawerTitle({ title, ...body }, "FALLBACK")), createElement(AD.DrawerBody, body))) }));
const { ApprovalRowDrawer } = await import("./src/components/Reviews/ApprovalRowDrawer.tsx"), { collabHardImpacts } = await import("./src/components/Reviews/approvalGates.ts");
const { ProfileDrawerDecision } = await import("./src/components/Reviews/ProfileDrawerDecision.tsx");
const { AxiosError } = await import("axios");
const base = { actingForName: null, safeBatchEligible: false, decidable: true, isOwnAppeal: false, selfConsent: false, createdAt: "2026-12-01T00:00:00Z" };
const html = (row) => { mutations.length = 0; si = 0; return renderToStaticMarkup(createElement(ApprovalRowDrawer, { row, orgId: "o1", revocable: "admin", onDecided() { order.push("close"); }, onClose() {} })); };
const approveOff = (h) => /<button[^>]*data-testid="drawer-approve-btn"[^>]*>/.exec(h)?.[0].includes('disabled=""');
const LOCK_HARD = "批准后负荷将超过企业设定的负荷上限", LOCK_RESTRICTED = "涉及你无权查看的负荷或项目影响";

// Spec-First 1: a redacted cross-department week over the hard cap locks approval and leaks nobody.
const week = (o) => ({ week_start: "2026-12-14", before_percent: 60, after_percent: 85, ...o });
const patch = (o = {}) => ({ id: "p1", kind: "goal_adjust", status: "pending", base_revision: 1, created_at: base.createdAt, goal_title: "请求方项目", visibility_mode: "department_scoped", has_redacted_cross_department: true, allow_elastic: true, my_pending_roles: ["manager_of_person"], load_impact: [], ...o });
const collab = (o) => ({ ...base, kind: "collab", key: "collab:p1", id: "p1", risk: "collab", source: patch(o) });
let h = html(collab({ load_impact: [week({ employee_name: "SecretName", is_redacted: true, exceeds_hard_cap: true, after_percent: null })] }));
equal(approveOff(h), true); equal(h.includes(LOCK_RESTRICTED), true); equal(h.includes("SecretName"), false); equal(h.includes("请求方项目"), true);
h = html(collab({ load_impact: [week({ employee_name: "SecretName", is_redacted: true, after_percent: null })] }));
equal(approveOff(h), false); equal(h.includes(LOCK_RESTRICTED), false);
// Visible worst week must not hide a redacted week that is over the cap.
h = html(collab({ has_redacted_cross_department: false, load_impact: [week({ after_percent: 50 }), week({ is_redacted: true, exceeds_hard_cap: true, after_percent: null })] }));
equal(approveOff(h), true);

// Spec-First 2: without elastic load the regular cap is a hard cap; with it the same week is fine.
const over = [week({ after_percent: 85, exceeds_effective_cap: true })];
h = html(collab({ has_redacted_cross_department: false, allow_elastic: false, load_impact: over }));
equal(approveOff(h), true); equal(h.includes(LOCK_HARD), true);
h = html(collab({ has_redacted_cross_department: false, allow_elastic: true, load_impact: over }));
equal(approveOff(h), false); equal(h.includes(LOCK_HARD), false);
equal(JSON.stringify(collabHardImpacts([week({ load_state: "over_limit" })], true).map((i) => i.exceeds_hard_cap)), "[true]");
// An unavailable impact never unlocks approval; reject stays usable.
h = html(collab({ has_redacted_cross_department: false, impact_available: false }));
equal(approveOff(h), true); equal(h.includes('data-testid="drawer-reject-toggle"'), true);

// Spec-First 3: a pure self_consent row has no decision controls, only the way to the inbox.
h = html({ ...collab({ has_redacted_cross_department: false, my_pending_roles: ["self_consent"] }), selfConsent: true });
for (const id of ["drawer-approve-btn", "drawer-reject-toggle", "approve-confirm-check"]) equal(h.includes(id), false, id);
equal(/<a href="\\/inbox"[^>]*>收件箱<\\/a>/.test(h), true);
h = html(collab({ has_redacted_cross_department: false }));
equal(approveOff(h), false);

// A decision reuses its idempotency key until saved and carries the elastic flag.
html(collab({ has_redacted_cross_department: false, allow_elastic: false }));
const { mutationFn, onSuccess } = mutations[0].opts;
await mutationFn({ d: "approved", reason: null }); await mutationFn({ d: "approved", reason: null });
equal(decides[0].headers["Idempotency-Key"], decides[1].headers["Idempotency-Key"]);
equal(JSON.stringify(decides[0].body), JSON.stringify({ decision: "approved", reason: null, allow_elastic: false }));
await onSuccess({}, { d: "approved", reason: null }); await mutationFn({ d: "approved", reason: null });
equal(decides[2].headers["Idempotency-Key"] !== decides[0].headers["Idempotency-Key"], true);

// Spec-First 4: workload approval waits for a preview covering every requested week.
const req = { id: "w1", employee_id: "e1", employee_name: "李工", requested_percent: 85, reason: "UAT", start_week: "2027-02-01", end_week: "2027-02-08", status: "pending" };
const workload = { ...base, kind: "workload", key: "workload:w1", id: "w1", risk: "elastic", source: req };
const wk = (week_start, other_percent, platform_percent) => ({ week_start, other_percent, platform_percent });
const ok = (weeks) => ({ isPending: false, isError: false, data: { request_id: "w1", employee_id: "e1", start_week: "2027-02-01", end_week: "2027-02-08", weeks } });
const two = [wk("2027-02-01", 35, 10), wk("2027-02-08", 20, 10)];
q = { isPending: true, isError: false, data: undefined }; h = html(workload);
equal(approveOff(h), true); equal(h.includes("正在读取该申请涉及周次的负荷基准"), true); equal(h.includes('data-testid="drawer-reject-toggle"'), true);
q = { ...ok(two), isError: true }; h = html(workload); equal(approveOff(h), true); equal(h.includes("无法取得该申请全部周次"), true);
q = ok([two[0]]); h = html(workload); equal(approveOff(h), true); equal(h.includes("无法取得该申请全部周次"), true);
q = ok(two); h = html(workload); equal(approveOff(h), false); equal(h.includes("load-impact-bar"), true); equal(h.includes("workload-base-state"), false);
equal(h.includes("退回说明将对申请人"), false); equal(h.includes("UAT"), true);
q = ok([wk("2027-02-01", 35, 30), wk("2027-02-08", 20, 30)]); h = html(workload); equal(approveOff(h), true);
q = ok(two);
equal(html({ ...workload, actingForName: "王总" }).includes("王总"), true);

// NERE-2879: workload and collaboration decisions share the same feedback; failures change nothing.
const settle = async (r, v) => { html(r); cancelled.length = 0; writes.length = 0; order.length = 0; toasts.length = 0; await mutations[0].opts.onSuccess({}, v); };
const wl = { count: 2, data: [{ id: "w1", status: "pending" }, { id: "w2", status: "pending" }] };
const statuses = (d) => JSON.stringify(d.data.map((r) => r.status));
await settle(workload, { approve: true, note: null });
equal(JSON.stringify(order), JSON.stringify(["cancel", "set", "toast", "close", "invalidate"]));
equal(JSON.stringify(cancelled), JSON.stringify([{ queryKey: ["capacity", "o1", "requests"], exact: true }]));
equal(toasts.at(-1)[1], "已批准：李工 · 申请负荷 85% 批准后 24 小时内可在「企业管理 → 审计日志」一键撤回并恢复原版本。");
equal(statuses(writes[0][1](wl)), JSON.stringify(["approved", "pending"]));
await settle(workload, { approve: false, note: "容量不足" });
equal(toasts.at(-1)[1], "已拒绝：李工 · 申请负荷 85% 拒绝项已退回，请申请人修改后重提。");
equal(statuses(writes[0][1](wl)), JSON.stringify(["returned", "pending"]));
await i18n.changeLanguage("en");
const workloadEn = { ...workload, source: { ...req, employee_name: "Li" } };
await settle(workloadEn, { approve: true, note: null });
equal(toasts.at(-1)[1], "Approved: Li · requested load 85% Within 24 hours of approval you can revoke it in Admin → Audit log and restore the previous version.");
await settle(workloadEn, { approve: false, note: "No capacity" });
equal(toasts.at(-1)[1], "Rejected: Li · requested load 85% Rejected items were sent back; the requester can revise and resubmit.");
await i18n.changeLanguage("zh-CN");
const pendingList = [{ id: "p1" }, { id: "p2" }];
await settle(collab({ has_redacted_cross_department: false }), { d: "approved", reason: null });
equal(JSON.stringify(cancelled), JSON.stringify([{ queryKey: ["collab", "o1", "pending-for-me", "workbench"], exact: true }]));
equal(JSON.stringify(writes[0][1](pendingList)), JSON.stringify([{ id: "p2" }]));
equal(toasts.at(-1)[1].startsWith("已批准：请求方项目"), true); equal(toasts.at(-1)[1].includes("全员签核生效后不可一键撤回"), true);
await settle(collab({ has_redacted_cross_department: false }), { d: "rejected", reason: "冲突" });
equal(toasts.at(-1)[1].startsWith("已拒绝：请求方项目"), true); equal(toasts.at(-1)[1].includes("不可一键撤回"), false);
const obs = []; for (const d of ["approved", "rejected"]) { await settle(collab({ has_redacted_cross_department: false, proposed_by_name: "合成提案人", ops: [{ op: "upsert_commitment", commitment: { allocation_percent: 25 } }] }), { d, reason: d === "rejected" ? "排期冲突" : null }); obs.push([toasts.at(-1)[1].includes("合成提案人"), toasts.at(-1)[1].includes("25%")]); }
equal(JSON.stringify(obs), "[[true,true],[true,true]]");
await settle(collab({ has_redacted_cross_department: true, proposed_by_name: "SecretProposer", ops: [{ op: "upsert_commitment", commitment: { allocation_percent: 25 } }] }), { d: "approved", reason: null });
equal(toasts.at(-1)[1].includes("SecretProposer"), false); equal(toasts.at(-1)[1].includes("25%"), true);
const shift = [];
for (const d of ["approved", "rejected"]) {
  await settle(collab({ has_redacted_cross_department: false, proposed_by_name: "合成提案人", ops: [{ op: "shift_work_window", work_id: "w1", work_title: "合成联调", delta_days: 7 }] }), { d, reason: d === "rejected" ? "排期冲突" : null });
  const copy = toasts.at(-1)[1];
  shift.push(copy.includes("合成联调") && copy.includes("移动 7 天"));
}
equal(JSON.stringify(shift), "[true,true]");
await settle(collab({ has_redacted_cross_department: true, proposed_by_name: "SecretProposer", ops: [{ op: "shift_work_window", redacted: true, work_id: "w1", work_title: "SecretWork", delta_days: 7 }] }), { d: "approved", reason: null });
equal(toasts.at(-1)[1].includes("SecretProposer"), false); equal(toasts.at(-1)[1].includes("SecretWork"), false); equal(toasts.at(-1)[1].includes("其他部门调整提议（细节已隐藏）"), true);
for (const r of [workload, collab({ has_redacted_cross_department: false })]) {
  html(r); cancelled.length = 0; writes.length = 0; order.length = 0; toasts.length = 0;
  mutations[0].opts.onError(new Error("boom"));
  equal(toasts.at(-1)[0], "err"); equal(cancelled.length + writes.length, 0); equal(JSON.stringify(order), JSON.stringify(["toast"]));
}

// Spec-First 5: an appeal shows who and what; the appellant's own appeal is read-only.
const appeal = { id: "a1", request_id: "r1", item_id: "i1", employee_id: "e1", reason: "证据不足", status: "open", created_at: base.createdAt, resolved_at: null, resolution_note: null, employee_name: "林小雨", capability_name: "数据分析" };
const row = (o, own) => ({ ...base, kind: "appeal", key: "appeal:a1", id: "a1", risk: own ? "ownAppeal" : "appeal", decidable: !own, isOwnAppeal: own, source: { ...appeal, ...o } });
h = html(row({}, true));
equal(h.includes("林小雨 · 数据分析"), true); equal(h.includes("证据不足"), true); equal(h.includes('data-testid="self-approval-forbidden"'), true); equal(h.includes("不能审批本人的请求"), true); equal(h.includes("SelfApprovalForbidden"), false);
for (const text of ["drawer-approve-btn", "drawer-reject-toggle", "维持原决定", "允许重新提交", "<textarea"]) equal(h.includes(text), false, text);
h = html(row({}, false));
equal(h.includes("维持原决定"), true); equal(h.includes("允许重新提交"), true); equal(h.includes('data-testid="self-approval-forbidden"'), false); equal(h.includes("drawer-approve-btn"), false);
h = html(row({ employee_name: null, capability_name: null }, false));
equal(h.includes('<h2 data-testid="title">申诉复核</h2>'), true);

// Round 2 (gate 1). A refresh over cached weeks is not a confirmed preview: approval locks, return stays usable.
q = { ...ok(two), isFetching: true, fetchStatus: "fetching" }; h = html(workload);
equal(approveOff(h), true); equal(h.includes("正在读取该申请涉及周次的负荷基准"), true);
equal(/<button[^>]*data-testid="drawer-reject-toggle"[^>]*>/.exec(h)?.[0].includes('disabled=""'), false);
q = ok(two);
// The tick follows what is shown: a longer critical-path delay needs a new tick, a reject draft survives it.
const find = (n, pred) => { if (!n || typeof n !== "object") return null; if (Array.isArray(n)) { for (const c of n) { const r = find(c, pred); if (r) return r; } return null; } if (pred(n)) return n; return find(n.props?.children, pred); };
const body = () => { si = 0; return AD.DrawerBody(lastDrawerProps); };
const byId = (id) => find(body(), (n) => n.props?.["data-testid"] === id);
const reason = () => find(body(), (n) => n.type === "textarea");
const tick = () => find(body(), (n) => n.type?.name === "ConfirmApproveCheck").props.onChange(true);
const delayed = (days) => collab({ has_redacted_cross_department: false, displaced_projects: [{ goal_id: "g2", project_name: "项目二", is_critical_path: true, delay_workdays: days, goal_owner_approval_missing: false }] });
persist = true; st.length = 0;
html(delayed(1)); equal(byId("drawer-approve-btn").props.disabled, true); tick(); equal(byId("drawer-approve-btn").props.disabled, false);
html(delayed(1)); equal(byId("drawer-approve-btn").props.disabled, false);
byId("drawer-reject-toggle").props.onClick(); reason().props.onChange({ target: { value: "草稿" } });
html(delayed(5)); equal(byId("drawer-approve-btn").props.disabled, true); equal(reason().props.value, "草稿");
// Another row resets everything, the reject draft included.
html({ ...delayed(5), key: "collab:p2" }); equal(reason(), null);
// A refresh of the same workload preview only clears the tick, never the reject draft.
const draft = "客户交付排期已锁定"; st.length = 0; q = ok(two); html(workload);
byId("drawer-reject-toggle").props.onClick(); reason().props.onChange({ target: { value: draft } }); equal(reason()?.props.value, draft);
q = { ...ok(two), isFetching: true, fetchStatus: "fetching" }; html(workload);
equal(byId("drawer-approve-btn").props.disabled, true); equal(reason()?.props.value, draft);
q = ok(two); html(workload); equal(reason()?.props.value, draft);
persist = false; st.length = 0;
// Only the workload approval can be revoked from the audit log; a collaboration plan says it cannot be revoked in one click.
h = html(collab({ has_redacted_cross_department: false }));
equal(h.includes("全员签核生效后不可一键撤回"), true); equal(h.includes("一键撤回并恢复"), false); equal(h.includes("24 小时内可在"), false);
equal(html(workload).includes('data-testid="approve-revoke-note"'), true);
// A redacted view may show the requested percent of the request itself.
const commit = (allocation_percent) => ({ op: "upsert_commitment", commitment: { work_id: "w1", person_id: "e2", allocation_percent, start_date: "2026-12-14", end_date: "2026-12-18" } });
equal(html(collab({ ops: [commit(30)] })).includes("所需负荷 30%"), true);
equal(html(collab({ ops: [commit(30), commit(50)] })).includes("所需负荷 50%"), true);
equal(html(collab({ ops: [] })).includes("所需负荷"), false);
// Own appeal: only an org admin can resolve appeals, so the notice must not point at the reporting line.
h = html(row({}, true));
equal(h.includes("请由另一位企业管理员处理"), true); equal(h.includes("汇报线上级"), false);
// Any pending self_consent, mixed with a manager signature or not, is decided in the inbox; the review stays read-only.
const mixedRow = { ...collab({ has_redacted_cross_department: false, my_pending_roles: ["self_consent", "manager_of_person"], required_approvals: [{ approval_role: "manager_of_person", decision: "pending" }, { approval_role: "self_consent", decision: "pending" }], load_impact: [week({ employee_name: "李工" })] }), selfConsent: true };
h = html(mixedRow);
for (const id of ["drawer-approve-btn", "drawer-reject-toggle", "approve-confirm-check"]) equal(h.includes(id), false, id);
equal(h.includes('href="/inbox"'), true); equal(h.includes("chain-row"), true); equal(h.includes("load-impact-bar"), true);
// Group rejection reasons are shown to the decider only.
rejecting = true; const note = (o) => html(collab({ has_redacted_cross_department: false, ...o }));
equal(note({ patch_group_id: "g1" }).includes("其他人只会看到方案未达成"), true);
equal(note({}).includes("其他人只会看到方案未达成"), false); equal(note({}).includes("计划及提议相关方可见"), true); rejecting = false;

// NERE-2807: profile rows are decided item by item inside the drawer.
const summary = { id: "r9", subject_employee_id: "e2", employee_name: "周宁", department_name: null, submitted_at: null, submitted_via: null, client_name: null, owner_reviewed: true, item_count: 2, can_decide: true, revision: 1, acting_for_name: "王总", has_employee_feedback: true, capability_preview: ["数据建模：L1 → L2"], batch_block_reasons: ["含审批前员工反馈，需逐条审阅"] };
const profile = (o = {}) => ({ ...base, kind: "profile", key: "profile:r9", id: "r9", risk: "feedback", actingForName: "王总", source: summary, ...o });
const item = (id, name, o = {}, after = {}) => ({ before: null, after: { id, op: "upsert", capability: { name, level_rubric: null }, after: { level: "L2", assessment_status: "confirmed", statement: name + "陈述" }, objection: null, owner_statement: null, decision: null, ...after }, evidence: [], jira_only: false, approvable: true, approval_blocked_reason: null, ...o });
const loaded = (items, o = {}) => ({ isPending: false, isError: false, isFetching: false, refetch: () => { refetches++; }, data: { id: "r9", revision: 7, items }, ...o });
const failed = (status, headers = {}) => ({ isPending: false, isError: true, isFetching: false, refetch: () => { refetches++; }, error: new AxiosError("x", "ERR", {}, {}, { status, headers, data: {}, statusText: "", config: {} }) });
const SUBMIT = 'data-testid="profile-decision-submit"', FORM = 'data-testid="profile-drawer-decision"';
const nothingWritable = (h) => { for (const id of [SUBMIT, "drawer-approve-btn", "drawer-reject-toggle", "approve-confirm-check", "item-approved", "item-rejected"]) equal(h.includes(id), false, id); };
const i1 = item("i1", "数据建模", {}, { objection: "我已有两年经验", owner_statement: "做过三个项目" });
const i2 = item("i2", "系统设计");
const blocked = item("i3", "云架构", { approvable: false, approval_blocked_reason: "仅 Jira 来源" });
queries.length = 0; q = loaded([i1, blocked]); h = html(profile());
equal(h.includes(FORM), true); equal(h.includes("数据建模") && h.includes("云架构"), true);
equal(h.includes("我已有两年经验") && h.includes("做过三个项目") && h.includes("不能批准：仅 Jira 来源"), true);
equal(h.includes("数据建模：L1 → L2") && h.includes("含审批前员工反馈，需逐条审阅") && h.includes("王总"), true);
equal(/<a href="\\/reviews\\/r9"[^>]*>查看并审批<\\/a>/.test(h), true);
equal(/<button[^>]*data-testid="item-approved"[^>]*>/.exec(h.slice(h.indexOf("云架构")))?.[0].includes('disabled=""'), true);
equal(queries.length, 1); equal(queries[0].gcTime, 0); equal(queries[0].retry, false); equal(queries[0].refetchOnWindowFocus, false);
await queries[0].queryFn(); equal(JSON.stringify(reviewCalls.at(-1)), JSON.stringify(["get", { path: { org_id: "o1", request_id: "r9" } }]));
// Loading and failures: no write control; a self request is told apart from a plain 403 and a 404.
q = { isPending: true, isError: false, data: undefined }; h = html(profile()); equal(h.includes("正在加载"), true); nothingWritable(h);
q = failed(403, { "x-error-code": "self_approval_forbidden" }); h = html(profile());
equal(h.includes('data-testid="self-approval-forbidden"') && h.includes("不能审批本人的请求"), true); equal(h.includes("SelfApprovalForbidden"), false); equal(h.includes("你没有审批该申请的权限"), false); nothingWritable(h);
q = failed(403); h = html(profile()); equal(h.includes("你没有审批该申请的权限"), true); equal(h.includes("self-approval-forbidden"), false); nothingWritable(h);
q = failed(404); h = html(profile()); equal(h.includes("该申请不存在或已撤回"), true); equal(h.includes("你没有审批该申请的权限"), false); nothingWritable(h);
// A request nobody can decide keeps its summary and reason, mounts no decision form and never reads the request.
queries.length = 0; q = loaded([i1]);
h = html(profile({ key: "profile:r8", id: "r8", risk: "blocked", decidable: false, source: { ...summary, id: "r8", can_decide: false, unavailable_reason: "没有可用的审批人", batch_block_reasons: [] } }));
equal(h.includes('href="/reviews/r8"'), false); equal(h.includes("没有可用的审批人"), true); equal(h.includes("数据建模：L1 → L2"), true); equal(queries.length, 0); equal(h.includes(FORM), false); nothingWritable(h);

// Spec-First 1 / 2 / 5: drive the form the way a user does.
persist = true; st.length = 0; q = loaded([i1, i2]);
let decided = 0, invalidated = 0;
const D = () => { si = 0; mutations.length = 0; return ProfileDrawerDecision({ orgId: "o1", requestId: "r9", employeeName: "周宁", revocable: "admin", onDecided: () => { decided++; order.push("close"); } }); };
const all = (n, pred, out = []) => { if (!n || typeof n !== "object") return out; if (Array.isArray(n)) { n.forEach((c) => all(c, pred, out)); return out; } if (pred(n)) out.push(n); return all(n.props?.children, pred, out); };
const bid = (t, id) => all(t, (n) => n.props?.["data-testid"] === id);
const submit = (t) => bid(t, "profile-decision-submit")[0].props.disabled;
const typeOf = (t, name) => all(t, (n) => n.type?.name === name);
const reasonBox = (t) => all(t, (n) => n.type === "textarea" && n.props.required)[0];
const submitForm = (t) => all(t, (n) => n.type === "form")[0].props.onSubmit({ preventDefault() {} });
let t = D(); equal(submit(t), true);
bid(t, "item-rejected")[0].props.onClick(); bid(t, "item-approved")[1].props.onClick(); t = D();
equal(reasonBox(t).props.value, ""); equal(typeOf(t, "RejectPrivacyNote").length, 1); equal(submit(t), true);
// The tick is given, so only the reason can still lock the submit.
equal(typeOf(t, "ConfirmApproveCheck").length, 1); equal(typeOf(t, "ConfirmApproveCheck")[0].props.revocable, "admin");
typeOf(t, "ConfirmApproveCheck")[0].props.onChange(true); t = D();
for (const blank of ["", "   ", "\\n\\t "]) { reasonBox(t).props.onChange({ target: { value: blank } }); t = D(); equal(submit(t), true, JSON.stringify(blank)); equal(typeOf(t, "RejectPrivacyNote").length, 1); submitForm(t); equal(mutations.at(-1).calls.length, 0); }
reasonBox(t).props.onChange({ target: { value: " 证据不足 " } }); t = D(); equal(submit(t), false);
q = loaded([i1, i2], { isFetching: true }); t = D(); equal(submit(t), true); // a refetch may carry a newer revision
pendingMutation = true; q = loaded([i1, i2]); t = D(); equal(submit(t), true); pendingMutation = false; // no double submit
q = loaded([i1, i2]); t = D(); submitForm(t);
equal(JSON.stringify(mutations.at(-1).calls), "[7]");
await mutations.at(-1).opts.mutationFn(7);
equal(JSON.stringify(reviewCalls.at(-1)), JSON.stringify(["decide", { path: { org_id: "o1", request_id: "r9" }, body: { revision: 7, decisions: [{ item_id: "i1", decision: "rejected", reason: "证据不足" }, { item_id: "i2", decision: "approved", reason: null }], comment: null } }]));
order.length = 0; toasts.length = 0; cancelled.length = 0; writes.length = 0;
await mutations.at(-1).opts.onSuccess(); equal(decided, 1);
// NERE-2879: the row leaves the pending list and the count drops before the toast and the close; the server re-read runs last.
equal(JSON.stringify(order), JSON.stringify(["cancel", "set", "toast", "close", "invalidate"]));
equal(JSON.stringify(cancelled), JSON.stringify([{ queryKey: ["reviews", "o1"], exact: true }]));
equal(JSON.stringify(writes[0][0]), JSON.stringify(["reviews", "o1"]));
equal(JSON.stringify(writes[0][1]({ data: [{ id: "r9" }, { id: "r7" }], count: 2 })), JSON.stringify({ data: [{ id: "r7" }], count: 1 }));
equal(writes[0][1](undefined), undefined);
equal(toasts.at(-1)[0], "ok"); equal(toasts.at(-1)[1].startsWith("已提交审批：周宁 · 数据建模（拒绝） · 系统设计 → L2"), true);
equal(toasts.at(-1)[1].includes("一键撤回并恢复原版本") && toasts.at(-1)[1].includes("拒绝项已退回"), true);
// All approved: only the explicit tick unlocks submit; changing a choice drops the tick again.
st.length = 0; t = D(); bid(t, "item-approved")[0].props.onClick(); bid(t, "item-approved")[1].props.onClick(); t = D();
equal(submit(t), true); equal(typeOf(t, "RejectPrivacyNote").length, 0); submitForm(t); equal(mutations.at(-1).calls.length, 0); typeOf(t, "ConfirmApproveCheck")[0].props.onChange(true); t = D(); equal(submit(t), false);
bid(t, "item-rejected")[0].props.onClick(); bid(t, "item-approved")[0].props.onClick(); t = D(); equal(submit(t), true);
// Spec-First 5: a 409 keeps the drawer open, drops every choice and reads the request again.
typeOf(t, "ConfirmApproveCheck")[0].props.onChange(true); t = D(); equal(submit(t), false);
const conflict = new AxiosError("x", "ERR", {}, {}, { status: 409, headers: {}, data: {}, statusText: "", config: {} });
const before = refetches; order.length = 0; toasts.length = 0; cancelled.length = 0; writes.length = 0;
mutations.at(-1).opts.onError(new Error("boom")); equal(refetches, before);
// NERE-2879: a failed save toasts the reason, keeps the drawer open and leaves lists and counts alone.
equal(toasts.at(-1)[0], "err"); equal(decided, 1); equal(cancelled.length + writes.length, 0); equal(JSON.stringify(order), JSON.stringify(["toast"]));
mutations.at(-1).opts.onError(conflict); equal(refetches, before + 1); t = D();
equal(decided, 1); equal(submit(t), true); equal(bid(t, "item-approved").every((b) => b.props["aria-pressed"] === false), true);
equal(all(t, (n) => n.props?.role === "alert").length, 1); equal(JSON.stringify(t).includes("内容已更新"), true);
persist = false; st.length = 0;
// Gate 1 round 1: before/after levels side by side, a 409 followed by a plain 403, and closing without waiting for refetches.
q = loaded([item("i4", "系统设计", { before: { level: "L1", assessment_status: "tentative", statement: "旧判断" } })]);
equal(/>L1<[\\s\\S]*>L2</.test(renderToStaticMarkup(createElement(ProfileDrawerDecision, { orgId: "o1", requestId: "r9", employeeName: "周宁", revocable: "admin", onDecided() {} }))), true);
persist = true; st.length = 0; q = loaded([i1]);
let reviewForm = D(); bid(reviewForm, "item-approved")[0].props.onClick();
reviewForm = D(); typeOf(reviewForm, "ConfirmApproveCheck")[0].props.onChange(true);
submitForm(D());
const readsBeforeConflict = refetches;
mutations.at(-1).opts.onError(conflict);
equal(refetches, readsBeforeConflict + 1);
for (const status of [403, 404]) { q = failed(status); const postConflict = D(); equal(JSON.stringify(postConflict).includes("内容已更新"), true); equal(bid(postConflict, "profile-decision-submit").length, 0); }
q = failed(403, { "x-error-code": "self_approval_forbidden" }); equal(bid(D(), "self-approval-forbidden").length, 1);
persist = false; st.length = 0;
runInvalidation = () => new Promise(() => {});
q = loaded([i1]); let closed = 0;
renderToStaticMarkup(createElement(ProfileDrawerDecision, { orgId: "o1", requestId: "r9", employeeName: "周宁", revocable: "admin", onDecided: () => { closed++; } }));
order.length = 0; await mutations.at(-1).opts.onSuccess();
// The re-read never ends here, yet the save already closed the drawer and the re-read is the last step.
equal(closed, 1); equal(order.at(-1), "invalidate"); runInvalidation = async () => {};
// NERE-2820 CB-2: only has_redacted_cross_department redacts; department_scoped alone keeps the banner, bar and exact lock.
const acting = (o) => ({ ...collab(o), actingForName: "王总" });
const critical = (owner_missing) => [{ goal_id: "g9", project_name: "核心账务升级", is_critical_path: true, delay_workdays: 3, goal_owner_approval_missing: owner_missing }];
const LOCK_OVER = "批准后负荷将超过 100%", LOCK_OWNER = "受波及项目缺少项目负责人确认";
h = html(acting({ has_redacted_cross_department: false, load_impact: [week({ employee_name: "李工", before_percent: 55, after_percent: 115 })], displaced_projects: critical(false) }));
equal(approveOff(h), true); equal(h.includes('data-testid="acting-for-banner"') && h.includes("王总"), true); equal(h.includes('data-testid="load-impact-bar"') && h.includes("115%"), true);
equal(h.includes("核心账务升级") && h.includes("关键路径"), true); equal(h.includes(LOCK_OVER), true); equal(h.includes(LOCK_RESTRICTED), false); equal(h.includes("redacted-impact"), false);
// Redacted cross-department weeks leak nobody, yet the visible week, the displaced project and the banner stay.
const mixed = [week({ employee_name: "李工", before_percent: 55, after_percent: 85 }), week({ employee_name: "SecretName", is_redacted: true, after_percent: null })];
h = html(acting({ has_redacted_cross_department: true, load_impact: mixed, displaced_projects: critical(false) }));
equal(approveOff(h), false); equal(h.includes("王总"), true); equal(h.includes('data-testid="load-impact-bar"') && h.includes("85%"), true); equal(h.includes("核心账务升级"), true);
equal(h.includes("redacted-impact"), true); equal(h.includes("SecretName"), false); equal(h.includes("李工"), false);
h = html(acting({ has_redacted_cross_department: true, load_impact: [mixed[0], week({ employee_name: "SecretName", is_redacted: true, after_percent: 120 })].map((w, i) => i ? w : { ...w, after_percent: 105 }) }));
equal(approveOff(h), true); equal(h.includes(LOCK_OVER), true); equal(h.includes(LOCK_RESTRICTED), false);
h = html(acting({ has_redacted_cross_department: true, load_impact: mixed, displaced_projects: critical(true) }));
equal(approveOff(h), true); equal(h.includes(LOCK_OWNER), true); equal(h.includes(LOCK_RESTRICTED), false);
h = html(acting({ has_redacted_cross_department: true, load_impact: [mixed[1], { ...mixed[1], exceeds_hard_cap: true }] }));
equal(approveOff(h), true); equal(h.includes(LOCK_RESTRICTED), true); equal(h.includes('data-testid="load-impact-bar"'), false); equal(h.includes("王总"), true); equal(h.includes("SecretName"), false);
equal(JSON.stringify(collabHardImpacts([week({ is_redacted: true, load_state: "over_limit" })], true).map((i) => i.exceeds_hard_cap)), "[true]");

// NERE-2820 CB-10: an appeal shows the before/after comparison and the employee feedback; the reason is shown once.
const full = { ...appeal, before_level: "L1", before_statement: "旧陈述", after_level: "L3", after_statement: "新陈述", employee_feedback: "我做过三个项目" };
h = html(row(full, false));
for (const text of ["appeal-diff", "L1", "旧陈述", "L3", "新陈述", "我做过三个项目", "appeal-privacy-note", "appeal-confirm-check"]) equal(h.includes(text), true, text);
equal(h.split("证据不足").length - 1, 1);
h = html(row(full, true));
for (const text of ["appeal-diff", "旧陈述", "新陈述", "我做过三个项目"]) equal(h.includes(text), true, text);
equal(h.split("证据不足").length - 1, 1); equal(h.includes("appeal-confirm-check"), false);
// Resolving needs the explicit tick for this very appeal as well as a reason.
const { AppealResolve } = await import("./src/components/Admin/Disputes.tsx");
persist = true; st.length = 0;
const AR = (a = full) => { si = 0; return AppealResolve({ orgId: "o1", appeal: a, isOwn: false }); };
const uphold = (t) => all(t, (n) => n.type?.name === "Button" && n.props.children === "维持原决定")[0].props.disabled;
const typeReason = (t, value) => all(t, (n) => n.type === "textarea")[0].props.onChange({ target: { value } });
const tickAppeal = (t, checked) => bid(t, "appeal-confirm-check")[0].props.onChange({ target: { checked } });
equal(uphold(AR()), true); tickAppeal(AR(), true); equal(uphold(AR()), true);
typeReason(AR(), "   "); equal(uphold(AR()), true);
typeReason(AR(), "证据充分"); equal(uphold(AR()), false);
equal(uphold(AR({ ...full, id: "a2" })), true);
tickAppeal(AR(), false); equal(uphold(AR()), true);
persist = false; st.length = 0;
equal(renderToStaticMarkup(createElement(ApprovalRowDrawer, { row: null, orgId: "o1", revocable: "admin", onDecided() {}, onClose() {} })), "");
process.exit(0);`

test("NERE-2803: row drawer keeps every write gate of the four row kinds", () => {
  const run = spawnSync("bun", ["-e", script], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(run.status, 0, `${run.stdout}\n${run.stderr}`)
})

const offlineScript = `import { mock } from "bun:test"; import { equal } from "node:assert/strict"; import { createElement } from "react"; import { renderToStaticMarkup } from "react-dom/server";
const [RQ, CL, AD, SN] = await Promise.all(["@tanstack/react-query", "./src/client/index.ts", "./src/components/Reviews/ApprovalReviewDrawer.tsx", "sonner"].map((p) => import(p)));
const i18n = (await import("./src/i18n/index.ts")).default, RI = await import("react-i18next");
const { createLocaleQueryClient } = await import("./src/i18n/localeQuerySync.ts");
let activeClient, capturedOpts, posts = 0, closed = 0; const toasts = [];
mock.module("sonner", () => ({ ...SN, toast: { success: (_t, o) => toasts.push(["ok", o.description]), error: (_t, o) => toasts.push(["err", o.description]) } }));
mock.module("react-i18next", () => ({ ...RI, useTranslation: () => ({ t: (k, p) => i18n.t(k, p), i18n }) }));
mock.module("@tanstack/react-query", () => ({ ...RQ, useQueryClient: () => activeClient, useQuery: () => ({ isPending: false, isError: false, isFetching: false, refetch: () => {}, data: { id: "r9", revision: 7, items: [] } }), useMutation: (o) => ((capturedOpts = o), { isPending: false, error: null, mutate: () => {} }) }));
mock.module("@tanstack/react-router", () => ({ Link: (p) => createElement("a", { href: p.to }, p.children) }));
mock.module("@/client", () => ({
  ...CL,
  ReviewsService: { ...CL.ReviewsService, decide: async () => (posts++, { data: {} }) },
  CapacityService: { ...CL.CapacityService, decideWorkloadRequest: async () => (posts++, { data: {} }) },
  CollabService: { ...CL.CollabService, decideCollabPatch: async () => (posts++, { data: {} }) },
}));
mock.module("@/components/Reviews/ApprovalReviewDrawer", () => ({ ...AD, ApprovalReviewDrawer: (body) => createElement(AD.DrawerBody, body) }));
const { ApprovalRowDrawer } = await import("./src/components/Reviews/ApprovalRowDrawer.tsx");
const { ProfileDrawerDecision } = await import("./src/components/Reviews/ProfileDrawerDecision.tsx");
const base = { actingForName: null, safeBatchEligible: false, decidable: true, isOwnAppeal: false, selfConsent: false, createdAt: "2026-12-01T00:00:00Z" };
const cases = [
  {
    name: "profile",
    vars: 7,
    render: () => createElement(ProfileDrawerDecision, { orgId: "o1", requestId: "r9", employeeName: "周宁", revocable: "admin", onDecided: () => { closed++; } }),
  },
  {
    name: "workload",
    vars: { approve: true, note: null },
    render: () => createElement(ApprovalRowDrawer, { orgId: "o1", revocable: "admin", onDecided: () => { closed++; }, onClose() {}, row: { ...base, kind: "workload", key: "workload:w1", id: "w1", risk: "elastic", source: { id: "w1", employee_id: "e1", employee_name: "李工", requested_percent: 85, reason: "UAT", start_week: "2027-02-01", end_week: "2027-02-08", status: "pending" } } }),
  },
  {
    name: "collab",
    vars: { d: "approved", reason: null },
    render: () => createElement(ApprovalRowDrawer, { orgId: "o1", revocable: "admin", onDecided: () => { closed++; }, onClose() {}, row: { ...base, kind: "collab", key: "collab:p1", id: "p1", risk: "collab", source: { id: "p1", kind: "goal_adjust", status: "pending", base_revision: 1, created_at: base.createdAt, goal_title: "请求方项目", visibility_mode: "department_scoped", has_redacted_cross_department: false, allow_elastic: true, my_pending_roles: ["manager_of_person"], load_impact: [] } } }),
  },
];
const settle = () => new Promise((r) => setTimeout(r, 20));
try {
  for (const c of cases) {
    posts = 0; closed = 0; toasts.length = 0; capturedOpts = undefined;
    const { queryClient } = createLocaleQueryClient(() => {});
    activeClient = queryClient;
    renderToStaticMarkup(c.render());
    equal(typeof capturedOpts?.mutationFn, "function", c.name);
    RQ.onlineManager.setOnline(false);
    const observer = new RQ.MutationObserver(queryClient, capturedOpts);
    const pending = observer.mutate(c.vars).catch(() => {});
    await settle();
    equal(observer.getCurrentResult().isPaused, false, c.name + ": paused while offline");
    equal(observer.getCurrentResult().isError, true, c.name + ": must fail immediately while offline");
    equal(posts, 0, c.name + ": posts while offline");
    equal(closed, 0, c.name + ": closed while offline");
    equal(toasts.length, 1, c.name + ": error toast count");
    equal(toasts[0][0], "err", c.name + ": toast kind");
    equal(toasts[0][1], i18n.t("common.errors.network"), c.name + ": toast copy");
    // Reconnecting alone must never replay the rejected approval decision.
    RQ.onlineManager.setOnline(true);
    await pending;
    await settle();
    equal(posts, 0, c.name + ": posts after reconnect without click");
    equal(closed, 0, c.name + ": closed after reconnect without click");
    // A manual retry after reconnect sends exactly once and closes the drawer.
    await observer.mutate(c.vars);
    equal(posts, 1, c.name + ": posts after manual retry");
    equal(closed, 1, c.name + ": closed after manual retry");
    equal(toasts.at(-1)[0], "ok", c.name + ": success toast after manual retry");
  }
} finally {
  RQ.onlineManager.setOnline(true);
}
process.exit(0);`

test("NERE-2911: offline approval submits fail fast and never replay on reconnect", () => {
  const run = spawnSync("bun", ["-e", offlineScript], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(run.status, 0, `${run.stdout}\n${run.stderr}`)
})
