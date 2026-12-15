import { deepEqual, equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { afterEach, describe, test } from "node:test"
import i18n, { setLocale } from "@/i18n"
import {
  canCompleteMilestoneFromCards,
  filterMilestoneMessages,
  isSecretOnlyNotice,
  MILESTONE_FUNCTIONS,
  recordPodTimestamp,
} from "./EmbeddedAiPod"

afterEach(() => setLocale("zh-CN", { invalidate: false }))

const cs = (
  id: string,
  fn: string,
  status: "draft" | "applied" | "discarded" = "draft",
) => ({
  id,
  revision: 1,
  status,
  undo_of_id: null,
  confirmed_once_at: null,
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

describe("Onboarding EmbeddedAiPod & OnboardingCopilot", () => {
  test("restored dictionary turn keeps its clarification", () => {
    const rows: Parameters<typeof filterMilestoneMessages>[0] = [
      {
        role: "user",
        created_at: "2026-12-07T02:00:00.123456Z",
        payload: {
          text: "Customize my dictionary",
          page: "/admin/rules?tab=dictionary",
        },
      },
      {
        role: "assistant",
        created_at: "2026-12-07T02:00:02.234567Z",
        payload: {
          messages: [
            { type: "text", text: "Which capabilities should I add?" },
          ],
        },
      },
    ]
    equal(
      filterMilestoneMessages(rows, "capabilities", "cold-session").length,
      2,
    )
    equal(
      filterMilestoneMessages(rows, "organization", "cold-session").length,
      0,
    )
  })

  test("validates bilingual keys, cold/refetch/cross-milestone filtering, and M4 completion rules", async () => {
    const keys = [
      "setup.onboarding.aiPod.ariaLabel",
      "setup.onboarding.aiPod.capabilities.allTemplatesToggle",
      "setup.onboarding.aiPod.capabilities.starters.techRnd.title",
      "setup.onboarding.aiPod.capabilities.starters.uploadMaterial.title",
      "setup.onboarding.aiPod.capabilities.starters.fromJira.title",
      "setup.onboarding.aiPod.organization.starters.uploadRoster.title",
      "setup.onboarding.aiPod.organization.starters.fromJira.title",
      "setup.onboarding.aiPod.governance.starters.standard.title",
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
      const uploadTitle = i18n.t(
        "setup.onboarding.aiPod.capabilities.starters.uploadMaterial.title",
      )
      const uploadDesc = i18n.t(
        "setup.onboarding.aiPod.capabilities.starters.uploadMaterial.desc",
      )
      const uploadPrompt = i18n.t(
        "setup.onboarding.aiPod.capabilities.starters.uploadMaterial.prompt",
      )
      const uploadFallback = i18n.t(
        "setup.onboarding.aiPod.capabilities.uploadFallbackPrompt",
      )
      equal(
        uploadTitle.includes("胜任力表") ||
          uploadTitle.includes("Competency Sheet"),
        false,
      )
      for (const text of [uploadDesc, uploadPrompt, uploadFallback]) {
        equal(
          /\btsv\b/.test(text) && /\bxls\b/.test(text),
          true,
          `${loc}:${text}`,
        )
      }
      for (const starter of ["techRnd", "aiotHardware"] as const) {
        const p = i18n.t(
          `setup.onboarding.aiPod.capabilities.starters.${starter}.prompt`,
        )
        equal(p.includes("update_employee_fields"), false, `${loc}:${starter}`)
      }
      const pilotPrompt = i18n.t(
        "setup.onboarding.aiPod.organization.starters.pilotTeam.prompt",
      )
      equal(pilotPrompt.includes("draft_roster_from_material"), true, loc)
      equal(pilotPrompt.includes("issue_accounts"), true, loc)
      equal(
        pilotPrompt.includes("并用 grant_role") ||
          pilotPrompt.includes("via grant_role"),
        false,
        `${loc}:pilotTeam`,
      )
      const describePrompt = i18n.t(
        "setup.onboarding.aiPod.organization.starters.describeOrg.prompt",
      )
      equal(describePrompt.includes("draft_roster_from_material"), true, loc)
      equal(describePrompt.includes("issue_accounts"), true, loc)
      for (const [m, toks] of [
        ["capabilities", ["inspect_jira_capability_config"]],
        [
          "organization",
          ["inspect_jira_org_structure", "missing_email_members"],
        ],
      ] as const) {
        const jp = i18n.t(
          `setup.onboarding.aiPod.${m}.starters.fromJira.prompt`,
        )
        for (const t of toks) equal(jp.includes(t), true, `${loc}:${m}:${t}`)
      }
    }
    equal(
      MILESTONE_FUNCTIONS.capabilities.has("apply_capability_template"),
      true,
    )
    equal(MILESTONE_FUNCTIONS.organization.has("issue_accounts"), true)
    equal(
      isSecretOnlyNotice({
        messages: [{ type: "text", text: "请用安全输入框填写" }],
      }),
      true,
    )

    recordPodTimestamp("sess-filter", "organization", "2026-12-07T01:00:00Z")
    const asst = (created_at: string, ...messages: Record<string, unknown>[]) =>
      ({ role: "assistant", created_at, payload: { messages } }) as Parameters<
        typeof filterMilestoneMessages
      >[0][number]
    const rawMessages: Parameters<typeof filterMilestoneMessages>[0] = [
      asst(
        "2026-12-07T00:00:00Z",
        { type: "text", text: "welcome" },
        { type: "setup_checklist" },
        { type: "setup_form", step: "model" },
      ),
      {
        role: "user",
        created_at: "2026-12-07T00:10:00Z",
        payload: { text: "import roster", page: "/admin/people?tab=roster" },
      },
      asst("2026-12-07T00:10:05Z", { type: "file_upload", kind: "work_csv" }),
      asst("2026-12-07T00:10:15Z", { type: "text", text: "Uploaded 3 rows" }),
    ]
    // Cold load / refetch: persisted page keeps user turn + FileUploadCard + follow-up upload reply.
    equal(
      filterMilestoneMessages(rawMessages, "organization", "fresh").length,
      3,
    )
    equal(
      filterMilestoneMessages(rawMessages, "capabilities", "fresh").length,
      0,
    )

    // M4 completion gating: unrelated / timezone-only / pending multi-card vs final card.
    const tz = cs("tz", "update_org_timezone"),
      ap = cs("ap", "update_approval_policy"),
      cap = cs("cap", "update_capacity_settings"),
      unrel = cs("acc", "issue_accounts", "applied")
    const m4Msgs = [
      asst(
        "2026-12-07T00:10:00Z",
        { type: "admin_change_set", change_set: ap },
        { type: "admin_change_set", change_set: cap },
      ),
    ]
    type Resolver = Parameters<typeof canCompleteMilestoneFromCards>[3]
    const idFn: Resolver = (x) => x
    const apDone: Resolver = (x) =>
      x.id === "ap" ? { ...ap, status: "applied" } : x
    for (const [card, msgs, resolve, expected] of [
      [unrel, m4Msgs, idFn, false],
      [
        { ...tz, status: "applied" },
        [
          asst("2026-12-07T00:10:00Z", {
            type: "admin_change_set",
            change_set: tz,
          }),
        ],
        idFn,
        false,
      ],
      [{ ...ap, status: "applied" }, m4Msgs, idFn, false],
      [{ ...cap, status: "applied" }, m4Msgs, apDone, true],
      // CB3-M4: earlier abandoned turn draft does not block new turn applied approval card.
      [
        { ...ap, id: "ap-new", status: "applied" },
        [
          asst("2026-12-07T00:05:00Z", {
            type: "admin_change_set",
            change_set: cs("ap-old", "update_approval_policy", "draft"),
          }),
          asst("2026-12-07T00:10:00Z", {
            type: "admin_change_set",
            change_set: cs("ap-new", "update_approval_policy", "draft"),
          }),
        ],
        idFn,
        true,
      ],
    ] as const) {
      equal(
        canCompleteMilestoneFromCards("governance", card, msgs, resolve),
        expected,
      )
    }

    // CB3-M2/M3 & mixed-stage sibling cards: pending sibling draft in same turn blocks premature collapse until settled.
    const tpl = cs("tpl", "apply_capability_template")
    const fld = cs("fld", "update_employee_fields")
    const m2Msgs = [
      asst(
        "2026-12-07T00:12:00Z",
        { type: "admin_change_set", change_set: tpl },
        { type: "admin_change_set", change_set: fld },
      ),
    ]
    const ros = cs("ros", "draft_roster_from_material")
    const acc = cs("acc-m3", "issue_accounts")
    const m3Msgs = [
      asst(
        "2026-12-07T00:13:00Z",
        { type: "admin_change_set", change_set: ros },
        { type: "admin_change_set", change_set: acc },
      ),
    ]
    const mixedTpl = cs("mixed-tpl", "apply_capability_template", "applied")
    const mixedRoster = cs("mixed-roster", "draft_roster_from_material")
    const mixed = [
      asst(
        "2026-12-07T00:14:00Z",
        { type: "admin_change_set", change_set: mixedTpl },
        { type: "admin_change_set", change_set: mixedRoster },
      ),
    ]
    const markDone =
      (id: string): Resolver =>
      (x) =>
        x.id === id ? { ...x, status: "applied" } : x
    const check = (
      m: "capabilities" | "organization",
      c: Parameters<typeof canCompleteMilestoneFromCards>[1],
      ms: typeof m2Msgs,
      r: Resolver,
      exp: boolean,
    ) => equal(canCompleteMilestoneFromCards(m, c, ms, r), exp)
    check("capabilities", { ...tpl, status: "applied" }, m2Msgs, idFn, false)
    check(
      "capabilities",
      { ...fld, status: "applied" },
      m2Msgs,
      markDone("tpl"),
      true,
    )
    check("organization", { ...ros, status: "applied" }, m3Msgs, idFn, false)
    check(
      "organization",
      { ...acc, status: "applied" },
      m3Msgs,
      markDone("ros"),
      true,
    )
    check("capabilities", mixedTpl, mixed, idFn, false)
    check(
      "capabilities",
      { ...mixedRoster, status: "applied" },
      mixed,
      idFn,
      true,
    )
    check(
      "capabilities",
      { ...mixedRoster, status: "discarded" },
      mixed,
      idFn,
      true,
    )

    // M2/M3 Jira inline connect: keeps update_jira_connection & secret_input without premature complete or leak.
    const jCs = cs("j1", "update_jira_connection", "applied")
    const mkJ = (
      page:
        | "/admin/assistant"
        | "/admin/rules?tab=dictionary"
        | "/admin/people?tab=roster",
    ) => [
      { role: "user" as const, payload: { text: "jira", page } },
      asst(
        "2026-12-08T00:10:00Z",
        { type: "admin_change_set", change_set: jCs },
        { type: "secret_input", change_set_id: "j1", field: "secret" },
      ),
    ]
    const jMsgs = mkJ("/admin/assistant")
    const imCs = cs("im", "update_im_setting")
    const mkIm = (page: "/admin/assistant" | "/admin/rules?tab=approval") => [
      { role: "user" as const, payload: { text: "im", page } },
      asst(
        "2026-12-08T00:12:00Z",
        { type: "admin_change_set", change_set: imCs },
        { type: "secret_input", change_set_id: "im", field: "app_secret" },
      ),
    ]
    for (const m of ["capabilities", "organization"] as const) {
      equal(filterMilestoneMessages(jMsgs, m, "cold").length, 2, m)
      equal(canCompleteMilestoneFromCards(m, jCs, jMsgs, idFn), false, m)
      equal(
        filterMilestoneMessages(mkIm("/admin/rules?tab=approval"), m, "cold")
          .length,
        0,
        `${m}:m4`,
      )
      equal(
        filterMilestoneMessages(mkIm("/admin/assistant"), m, "cold").length,
        0,
        `${m}:assistant-im`,
      )
    }
    for (const p of [
      "/admin/rules?tab=dictionary",
      "/admin/people?tab=roster",
      "/admin/assistant",
    ] as const) {
      equal(
        filterMilestoneMessages(mkJ(p), "governance", "cold").length,
        0,
        `governance:no-jira-leak:${p}`,
      )
    }
    equal(
      filterMilestoneMessages(mkIm("/admin/assistant"), "governance", "cold")
        .length,
      2,
    )
    equal(
      filterMilestoneMessages(
        mkIm("/admin/rules?tab=approval"),
        "governance",
        "cold",
      ).length,
      2,
    )
    equal(
      filterMilestoneMessages(
        mkJ("/admin/rules?tab=dictionary"),
        "capabilities",
        "cold",
      ).length,
      2,
    )
    equal(
      filterMilestoneMessages(
        mkJ("/admin/rules?tab=dictionary"),
        "organization",
        "cold",
      ).length,
      0,
    )
    const dCs = cs("d1", "draft_dictionary_from_material", "applied")
    const dMsgs = [
      asst("2026-12-08T00:13:00Z", {
        type: "admin_change_set",
        change_set: dCs,
      }),
    ]
    equal(canCompleteMilestoneFromCards("capabilities", dCs, dMsgs, idFn), true)
  })

  test("filters secret_input cards per card across mixed turns, mixed ChangeSets, and cross-turn replies", () => {
    const asst = (created_at: string, ...messages: Record<string, unknown>[]) =>
      ({ role: "assistant", created_at, payload: { messages } }) as Parameters<
        typeof filterMilestoneMessages
      >[0][number]
    const cardsOf = (
      filtered: ReturnType<typeof filterMilestoneMessages>,
      index = 1,
    ) => {
      const entry = filtered[index]
      equal(Boolean(entry && "messages" in entry.payload), true)
      return entry && "messages" in entry.payload ? entry.payload.messages : []
    }
    const secretFields = (
      cards: ReadonlyArray<{ type?: string; field?: string }>,
    ) =>
      cards.flatMap((c) =>
        c.type === "secret_input" && typeof c.field === "string"
          ? [c.field]
          : [],
      )

    const rosCs = cs("ros-mix", "draft_roster_from_material")
    const imCs = cs("im-mix", "update_im_setting")
    const sameTurnMixed: Parameters<typeof filterMilestoneMessages>[0] = [
      {
        role: "user",
        payload: {
          text: "import roster and bind feishu",
          page: "/admin/assistant",
        },
      },
      asst(
        "2026-12-08T01:00:00Z",
        { type: "text", text: "已起草花名册与飞书配置" },
        { type: "admin_change_set", change_set: rosCs },
        { type: "admin_change_set", change_set: imCs },
        {
          type: "secret_input",
          change_set_id: "im-mix",
          field: "app_secret",
          title: "Feishu App Secret",
        },
      ),
    ]
    const orgCards = cardsOf(
      filterMilestoneMessages(sameTurnMixed, "organization", "cold"),
    )
    deepEqual(
      orgCards.map((c) => c.type),
      ["text", "admin_change_set", "admin_change_set"],
    )
    deepEqual(secretFields(orgCards), [])
    equal(
      orgCards.some(
        (c) =>
          c.type === "admin_change_set" &&
          c.change_set.items.some(
            (i) => i.function === "draft_roster_from_material",
          ),
      ),
      true,
    )
    deepEqual(
      secretFields(
        cardsOf(filterMilestoneMessages(sameTurnMixed, "governance", "cold")),
      ),
      ["app_secret"],
    )
    equal(
      filterMilestoneMessages(sameTurnMixed, "capabilities", "cold").length,
      0,
    )

    const hybridCs = {
      ...cs("hybrid-1", "update_jira_connection"),
      items: [
        ...cs("hybrid-1", "update_jira_connection").items,
        ...cs("hybrid-1", "update_im_setting").items,
      ],
    }
    const mkHybridTurn = (
      page:
        | "/admin/assistant"
        | "/admin/rules?tab=dictionary"
        | "/admin/people?tab=roster"
        | "/admin/rules?tab=approval",
    ): Parameters<typeof filterMilestoneMessages>[0] => [
      { role: "user", payload: { text: "hybrid", page } },
      asst(
        "2026-12-08T01:05:00Z",
        { type: "text", text: "请按需填写密钥" },
        { type: "admin_change_set", change_set: hybridCs },
        {
          type: "secret_input",
          change_set_id: "hybrid-1",
          field: "secret",
          title: "Jira Secret",
        },
        {
          type: "secret_input",
          change_set_id: "hybrid-1",
          field: "app_secret",
          title: "Feishu App Secret",
        },
      ),
    ]
    const hybridAssistant = mkHybridTurn("/admin/assistant")
    for (const m of ["capabilities", "organization"] as const) {
      deepEqual(
        secretFields(
          cardsOf(filterMilestoneMessages(hybridAssistant, m, "cold")),
        ),
        ["secret"],
        m,
      )
    }
    deepEqual(
      secretFields(
        cardsOf(filterMilestoneMessages(hybridAssistant, "governance", "cold")),
      ),
      ["app_secret"],
    )
    deepEqual(
      secretFields(
        cardsOf(
          filterMilestoneMessages(
            mkHybridTurn("/admin/rules?tab=dictionary"),
            "capabilities",
            "cold",
          ),
        ),
      ),
      ["secret"],
    )
    equal(
      filterMilestoneMessages(
        mkHybridTurn("/admin/rules?tab=dictionary"),
        "organization",
        "cold",
      ).length,
      0,
    )
    deepEqual(
      secretFields(
        cardsOf(
          filterMilestoneMessages(
            mkHybridTurn("/admin/rules?tab=dictionary"),
            "governance",
            "cold",
          ),
        ),
      ),
      [],
    )
    deepEqual(
      secretFields(
        cardsOf(
          filterMilestoneMessages(
            mkHybridTurn("/admin/people?tab=roster"),
            "organization",
            "cold",
          ),
        ),
      ),
      ["secret"],
    )
    deepEqual(
      secretFields(
        cardsOf(
          filterMilestoneMessages(
            mkHybridTurn("/admin/rules?tab=approval"),
            "governance",
            "cold",
          ),
        ),
      ),
      ["app_secret"],
    )

    const emptyAfterCardFilter: Parameters<typeof filterMilestoneMessages>[0] =
      [
        {
          role: "user",
          payload: { text: "roster", page: "/admin/people?tab=roster" },
        },
        asst(
          "2026-12-08T01:08:00Z",
          { type: "setup_checklist" },
          {
            type: "secret_input",
            change_set_id: "im-mix",
            field: "app_secret",
            title: "Feishu App Secret",
          },
        ),
        asst("2026-12-08T01:08:05Z", { type: "text", text: "请补充邮箱列" }),
      ]
    const filteredEmpty = filterMilestoneMessages(
      emptyAfterCardFilter,
      "organization",
      "cold",
    )
    equal(filteredEmpty.length, 2)
    deepEqual(cardsOf(filteredEmpty, 1), [
      { type: "text", text: "请补充邮箱列" },
    ])

    const jiraCs = cs("j-cross", "update_jira_connection", "applied")
    const imCrossCs = cs("im-cross", "update_im_setting")
    const crossTurnMsgs: Parameters<typeof filterMilestoneMessages>[0] = [
      {
        role: "user",
        payload: { text: "connect jira", page: "/admin/assistant" },
      },
      asst(
        "2026-12-08T01:10:00Z",
        { type: "admin_change_set", change_set: jiraCs },
        { type: "text", text: "请先确认连接参数" },
      ),
      {
        role: "user",
        payload: { text: "jira token", page: "/admin/assistant" },
      },
      asst(
        "2026-12-08T01:11:00Z",
        { type: "text", text: "请填写 Jira Token" },
        {
          type: "secret_input",
          change_set_id: "j-cross",
          field: "secret",
          title: "Jira Secret",
        },
      ),
      {
        role: "user",
        payload: { text: "setup feishu", page: "/admin/assistant" },
      },
      asst("2026-12-08T01:12:00Z", {
        type: "admin_change_set",
        change_set: imCrossCs,
      }),
      {
        role: "user",
        payload: { text: "feishu secret", page: "/admin/assistant" },
      },
      asst(
        "2026-12-08T01:13:00Z",
        { type: "text", text: "请填写飞书 App Secret" },
        {
          type: "secret_input",
          change_set_id: "im-cross",
          field: "app_secret",
          title: "Feishu App Secret",
        },
      ),
    ]
    for (const m of ["capabilities", "organization"] as const) {
      const res = filterMilestoneMessages(crossTurnMsgs, m, "cold")
      equal(res.length, 4, m)
      deepEqual(
        cardsOf(res, 1).map((c) => c.type),
        ["admin_change_set", "text"],
      )
      deepEqual(secretFields(cardsOf(res, 3)), ["secret"], m)
      equal(
        canCompleteMilestoneFromCards(m, jiraCs, res, (x) => x),
        false,
        m,
      )
    }
    const govRes = filterMilestoneMessages(crossTurnMsgs, "governance", "cold")
    equal(govRes.length, 4)
    deepEqual(secretFields(cardsOf(govRes, 3)), ["app_secret"])
  })

  test("integrates OnboardingLaunchpad -> EmbeddedAiPod -> ChangeSetCard (YAML, B3 retry/batch .xlsx, B4 multi-card, Copilot)", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test";
import { deepEqual, equal } from "node:assert/strict";
import { renderToStaticMarkup as r } from "react-dom/server";
const [R, RQ, RR, clientMod] = await Promise.all([
  import("react"), import("@tanstack/react-query"), import("@tanstack/react-router"), import("./src/client/index.ts"),
]);
let st = new Map(), rc = new Map(), streamCalls = [], uploadedFiles = [], uploadedSessions = [], completeCalls = [], failRefetch = false, refetchSetup = null, refetchCount = 0, serverSetupData = null;
const storage = new Map();
globalThis.localStorage = { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k) };
let convSessions = [{ id: "sess-setup", purpose: "setup", last_activity_at: "2026-12-07T00:00:00Z", turn_count: 0, preview: "" }];
let createdSeq = 0, historyError = null;
const resetRender = () => rc.clear(), resetState = () => { st.clear(); rc.clear(); };
const cacheMap = new Map();
const makeSetupM2 = (m2, m3 = "pending", m4 = "pending") => ({
  completed: m2 === "completed" && m3 === "completed" && m4 === "completed",
  next_step_key: m2 === "pending" ? "capabilities" : m3 === "pending" ? "roster" : m4 === "pending" ? "approval_policy" : null,
  model_status: "completed",
  can_enter_workspace: true,
  all_milestones_completed: m2 === "completed" && m3 === "completed" && m4 === "completed",
  steps: [["model","completed"],["capabilities",m2],["roster",m3],["accounts",m3],["approval_policy",m4]].map(([key,status],i) => ({ key, title: key, description: "", order: i*10+20, required: true, skippable: true, status, blockers: [] })),
  milestones: [["model",1,"P0","completed",["model"]],["capabilities",2,"P1",m2,["capabilities"]],["organization",3,"P1",m3,["roster","accounts"]],["governance",4,"P1",m4,["approval_policy"]]].map(([key,order,tier,status,step_keys]) => ({ key, order, tier, status, skippable: true, step_keys, blockers: [] })),
});
const makeSetup = (m3, m4) => makeSetupM2("completed", m3, m4);
let setupData = makeSetup("pending", "pending");
const csMap = {
  "cs-acc-1": { id: "cs-acc-1", revision: 1, status: "draft", undo_of_id: null, confirmed_once_at: null, items: [{ function: "issue_accounts", title: "Issue accounts", args: {}, before: null, after: {}, risk: "high", undoable: false }] },
  "cs-acc-2": { id: "cs-acc-2", revision: 1, status: "draft", undo_of_id: null, confirmed_once_at: null, items: [{ function: "issue_accounts", title: "Issue batch 2", args: {}, before: null, after: {}, risk: "normal", undoable: false }] },
  "cs-unrel": { id: "cs-unrel", revision: 1, status: "draft", undo_of_id: null, confirmed_once_at: null, items: [{ function: "issue_accounts", title: "Unrelated", args: {}, before: null, after: {}, risk: "normal", undoable: false }] },
  "cs-ap": { id: "cs-ap", revision: 1, status: "draft", undo_of_id: null, confirmed_once_at: null, items: [{ function: "update_approval_policy", title: "Approval", args: {}, before: {}, after: {}, risk: "normal", undoable: true }] },
  "cs-cap": { id: "cs-cap", revision: 1, status: "draft", undo_of_id: null, confirmed_once_at: null, items: [{ function: "update_capacity_settings", title: "Capacity", args: {}, before: {}, after: {}, risk: "normal", undoable: true }] },
  "cs-tpl": { id: "cs-tpl", revision: 1, status: "draft", undo_of_id: null, confirmed_once_at: null, items: [{ function: "apply_capability_template", title: "Apply template", args: {}, before: null, after: {}, risk: "normal", undoable: true }] },
  "cs-fld": { id: "cs-fld", revision: 1, status: "draft", undo_of_id: null, confirmed_once_at: null, items: [{ function: "update_employee_fields", title: "Update fields", args: {}, before: null, after: {}, risk: "normal", undoable: true }] },
  "cs-tpl-2": { id: "cs-tpl-2", revision: 1, status: "draft", undo_of_id: null, confirmed_once_at: null, items: [{ function: "apply_capability_template", title: "Apply template 2", args: {}, before: null, after: {}, risk: "normal", undoable: true }] },
  "cs-fld-2": { id: "cs-fld-2", revision: 1, status: "draft", undo_of_id: null, confirmed_once_at: null, items: [{ function: "update_employee_fields", title: "Update fields 2", args: {}, before: null, after: {}, risk: "normal", undoable: true }] },
  "cs-pilot": { id: "cs-pilot", revision: 1, status: "draft", undo_of_id: null, confirmed_once_at: null, items: [{ function: "draft_roster_from_material", title: "Draft pilot", args: {}, before: null, after: {}, risk: "high", undoable: false }, { function: "issue_accounts", title: "Issue accounts", args: {}, before: null, after: {}, risk: "normal", undoable: false }] },
  "cs-roster-only": { id: "cs-roster-only", revision: 1, status: "draft", undo_of_id: null, confirmed_once_at: null, items: [{ function: "draft_roster_from_material", title: "Roster only", args: {}, before: null, after: {}, risk: "normal", undoable: false }] },
  "cs-jira": { id: "cs-jira", revision: 1, status: "draft", undo_of_id: null, confirmed_once_at: null, items: [{ function: "update_jira_connection", title: "Update Jira", args: {}, before: null, after: {}, risk: "normal", undoable: true }] },
  "cs-im": { id: "cs-im", revision: 1, status: "draft", undo_of_id: null, confirmed_once_at: null, items: [{ function: "update_im_setting", title: "Update IM", args: {}, before: null, after: {}, risk: "normal", undoable: true }] },
};
for (const [id, v] of Object.entries(csMap)) cacheMap.set("admin-change-set:o1:" + id, v);
let sessionMessages = [];
mock.module("react", () => ({
  ...R,
  useId: () => "id", useCallback: (f) => f, useRef: (x) => ({ current: x }), useEffect: () => {}, useLayoutEffect: () => {}, useSyncExternalStore: (_sub, get) => get(),
  useState: (x) => {
    const loc = (new Error().stack || "").split("\\n")[2] || String(rc.size);
    const n = (rc.get(loc) ?? 0) + 1; rc.set(loc, n);
    const k = loc + "#" + n;
    if (!st.has(k)) st.set(k, typeof x === "function" ? x() : x);
    return [st.get(k), (v) => { st.set(k, typeof v === "function" ? v(st.get(k)) : v); }];
  },
}));
const i18n = (await import("./src/i18n/index.ts")).default; await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
mock.module("@tanstack/react-router", () => ({ ...RR, Link: ({ children, to, ...p }) => R.createElement("a", { href: to, ...p }, children), useLocation: () => ({ pathname: "/onboarding", search: {} }), useNavigate: () => async () => {}, useRouter: () => ({ state: {} }) }));
mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ org: { id: "o1", name: "星澜科技", employee_fields: [] }, roles: ["org_admin"], employeeId: "e1", memberships: [], isPending: false }) }));
mock.module("@/hooks/useSetup", () => ({ useSetup: () => ({ isPending: false, isError: false, data: setupData, refetch: async () => { refetchCount++; if (failRefetch) return { isError: true, error: new Error("503"), data: setupData }; if (refetchSetup) { setupData = refetchSetup; refetchSetup = null; } else if (serverSetupData) { setupData = serverSetupData; } return { isError: false, data: setupData }; } }) }));
mock.module("@/hooks/useAdminAvailability", () => ({ useAdminAvailability: () => ({ data: { available: true, reason: "" } }) }));
mock.module("@/hooks/useCopyToClipboard", () => ({ useCopyToClipboard: () => [null, async () => true] }));
for (const [m, k, v] of [["Model/ModelSettingForm","ModelSettingForm","MODEL_FORM"],["Onboarding/ManualDictionaryForm","ManualDictionaryForm","MANUAL_DICT"],["Onboarding/ManualOrgRosterForm","ManualOrgRosterForm","MANUAL_ROSTER"],["Onboarding/ManualGovernanceForm","ManualGovernanceForm","MANUAL_GOV"]]) mock.module("@/components/" + m, () => ({ [k]: () => R.createElement("div", null, v) }));
mock.module("@tanstack/react-query", () => ({
  ...RQ,
  useQueryClient: () => ({
    setQueryData: (k, v) => { if (k[0] === "admin-change-set") cacheMap.set(k.join(":"), v); if (k[0] === "setup") setupData = v; },
    getQueryData: (k) => cacheMap.get(k.join(":")),
    invalidateQueries: async (opts) => {
      if (serverSetupData && (!opts || (opts.queryKey ? opts.queryKey[0] === "setup" : !opts.predicate || opts.predicate({ queryKey: ["setup", "o1"] })))) {
        setupData = serverSetupData;
      }
    },
  }),
  useMutationState: () => [],
  useMutation: (opts) => ({
    isPending: false, isSuccess: false, error: null, data: undefined, variables: undefined, submittedAt: 0, reset: () => {},
    mutate: (arg) => Promise.resolve(opts.mutationFn(arg)).then((res) => opts.onSuccess?.(res, arg)).finally(() => opts.onSettled?.()),
    mutateAsync: async (arg) => { try { const res = await opts.mutationFn(arg); await opts.onSuccess?.(res, arg); return res; } finally { await opts.onSettled?.(); } },
  }),
  useQuery: (opts) => {
    const k = opts.queryKey[0];
    if (k === "conversation-history") return { isPending: false, isFetching: false, isError: false, data: { data: convSessions, retention_days: 90 } };
    if (k === "admin-assistant-messages") return { isPending: false, isFetching: false, isError: Boolean(historyError), error: historyError, data: historyError ? undefined : sessionMessages };
    if (k === "admin-change-set") return { isPending: false, isFetching: false, isError: false, data: cacheMap.get(opts.queryKey.join(":")) ?? csMap[opts.queryKey[2]], error: null };
    if (k === "admin-assistant-availability") return { isPending: false, isError: false, data: { available: true, reason: "" } };
    if (k === "setup") return { isPending: false, isError: false, data: setupData, refetch: async () => ({ isError: false, data: setupData }) };
    return { isPending: false, isFetching: false, isError: false, data: { enabled: true } };
  },
}));
mock.module("@/client", () => ({
  ...clientMod,
  SetupService: {
    ...clientMod.SetupService,
    readSetup: async () => ({ data: serverSetupData ?? setupData }),
    completeStep: async ({ path: p }) => { completeCalls.push(p.key); if (p.key === "approval_policy") setupData = makeSetup("completed", "completed"); if (p.key === "capabilities" && serverSetupData) serverSetupData = { ...serverSetupData, steps: serverSetupData.steps.map((s) => s.key === "capabilities" ? { ...s, status: "completed" } : s) }; setupData = serverSetupData ?? setupData; return { data: setupData }; },
  },
  AdminAssistantService: {
    ...clientMod.AdminAssistantService,
    assistantListSessions: async () => ({ data: { data: convSessions } }),
    assistantCreateSession: async () => {
      createdSeq += 1;
      const id = "sess-fallback-" + createdSeq;
      convSessions = [{ id, purpose: null, last_activity_at: "2026-12-07T02:00:00Z", turn_count: 0, preview: "" }, ...convSessions];
      return { data: { session_id: id } };
    },
    assistantUploadAttachment: async ({ path: p, body }) => { uploadedSessions.push(p.session_id); uploadedFiles.push(body.file.name); return { data: { id: "att-yaml-1", filename: body.file.name, kind: "file", size: 120 } }; },
    assistantApplyChangeSet: async ({ path: p }) => {
      const cur = cacheMap.get("admin-change-set:o1:" + p.id);
      if ((p.id === "cs-acc-1" || p.id === "cs-pilot") && !cur.confirmed_once_at) { const n = { ...cur, confirmed_once_at: "2026-12-07T02:01:00Z" }; cacheMap.set("admin-change-set:o1:" + p.id, n); return { data: { ...n, one_time: [] } }; }
      const applied = { ...cur, status: "applied", confirmed_once_at: null }; cacheMap.set("admin-change-set:o1:" + p.id, applied);
      if (p.id === "cs-tpl" || p.id === "cs-tpl-2") { serverSetupData = makeSetupM2("completed", "pending", "pending"); }
      if (p.id === "cs-pilot") { serverSetupData = makeSetupM2("completed", "completed", "pending"); }
      if (p.id === "cs-roster-only") {
        const blocked = makeSetupM2("completed", "pending", "pending");
        blocked.milestones[2].blockers = ["还有 4 名在职员工没有账号"];
        serverSetupData = blocked;
      }
      const one_time = p.id === "cs-acc-1" ? [{ type: "accounts_excel", filename: "batch1.xlsx", content_base64: "AA==" }] : p.id === "cs-acc-2" ? [{ type: "accounts_excel", filename: "batch2.xlsx", content_base64: "AA==" }] : p.id === "cs-pilot" ? [{ type: "accounts_file", filename: "账号-星澜科技.xlsx", content_base64: "AA==", count: 4 }] : [];
      return { data: { ...applied, one_time } };
    },
    assistantDiscardChangeSet: async ({ path: p }) => {
      const cur = cacheMap.get("admin-change-set:o1:" + p.id);
      const discarded = { ...cur, status: "discarded" };
      cacheMap.set("admin-change-set:o1:" + p.id, discarded);
      return { data: discarded };
    },
  },
}));
mock.module("@/components/Chat/useStreamingTurn", () => ({
  useStreamingTurn: ({ storageKey, sessionId, resolveSession, onComplete }) => ({
    run: async (body, payload) => {
      const id = sessionId ?? (await resolveSession(new AbortController().signal));
      streamCalls.push({ storageKey, body, payload, id });
      onComplete(id, { role: "user", payload, created_at: "2026-12-07T02:00:00Z" }, { messages: [{ type: "text", text: "ok" }] }, "2026-12-07T02:00:01Z");
      return id;
    },
    sessionId, pendingUserMessage: undefined, isPending: false, stopped: false, error: null, text: "", tools: [], stop: () => {},
  }),
}));
const { OnboardingLaunchpad } = await import("./src/components/Onboarding/OnboardingLaunchpad.tsx");
const { EmbeddedAiPod } = await import("./src/components/Onboarding/EmbeddedAiPod.tsx");
const { OnboardingCopilot } = await import("./src/components/Onboarding/OnboardingCopilot.tsx");
const find = (n, p) => (!n || typeof n !== "object") ? null : Array.isArray(n) ? n.reduce((a, c) => a ?? find(c, p), null) : p(n) ? n : find(n.props?.children, p);
const findAll = (n, p, acc = []) => { if (!n || typeof n !== "object") return acc; if (Array.isArray(n)) { for (const c of n) findAll(c, p, acc); return acc; } if (p(n)) acc.push(n); findAll(n.props?.children, p, acc); return acc; };
const expand = (n) => {
  if (!n || typeof n !== "object") return n;
  if (Array.isArray(n)) return n.map(expand);
  if (typeof n.type === "function") return expand(n.type(n.props));
  return n.props?.children ? { ...n, props: { ...n.props, children: expand(n.props.children) } } : n;
};
const clickApply = async (tree, idx, labelKey) => {
  const card = findAll(tree, (e) => e.type === "section" && e.props?.["aria-label"] === i18n.t("adminAssistant.changeSet.cardAria"))[idx];
  find(card, (e) => e.props?.children === i18n.t("adminAssistant.changeSet." + labelKey)).props.onClick();
  await new Promise((res) => setTimeout(res, 15));
};

// 1. YAML upload + real M2 tech-rnd & M4 standard starter streaming turns.
resetState();
const pod2 = EmbeddedAiPod({ orgId: "o1", milestoneKey: "capabilities", onApplied: async () => {} });
const fileInput = find(pod2, (e) => e.type === "input" && e.props?.type === "file");
equal(fileInput.props.accept.includes(".yaml,.yml"), true);
const { ChatComposer } = await import("./src/components/Chat/ChatComposer.tsx");
const received = [];
const composer = ChatComposer({
  id: "c1", label: "l", placeholder: "p", text: "",
  onChange: () => {}, onSend: async () => true,
  busy: false, disabled: false, onStop: () => {},
  onUpload: async (file) => { received.push(file.name); return {}; },
});
const input = find(composer, (e) => e.type === "input" && e.props?.type === "file");
for (const picker of [fileInput, input]) {
  for (const ext of [".xls", ".tsv"]) {
    equal(picker.props.accept.split(",").includes(ext), true);
  }
}
input.props.onChange({ target: {
  files: [new File(["x"], "skills.xls"), new File(["x"], "skills.tsv")],
  value: "x",
}});
deepEqual(received, ["skills.xls", "skills.tsv"]);
fileInput.props.onChange({ target: { files: [{ name: "skills.yaml", size: 120 }], value: "x" } });
await new Promise((res) => setTimeout(res, 15));
equal(uploadedFiles[0], "skills.yaml"); equal(streamCalls[0].body.attachment_ids[0], "att-yaml-1");
const b1 = streamCalls.length;
find(pod2, (e) => e.type === "button" && r(e).includes("tech-rnd")).props.onClick();
await Promise.resolve();
equal(streamCalls.length, b1 + 1); equal(streamCalls.at(-1).body.page, "/admin/rules?tab=dictionary"); equal(streamCalls.at(-1).body.text.includes("tech-rnd"), true);
resetRender(); const pod4 = EmbeddedAiPod({ orgId: "o1", milestoneKey: "governance", onApplied: async () => {} });
find(pod4, (e) => e.type === "button" && r(e).includes(i18n.t("setup.onboarding.aiPod.governance.starters.standard.title"))).props.onClick();
await Promise.resolve();
equal(streamCalls.at(-1).body.page, "/admin/rules?tab=approval"); equal(streamCalls.at(-1).body.text.includes("update_approval_policy"), true);

// 2. B3 full flow: high-risk 1st confirm MUST NOT call setup.refetch or emit .xlsx; 2 batches + retry -> M4 preserves BOTH .xlsx!
sessionMessages = [
  { role: "user", payload: { text: "issue accounts", page: "/admin/people?tab=roster" } },
  { role: "assistant", payload: { messages: [{ type: "admin_change_set", change_set: csMap["cs-acc-1"] }, { type: "admin_change_set", change_set: csMap["cs-acc-2"] }] } },
];
resetState();
const lp1 = expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
await clickApply(lp1, 0, "applyButton");
resetRender(); equal(refetchCount, 0);
equal(r(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" })).includes(i18n.t("adminAssistant.changeSet.downloadAccounts")), false);
failRefetch = true;
resetRender();
const lp2 = expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
await clickApply(lp2, 0, "reconfirmButton");
resetRender();
// CB3: cs-acc-2 is still draft in the same turn, so card 1 does NOT collapse/refetch yet.
equal(refetchCount, 0);
const lpMidHtml = r(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
equal(lpMidHtml.includes(i18n.t("adminAssistant.changeSet.downloadAccounts")), true);
equal(lpMidHtml.includes(i18n.t("setup.onboarding.launchpad.syncFailed")), false);
resetRender();
const lp2b = expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
await clickApply(lp2b, 1, "applyButton");
resetRender();
const lpRetryHtml = r(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
equal(lpRetryHtml.includes(i18n.t("setup.onboarding.launchpad.syncFailed")) && lpRetryHtml.includes(i18n.t("adminAssistant.changeSet.downloadAccounts")), true);
failRefetch = false; refetchSetup = makeSetup("completed", "pending");
resetRender();
const lpRetryTree = OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" });
find(lpRetryTree, (e) => e.props?.children === i18n.t("setup.onboarding.launchpad.retrySync")).props.onClick();
await new Promise((res) => setTimeout(res, 15));
deepEqual(completeCalls, ["roster", "accounts"]);
resetRender();
const lpM4Html = r(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
equal(lpM4Html.includes("已完成 3 / 4") && lpM4Html.split(i18n.t("adminAssistant.changeSet.downloadAccounts")).length - 1 === 2, true);

// 3. B4 full flow: M4 expanded -> unrelated card & partial multi-card do NOT complete; final governance card completes M4!
completeCalls = [];
sessionMessages = [
  { role: "user", payload: { text: "gov", page: "/admin/rules?tab=approval" } },
  { role: "assistant", payload: { messages: [
    { type: "admin_change_set", change_set: csMap["cs-unrel"] },
    { type: "admin_change_set", change_set: csMap["cs-ap"] },
    { type: "admin_change_set", change_set: csMap["cs-cap"] },
  ] } },
];
resetState();
for (const idx of [0, 1]) {
  resetRender();
  await clickApply(expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" })), idx, "applyButton");
  deepEqual(completeCalls, []);
}
resetRender();
await clickApply(expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" })), 2, "applyButton");
deepEqual(completeCalls, ["approval_policy"]);

// 4. Copilot visibility gate & 3 redline presets.
resetState(); equal(r(OnboardingCopilot({ orgId: "o1", modelStatus: "skipped" })), "");
resetState(); const cop = OnboardingCopilot({ orgId: "o1", modelStatus: "completed" });
find(cop, (e) => e.props?.["aria-expanded"] === false).props.onClick();
resetRender(); const copOpen = OnboardingCopilot({ orgId: "o1", modelStatus: "completed" });
const copHtml = r(copOpen);
for (const p of ["e8Scope", "noPerfEval", "e21VsE51"]) equal(copHtml.includes(i18n.t("setup.onboarding.copilot.presets." + p + ".label")), true);
findAll(copOpen, (e) => typeof e.props?.onClick === "function" && r(e).includes("E51"))[0].props.onClick();
await new Promise((res) => setTimeout(res, 15));
equal(streamCalls.some((c) => c.storageKey === "onboarding-copilot:o1" && c.body.text.includes("E51")), true);

// 5. CB1: fallback session without purpose="setup" persists across remount, and 404 expiry resets & creates a fresh session.
const { AxiosError, AxiosHeaders } = await import("axios");
const { clearAssistantTurns } = await import("./src/components/Chat/assistantTurnStore.ts");
clearAssistantTurns();
storage.clear();
convSessions = [];
createdSeq = 0;
uploadedSessions = [];
sessionMessages = [];
resetState();
const podCold = EmbeddedAiPod({ orgId: "o-cb1", milestoneKey: "capabilities", onApplied: async () => {} });
find(podCold, (e) => e.type === "input" && e.props?.type === "file").props.onChange({ target: { files: [{ name: "a.yaml", size: 10 }], value: "x" } });
await new Promise((res) => setTimeout(res, 15));
equal(uploadedSessions.at(-1), "sess-fallback-1");
equal(storage.get("onboarding-setup-session:o-cb1"), "sess-fallback-1");
// Remount (even if session summary list does not include freshly created session) keeps the exact same fallback session ID.
convSessions = [];
resetState();
const podRemount = EmbeddedAiPod({ orgId: "o-cb1", milestoneKey: "capabilities", onApplied: async () => {} });
find(podRemount, (e) => e.type === "input" && e.props?.type === "file").props.onChange({ target: { files: [{ name: "b.yaml", size: 10 }], value: "x" } });
await new Promise((res) => setTimeout(res, 15));
equal(uploadedSessions.at(-1), "sess-fallback-1");
// 404 on history clears expired fallback session ID and creates sess-fallback-2 once for both upload and send.
historyError = new AxiosError("Not Found", undefined, undefined, undefined, { status: 404, statusText: "Not Found", headers: {}, config: { headers: new AxiosHeaders() }, data: { detail: "not found" } });
resetRender();
const podExpired = EmbeddedAiPod({ orgId: "o-cb1", milestoneKey: "capabilities", onApplied: async () => {} });
find(podExpired, (e) => e.type === "input" && e.props?.type === "file").props.onChange({ target: { files: [{ name: "c.yaml", size: 10 }], value: "x" } });
await new Promise((res) => setTimeout(res, 15));
equal(uploadedSessions.at(-1), "sess-fallback-2");
equal(storage.get("onboarding-setup-session:o-cb1"), "sess-fallback-2");
equal(streamCalls.at(-1).body.attachment_ids[0], "att-yaml-1");
equal(streamCalls.at(-1).id, uploadedSessions.at(-1));
equal(createdSeq, 2);

// 6. CB3-R: cold/resume (manualExpanded=undefined) keeps M2 expanded across real setup refetch while sibling card is draft, then advances to M3 on discard or apply.
const sectionToggle = (tree, titleKey) => {
  const sec = find(tree, (e) => e.type === "section" && e.props?.["aria-label"] === i18n.t("setup.onboarding.launchpad.milestones." + titleKey + ".title"));
  return find(sec, (e) => e.type === "button" && typeof e.props?.["aria-expanded"] === "boolean");
};
const runCb3RefetchFlow = async (tplId, fldId, settleAction) => {
  historyError = null;
  convSessions = [{ id: "sess-setup", purpose: "setup", last_activity_at: "2026-12-07T00:00:00Z", turn_count: 0, preview: "" }];
  serverSetupData = makeSetupM2("pending", "pending", "pending");
  setupData = serverSetupData;
  sessionMessages = [
    { role: "user", payload: { text: "setup capabilities", page: "/admin/rules?tab=dictionary" } },
    { role: "assistant", payload: { messages: [{ type: "admin_change_set", change_set: csMap[tplId] }, { type: "admin_change_set", change_set: csMap[fldId] }] } },
  ];
  resetState();
  const initialTree = expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
  equal(sectionToggle(initialTree, "capabilities").props["aria-expanded"], true);
  equal(sectionToggle(initialTree, "organization").props["aria-expanded"], false);

  await clickApply(initialTree, 0, "applyButton");
  resetRender();
  equal(setupData.milestones[1].status, "completed");
  const midTree = expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
  equal(sectionToggle(midTree, "capabilities").props["aria-expanded"], true);
  equal(sectionToggle(midTree, "organization").props["aria-expanded"], false);
  const fldCard = findAll(midTree, (e) => e.type === "section" && e.props?.["aria-label"] === i18n.t("adminAssistant.changeSet.cardAria"))[1];
  equal(Boolean(find(fldCard, (e) => e.props?.children === i18n.t("adminAssistant.changeSet.applyButton"))), true);
  equal(Boolean(find(fldCard, (e) => e.props?.children === i18n.t("adminAssistant.changeSet.discardButton"))), true);

  await clickApply(midTree, 1, settleAction);
  resetRender();
  const doneTree = expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
  equal(sectionToggle(doneTree, "capabilities").props["aria-expanded"], false);
  equal(sectionToggle(doneTree, "organization").props["aria-expanded"], true);
};
await runCb3RefetchFlow("cs-tpl", "cs-fld", "discardButton");
await runCb3RefetchFlow("cs-tpl-2", "cs-fld-2", "applyButton");

// 7. M3 single-card atomic pilot team (roster + issue_accounts) shows OneTimeOutputCards, completes M3, expands M4; partial roster shows blockers.
serverSetupData = makeSetupM2("completed", "pending", "pending");
setupData = serverSetupData;
sessionMessages = [
  { role: "user", payload: { text: "roster only", page: "/admin/people?tab=roster" } },
  { role: "assistant", payload: { messages: [{ type: "admin_change_set", change_set: csMap["cs-roster-only"] }] } },
];
resetState();
await clickApply(expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" })), 0, "applyButton");
resetRender();
const m3BlockedTree = expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
equal(sectionToggle(m3BlockedTree, "organization").props["aria-expanded"], true);
equal(r(m3BlockedTree).includes("还有 4 名在职员工没有账号"), true);

completeCalls = [];
serverSetupData = makeSetupM2("completed", "pending", "pending");
setupData = serverSetupData;
sessionMessages = [
  { role: "user", payload: { text: "pilot team", page: "/admin/people?tab=roster" } },
  { role: "assistant", payload: { messages: [{ type: "admin_change_set", change_set: csMap["cs-pilot"] }] } },
];
resetState();
await clickApply(expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" })), 0, "applyButton");
resetRender();
await clickApply(expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" })), 0, "reconfirmButton");
resetRender();
const m3DoneTree = expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" }));
const m3DoneHtml = r(m3DoneTree);
equal(m3DoneHtml.includes(i18n.t("adminAssistant.changeSet.downloadAccounts")), true);
equal(m3DoneHtml.includes("已完成 3 / 4"), true);
equal(sectionToggle(m3DoneTree, "organization").props["aria-expanded"], false);
equal(sectionToggle(m3DoneTree, "governance").props["aria-expanded"], true);

// 8. M2 & M3 fromJira starters and non-advancing update_jira_connection card.
completeCalls = [];
serverSetupData = setupData = makeSetupM2("pending", "pending", "pending");
sessionMessages = [
  { role: "user", payload: { text: "from jira", page: "/admin/rules?tab=dictionary" } },
  { role: "assistant", payload: { messages: [{ type: "admin_change_set", change_set: csMap["cs-jira"] }, { type: "secret_input", change_set_id: "cs-jira", field: "secret" }] } },
];
resetState();
await clickApply(expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" })), 0, "applyButton");
resetRender();
deepEqual(completeCalls, []);
equal(sectionToggle(expand(OnboardingLaunchpad({ orgId: "o1", orgName: "星澜科技" })), "capabilities").props["aria-expanded"], true);
for (const [key, fn] of [["capabilities", "inspect_jira_capability_config"], ["organization", "inspect_jira_org_structure"]] as const) {
  const pod = EmbeddedAiPod({ orgId: "o1", milestoneKey: key, onApplied: async () => {} });
  find(pod, (e) => e.type === "button" && r(e).includes("Jira")).props.onClick();
  await Promise.resolve();
  equal(streamCalls.at(-1).body.text.includes(fn), true);
}

// 9. Mixed-card render check: EmbeddedAiPod strips mismatched Feishu secret_input from M3 view while keeping M4 & M2 Jira secret_input.
sessionMessages = [
  { role: "user", payload: { text: "mixed assistant reply", page: "/admin/assistant" } },
  {
    role: "assistant",
    payload: {
      messages: [
        { type: "text", text: "Mixed assistant summary" },
        { type: "admin_change_set", change_set: csMap["cs-pilot"] },
        { type: "admin_change_set", change_set: csMap["cs-im"] },
        { type: "secret_input", change_set_id: "cs-im", field: "app_secret", title: "Feishu App Secret" },
        { type: "admin_change_set", change_set: csMap["cs-jira"] },
        { type: "secret_input", change_set_id: "cs-jira", field: "secret", title: "Jira Token Secret" },
      ],
    },
  },
];
resetState();
const m3MixedHtml = r(EmbeddedAiPod({ orgId: "o1", milestoneKey: "organization", onApplied: async () => {} }));
equal(m3MixedHtml.includes("Mixed assistant summary"), true);
equal(m3MixedHtml.includes("Draft pilot"), true);
equal(m3MixedHtml.includes("Jira Token Secret"), true);
equal(m3MixedHtml.includes(i18n.t("adminAssistant.secretInput.appSecretTitle")), false);
const m4MixedHtml = r(EmbeddedAiPod({ orgId: "o1", milestoneKey: "governance", onApplied: async () => {} }));
equal(m4MixedHtml.includes(i18n.t("adminAssistant.secretInput.appSecretTitle")), true);
equal(m4MixedHtml.includes("Jira Token Secret"), false);
process.exit(0);`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
