import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { afterEach, describe, test } from "node:test"
import i18n, { setLocale } from "@/i18n"
import {
  isValidCapacityCap,
  isValidOwnerReviewDays,
  requiresCollabRiskConfirmation,
  validateGovernanceDraft,
} from "./ManualGovernanceForm"
import { validateQuickOnboardInput } from "./ManualOrgRosterForm"

afterEach(() => setLocale("zh-CN", { invalidate: false }))

describe("Onboarding manual fallback forms", () => {
  test("validates E16 required email, capacity 50-100 bounds, collab risk gate, and Feishu ack", () => {
    const baseRoster = {
      employeeCode: "E01",
      displayName: "张三",
      department: "研发中心/平台工程部",
      email: "zhangsan@example.com",
    }
    equal(
      validateQuickOnboardInput({ ...baseRoster, email: "" }),
      "errRequired",
    )
    equal(
      validateQuickOnboardInput({ ...baseRoster, email: "bad-email" }),
      "errEmailInvalid",
    )
    equal(validateQuickOnboardInput(baseRoster), null)

    for (const bad of ["49", "101", "70.5", "", "abc"])
      equal(isValidCapacityCap(bad), false)
    for (const good of ["50", "70", "100"])
      equal(isValidCapacityCap(good), true)
    equal(isValidOwnerReviewDays("0"), false)
    equal(isValidOwnerReviewDays("91"), false)
    equal(isValidOwnerReviewDays("14"), true)
    equal(
      requiresCollabRiskConfirmation("department_scoped", "manager_routed"),
      false,
    )
    equal(requiresCollabRiskConfirmation("open", "manager_routed"), true)
    equal(
      requiresCollabRiskConfirmation("department_scoped", "direct_consent"),
      true,
    )

    const base = {
      requireManager: true,
      ownerReviewDays: "14",
      timezone: "Asia/Shanghai",
      capacityEnabled: true,
      capacityCap: "70",
      visibilityMode: "department_scoped" as const,
      approvalMode: "manager_routed" as const,
      collabRiskAck: false,
      feishuEnabled: false,
      feishuAppId: "",
      feishuAppSecret: "",
      feishuRiskAck: false,
    }
    equal(validateGovernanceDraft(base, false), null)
    equal(
      validateGovernanceDraft({ ...base, capacityCap: "49" }, false),
      "errCapacityCap",
    )
    equal(
      validateGovernanceDraft({ ...base, capacityCap: "101" }, false),
      "errCapacityCap",
    )
    equal(
      validateGovernanceDraft({ ...base, visibilityMode: "open" }, false),
      "errCollabRiskAck",
    )
    equal(
      validateGovernanceDraft(
        { ...base, visibilityMode: "open", collabRiskAck: true },
        false,
      ),
      null,
    )
    equal(
      validateGovernanceDraft({ ...base, feishuEnabled: true }, false),
      "errFeishuAck",
    )
    equal(
      validateGovernanceDraft(
        { ...base, feishuEnabled: true, feishuRiskAck: true },
        false,
      ),
      "errFeishuCreds",
    )
    equal(
      validateGovernanceDraft(
        { ...base, feishuEnabled: true, feishuRiskAck: true },
        true,
      ),
      null,
    )
    equal(
      validateGovernanceDraft(
        {
          ...base,
          feishuEnabled: true,
          feishuRiskAck: true,
          feishuAppId: "new-app-id",
          feishuAppSecret: "",
        },
        true,
      ),
      "errFeishuCreds",
    )
    equal(
      validateGovernanceDraft(
        {
          ...base,
          feishuEnabled: true,
          feishuRiskAck: true,
          feishuAppId: "new-app-id",
          feishuAppSecret: "new-secret",
        },
        true,
      ),
      null,
    )
  })

  test("bilingual setup.onboarding keys exist in zh-CN and en", async () => {
    const keys = [
      "setup.onboarding.dictionary.saveButton",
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
let states = [], si = 0, calls = [], completed = 0, accountsState = { isPending: false, isSuccess: true, isError: false, error: null, data: 2, refetch: async () => {} }, failCollabOnce = false, mutErr = null;
mock.module("react", () => ({
  ...R,
  useState: (i) => { const x = si++; if (!(x in states)) states[x] = typeof i === "function" ? i() : i; return [states[x], (v) => { states[x] = typeof v === "function" ? v(states[x]) : v; }]; },
  useId: () => "t",
}));
const i18n = (await import("./src/i18n/index.ts")).default;
await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
const templates = Array.from({ length: 11 }, (_, idx) => ({
  id: "tpl-" + idx, name: "模板" + idx, industry: "行业" + idx, description: "描述" + idx,
  capability_count: 10 + idx, categories: ["研发", "协作"], recommended: idx === 0,
}));
mock.module("@tanstack/react-query", () => ({
  ...RQ,
  useQueryClient: () => ({ invalidateQueries: async () => {} }),
  useMutation: (o) => ({
    isPending: false,
    error: mutErr,
    reset: () => { mutErr = null; },
    mutate: (a) => {
      mutErr = null;
      Promise.resolve().then(() => o.mutationFn(a)).then(
        (d) => o.onSuccess?.(d),
        (e) => { mutErr = e; o.onError?.(e); },
      ).finally(() => o.onSettled?.());
    },
  }),
  useQuery: (o) => {
    const k = o.queryKey[0];
    if (k === "capability-templates") return { isPending: false, isSuccess: true, isError: false, error: null, data: templates };
    if (k === "accounts") return accountsState;
    if (k === "onboarding-governance") return {
      isPending: false, isSuccess: true, isError: false, error: null,
      data: {
        policy: { current: { require_manager: true, owner_review_days: 14, category_overrides: {}, no_approval_category_overrides: {} } },
        timezone: { timezone: "Asia/Shanghai" },
        capacity: { enabled: true, default_allocation_cap_percent: 70 },
        collab: { visibility_mode: "department_scoped", approval_mode: "manager_routed" },
        imSettings: [{ platform: "feishu", enabled: false, has_credentials: false, email_auto_bind: true }],
      },
    };
    return { isPending: false, isSuccess: false, isError: false, error: null, data: undefined };
  },
}));
mock.module("@/client", () => ({
  CapabilityTemplatesService: { templatesReadTemplates: async () => ({ data: templates }), templatesActivateCapabilitySchema: async (p) => { calls.push(["activate", p.body.template_id]); return { data: {} }; } },
  OrgsService: { updateEmployeeFields: async (p) => { calls.push(["fields", p.body.fields]); return { data: {} }; } },
  RosterService: {
    previewSingleChange: async (p) => { calls.push(["onboard", p.body]); return { data: { id: "imp-1", base_revision: 1, can_apply: true } }; },
    applyImport: async (p) => { calls.push(["apply", p.path.id, p.body.confirm_mass_deactivation]); return { data: { summary: { added: 1 } } }; },
    uploadImport: async (p) => {
      calls.push(["upload", p.body.file.name]);
      if (p.body.file.name === "rejected.csv") throw new Error("too large");
      return { data: { id: "imp-2", base_revision: 2, can_apply: true, summary: { added: 1 }, changes: [], departments: [], created_departments: [], unused_departments: [], warnings: [], blockers: [], active_count: 1, requires_mass_deactivation_confirm: true, column_mapping: {}, issues: [] } };
    },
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
const { ManualDictionaryForm } = await import("./src/components/Onboarding/ManualDictionaryForm.tsx");
const { ManualOrgRosterForm } = await import("./src/components/Onboarding/ManualOrgRosterForm.tsx");
const { ManualGovernanceForm } = await import("./src/components/Onboarding/ManualGovernanceForm.tsx");
const { Checkbox } = await import("./src/components/ui/checkbox.tsx");

states = []; si = 0;
let d = ManualDictionaryForm({ orgId: "o1", onCompleted: () => { completed++; } });
equal(renderToStaticMarkup(d).includes("模板10"), true);
find(d, (e) => e.type === "select").props.onChange({ target: { value: "tpl-2" } });
si = 0; d = ManualDictionaryForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(d, (e) => e.type === Checkbox && e.props?.id === "t-f-job_family").props.onCheckedChange(true);
si = 0; d = ManualDictionaryForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(d, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
await new Promise((r) => setTimeout(r, 10));
deepEqual(calls, [["activate", "tpl-2"], ["fields", ["job_family"]]]);
equal(completed, 1);
si = 0;
equal(renderToStaticMarkup(ManualDictionaryForm({ orgId: "o1", showEmployeeFields: false })).includes("t-f-job_family"), false);

states = []; calls = []; si = 0;
let r = ManualOrgRosterForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(r, (e) => e.props?.id === "t-employeeCode").props.onChange({ target: { value: "E009" } });
find(r, (e) => e.props?.id === "t-displayName").props.onChange({ target: { value: "王五" } });
find(r, (e) => e.props?.id === "t-department").props.onChange({ target: { value: "研发中心/平台组" } });
si = 0; r = ManualOrgRosterForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(r, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
equal(calls.length, 0);
si = 0; r = ManualOrgRosterForm({ orgId: "o1", onCompleted: () => { completed++; } });
equal(Boolean(find(r, (e) => e.props?.role === "alert")), true);
find(r, (e) => e.props?.id === "t-email").props.onChange({ target: { value: "wangwu@example.com" } });
si = 0; r = ManualOrgRosterForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(r, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
await new Promise((x) => setTimeout(x, 10));
deepEqual(calls.map((c) => c[0]), ["onboard", "apply"]);
equal(completed, 1);
globalThis.document = { createElement: () => ({ click: () => {} }) };
globalThis.URL.createObjectURL = () => "blob:test";
globalThis.URL.revokeObjectURL = () => {};
si = 0; r = ManualOrgRosterForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(r, (e) => e.props?.type === "file").props.onChange({ target: { files: [{ name: "r.csv" }], value: "r.csv" } });
await new Promise((x) => setTimeout(x, 10));
si = 0; r = ManualOrgRosterForm({ orgId: "o1", onCompleted: () => { completed++; } });
const applyBtnBefore = find(r, (e) => e.props?.type === "button" && e.props?.children === i18n.t("setup.onboarding.roster.applyButton"));
equal(applyBtnBefore.props.disabled, true);
find(r, (e) => e.type === Checkbox && e.props?.id === "t-mass-deactivate").props.onCheckedChange(true);
si = 0; r = ManualOrgRosterForm({ orgId: "o1", onCompleted: () => { completed++; } });
const applyBtnAfter = find(r, (e) => e.props?.type === "button" && e.props?.children === i18n.t("setup.onboarding.roster.applyButton"));
equal(applyBtnAfter.props.disabled, false);
find(r, (e) => e.props?.type === "file").props.onChange({ target: { files: [{ name: "rejected.csv" }], value: "rejected.csv" } });
await new Promise((x) => setTimeout(x, 10));
si = 0; r = ManualOrgRosterForm({ orgId: "o1", onCompleted: () => { completed++; } });
equal(find(r, (e) => e.props?.type === "button" && e.props?.children === i18n.t("setup.onboarding.roster.applyButton")), null);
find(r, (e) => e.props?.type === "file").props.onChange({ target: { files: [{ name: "r.csv" }], value: "r.csv" } });
await new Promise((x) => setTimeout(x, 10));
si = 0; r = ManualOrgRosterForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(r, (e) => e.type === Checkbox && e.props?.id === "t-mass-deactivate").props.onCheckedChange(true);
si = 0; r = ManualOrgRosterForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(r, (e) => e.props?.type === "button" && e.props?.children === i18n.t("setup.onboarding.roster.applyButton")).props.onClick();
await new Promise((x) => setTimeout(x, 10));
equal(completed, 1);
find(r, (e) => e.props?.type === "button" && e.props?.children === i18n.t("setup.onboarding.roster.issueButton")).props.onClick();
await new Promise((x) => setTimeout(x, 10));
equal(completed, 2);
deepEqual(calls.map((c) => c[0]), ["onboard", "apply", "upload", "upload", "upload", "apply", "issue"]);
equal(calls[1][2], false);
equal(calls[5][2], true);
accountsState = { isPending: false, isSuccess: false, isError: true, error: new Error("net"), data: undefined, refetch: async () => {} };
si = 0;
const errHtml = renderToStaticMarkup(ManualOrgRosterForm({ orgId: "o1" }));
equal(errHtml.includes(i18n.t("setup.onboarding.roster.allIssued")), false);
equal(errHtml.includes(i18n.t("common.actions.retry")), true);

states = []; calls = []; si = 0; mutErr = null; failCollabOnce = true;
let g = ManualGovernanceForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(g, (e) => e.props?.id === "t-cap").props.onChange({ target: { value: "49" } });
si = 0; g = ManualGovernanceForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(g, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
equal(calls.length, 0);
find(g, (e) => e.props?.id === "t-cap").props.onChange({ target: { value: "80" } });
find(g, (e) => e.props?.id === "t-vis").props.onChange({ target: { value: "open" } });
si = 0; g = ManualGovernanceForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(g, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
equal(calls.length, 0);
find(g, (e) => e.props?.id === "t-cack").props.onChange(true);
si = 0; g = ManualGovernanceForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(g, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
await new Promise((x) => setTimeout(x, 10));
deepEqual(calls.map((c) => c[0]), ["policy", "tz", "cap"]);
si = 0;
const partialHtml = renderToStaticMarkup(ManualGovernanceForm({ orgId: "o1", onCompleted: () => { completed++; } }));
equal(partialHtml.includes(i18n.t("setup.onboarding.governance.stepLabels.policy")), true);
si = 0; g = ManualGovernanceForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(g, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
await new Promise((x) => setTimeout(x, 10));
deepEqual(calls.map((c) => c[0]), ["policy", "tz", "cap", "collab"]);
equal(completed, 3);
process.exit(0);
`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
