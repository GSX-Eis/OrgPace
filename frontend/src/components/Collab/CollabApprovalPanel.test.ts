import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import fs from "node:fs"
import path from "node:path"
import { describe, test } from "node:test"
import { checkI18n } from "../../../scripts/check-i18n"

const frontendDir = path.resolve(import.meta.dirname, "../../..")

describe("CollabApprovalPanel NERE-2710", () => {
  test("covers front-surfaced impact, double-click Idempotency-Key lock, redaction, withdraw, and bilingual drift-free i18n", () => {
    equal(checkI18n().errors.length, 0)
    const zh = fs.readFileSync(
      path.join(frontendDir, "src/i18n/locales/zh-CN/collabApproval.json"),
      "utf8",
    )
    equal(
      /(?<!生)成员|人员|同事|利用率|超载|排期冲突|冲刺额度|动用弹性|弹性空间|平时\s*70%\s*上限|暂留|组织(?!架构)|脱敏/.test(
        zh,
      ),
      false,
    )
    const script = `import { mock } from "bun:test"; import { deepEqual, equal } from "node:assert/strict"; import { renderToStaticMarkup } from "react-dom/server";
const R = await import("react"); const states = [], refs = []; let si = 0, ri = 0;
mock.module("react", () => ({ ...R, useEffect: () => {}, useRef: (v) => (refs[ri++] ??= { current: v }), useState: (v) => { const i = si++; if (!(i in states)) states[i] = typeof v === "function" ? v() : v; return [states[i], (n) => { states[i] = typeof n === "function" ? n(states[i]) : n; }]; } }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
mock.module("sonner", () => ({ toast: { success: () => {}, error: () => {} } }));
mock.module("@/hooks/useAuth", () => ({ default: () => ({ user: { id: "u-me" } }) }));
mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ roles: ["dept_manager"] }) }));
const decideCalls = [], withdrawCalls = []; let resolveDecide = null, rejectNext = false;
const wait = () => new Promise((r) => setTimeout(r, 10));
mock.module("@tanstack/react-query", () => ({ useQuery: (o) => ({ isPending: false, isError: false, isSuccess: true, data: o.queryKey[2] !== "patches" ? undefined : o.queryKey.at(-1) ? patches.filter((p) => p.my_pending_roles?.length) : patches, refetch: async () => {} }), useMutation: (o) => { const m = { isPending: false, error: null, reset: () => {}, mutate: (arg) => { m.isPending = true; Promise.resolve(o.mutationFn(arg)).then((r) => o.onSuccess?.(r, arg), (e) => o.onError?.(e, arg)).finally(() => { m.isPending = false; o.onSettled?.(null, null, arg); }); } }; return m; } }));
mock.module("@/client", () => ({ CapabilitiesService: { readCapabilities: async () => ({ data: { data: [] } }) }, CollabService: { decideCollabPatch: (req) => { decideCalls.push(req); if (rejectNext) { rejectNext = false; return Promise.reject(new Error("net")); } return new Promise((r) => { resolveDecide = () => r({ data: {} }); }); }, withdrawCollabPatch: async (req) => { withdrawCalls.push(req); return { data: {} }; } } }));
const base = { goal_id: "g1", goal_title: "新项目 A", kind: "propose", base_revision: 1, created_at: "2026-12-15", approvals: [], my_pending_roles: [], proposed_by_user_id: "u-other" };
const patches = [
  { ...base, id: "p-crit", status: "pending", fail_reason: "insufficient_data,over_capacity", allow_elastic: true, proposed_by_name: "张经理", my_pending_roles: ["goal_owner"], ops: [{ op: "add_work", work: { title: "接口联调", window_start: "2026-12-15", window_end: "2026-12-20" } }], displaced_projects: [{ goal_id: "g2", project_name: "账单结算 v2", is_critical_path: true, delay_workdays: 5, goal_owner_name: "周总", goal_owner_approval_missing: true, affected_employee_names: ["李工"] }], safe_alternatives: [{ kind: "visible_employee", employee_name: "王工", department_name: "研发部", available_percent: 40, delay_workdays: 0, manager_approval_required: false }] },
  { ...base, id: "p-red", goal_id: "g3", status: "pending", has_redacted_cross_department: true, approvals: [{ id: "a4", approval_role: "manager_of_person", decision: "not_reached", is_redacted: true, subject_employee_name: "SecretCrossName" }], displaced_projects: [{ goal_id: "g4", project_name: "外部项目", is_critical_path: false, delay_workdays: 2, goal_owner_name: "SecretOwnerName", goal_owner_approval_missing: true, affected_employee_names: ["SecretCrossEmp"] }], safe_alternatives: [{ kind: "redacted_department_borrow", employee_name: "SecretAltEmp", department_name: "平台部", available_borrow_count: 3, delay_workdays: 0, manager_approval_required: true }] },
  { ...base, id: "p-load", status: "pending", allow_elastic: true, required_approvals: [{ approval_role: "goal_owner", decision: "approved" }, { approval_role: "manager_of_person", decision: "pending", subject_employee_name: "李工" }, { approval_role: "self_consent", decision: "pending", subject_employee_name: "李工" }], load_impact: [{ employee_name: "李工", week_start: "2026-12-21", before_percent: 65, after_percent: 85, load_state: "elastic" }, { employee_name: "李工", week_start: "2026-12-28", before_percent: 95, after_percent: 100, load_state: "elastic" }, { employee_name: "李工", week_start: "2027-01-04", before_percent: 95, after_percent: 105, load_state: "over_limit", exceeds_effective_cap: true, exceeds_hard_cap: true }, { employee_name: "SecretLoadName", week_start: "2027-01-11", before_percent: 10, after_percent: 120, load_state: "over_limit", exceeds_hard_cap: true, is_redacted: true }] },
  { ...base, id: "p-eff", status: "pending", allow_elastic: false, required_approvals: [{ approval_role: "manager_of_person", decision: "pending", subject_employee_name: "王工" }, { approval_role: "self_consent", decision: "pending", subject_employee_name: "王工" }], load_impact: [{ employee_name: "王工", week_start: "2026-12-21", before_percent: 65, after_percent: 85, load_state: "elastic", exceeds_effective_cap: true }] },
  { ...base, id: "p-mine", status: "pending", proposed_by_user_id: "u-me" },
  { ...base, id: "p-done", status: "committed", proposed_by_user_id: "u-me", approvals: [{ id: "a5", approval_role: "goal_owner", decision: "approved", is_redacted: false }] },
];
const { CollabApprovalPanel, getOrCreateIdempotencyKey, sanitizeDisplacedProject, sanitizeSafeAlternative } = await import("./src/components/Collab/CollabApprovalPanel.tsx");
const ks = new Map(), k1 = getOrCreateIdempotencyKey(ks, "p1", "approved");
equal(k1.length > 0 && k1 === getOrCreateIdempotencyKey(ks, "p1", "approved") && k1 !== getOrCreateIdempotencyKey(ks, "p1", "rejected"), true);
const rdp = sanitizeDisplacedProject(patches[1].displaced_projects[0], true);
equal(rdp.goalOwnerName === null && rdp.showRedactedAffected, true); deepEqual(rdp.visibleNames, []);
equal(sanitizeSafeAlternative(patches[1].safe_alternatives[0], true).employeeName, null);
const render = () => { si = 0; ri = 0; return CollabApprovalPanel({ orgId: "o1", goalId: "g1", formatError: () => null, onRefresh: async () => {} }); };
const btns = (t) => { const out = []; const w = (n) => { if (!n || typeof n !== "object") return; if (Array.isArray(n)) return n.forEach(w); if (n.type?.name === "Button") out.push(n); w(n.props?.children); }; w(t); return out; };
const btn = (...labels) => btns(render()).find((b) => labels.includes(b.props.children));
const h1 = renderToStaticMarkup(render());
equal(h1.includes("<details"), false);
for (const s of ["账单结算 v2", "关键路径", "预计延误 5 个工作日", "缺少项目负责人（周总）审批", "approval-over-capacity-p-crit", "approval-chain-p-crit", "项目负责人：待审批", "管辖经理：未达成", "项目负责人：已同意", "管辖经理（李工）：待审批", "本人确认（李工）：待本人确认", "管辖经理（王工）：待审批", "65% → 85%（赶工额度）", "95% → 100%（赶工额度）", "95% → 105%（超过 100%，不可保存）", "其他部门员工 · 2027-01-11 起一周：超出个人可用上限，不可保存", "65% → 85%（超出本单可用上限）", "approval-over-capacity-p-eff", "approval-over-capacity-p-load", "推荐安全替代方案", "王工", "变更操作明细", "接口联调"]) equal(h1.includes(s), true, "missing: " + s);
for (const [txt, n] of [["存在超过 100% 超负荷阻断", 1], ["存在超出常规配额上限", 1], ["该申请触发了周负荷超限阻断", 1]]) equal(h1.split(txt).length - 1, n, txt);
for (const s of ["SecretCrossName", "SecretOwnerName", "SecretCrossEmp", "SecretAltEmp", "SecretLoadName", "auto-execute", "自动执行"]) equal(h1.includes(s), false, "leaked: " + s);
equal(btns(render()).filter((b) => b.props.children === "撤回").length, 1);
const all = (t, name) => { const out = []; const w = (n) => { if (!n || typeof n !== "object") return; if (Array.isArray(n)) return n.forEach(w); if (n.type?.name === name) out.push(n); w(n.props?.children); }; w(t); return out; };
equal(btn("同意").props.disabled, true);
all(render(), "ConfirmApproveCheck").forEach((c) => c.props.onChange(true));
equal(btn("同意").props.disabled, true);
equal(renderToStaticMarkup(render()).includes("受波及项目缺少项目负责人确认，不能批准"), true);
patches[0].displaced_projects[0].goal_id = patches[0].goal_id;
all(render(), "ConfirmApproveCheck").forEach((c) => c.props.onChange(true));
equal(btn("同意").props.disabled, false);
patches[0].displaced_projects[0].goal_id = "g2";
equal(btn("同意").props.disabled, true);
patches[0].displaced_projects[0].goal_owner_approval_missing = false;
// NERE-2820: the impact changed since the tick, so the confirmation is void until it is given again.
equal(btn("同意").props.disabled, true); equal(all(render(), "ConfirmApproveCheck")[0].props.checked, false);
all(render(), "ConfirmApproveCheck").forEach((c) => c.props.onChange(true));
equal(btn("同意").props.disabled, false);
// NERE-2790 gate 1: in-group pending owners are not locked, outside ones are
const orig = { ...patches[0] }, tag = (t, ty) => { const out = []; const w = (n) => { if (!n || typeof n !== "object") return; if (Array.isArray(n)) return n.forEach(w); if (n.type === ty) out.push(n); w(n.props?.children); }; w(t); return out; };
const ownerRows = (...ids) => ids.map((goal_id) => ({ goal_id, project_name: goal_id, goal_owner_approval_missing: true }));
Object.assign(patches[0], { fail_reason: null, patch_group_id: "group-ab", group_members: [{ patch_id: "p-crit", goal_id: "g1" }, { patch_id: "p-other", goal_id: "g2" }], load_impact: [{ before_percent: 45, after_percent: 60 }], displaced_projects: ownerRows("g1", "g2") });
all(render(), "ConfirmApproveCheck").forEach((c) => c.props.onChange(true));
equal(btn("同意").props.disabled, false);
patches[0].group_members.pop(); equal(btn("同意").props.disabled, true);
patches[0].group_members.push({ patch_id: "p-other", goal_id: "g2" }); patches[0].load_impact = [{ before_percent: 45, after_percent: 101 }];
equal(btn("同意").props.disabled, true);
// Rejection needs a real reason and tells the group-aware visibility.
btn("拒绝").props.onClick();
equal(renderToStaticMarkup(render()).includes("需要所有人都同意才会生效，拒绝理由仅本人可见"), true);
equal(btn("确认拒绝").props.disabled, true);
tag(render(), "textarea")[0].props.onChange({ target: { value: "  \\n\\t " } });
equal(btn("确认拒绝").props.disabled, true);
tag(render(), "form")[0].props.onSubmit({ preventDefault: () => {} });
equal(decideCalls.length, 0);
patches[0].patch_group_id = null;
equal(renderToStaticMarkup(render()).includes("对计划及提议相关方可见"), true);
btn("取消").props.onClick();
Object.assign(patches[0], orig); for (const k of ["patch_group_id", "group_members", "load_impact"]) if (!(k in orig)) delete patches[0][k];
const approve = btn("同意");
approve.props.onClick(); approve.props.onClick();
equal(decideCalls.length, 1); equal(Boolean(decideCalls[0].headers["Idempotency-Key"]), true);
const h2 = renderToStaticMarkup(render());
equal(h2.includes("approval-submitting-p-crit") && h2.includes("15–20 秒"), true);
equal(btns(render()).filter((b) => ["提交同意中...", "拒绝", "撤回"].includes(b.props.children)).every((b) => b.props.disabled === true), true);
const finish = resolveDecide; states.length = refs.length = 0;
const reopened = btn("同意", "提交同意中...");
reopened.props.onClick();
equal(decideCalls.length, 1); equal(reopened.props.disabled, true);
finish(); await wait();
all(render(), "ConfirmApproveCheck").forEach((c) => c.props.onChange(true));
equal(btn("同意").props.disabled, false);
rejectNext = true; btn("同意").props.onClick(); await wait();
btn("同意").props.onClick();
equal(decideCalls[1].headers["Idempotency-Key"], decideCalls[2].headers["Idempotency-Key"]);
resolveDecide(); await wait();
btn("撤回").props.onClick();
equal(withdrawCalls.length, 1); equal(withdrawCalls[0].path.patch_id, "p-mine");
const probe = { ...base, id: "p-probe", status: "failed", fail_reason: "insufficient_data,over_capacity" }, wk = { employee_name: "员工甲", week_start: "2026-12-21" };
const verify = (fields, text) => { patches.splice(0, patches.length, { ...probe, ...fields }); const html = renderToStaticMarkup(render()); equal(html.includes("approval-over-capacity-p-probe"), true); equal(html.includes(text), true, text); equal(html.includes("超过 100%"), false); equal(html.includes("超出 70%"), false); };
verify({ load_impact: [] }, "该申请触发了周负荷超限阻断");
verify({ load_impact: [{ ...wk, before_percent: 50, after_percent: 65, regular_cap: 70, elastic_cap: 100, load_state: "regular" }] }, "该申请触发了周负荷超限阻断");
verify({ status: "pending", fail_reason: null, allow_elastic: true, load_impact: [{ ...wk, before_percent: 65, after_percent: 85, regular_cap: 70, elastic_cap: 80, load_state: "over_limit", exceeds_effective_cap: true, exceeds_hard_cap: true }] }, "存在超出个人可用上限的超负荷阻断");
verify({ status: "pending", fail_reason: null, allow_elastic: false, load_impact: [{ ...wk, before_percent: 55, after_percent: 65, regular_cap: 60, elastic_cap: 100, load_state: "elastic", exceeds_effective_cap: true }] }, "存在超出常规配额上限");
// NERE-2820 CB-1: same hard locks as the drawer and the card, a tick bound to the shown impact, the delegate and the honest revoke note.
const gate = (fields) => { patches.splice(0, patches.length, { ...base, id: "p-gate", status: "pending", allow_elastic: true, my_pending_roles: ["manager_of_person"], ...fields }); states.length = refs.length = 0; };
const tickAll = () => all(render(), "ConfirmApproveCheck").forEach((c) => c.props.onChange(true));
const w85 = { ...wk, before_percent: 55, after_percent: 85, exceeds_effective_cap: true };
gate({ allow_elastic: false, load_impact: [w85] }); tickAll(); equal(btn("同意").props.disabled, true);
equal(renderToStaticMarkup(render()).includes("批准后负荷将超过企业设定的负荷上限"), true);
gate({ allow_elastic: true, load_impact: [w85] }); tickAll(); equal(btn("同意").props.disabled, false);
gate({ load_impact: [{ week_start: "2026-12-21", is_redacted: true, after_percent: null, load_state: "over_limit" }] }); tickAll(); equal(btn("同意").props.disabled, true);
gate({ impact_available: false, load_impact: [] }); tickAll(); equal(btn("同意").props.disabled, true);
equal(renderToStaticMarkup(render()).includes("无法读取签署链与负荷影响"), true);
gate({ impact_available: true, load_impact: [] }); tickAll(); equal(btn("同意").props.disabled, false);
gate({ load_impact: [{ ...wk, before_percent: 40, after_percent: 60 }] }); tickAll(); equal(btn("同意").props.disabled, false);
patches[0].load_impact = [{ ...wk, before_percent: 40, after_percent: 65 }];
equal(btn("同意").props.disabled, true); equal(all(render(), "ConfirmApproveCheck")[0].props.checked, false);
// Reverting the numbers never brings the old tick back (gate 1 round 1).
const atLoad = (after_percent) => [{ ...wk, before_percent: 40, after_percent }];
gate({ load_impact: atLoad(60) }); tickAll(); equal(btn("同意").props.disabled, false);
patches[0].load_impact = atLoad(65); equal(btn("同意").props.disabled, true);
patches[0].load_impact = atLoad(60);
equal(all(render(), "ConfirmApproveCheck")[0].props.checked, false); equal(btn("同意").props.disabled, true);
tickAll(); equal(btn("同意").props.disabled, false);
const delegated = renderToStaticMarkup((gate({ acting_for_name: "王总" }), render()));
for (const s of ["acting-for-badge", "汇报线自动代理 · 代表 王总", "全员签核生效后不可一键撤回", "审计日志"]) equal(delegated.includes(s), true, s);
equal(delegated.includes("actingFor"), false);
for (const s of ["24 小时内可在", "一键撤回并恢复"]) equal(delegated.includes(s), false, s);
equal(renderToStaticMarkup((gate({}), render())).includes("acting-for-badge"), false);
process.exit(0);`
    const run = spawnSync("bun", ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(run.status, 0, `${run.stdout}\n${run.stderr}`)
  })
})
