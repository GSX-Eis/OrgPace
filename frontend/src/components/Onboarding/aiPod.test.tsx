import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { afterEach, describe, test } from "node:test"
import i18n, { setLocale } from "@/i18n"
import {
  filterMilestoneMessages,
  isSecretOnlyNotice,
  MILESTONE_FUNCTIONS,
  recordPodTimestamp,
} from "./EmbeddedAiPod"

afterEach(() => setLocale("zh-CN", { invalidate: false }))

describe("Onboarding EmbeddedAiPod & OnboardingCopilot", () => {
  test("validates bilingual aiPod & copilot keys and filters setup bootstrap messages", async () => {
    const keys = [
      "setup.onboarding.aiPod.ariaLabel",
      "setup.onboarding.aiPod.capabilities.allTemplatesToggle",
      "setup.onboarding.aiPod.capabilities.starters.techRnd.title",
      "setup.onboarding.aiPod.capabilities.starters.aiotHardware.title",
      "setup.onboarding.aiPod.capabilities.starters.uploadMaterial.title",
      "setup.onboarding.aiPod.organization.starters.uploadRoster.title",
      "setup.onboarding.aiPod.organization.starters.pilotTeam.title",
      "setup.onboarding.aiPod.organization.starters.describeOrg.title",
      "setup.onboarding.aiPod.governance.starters.standard.title",
      "setup.onboarding.aiPod.governance.starters.agile.title",
      "setup.onboarding.aiPod.governance.starters.fastLaunch.title",
      "setup.onboarding.copilot.fabLabel",
      "setup.onboarding.copilot.presets.e8Scope.label",
      "setup.onboarding.copilot.presets.noPerfEval.label",
      "setup.onboarding.copilot.presets.e21VsE51.label",
    ]
    for (const loc of ["zh-CN", "en"] as const) {
      await setLocale(loc, { invalidate: false })
      for (const k of keys) {
        const val = i18n.t(k, { count: 11 })
        equal(Boolean(val) && val !== k, true, `${loc}:${k}`)
      }
    }

    equal(
      MILESTONE_FUNCTIONS.capabilities.has("apply_capability_template"),
      true,
    )
    equal(MILESTONE_FUNCTIONS.organization.has("issue_accounts"), true)
    equal(MILESTONE_FUNCTIONS.governance.has("update_capacity_settings"), true)
    equal(
      isSecretOnlyNotice({
        messages: [{ type: "text", text: "请用安全输入框填写" }],
      }),
      true,
    )

    const cs = (fn: string) => ({
      id: `cs-${fn}`,
      revision: 1,
      status: "draft" as const,
      undo_of_id: null,
      items: [
        {
          function: fn,
          args: {},
          before: null,
          after: {},
          risk: "normal" as const,
          undoable: true,
        },
      ],
    })
    recordPodTimestamp("sess-filter", "organization", "2026-12-07T01:00:00Z")
    const rawMessages = [
      {
        role: "assistant" as const,
        created_at: "2026-12-07T00:00:00Z",
        payload: {
          messages: [
            { type: "text" as const, text: "welcome" },
            { type: "setup_checklist" as const },
            { type: "setup_form" as const, step: "model" as const },
          ],
        },
      },
      {
        role: "user" as const,
        created_at: "2026-12-07T00:10:00Z",
        payload: {
          text: "apply tech-rnd",
          page: "/admin/rules?tab=dictionary" as const,
        },
      },
      {
        role: "assistant" as const,
        created_at: "2026-12-07T00:10:05Z",
        payload: {
          messages: [
            {
              type: "admin_change_set" as const,
              change_set: cs("apply_capability_template"),
            },
          ],
        },
      },
      {
        role: "user" as const,
        created_at: "2026-12-07T01:00:00Z",
        payload: {
          text: "pilot team",
          page: "/admin/people?tab=roster" as const,
        },
      },
    ]
    const capMsgs = filterMilestoneMessages(
      rawMessages,
      "capabilities",
      "sess-filter",
    )
    equal(capMsgs.length, 2)
    const orgMsgs = filterMilestoneMessages(
      rawMessages,
      "organization",
      "sess-filter",
    )
    equal(orgMsgs.length, 1)
    equal((orgMsgs[0].payload as { text: string }).text, "pilot team")
  })

  test("renders EmbeddedAiPod starters, triggers streaming turns, enforces high-risk 2-step ChangeSetCard, and gates OnboardingCopilot", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test";
import { equal } from "node:assert/strict";
import { renderToStaticMarkup as r } from "react-dom/server";
const [R, RQ, RR, clientMod] = await Promise.all([
  import("react"),
  import("@tanstack/react-query"),
  import("@tanstack/react-router"),
  import("./src/client/index.ts"),
]);
let st = [], si = 0, appliedCalls = [], streamCalls = [], applyCount = 0;
let csState = {
  id: "cs-high-1",
  revision: 1,
  status: "draft",
  undo_of_id: null,
  confirmed_once_at: null,
  items: [{
    function: "update_collab_settings",
    title: "Update collaboration settings",
    args: { visibility_mode: "open", approval_mode: "direct_consent" },
    before: { visibility_mode: "department_scoped", approval_mode: "manager_routed" },
    after: { visibility_mode: "open", approval_mode: "direct_consent" },
    impact: { count: 10, text: "Open visibility to whole org" },
    risk: "high",
    undoable: true,
  }],
};
let sessionMessages = [];
mock.module("react", () => ({
  ...R,
  useId: () => "id",
  useRef: (init) => ({ current: init }),
  useEffect: () => {},
  useLayoutEffect: () => {},
  useState: (x) => {
    const i = si++;
    if (!(i in st)) st[i] = typeof x === "function" ? x() : x;
    return [st[i], (v) => { st[i] = typeof v === "function" ? v(st[i]) : v; }];
  },
}));
const i18n = (await import("./src/i18n/index.ts")).default;
await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
mock.module("@tanstack/react-router", () => ({
  ...RR,
  Link: ({ children, to, ...p }) => R.createElement("a", { href: to, ...p }, children),
  useNavigate: () => async () => {},
  useRouter: () => ({ state: {} }),
}));
mock.module("@/hooks/useOrg", () => ({
  useOrg: () => ({ org: { id: "o1", name: "星澜科技" }, roles: ["org_admin"], employeeId: "e1", memberships: [], isPending: false }),
}));
mock.module("@/hooks/useSetup", () => ({
  useSetup: () => ({ data: { model_status: "completed" } }),
}));
mock.module("@/hooks/useAdminAvailability", () => ({
  useAdminAvailability: () => ({ data: { available: true, reason: "" } }),
}));
mock.module("@tanstack/react-query", () => ({
  ...RQ,
  useQueryClient: () => ({
    setQueryData: () => {},
    getQueryData: () => undefined,
    invalidateQueries: async () => {},
  }),
  useMutationState: () => [],
  useMutation: (opts) => ({
    isPending: false,
    isSuccess: false,
    error: null,
    data: undefined,
    variables: undefined,
    submittedAt: 0,
    reset: () => {},
    mutate: (arg) => {
      Promise.resolve(opts.mutationFn(arg)).then((res) => {
        opts.onSuccess?.(res, arg);
      });
    },
    mutateAsync: async (arg) => {
      const res = await opts.mutationFn(arg);
      opts.onSuccess?.(res, arg);
      return res;
    },
  }),
  useQuery: (opts) => {
    const k = opts.queryKey[0];
    if (k === "conversation-history") {
      return { isPending: false, isFetching: false, isError: false, data: { data: [{ id: "sess-setup", purpose: "setup", last_activity_at: "2026-12-07T00:00:00Z", turn_count: 0, preview: "" }], retention_days: 90 } };
    }
    if (k === "admin-assistant-messages") {
      return { isPending: false, isFetching: false, isError: false, data: sessionMessages };
    }
    if (k === "capability-templates") {
      return { isPending: false, isError: false, data: opts.enabled === false ? undefined : [{ id: "tech-rnd", name: "科技研发", industry: "IT", capability_count: 12, recommended: true, description: "", categories: [] }] };
    }
    if (k === "admin-change-set") {
      return { isPending: false, isFetching: false, isError: false, data: csState, error: null };
    }
    if (k === "admin-assistant-availability") {
      return { isPending: false, isError: false, data: { available: true, reason: "" } };
    }
    return { isPending: false, isFetching: false, isError: false, data: { model_status: "completed" } };
  },
}));
mock.module("@/components/Chat/useStreamingTurn", () => ({
  useStreamingTurn: ({ storageKey, onComplete }) => ({
    run: async (body, payload) => {
      streamCalls.push({ storageKey, body, payload });
      const resp = { messages: [{ type: "text", text: "已按要求生成确认卡" }] };
      onComplete("sess-setup", { role: "user", payload, created_at: "2026-12-07T02:00:00Z" }, resp, "2026-12-07T02:00:01Z");
      return "sess-setup";
    },
    sessionId: "sess-setup",
    pendingUserMessage: undefined,
    isPending: false,
    stopped: false,
    error: null,
    text: "",
    tools: [],
    stop: () => {},
  }),
}));
mock.module("@/client", () => ({
  ...clientMod,
  AdminAssistantService: {
    ...clientMod.AdminAssistantService,
    assistantListSessions: async () => ({ data: { data: [{ id: "sess-setup", purpose: "setup" }] } }),
    assistantCreateSession: async () => ({ data: { session_id: "sess-new" } }),
    assistantApplyChangeSet: async () => {
      applyCount++;
      if (applyCount === 1) {
        csState = { ...csState, confirmed_once_at: "2026-12-07T02:01:00Z" };
        return { data: { ...csState, one_time: [] } };
      }
      csState = { ...csState, status: "applied", confirmed_once_at: null };
      return { data: { ...csState, one_time: [{ type: "accounts_excel", filename: "accounts.xlsx", content_base64: "AA==" }] } };
    },
  },
  CapabilityTemplatesService: {
    ...clientMod.CapabilityTemplatesService,
    templatesReadTemplates: async () => ({ data: [] }),
  },
}));
const { EmbeddedAiPod } = await import("./src/components/Onboarding/EmbeddedAiPod.tsx");
const { OnboardingCopilot } = await import("./src/components/Onboarding/OnboardingCopilot.tsx");
const { ChangeSetCard } = await import("./src/components/AdminAssistant/ChangeSetCard.tsx");
const find = (n, p) => (!n || typeof n !== "object") ? null : Array.isArray(n) ? n.reduce((a, c) => a ?? find(c, p), null) : p(n) ? n : find(n.props?.children, p);
const findAll = (n, p, acc = []) => { if (!n || typeof n !== "object") return acc; if (Array.isArray(n)) { for (const c of n) findAll(c, p, acc); return acc; } if (p(n)) acc.push(n); findAll(n.props?.children, p, acc); return acc; };

// 1. Milestone 2 Pod renders 3 starters + clicking tech-rnd triggers streaming turn with setup session.
st = []; si = 0;
const pod2Tree = EmbeddedAiPod({ orgId: "o1", milestoneKey: "capabilities", onApplied: async (oneTime) => { appliedCalls.push(oneTime); } });
const pod2Html = r(pod2Tree);
equal(pod2Html.includes("tech-rnd") && pod2Html.includes("aiot-hardware") && pod2Html.includes("查看全部 11 套内置行业模板"), true);
const techRndBtn = find(pod2Tree, (e) => e.type === "button" && r(e).includes("tech-rnd"));
techRndBtn.props.onClick();
await Promise.resolve();
equal(streamCalls.length, 1);
equal(streamCalls[0].body.page, "/admin/rules?tab=dictionary");
equal(streamCalls[0].body.text.includes("tech-rnd"), true);

// 1b. Milestone 3 & 4 Pods render expected starter cards and prefill / route properly.
st = []; si = 0;
const pod3Tree = EmbeddedAiPod({ orgId: "o1", milestoneKey: "organization", onApplied: async () => {} });
const pod3Html = r(pod3Tree);
equal(pod3Html.includes("最小试点团队") && pod3Html.includes("一句话口述部门与经理授权"), true);
const describeBtn = find(pod3Tree, (e) => e.type === "button" && r(e).includes("一句话口述部门与经理授权"));
describeBtn.props.onClick();
equal(streamCalls.length, 1);
st = []; si = 0;
const pod4Tree = EmbeddedAiPod({ orgId: "o1", milestoneKey: "governance", onApplied: async () => {} });
const pod4Html = r(pod4Tree);
equal(pod4Html.includes("标准稳健方案") && pod4Html.includes("极速冷启动"), true);
const fastBtn = find(pod4Tree, (e) => e.type === "button" && r(e).includes("极速冷启动"));
fastBtn.props.onClick();
await Promise.resolve();
equal(streamCalls.length, 2);
equal(streamCalls[1].body.page, "/admin/rules?tab=approval");

// 2. High-risk ChangeSetCard requires 2-step confirmation (first click enters reconfirm state; second click applies and invokes onApplied).
st = []; si = 0;
const csTree1 = ChangeSetCard({ orgId: "o1", changeSet: csState, disabled: false, onApplied: (_d, oneTime) => appliedCalls.push(oneTime) });
const applyBtn1 = find(csTree1, (e) => e.props?.children === i18n.t("adminAssistant.changeSet.applyButton"));
applyBtn1.props.onClick();
await new Promise((res) => setTimeout(res, 10));
equal(appliedCalls.length, 0);
st = []; si = 0;
const csTree2 = ChangeSetCard({ orgId: "o1", changeSet: csState, disabled: false, onApplied: (_d, oneTime) => appliedCalls.push(oneTime) });
const csHtml2 = r(csTree2);
equal(csHtml2.includes(i18n.t("adminAssistant.changeSet.reconfirmStatus")), true);
const reconfirmBtn = find(csTree2, (e) => e.props?.children === i18n.t("adminAssistant.changeSet.reconfirmButton"));
reconfirmBtn.props.onClick();
await new Promise((res) => setTimeout(res, 10));
equal(appliedCalls.length, 1);
equal(appliedCalls[0][0].filename, "accounts.xlsx");

// 3. OnboardingCopilot visibility gate (pending/skipped -> hidden; completed -> visible + 3 redline presets + streaming turn).
st = []; si = 0;
equal(r(OnboardingCopilot({ orgId: "o1", modelStatus: "pending" })), "");
st = []; si = 0;
equal(r(OnboardingCopilot({ orgId: "o1", modelStatus: "skipped" })), "");
st = []; si = 0;
const copilotClosed = OnboardingCopilot({ orgId: "o1", modelStatus: "completed" });
equal(r(copilotClosed).includes("✦ 问问 AI 副驾"), true);
const fab = find(copilotClosed, (e) => e.props?.["aria-expanded"] === false);
fab.props.onClick();
si = 0;
const copilotOpen = OnboardingCopilot({ orgId: "o1", modelStatus: "completed" });
const openHtml = r(copilotOpen);
equal(openHtml.includes("部门经理 (E8)") && openHtml.includes("绩效或薪酬") && openHtml.includes("无需审批 (E51)"), true);
const presetBtn = findAll(copilotOpen, (e) => typeof e.props?.onClick === "function" && r(e).includes("E51"))[0];
presetBtn.props.onClick();
await new Promise((res) => setTimeout(res, 10));
equal(streamCalls.some((c) => c.storageKey === "onboarding-copilot:o1" && c.body.text.includes("E51")), true);
process.exit(0);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
