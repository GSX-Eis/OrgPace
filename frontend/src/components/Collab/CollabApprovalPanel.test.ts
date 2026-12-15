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
mock.module("@tanstack/react-query", () => ({ useQuery: () => ({ isPending: false, isError: false, isSuccess: true, data: patches, refetch: async () => {} }), useMutation: (o) => { const m = { isPending: false, error: null, reset: () => {}, mutate: (arg) => { m.isPending = true; Promise.resolve(o.mutationFn(arg)).then((r) => o.onSuccess?.(r, arg), (e) => o.onError?.(e, arg)).finally(() => { m.isPending = false; o.onSettled?.(); }); } }; return m; } }));
mock.module("@/client", () => ({ CapabilitiesService: { readCapabilities: async () => ({ data: { data: [] } }) }, CollabService: { listCollabPatches: async () => ({ data: patches }), getCollabPatchDetail: async () => ({ data: patches[0] }), decideCollabPatch: (req) => { decideCalls.push(req); if (rejectNext) { rejectNext = false; return Promise.reject(new Error("net")); } return new Promise((r) => { resolveDecide = () => r({ data: {} }); }); }, withdrawCollabPatch: async (req) => { withdrawCalls.push(req); return { data: {} }; } } }));
const patches = [
  { id: "p-crit", goal_id: "g1", goal_title: "新项目 A", kind: "propose", status: "pending", fail_reason: "over_capacity", allow_elastic: true, proposed_by_user_id: "u-me", proposed_by_name: "张经理", base_revision: 1, created_at: "2026-12-15", my_pending_roles: ["goal_owner"], ops: [{ op: "add_work", work: { title: "接口联调", window_start: "2026-12-15", window_end: "2026-12-20" } }], approvals: [{ id: "a1", approval_role: "goal_owner", decision: "pending", is_redacted: false, subject_employee_name: "李工" }, { id: "a2", approval_role: "manager_of_person", decision: "approved", is_redacted: false }, { id: "a3", approval_role: "self_consent", decision: "pending", is_redacted: false }], displaced_projects: [{ goal_id: "g2", project_name: "账单结算 v2", is_critical_path: true, delay_workdays: 5, goal_owner_name: "周总", goal_owner_approval_missing: true, affected_employee_names: ["李工"] }], safe_alternatives: [{ kind: "visible_employee", employee_name: "王工", department_name: "研发部", available_percent: 40, delay_workdays: 0, manager_approval_required: false }] },
  { id: "p-red", goal_id: "g3", goal_title: "跨部项目", kind: "propose", status: "pending", base_revision: 1, created_at: "2026-12-15", has_redacted_cross_department: true, my_pending_roles: [], approvals: [{ id: "a4", approval_role: "manager_of_person", decision: "not_reached", is_redacted: true, subject_employee_name: "SecretCrossName" }], displaced_projects: [{ goal_id: "g4", project_name: "外部项目", is_critical_path: false, delay_workdays: 2, goal_owner_name: "SecretOwnerName", goal_owner_approval_missing: true, affected_employee_names: ["SecretCrossEmp"] }], safe_alternatives: [{ kind: "redacted_department_borrow", employee_name: "SecretAltEmp", department_name: "平台部", available_borrow_count: 3, delay_workdays: 0, manager_approval_required: true }] },
];
const { CollabApprovalPanel, getOrCreateIdempotencyKey, sanitizeDisplacedProject, sanitizeSafeAlternative } = await import("./src/components/Collab/CollabApprovalPanel.tsx");
const ks = new Map(), k1 = getOrCreateIdempotencyKey(ks, "p1", "approved");
equal(k1.length > 0 && k1 === getOrCreateIdempotencyKey(ks, "p1", "approved") && k1 !== getOrCreateIdempotencyKey(ks, "p1", "rejected"), true);
const rdp = sanitizeDisplacedProject(patches[1].displaced_projects[0], true);
equal(rdp.goalOwnerName === null && rdp.showRedactedAffected, true); deepEqual(rdp.visibleNames, []);
equal(sanitizeSafeAlternative(patches[1].safe_alternatives[0], true).employeeName, null);
const render = () => { si = 0; ri = 0; return CollabApprovalPanel({ orgId: "o1", goalId: "g1", formatError: () => null, onRefresh: async () => {} }); };
const btns = (t) => { const out = []; const w = (n) => { if (!n || typeof n !== "object") return; if (Array.isArray(n)) return n.forEach(w); if (n.type?.name === "Button") out.push(n); w(n.props?.children); }; w(t); return out; };
const t1 = render(), h1 = renderToStaticMarkup(t1);
equal(h1.includes("<details"), false);
for (const s of ["账单结算 v2", "关键路径", "预计延误 5 个工作日", "缺少项目负责人（周总）审批", "超过 100% 超负荷阻断", "审批链状态", "推荐安全替代方案", "王工", "变更操作明细", "接口联调"]) equal(h1.includes(s), true, "missing: " + s);
for (const s of ["SecretCrossName", "SecretOwnerName", "SecretCrossEmp", "SecretAltEmp", "auto-execute", "自动执行"]) equal(h1.includes(s), false, "leaked: " + s);
const approve = btns(t1).find((b) => b.props.children === "同意");
approve.props.onClick(); approve.props.onClick();
equal(decideCalls.length, 1); equal(Boolean(decideCalls[0].headers["Idempotency-Key"]), true);
const t2 = render(), h2 = renderToStaticMarkup(t2);
equal(h2.includes("approval-submitting-p-crit") && h2.includes("15–20 秒"), true);
equal(btns(t2).filter((b) => ["提交同意中...", "拒绝", "撤回"].includes(b.props.children)).every((b) => b.props.disabled === true), true);
resolveDecide(); await new Promise((r) => setTimeout(r, 10));
rejectNext = true;
btns(render()).find((b) => b.props.children === "同意").props.onClick(); await new Promise((r) => setTimeout(r, 10));
btns(render()).find((b) => b.props.children === "同意").props.onClick();
equal(decideCalls[1].headers["Idempotency-Key"], decideCalls[2].headers["Idempotency-Key"]);
resolveDecide(); await new Promise((r) => setTimeout(r, 10));
btns(render()).find((b) => b.props.children === "撤回").props.onClick();
equal(withdrawCalls.length, 1); process.exit(0);`
    const run = spawnSync("bun", ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(run.status, 0, `${run.stdout}\n${run.stderr}`)
  })
})
