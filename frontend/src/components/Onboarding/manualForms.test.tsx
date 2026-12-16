import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { afterEach, describe, test } from "node:test"
import i18n, { setLocale } from "@/i18n"
import {
  type GovernanceDraft,
  governanceWrites,
  isValidCapacityCap,
  isValidOwnerReviewDays,
  requiresCollabRiskConfirmation,
  validateGovernanceDraft,
} from "./ManualGovernanceForm"
import {
  type ManualOrgRosterForm,
  validateQuickOnboardInput,
} from "./ManualOrgRosterForm"

afterEach(() => setLocale("zh-CN", { invalidate: false }))

describe("Onboarding manual fallback forms", () => {
  test("validates E16 required email, capacity 50-100 bounds, collab risk gate, and Feishu ack", () => {
    const hasNoOnCompleted: "onCompleted" extends keyof Parameters<
      typeof ManualOrgRosterForm
    >[0]
      ? false
      : true = true
    equal(hasNoOnCompleted, true)
    const r0 = {
      employeeCode: "E01",
      displayName: "张三",
      department: "研发中心/平台工程部",
      email: "zhangsan@example.com",
    }
    for (const [e, exp] of [
      ["", "errRequired"],
      ["bad-email", "errEmailInvalid"],
      [r0.email, null],
    ] as const)
      equal(validateQuickOnboardInput({ ...r0, email: e }), exp)
    for (const bad of ["49", "101", "70.5", "", "abc"])
      equal(isValidCapacityCap(bad), false)
    for (const good of ["50", "70", "100"])
      equal(isValidCapacityCap(good), true)
    for (const [d, exp] of [
      ["0", false],
      ["91", false],
      ["14", true],
    ] as const)
      equal(isValidOwnerReviewDays(d), exp)
    const server = {
      requireManager: true,
      ownerReviewDays: 14,
      capacityEnabled: true,
      capacityCap: 70,
      visibilityMode: "department_scoped",
      approvalMode: "manager_routed",
    } as const
    const same = {
      requireManager: true,
      ownerReviewDays: "14",
      timezone: "Asia/Shanghai",
      capacityEnabled: true,
      capacityCap: "70",
      visibilityMode: "department_scoped",
      approvalMode: "manager_routed",
      collabRiskAck: false,
      feishuEnabled: false,
      feishuAppId: "",
      feishuAppSecret: "",
      feishuRiskAck: false,
    } as const
    const none = { policy: false, capacity: false, collab: false }
    for (const [patch, version, expected] of [
      [{}, 1, none],
      [{ timezone: "Asia/Tokyo" }, 1, none],
      [{}, 0, { ...none, policy: true }], // NERE-2760 CB5: first save initialises the policy
      [{ capacityCap: "80" }, 1, { ...none, capacity: true }],
      [{ requireManager: false }, 1, { ...none, policy: true }],
      [{ ownerReviewDays: "7" }, 1, { ...none, policy: true }],
      [{ capacityEnabled: false }, 1, { ...none, capacity: true }],
      [{ visibilityMode: "open" }, 1, { ...none, collab: true }],
      [{ approvalMode: "direct_consent" }, 1, { ...none, collab: true }],
    ] as const)
      deepEqual(
        governanceWrites({ ...same, ...patch }, server, version),
        expected,
      )
    for (const [v, a, exp] of [
      ["department_scoped", "manager_routed", false],
      ["open", "manager_routed", true],
      ["department_scoped", "direct_consent", true],
    ] as const)
      equal(requiresCollabRiskConfirmation(v, a), exp)

    const base: GovernanceDraft = {
      requireManager: true,
      ownerReviewDays: "14",
      timezone: "Asia/Shanghai",
      capacityEnabled: true,
      capacityCap: "70",
      visibilityMode: "department_scoped",
      approvalMode: "manager_routed",
      collabRiskAck: false,
      feishuEnabled: false,
      feishuAppId: "",
      feishuAppSecret: "",
      feishuRiskAck: false,
    }
    const fs = { feishuEnabled: true, feishuRiskAck: true }
    const cases: Array<[Partial<typeof base>, string | null, boolean?]> = [
      [{}, null],
      [{ capacityCap: "49" }, "errCapacityCap"],
      [{ capacityCap: "101" }, "errCapacityCap"],
      [{ visibilityMode: "open" }, "errCollabRiskAck"],
      [{ visibilityMode: "open", collabRiskAck: true }, null],
      [{ feishuEnabled: true }, "errFeishuAck"],
      [fs, "errFeishuCreds"],
      [fs, null, true],
      [{ ...fs, feishuAppId: "a1" }, "errFeishuCreds", true],
      [{ ...fs, feishuAppId: "a1", feishuAppSecret: "s1" }, null, true],
    ]
    for (const [patch, expected, hasCreds = false] of cases)
      equal(validateGovernanceDraft({ ...base, ...patch }, hasCreds), expected)
  })

  test("bilingual setup.onboarding keys exist in zh-CN and en", async () => {
    const keys = [
      "setup.onboarding.dictionary.saveButton",
      "setup.onboarding.dictionary.keepCurrentOption",
      "setup.onboarding.dictionary.overwriteAck",
      "setup.onboarding.dictionary.saveFieldsOnlyButton",
      "setup.onboarding.model.connectFailed",
      "setup.onboarding.roster.errEmailInvalid",
      "setup.onboarding.roster.massDeactivateAck",
      "setup.onboarding.roster.loadingAccounts",
      "setup.onboarding.roster.issueButton",
      "setup.onboarding.governance.collabRiskWarning",
      "setup.onboarding.governance.feishuRiskAck",
      "setup.onboarding.governance.errCapacityCap",
      "setup.onboarding.governance.partialSaved",
      "setup.onboarding.governance.stepLabels.policy",
    ]
    for (const loc of ["zh-CN", "en"] as const) {
      await setLocale(loc, { invalidate: false })
      for (const k of keys) {
        const val = i18n.t(k)
        equal(Boolean(val) && val !== k, true, `${loc} missing ${k}`)
      }
    }
  })

  test("renders and submits all three manual fallback forms with boundary checks", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test";
import { deepEqual, equal } from "node:assert/strict";
import { renderToStaticMarkup } from "react-dom/server";
const [R, RQ] = await Promise.all([import("react"), import("@tanstack/react-query")]);
const qOk = (data) => ({ isPending: false, isSuccess: true, isError: false, error: null, data });
const govData = { policy: { current: { require_manager: true, owner_review_days: 14, category_overrides: {}, no_approval_category_overrides: {} } }, timezone: { timezone: "Asia/Shanghai" }, capacity: { enabled: true, default_allocation_cap_percent: 70 }, collab: { visibility_mode: "department_scoped", approval_mode: "manager_routed" }, imSettings: [{ platform: "feishu", enabled: false, has_credentials: false, email_auto_bind: true }] };
let impactState = { ...qOk({ active_employees_count: 500, department_count: 18, department_depth: 4, active_projects_count: 40 }), isFetching: false, refetch: () => {} };
let states = [], si = 0, calls = [], completed = 0, changed = 0, accountsState = qOk(2), capabilitiesState = { isPending: false, isSuccess: false, isError: false, error: null, data: undefined }, failCollabOnce = false, mutErr = null;
mock.module("react", () => ({ ...R, useCallback: (f) => f, useId: () => "t", useState: (i) => { const x = si++; if (!(x in states)) states[x] = typeof i === "function" ? i() : i; return [states[x], (v) => { states[x] = typeof v === "function" ? v(states[x]) : v; }]; } }));
const i18n = (await import("./src/i18n/index.ts")).default;
await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
const templates = Array.from({ length: 11 }, (_, idx) => ({ id: "tpl-" + idx, name: "模板" + idx, industry: "行业" + idx, description: "描述" + idx, capability_count: 10 + idx, categories: ["研发", "协作"], recommended: idx === 0 }));
mock.module("@tanstack/react-query", () => ({
  ...RQ,
  useQueryClient: () => ({ invalidateQueries: async () => {} }),
  useMutation: (o) => ({ isPending: false, error: mutErr, reset: () => { mutErr = null; }, mutate: (a) => { mutErr = null; Promise.resolve().then(() => o.mutationFn(a)).then((d) => o.onSuccess?.(d), (e) => { mutErr = e; o.onError?.(e); }).finally(() => o.onSettled?.()); } }),
  useQuery: (o) => o.queryKey[1] === "policy-impact" ? impactState : o.queryKey[0] === "capability-templates" ? qOk(templates) : o.queryKey[0] === "capabilities" ? capabilitiesState : o.queryKey[0] === "accounts" ? accountsState : o.queryKey[0] === "onboarding-governance" ? qOk(govData) : { isPending: false, isSuccess: false, isError: false, error: null, data: undefined },
}));
mock.module("@/client", () => ({
  AdminService: {},
  CapabilitiesService: { readCapabilities: async () => ({ data: capabilitiesState.data }) },
  CapabilityTemplatesService: { templatesReadTemplates: async () => ({ data: templates }), templatesActivateCapabilitySchema: async (p) => { calls.push(["activate", p.body.template_id]); return { data: {} }; } },
  OrgsService: { updateEmployeeFields: async (p) => { calls.push(["fields", p.body.fields]); return { data: {} }; } },
  RosterService: {
    previewSingleChange: async (p) => { calls.push(["onboard", p.body]); return { data: { id: "imp-1", base_revision: 1, can_apply: true } }; },
    applyImport: async (p) => { calls.push(["apply", p.path.id, p.body.confirm_mass_deactivation]); return { data: { summary: { added: 1 } } }; },
    uploadImport: async (p) => { calls.push(["upload", p.body.file.name]); if (p.body.file.name === "rejected.csv") throw new Error("too large"); return { data: { id: "imp-2", base_revision: 2, can_apply: true, summary: { added: 1 }, changes: [], departments: [], created_departments: [], unused_departments: [], warnings: [], blockers: [], active_count: 1, requires_mass_deactivation_confirm: true, column_mapping: {}, issues: [] } }; },
  },
  AccountsService: {
    readAccounts: async () => ({ data: { count: 2 } }),
    issueAccounts: async () => { calls.push(["issue"]); return { data: new Blob(["x"]), headers: { "x-issued-count": "2", "content-disposition": "attachment; filename*=UTF-8''accounts.xlsx" } }; },
  },
  ApprovalPolicyService: { policyPutApprovalPolicy: async (p) => { calls.push(["policy", p.body.owner_review_days]); return { data: {} }; } },
  DraftingSettingsService: { settingsPutOrgTimezone: async (p) => { calls.push(["tz", p.body.timezone]); return { data: {} }; } },
  CapacityService: { putCapacitySettings: async (p) => { calls.push(["cap", p.body.default_allocation_cap_percent]); return { data: {} }; } },
  CollabService: { putCollabSettings: async (p) => { if (failCollabOnce) { failCollabOnce = false; throw new Error("collab fail"); } calls.push(["collab", p.body]); return { data: {} }; } },
  ImSettingsService: { settingsPutImSetting: async (p) => { calls.push(["im", p.body]); return { data: {} }; } },
}));
const find = (n, p) => { if (!n || typeof n !== "object") return null; if (Array.isArray(n)) { for (const c of n) { const h = find(c, p); if (h) return h; } return null; } return p(n) ? n : find(n.props?.children, p); };
const tick = () => new Promise((r) => setTimeout(r, 10));
const setVal = (n, id, value) => find(n, (e) => e.props?.id === id).props.onChange({ target: { value } });
const submit = (n) => find(n, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
const btn = (n, key) => find(n, (e) => e.props?.type === "button" && e.props?.children === i18n.t("setup.onboarding.roster." + key));
const { ManualDictionaryForm } = await import("./src/components/Onboarding/ManualDictionaryForm.tsx");
const { ManualOrgRosterForm } = await import("./src/components/Onboarding/ManualOrgRosterForm.tsx");
const { ManualGovernanceForm } = await import("./src/components/Onboarding/ManualGovernanceForm.tsx");
const { Checkbox } = await import("./src/components/ui/checkbox.tsx");

const render = (fn) => { si = 0; return fn({ orgId: "o1", onCompleted: () => { completed++; } }); };
const sub = (fn) => { const el = render(fn); submit(el); return el; };
const renderR = () => { si = 0; return ManualOrgRosterForm({ orgId: "o1", onChanged: () => { changed++; } }); };
const subR = () => { const el = renderR(); submit(el); return el; };

let d = render(ManualDictionaryForm);
equal(renderToStaticMarkup(d).includes("模板10"), true);
find(d, (e) => e.type === "select").props.onChange({ target: { value: "tpl-2" } });
d = render(ManualDictionaryForm);
find(d, (e) => e.type === Checkbox && e.props?.id === "t-f-job_family").props.onCheckedChange(true);
d = sub(ManualDictionaryForm);
await tick();
deepEqual(calls, [["activate", "tpl-2"], ["fields", ["job_family"]]]);
equal(completed, 1);
si = 0;
equal(renderToStaticMarkup(ManualDictionaryForm({ orgId: "o1", showEmployeeFields: false })).includes("t-f-job_family"), false);

// CB6: existing active dictionary defaults to keep-current (only saves fields), requires explicit switch + ack to activate template.
states = []; calls = [];
capabilitiesState = qOk({ schema_version: { version: 2 }, data: [{ key: "k1" }, { key: "k2" }] });
let dExist = render(ManualDictionaryForm);
const dExistHtml = renderToStaticMarkup(dExist);
equal(dExistHtml.includes("第 2 版 · 2 项能力"), true);
equal(find(dExist, (e) => e.type === "select").props.value, "__keep__");
find(dExist, (e) => e.type === Checkbox && e.props?.id === "t-f-job_family").props.onCheckedChange(true);
dExist = sub(ManualDictionaryForm);
await tick();
deepEqual(calls, [["fields", ["job_family"]]]);
calls = [];
find(dExist, (e) => e.type === "select").props.onChange({ target: { value: "tpl-2" } });
dExist = render(ManualDictionaryForm);
equal(find(dExist, (e) => e.props?.type === "submit").props.disabled, true);
submit(dExist);
await tick();
deepEqual(calls, []);
find(dExist, (e) => e.type === Checkbox && e.props?.id === "t-overwrite-ack").props.onCheckedChange(true);
dExist = render(ManualDictionaryForm);
equal(find(dExist, (e) => e.props?.type === "submit").props.disabled, false);
submit(dExist);
await tick();
deepEqual(calls, [["activate", "tpl-2"], ["fields", ["job_family"]]]);
equal(completed, 3);
completed = 1;
capabilitiesState = { isPending: false, isSuccess: false, isError: false, error: null, data: undefined };

states = []; calls = [];
let r = renderR();
setVal(r, "t-employeeCode", "E009");
setVal(r, "t-displayName", "王五");
setVal(r, "t-department", "研发中心/平台组");
r = subR();
equal(calls.length, 0);
equal(Boolean(find(renderR(), (e) => e.props?.role === "alert")), true);
setVal(r, "t-email", "wangwu@example.com");
r = subR();
await tick();
deepEqual(calls.map((c) => c[0]), ["onboard", "apply"]);
equal(changed, 1);
equal(completed, 1);
globalThis.document = { createElement: () => ({ click: () => {} }) };
globalThis.URL.createObjectURL = () => "blob:test";
globalThis.URL.revokeObjectURL = () => {};
const upload = async (name) => {
  find(r, (e) => e.props?.type === "file").props.onChange({ target: { files: [{ name }], value: name } });
  await tick();
  r = renderR();
};
r = renderR();
await upload("r.csv");
equal(btn(r, "applyButton").props.disabled, true);
find(r, (e) => e.type === Checkbox && e.props?.id === "t-mass-deactivate").props.onCheckedChange(true);
r = renderR();
equal(btn(r, "applyButton").props.disabled, false);
await upload("rejected.csv");
equal(btn(r, "applyButton"), null);
await upload("r.csv");
find(r, (e) => e.type === Checkbox && e.props?.id === "t-mass-deactivate").props.onCheckedChange(true);
r = renderR();
btn(r, "applyButton").props.onClick();
await tick();
equal(changed, 2);
equal(completed, 1);
btn(r, "issueButton").props.onClick();
await tick();
equal(accountsState.data, 2);
equal(changed, 3);
equal(completed, 1);
deepEqual(calls.map((c) => c[0]), ["onboard", "apply", "upload", "upload", "upload", "apply", "issue"]);
equal(calls[1][2], false);
equal(calls[5][2], true);
accountsState = { isPending: false, isSuccess: false, isError: true, error: new Error("net"), data: undefined, refetch: async () => {} };
const errHtml = renderToStaticMarkup(renderR());
equal(errHtml.includes(i18n.t("setup.onboarding.roster.allIssued")), false);
equal(errHtml.includes(i18n.t("common.actions.retry")), true);

states = []; calls = []; mutErr = null; failCollabOnce = true;
let g = render(ManualGovernanceForm);
setVal(g, "t-cap", "49");
g = sub(ManualGovernanceForm);
equal(calls.length, 0);
setVal(g, "t-cap", "80");
find(g, (e) => e.props?.id === "t-vis").props.onValueChange("open");
g = sub(ManualGovernanceForm);
equal(calls.length, 0);
find(g, (e) => e.props?.id === "t-cack").props.onChange(true);
// NERE-2742 CB5: changed enterprise rules stay blocked until the write gate is confirmed.
const { EnterprisePolicyWriteGate: Gate } = await import("./src/components/Admin/EnterprisePolicyWriteGate.tsx");
const saveDisabled = () => find(render(ManualGovernanceForm), (e) => e.props?.type === "submit").props.disabled;
const gateBox = () => find(Gate(find(render(ManualGovernanceForm), (e) => e.type === Gate).props), (e) => e.props?.["data-testid"] === "policy-write-gate-confirm");
g = sub(ManualGovernanceForm);
await tick();
equal(calls.length, 0);
equal(saveDisabled(), true);
equal(gateBox().props.checked, false);
gateBox().props.onChange({ target: { checked: true } });
equal(saveDisabled(), false);
setVal(render(ManualGovernanceForm), "t-cap", "81");
equal(saveDisabled(), true);
setVal(render(ManualGovernanceForm), "t-cap", "80");
equal(saveDisabled(), true);
gateBox().props.onChange({ target: { checked: true } });
equal(saveDisabled(), false);
g = sub(ManualGovernanceForm);
await tick();
deepEqual(calls.map((c) => c[0]), ["policy", "cap"]);
equal(renderToStaticMarkup(render(ManualGovernanceForm)).includes(i18n.t("setup.onboarding.governance.stepLabels.policy")), true);
g = sub(ManualGovernanceForm);
await tick();
deepEqual(calls.map((c) => c[0]), ["policy", "cap", "collab"]);
equal(completed, 2);
equal(changed, 3);
// NERE-2742 gate-1 round 1 #1: a refreshed server value re-opens the gate even when the local draft is unchanged.
states = []; calls = [];
setVal(render(ManualGovernanceForm), "t-cap", "80");
setVal(render(ManualGovernanceForm), "t-cap", "70");
govData.capacity.default_allocation_cap_percent = 75;
const staleDisabled = saveDisabled();
sub(ManualGovernanceForm);
await tick();
deepEqual([staleDisabled, calls.filter(([kind]) => kind === "cap")], [true, []]);
govData.capacity.default_allocation_cap_percent = 70;
// NERE-2742 gate-1 round 1 #2: a failed impact refresh voids the confirmation even if the retry returns the same numbers.
states = []; calls = [];
setVal(render(ManualGovernanceForm), "t-cap", "80");
gateBox().props.onChange({ target: { checked: true } });
equal(saveDisabled(), false);
const ready = impactState;
impactState = { ...ready, isError: true, isSuccess: false };
equal(saveDisabled(), true);
impactState = ready;
deepEqual([gateBox().props.checked, saveDisabled()], [false, true]);
// NERE-2742 gate-1 round 2 #1: a voided confirmation never revives when impact numbers or the server baseline return to the confirmed values.
states = []; calls = [];
setVal(render(ManualGovernanceForm), "t-cap", "80");
const status = () => [gateBox().props.checked, saveDisabled()];
const stable = impactState;
gateBox().props.onChange({ target: { checked: true } });
impactState = { ...stable, data: { ...stable.data, active_employees_count: 501 } };
const changedImpact = status();
impactState = stable;
const restoredImpact = status();
gateBox().props.onChange({ target: { checked: true } });
govData.capacity.default_allocation_cap_percent = 75;
const changedBase = status();
govData.capacity.default_allocation_cap_percent = 70;
deepEqual([changedImpact, restoredImpact, changedBase, status()], [[false, true], [false, true], [false, true], [false, true]]);
// NERE-2742 gate-1 round 2 #2: a confirmation belongs to one draft id and revision, also when the card instance is reused.
const { usePolicyGate } = await import("./src/components/Admin/EnterprisePolicyWriteGate.tsx");
const hook = (key) => { si = 0; return usePolicyGate("o1", { changes: true, key }); };
states = [];
hook("a:1").setConfirmed(true);
deepEqual([hook("a:1").confirmed, hook("b:1").confirmed, hook("a:1").confirmed], [true, false, false]);
// NERE-2760 CB5: the gate and the writes cover exactly the rules this save edits.
const submitBtn = () => find(render(ManualGovernanceForm), (e) => e.props?.type === "submit");
const gateOn = () => Boolean(find(render(ManualGovernanceForm), (e) => e.type === Gate).props.gate.changes);
const kinds = () => calls.map((c) => c[0]);
govData.policy.current.version = 1;
states = []; calls = [];
find(render(ManualGovernanceForm), (e) => e.props?.id === "t-tz").props.onValueChange("Asia/Tokyo");
deepEqual([gateOn(), submitBtn().props.disabled], [false, false]);
sub(ManualGovernanceForm);
await tick();
deepEqual(calls, [["tz", "Asia/Tokyo"]]);
states = []; calls = [];
setVal(render(ManualGovernanceForm), "t-cap", "80");
deepEqual([gateOn(), submitBtn().props.disabled], [true, true]);
sub(ManualGovernanceForm);
await tick();
equal(calls.length, 0);
gateBox().props.onChange({ target: { checked: true } });
sub(ManualGovernanceForm);
await tick();
deepEqual(calls, [["cap", 80]]);
govData.policy.current.version = 0;
states = []; calls = [];
deepEqual([gateOn(), submitBtn().props.disabled], [true, true]);
sub(ManualGovernanceForm);
await tick();
equal(calls.length, 0);
gateBox().props.onChange({ target: { checked: true } });
sub(ManualGovernanceForm);
await tick();
deepEqual(kinds(), ["policy"]);
// NERE-2760 gate-1 round 1 #3: the first save shows the approval rules it is about to initialise.
states = []; calls = [];
const initialMarkup = renderToStaticMarkup(Gate(find(render(ManualGovernanceForm), (e) => e.type === Gate).props));
equal(initialMarkup.includes(i18n.t("admin.approvalPolicy.requireManagerLabel")), true);
equal(initialMarkup.includes(i18n.t("admin.approvalPolicy.ownerReviewDaysLabel")), true);
equal(saveDisabled(), true);
govData.policy.current.version = 1;
// NERE-2760 gate-1 round 1 #2: an unedited time zone is never written back; Feishu is checked and written only when edited.
const feishuRow = govData.imSettings[0];
states = []; calls = [];
govData.timezone.timezone = "Europe/Paris";
setVal(render(ManualGovernanceForm), "t-cap", "80");
gateBox().props.onChange({ target: { checked: true } });
sub(ManualGovernanceForm);
await tick();
deepEqual(calls, [["cap", 80]]);
govData.timezone.timezone = "Asia/Shanghai";
feishuRow.enabled = true; feishuRow.has_credentials = true;
states = []; calls = [];
find(render(ManualGovernanceForm), (e) => e.props?.id === "t-tz").props.onValueChange("Asia/Tokyo");
equal(saveDisabled(), false);
sub(ManualGovernanceForm);
await tick();
deepEqual(calls, [["tz", "Asia/Tokyo"]]);
states = []; calls = [];
setVal(render(ManualGovernanceForm), "t-feishuAppId", "cli_new");
setVal(render(ManualGovernanceForm), "t-feishuAppSecret", "s");
sub(ManualGovernanceForm);
await tick();
equal(calls.length, 0);
feishuRow.enabled = false; feishuRow.has_credentials = false;
// NERE-2760 gate-1 round 2: credentials typed under a Feishu toggle that was switched off again are hidden and never submitted.
states = []; calls = [];
const toggleFeishu = (on) => find(render(ManualGovernanceForm), (e) => e.props?.id === "t-fs").props.onChange(on);
toggleFeishu(true);
setVal(render(ManualGovernanceForm), "t-feishuAppId", "placeholder");
toggleFeishu(false);
find(render(ManualGovernanceForm), (e) => e.props?.id === "t-tz").props.onValueChange("Asia/Tokyo");
sub(ManualGovernanceForm);
await tick();
deepEqual(kinds(), ["tz"]);
// Disabling an enabled Feishu sends no hidden credential fields.
feishuRow.enabled = true; feishuRow.has_credentials = true;
states = []; calls = [];
setVal(render(ManualGovernanceForm), "t-feishuAppId", "placeholder");
toggleFeishu(false);
sub(ManualGovernanceForm);
await tick();
deepEqual(calls, [["im", { enabled: false, email_auto_bind: true, credentials: {}, data_transfer_acknowledged: false }]]);
feishuRow.enabled = false; feishuRow.has_credentials = false;
// NERE-2760 gate-1 round 1 #1: a paused refresh voids the confirmation, so it is not revived once the refresh finishes with the same numbers.
states = []; calls = [];
setVal(render(ManualGovernanceForm), "t-cap", "80");
const ready500 = { ...impactState, fetchStatus: "idle", data: { ...impactState.data, active_employees_count: 500 } };
impactState = ready500;
gateBox().props.onChange({ target: { checked: true } });
equal(saveDisabled(), false);
impactState = { ...ready500, fetchStatus: "paused" };
equal(saveDisabled(), true);
impactState = { ...ready500, fetchStatus: "fetching", isFetching: true };
equal(saveDisabled(), true);
impactState = { ...ready500, data: { ...ready500.data } };
deepEqual([gateBox().props.checked, saveDisabled()], [false, true]);
impactState = ready500;
process.exit(0);
`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
