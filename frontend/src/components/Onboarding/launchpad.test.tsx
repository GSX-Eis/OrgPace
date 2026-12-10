import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { afterEach, describe, test } from "node:test"
import i18n, { setLocale } from "@/i18n"
import {
  advanceMilestoneAfterRefresh,
  resolveEffectiveTab,
  resolveExpandedMilestone,
  resolveWorkspaceDestination,
  selectCoreSkippableStepKeys,
  skipStepsProgressively,
  unwrapSetupRefetch,
} from "./OnboardingLaunchpad"

afterEach(() => setLocale("zh-CN", { invalidate: false }))

type St = "pending" | "completed" | "skipped"
const makeSetup = (
  m: St,
  rest: St = "pending",
  org: St = rest,
  gov: St = rest,
) => ({
  completed: false,
  next_step_key: null,
  model_status: m,
  can_enter_workspace: m !== "pending",
  all_milestones_completed: [m, rest, org, gov].every((v) => v === "completed"),
  steps: (
    [
      ["model", m],
      ["capabilities", rest],
      ["roster", org],
      ["accounts", org],
      ["approval_policy", gov],
    ] as const
  ).map(([key, status], idx) => ({
    key,
    title: key,
    description: "",
    order: (idx + 2) * 10,
    required: true,
    skippable: true,
    status,
    blockers: [],
  })),
  milestones: (
    [
      ["model", 1, "P0", m, ["model"]],
      ["capabilities", 2, "P1", rest, ["capabilities"]],
      ["organization", 3, "P1", org, ["roster", "accounts"]],
      ["governance", 4, "P1", gov, ["approval_policy"]],
    ] as const
  ).map(([key, order, tier, status, step_keys]) => ({
    key,
    order,
    tier,
    status,
    skippable: true,
    step_keys: [...step_keys],
    blockers: [],
  })),
})

describe("OnboardingLaunchpad authoritative flow & guards", () => {
  test("advances only after GET /setup confirms milestone completed (positive & negative)", async () => {
    const s2Before = makeSetup("completed", "pending")
    const s2After = makeSetup("completed", "completed", "pending")
    const m2Calls: string[] = []
    const r2 = await advanceMilestoneAfterRefresh({
      milestoneKey: "capabilities",
      setupBefore: s2Before,
      completeStep: async (k) => {
        m2Calls.push(k)
      },
      refetchSetup: async () => s2After,
    })
    deepEqual(m2Calls, ["capabilities"])
    equal(r2.advanced, true)
    equal(r2.nextExpanded, "organization")

    // Negative 1: M3 still pending (e.g. accounts unissued) -> must NOT advance to M4.
    const r3Pend = await advanceMilestoneAfterRefresh({
      milestoneKey: "organization",
      setupBefore: s2After,
      completeStep: async () => {},
      refetchSetup: async () => s2After,
    })
    equal(r3Pend.advanced, false)
    equal(r3Pend.nextExpanded, undefined)

    // Negative 2: GET /setup refresh fails -> must NOT advance to M4.
    const r3Err = await advanceMilestoneAfterRefresh({
      milestoneKey: "organization",
      setupBefore: s2After,
      completeStep: async () => {},
      refetchSetup: async () => {
        throw new Error("net")
      },
    })
    equal(r3Err.advanced, false)

    // Positive M3 (including resume from skipped) & M4 explicit completeStep("approval_policy").
    const resumed: string[] = []
    const s3Done = makeSetup("completed", "completed", "completed", "pending")
    const r3Done = await advanceMilestoneAfterRefresh({
      milestoneKey: "organization",
      setupBefore: makeSetup("completed", "completed", "skipped", "pending"),
      completeStep: async (k) => {
        resumed.push(k)
      },
      refetchSetup: async () => s3Done,
    })
    deepEqual(resumed, ["roster", "accounts"])
    equal(r3Done.advanced, true)
    equal(r3Done.nextExpanded, "governance")

    const govCalls: string[] = []
    const r4 = await advanceMilestoneAfterRefresh({
      milestoneKey: "governance",
      setupBefore: s3Done,
      completeStep: async (k) => {
        govCalls.push(k)
      },
      refetchSetup: async () =>
        makeSetup("completed", "completed", "completed", "completed"),
    })
    deepEqual(govCalls, ["approval_policy"])
    equal(r4.advanced, true)
    equal(r4.nextExpanded, null)
  })

  test("M4 failed completion keeps milestone open", async () => {
    const before = makeSetup("completed", "completed", "completed", "pending")
    const result = await advanceMilestoneAfterRefresh({
      milestoneKey: "governance",
      setupBefore: before,
      completeStep: async () => {
        throw new Error("503")
      },
      refetchSetup: async () => before,
    })
    equal(result.advanced, false)
    equal(result.nextExpanded, undefined)
  })

  test("does not advance when automatic steps cannot be persisted", async () => {
    const done = makeSetup("completed", "completed", "completed", "pending")
    const result = await advanceMilestoneAfterRefresh({
      milestoneKey: "organization",
      setupBefore: done,
      refetchSetup: async () => done,
      completeStep: async () => {
        throw new Error("503")
      },
    })
    equal(result.advanced, false)
    equal(result.nextExpanded, undefined)
    equal(result.error?.message, "503")
  })

  test("unwrapSetupRefetch blocks cached completion on GET failure and skipStepsProgressively recovers from 409", async () => {
    const cachedDone = makeSetup("completed", "completed")
    const errRes = await advanceMilestoneAfterRefresh({
      milestoneKey: "capabilities",
      setupBefore: makeSetup("completed", "pending"),
      completeStep: async () => {},
      refetchSetup: async () =>
        unwrapSetupRefetch({
          isError: true,
          error: new Error("503"),
          data: cachedDone,
        }),
    })
    equal(errRes.advanced, false)
    equal(errRes.nextExpanded, undefined)

    const synced: string[] = []
    const s1 = makeSetup("completed", "completed", "skipped", "pending")
    s1.steps[2].status = "skipped"
    s1.steps[3].status = "pending"
    const s2 = {
      ...makeSetup("completed", "completed", "completed", "pending"),
      steps: s1.steps.map((s) =>
        s.key === "accounts" ? { ...s, status: "completed" as const } : s,
      ),
    }
    const r409 = await skipStepsProgressively({
      initialSetup: makeSetup("completed", "completed", "pending"),
      stepKeys: ["roster", "accounts", "approval_policy"],
      skipStep: async (k) => {
        if (k === "roster") return s1
        throw new Error("409")
      },
      refetchSetup: async () => s2,
      onSync: (st) =>
        synced.push(st.steps.map((s) => `${s.key}:${s.status}`).join(",")),
    })
    equal(r409.failedKey, "accounts")
    equal(synced.length, 2)
    equal(synced[0].includes("roster:skipped"), true)
    equal(synced[1].includes("accounts:completed"), true)

    const retried: string[] = []
    const retryKeys = r409.setup.steps
      .filter((s) => s.skippable && s.status === "pending")
      .map((s) => s.key)
    deepEqual(retryKeys, ["approval_policy"])
    const s3 = { ...s2, completed: true }
    const rRetry = await skipStepsProgressively({
      initialSetup: r409.setup,
      stepKeys: retryKeys,
      skipStep: async (k) => {
        retried.push(k)
        return s3
      },
      refetchSetup: async () => s3,
      onSync: () => {},
    })
    deepEqual(retried, ["approval_policy"])
    equal(rRetry.setup.completed, true)

    deepEqual(resolveWorkspaceDestination(false, { roles: ["org_admin"] }), {
      to: "/assistant",
      search: { mode: "admin" },
    })
    deepEqual(resolveWorkspaceDestination(true, { roles: ["org_admin"] }), {
      to: "/assistant",
      search: { mode: "admin" },
    })
  })

  test("enforces C2/C3/C4 rules and bilingual keys", async () => {
    equal(
      resolveExpandedMilestone(makeSetup("pending").milestones, undefined),
      "model",
    )
    equal(
      resolveExpandedMilestone(makeSetup("completed").milestones, undefined),
      "capabilities",
    )
    equal(resolveEffectiveTab(false, "ai"), "manual")
    equal(resolveEffectiveTab(true, undefined), "ai")
    equal(resolveEffectiveTab(true, "manual"), "manual")
    const baseSetup = makeSetup("completed", "completed", "pending", "pending")
    const setupWithDay2 = {
      ...baseSetup,
      steps: [
        ...baseSetup.steps.map((s) =>
          s.key === "approval_policy" ? { ...s, required: false } : s,
        ),
        {
          key: "sources",
          title: "sources",
          description: "",
          order: 70,
          required: false,
          skippable: true,
          status: "pending" as const,
          blockers: [],
        },
        {
          key: "initial_profiles",
          title: "initial_profiles",
          description: "",
          order: 90,
          required: false,
          skippable: false,
          status: "pending" as const,
          blockers: [],
        },
      ],
    }
    deepEqual(selectCoreSkippableStepKeys(setupWithDay2), [
      "roster",
      "accounts",
      "approval_policy",
    ])
    const keys = [
      "common.nav.spaces.onboarding",
      "common.nav.items.onboardingLaunchpad",
      "setup.onboarding.launchpad.heroTitle",
      "setup.onboarding.launchpad.degradedBanner",
      "setup.onboarding.launchpad.aiRequiresModel",
      "setup.onboarding.launchpad.milestoneBlockersTitle",
      "setup.onboarding.model.enableAndNext",
      "setup.onboarding.day2.mcpHint",
    ]
    for (const loc of ["zh-CN", "en"] as const) {
      await setLocale(loc, { invalidate: false })
      for (const k of keys)
        equal(Boolean(i18n.t(k)) && i18n.t(k) !== k, true, `${loc}:${k}`)
    }
  })

  test("renders launchpad C1-C5 states, degraded AI tab block, and sidebar red dot gating", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test"; import { equal } from "node:assert/strict"; import { renderToStaticMarkup as r } from "react-dom/server";
const [R, RQ, clientMod] = await Promise.all([import("react"), import("@tanstack/react-query"), import("./src/client/index.ts")]);
let st = [], si = 0, roles = ["org_admin"], sd = null, avail = { isPending: false, isError: false, data: { available: true, reason: "" } };
let testResult = { ok: true, message: "ok" }, modelCompleteCalls = 0, modelCompletedEvents = 0;
const make = (m, rest = "pending", extra = {}) => ({
  completed: false, next_step_key: "model", model_status: m, can_enter_workspace: m !== "pending", all_milestones_completed: false,
  steps: ["model", "capabilities", "roster", "accounts", "approval_policy"].map((key, i) => ({ key, title: key, description: "", order: i * 10 + 20, required: true, skippable: true, status: key === "model" ? m : rest, blockers: [] })),
  milestones: [["model", 1, "P0", m, ["model"]], ["capabilities", 2, "P1", rest, ["capabilities"]], ["organization", 3, "P1", rest, ["roster", "accounts"]], ["governance", 4, "P1", rest, ["approval_policy"]]].map(([key, order, tier, status, step_keys]) => ({ key, order, tier, status, skippable: true, step_keys, blockers: [] })),
  ...extra,
});
mock.module("react", () => ({ ...R, useId: () => "id", useState: (x) => { const i = si++; if (!(i in st)) st[i] = typeof x === "function" ? x() : x; return [st[i], (v) => { st[i] = typeof v === "function" ? v(st[i]) : v; }]; } }));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
mock.module("@tanstack/react-router", () => ({ createFileRoute: () => (o) => ({ options: o }), Navigate: ({ to }) => R.createElement("div", { "data-redirect": to }), Link: ({ children, to, ...p }) => R.createElement("a", { href: to, ...p }, children), useLocation: () => ({ pathname: "/collab", search: {} }), useNavigate: () => async () => {} }));
mock.module("@tanstack/react-query", () => ({ ...RQ, useQueryClient: () => ({ setQueryData: () => {}, invalidateQueries: async () => {} }), useMutation: (o) => ({ isPending: false, error: null, variables: undefined, mutate: (a) => { o?.onMutate?.(a); return Promise.resolve(o?.mutationFn?.(a)).then((d) => o?.onSuccess?.(d, a), () => {}); } }), useQuery: (o) => o.queryKey[0] === "admin-assistant-availability" ? avail : { isPending: false, isError: false, data: o.queryKey[0] === "setup" ? sd : { enabled: true }, refetch: async () => ({ data: sd }) } }));
mock.module("@/client", () => ({ ...clientMod, ModelSettingService: { settingTestModelSetting: async () => ({ data: testResult }) }, SetupService: { completeStep: async ({ path: p }) => { if (p.key === "model") modelCompleteCalls++; return { data: make("completed") }; }, skipStep: async () => ({ data: make("skipped") }) } }));
mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ org: { id: "o1", name: "星澜科技", employee_fields: [] }, roles, employeeId: "e1", memberships: [], isPending: false }) }));
mock.module("@/hooks/useInbox", () => ({ useInbox: () => ({ data: { unread_count: 0 } }) }));
mock.module("@/hooks/usePendingApprovals", () => ({ usePendingApprovals: () => ({ capacity: { data: { enabled: false } }, totalCount: 0 }) }));
mock.module("@/hooks/useAssistantWorkspace", () => ({ useAssistantWorkspace: () => ({ searchMode: "admin", org: { id: "o1", name: "星澜科技" }, mode: "admin", storageKey: "k" }) }));
mock.module("@/components/Model/ModelSettingForm", () => ({ ModelSettingForm: () => R.createElement("div", null, "MODEL_FORM") }));
mock.module("@/components/Onboarding/ManualDictionaryForm", () => ({ ManualDictionaryForm: () => R.createElement("div", null, "MANUAL_DICT") }));
mock.module("@/components/Onboarding/ManualOrgRosterForm", () => ({ ManualOrgRosterForm: () => R.createElement("div", null, "MANUAL_ROSTER") }));
mock.module("@/components/Onboarding/ManualGovernanceForm", () => ({ ManualGovernanceForm: () => R.createElement("div", null, "MANUAL_GOV") }));
mock.module("@/components/Onboarding/EmbeddedAiPod", () => ({ EmbeddedAiPod: () => R.createElement("div", null, "EMBEDDED_AI_POD") }));
mock.module("@/components/Onboarding/OnboardingCopilot", () => ({ OnboardingCopilot: () => R.createElement("div", null, "ONBOARDING_COPILOT") }));
const { OnboardingLaunchpad } = await import("./src/components/Onboarding/OnboardingLaunchpad.tsx");
const { MilestoneModelCard } = await import("./src/components/Onboarding/MilestoneModelCard.tsx");
const { Route: OnboardingRoute } = await import("./src/routes/_layout/onboarding.tsx");
const OnboardingPage = OnboardingRoute.options.component;
const { useWorkspaceNavigation } = await import("./src/components/Sidebar/SpacePanel.tsx");
const { Main } = await import("./src/components/Sidebar/Main.tsx");
const find = (n, p) => (!n || typeof n !== "object") ? null : Array.isArray(n) ? n.reduce((a, c) => a ?? find(c, p), null) : p(n) ? n : find(n.props?.children, p);
sd = make("completed", "skipped", { completed: true, all_milestones_completed: false });
for (const nr of [["employee"], ["dept_manager"]]) { roles = nr; equal(useWorkspaceNavigation().destinations.onboarding, undefined); equal(r(OnboardingPage()).includes('data-redirect="/"'), true); }
roles = ["org_admin"]; equal(r(OnboardingPage()).includes("欢迎配置「星澜科技」"), true);
const navInc = useWorkspaceNavigation(); equal(navInc.destinations.onboarding?.dot, true);
equal(r(Main({ space: "onboarding", active: "collab", ...navInc.destinations.onboarding })).includes("onboarding-progress-dot"), true);
sd = make("completed", "completed", { completed: true, all_milestones_completed: true });
equal(r(Main({ space: "onboarding", active: "collab", ...useWorkspaceNavigation().destinations.onboarding })).includes("onboarding-progress-dot"), false);
st = []; si = 0; sd = make("pending"); const h2 = r(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
equal(h2.includes("已完成 0 / 4") && h2.includes("MODEL_FORM") && !h2.includes("ONBOARDING_COPILOT"), true);
si = 0; equal(find(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }), (e) => e.props?.children === i18n.t("setup.onboarding.launchpad.enterWorkspaceSkipRest")).props.disabled, true);
st = []; si = 0; sd = make("completed"); const h3 = r(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
equal(h3.includes("已完成 1 / 4") && h3.includes("EMBEDDED_AI_POD") && h3.includes("ONBOARDING_COPILOT"), true);
st = []; si = 0; sd = make("skipped"); const t4 = OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" });
equal(r(t4).includes(i18n.t("setup.onboarding.launchpad.degradedBanner")) && r(t4).includes("MANUAL_DICT") && !r(t4).includes("ONBOARDING_COPILOT"), true);
find(t4, (e) => e.props?.role === "tab" && e.props?.children === i18n.t("setup.onboarding.launchpad.tabAi")).props.onClick();
si = 0; const h4 = r(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
equal(h4.includes(i18n.t("setup.onboarding.launchpad.aiRequiresModel")) && h4.includes("MANUAL_DICT"), true);
// CB5-1: historical model_status=completed with real-time available=false degrades to manual tab, banner, and hides copilot.
st = []; si = 0; sd = make("completed"); avail = { isPending: false, isError: false, data: { available: false, reason: "模型已关闭" } };
const h5 = r(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
equal(h5.includes(i18n.t("setup.onboarding.launchpad.degradedBanner")) && h5.includes("MANUAL_DICT") && !h5.includes("EMBEDDED_AI_POD") && !h5.includes("ONBOARDING_COPILOT"), true);
// CB5-2: MilestoneModelCard blocks completeStep and onCompleted when connectivity test fails, and advances when ok=true.
st = []; si = 0; testResult = { ok: false, message: "连接超时" }; modelCompleteCalls = 0; modelCompletedEvents = 0;
const mcFail = MilestoneModelCard({ orgId: "o1", modelStatus: "pending", onCompleted: () => { modelCompletedEvents++; }, onSkipped: () => {} });
await find(mcFail, (e) => e.props?.children === i18n.t("setup.onboarding.model.enableAndNext")).props.onClick();
equal(modelCompleteCalls, 0); equal(modelCompletedEvents, 0);
si = 0;
const mcFailHtml = r(MilestoneModelCard({ orgId: "o1", modelStatus: "pending", onCompleted: () => {}, onSkipped: () => {} }));
equal(mcFailHtml.includes("连接超时"), true);
testResult = { ok: true, message: "ok" };
si = 0;
const mcOk = MilestoneModelCard({ orgId: "o1", modelStatus: "pending", onCompleted: () => { modelCompletedEvents++; }, onSkipped: () => {} });
await find(mcOk, (e) => e.props?.children === i18n.t("setup.onboarding.model.enableAndNext")).props.onClick();
equal(modelCompleteCalls, 1); equal(modelCompletedEvents, 1);
// M3 pending with server blockers renders blocker banner explicitly; cleared when completed.
st = []; si = 0; avail = { isPending: false, isError: false, data: { available: true, reason: "" } };
sd = make("completed");
sd.milestones[1].status = "completed";
sd.milestones[2].blockers = ["还有 4 名在职员工没有账号"];
const hBlocked = r(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
equal(hBlocked.includes(i18n.t("setup.onboarding.launchpad.milestoneBlockersTitle")), true);
equal(hBlocked.includes("还有 4 名在职员工没有账号"), true);
sd.milestones[2].status = "completed";
sd.milestones[2].blockers = [];
si = 0;
const hCleared = r(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
equal(hCleared.includes("还有 4 名在职员工没有账号"), false);
process.exit(0);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
