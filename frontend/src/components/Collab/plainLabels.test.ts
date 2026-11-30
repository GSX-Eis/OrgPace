import assert from "node:assert/strict"
import fs from "node:fs"
import path from "node:path"
import { afterEach, describe, test } from "node:test"
import { setLocale } from "@/i18n"
import { checkI18n } from "../../../scripts/check-i18n"
import {
  approvalDecisionLabel,
  type CollabLabelKey,
  collabLabel,
  patchFailReasonText,
  patchOpSummary,
  relationLabel,
  visibleRejectionReason,
} from "./plainLabels"

const FORBIDDEN_TERMS =
  /\b(WorldGraph|GraphPatch|RelationEdge|CommitmentEdge|WorkNode|SchedulingCore)\b/i
const ENUM_KEYS = (
  "propose adjust feedback_response cancel pending committed failed withdrawn " +
  "goal_owner self_consent manager_of_person approved rejected not_reached " +
  "draft active completed cancelled execution co_design review_mentoring " +
  "verification open in_progress done no_tasks on_track tasks_done overdue " +
  "handed_over status_unknown finish_to_start start_to_start co_create " +
  "mentor_review handoff parallel"
).split(" ") as CollabLabelKey[]
const OP_CASES: [Record<string, unknown>, string?, string?][] = [
  [
    {
      op: "add_work",
      work: {
        title: "API",
        window_start: "2026-12-01",
        window_end: "2026-12-05",
      },
    },
    "新增工作项「API」（2026-12-01 至 2026-12-05）",
    'Add work item "API" (2026-12-01 to 2026-12-05)',
  ],
  [{ op: "remove_work" }],
  [{ op: "split_work", new_works: [{}, {}] }],
  [
    {
      op: "merge_works",
      source_work_ids: ["w1", "w2"],
      merged_work: { title: "M" },
    },
  ],
  [
    { op: "shift_work_window", delta_days: -3 },
    "调整工作时间窗（移动 -3 天）",
    "Shift work window (-3 day(s))",
  ],
  [
    {
      op: "add_relation",
      relation: { relation_type: "work_dependency", kind: "finish_to_start" },
    },
  ],
  [
    {
      op: "add_relation",
      relation: {
        relation_type: "person_collaboration",
        kind: "mentor_review",
      },
    },
  ],
  [{ op: "remove_relation" }],
  [
    { op: "upsert_commitment", commitment: { allocation_percent: 40 } },
    "发起协作邀请（投入 40%）",
    "Collaboration invitation (40% allocation)",
  ],
  [
    { op: "upsert_commitment", commitment: { person_redacted: true } },
    "发起协作邀请（跨部门成员已脱敏）",
    "Collaboration invitation (cross-department member redacted)",
  ],
  [{ op: "remove_commitment" }],
  [{ op: "inject_rt_feedback", kind: "leave" }],
  [{ op: "inject_rt_feedback", kind: "load_change" }],
  [
    { op: "inject_rt_feedback", kind: "work_delay", delay_days: 2 },
    "延期影响提示（2 天）",
    "Delay impact notice (2 day(s))",
  ],
  [{ op: "inject_rt_feedback", kind: "person_offboard" }],
  [{ op: "patch_meta", note: "Sync" }],
  [{ op: "patch_meta", note_redacted: true }],
  [{ op: "unknown", redacted: true }],
]

afterEach(async () => {
  await setLocale("zh-CN", { invalidate: false })
})

describe("plainLabels and bilingual collab dictionary", () => {
  test("maps all enums and ops to real bilingual copy without raw keys or graph jargon", async () => {
    for (const locale of ["zh-CN", "en"] as const) {
      await setLocale(locale, { invalidate: false })
      const outputs = [
        ...ENUM_KEYS.map(collabLabel),
        approvalDecisionLabel("rejected", true),
        relationLabel({
          relation_kind: "work_dependency",
          dependency_kind: "finish_to_start",
        }),
        relationLabel({
          relation_kind: "person_collaboration",
          collaboration_kind: "mentor_review",
        }),
        ...OP_CASES.map(([op]) => patchOpSummary(op)),
      ]
      for (const text of outputs) {
        assert.ok(text.trim().length > 0)
        assert.equal(text.includes("collab."), false)
        assert.equal(FORBIDDEN_TERMS.test(text), false)
      }
      assert.equal(
        approvalDecisionLabel("rejected", true),
        locale === "zh-CN" ? "未达成" : "Not reached",
      )
      assert.equal(
        collabLabel("propose"),
        locale === "zh-CN" ? "协作邀请" : "Collaboration Invitation",
      )
      assert.equal(
        collabLabel("adjust"),
        locale === "zh-CN" ? "负荷调整" : "Workload Adjustment",
      )
      assert.equal(
        collabLabel("feedback_response"),
        locale === "zh-CN" ? "延期影响提示" : "Delay Impact Notice",
      )
      for (const [op, zh, en] of OP_CASES) {
        if (zh && en)
          assert.equal(patchOpSummary(op), locale === "zh-CN" ? zh : en)
      }
    }
  })

  test("relation labels render real bilingual copy", async () => {
    for (const [locale, start, handoff, coCreate, parallel] of [
      ["zh-CN", "同步开始", "交接协同", "联合共创", "并行协作"],
      [
        "en",
        "Start together",
        "Handoff",
        "Co-creation",
        "Parallel collaboration",
      ],
    ] as const) {
      await setLocale(locale, { invalidate: false })
      assert.equal(collabLabel("start_to_start"), start)
      assert.equal(collabLabel("handoff"), handoff)
      assert.equal(collabLabel("co_create"), coCreate)
      assert.equal(collabLabel("parallel"), parallel)
    }
  })

  test("collab locales pass check-i18n with zero graph-theory terms", () => {
    const dir = path.resolve(import.meta.dirname, "../../i18n/locales")
    for (const loc of ["zh-CN", "en"] as const) {
      const text = fs.readFileSync(path.join(dir, loc, "collab.json"), "utf-8")
      assert.equal(FORBIDDEN_TERMS.test(text), false)
    }
    assert.deepEqual(checkI18n().errors, [])
  })

  test("reject privacy notice and redacted rejection labels match exact bilingual contract", async () => {
    const { default: i18n } = await import("@/i18n")
    const dir = path.resolve(import.meta.dirname, "../../i18n/locales")
    const expectedNotice = {
      "zh-CN": "拒绝理由仅本人可见，不会写入画像或用于考核",
      en: "Your reason is visible only to you and will never be added to your profile or used for evaluation.",
    } as const
    for (const locale of ["zh-CN", "en"] as const) {
      await setLocale(locale, { invalidate: false })
      const dict = JSON.parse(
        fs.readFileSync(path.join(dir, locale, "collab.json"), "utf-8"),
      ) as Record<string, unknown>
      assert.equal(dict.rejectPrivacyNotice, expectedNotice[locale])
      assert.equal(i18n.t("collab.rejectPrivacyNotice"), expectedNotice[locale])
      const notReached = locale === "zh-CN" ? "未达成" : "Not reached"
      assert.equal(approvalDecisionLabel("not_reached", false), notReached)
      assert.equal(approvalDecisionLabel("rejected", true), notReached)
      assert.equal(
        patchFailReasonText("not_reached", (k) => i18n.t(k)),
        notReached,
      )
      assert.equal(
        patchFailReasonText("expired", (k) => i18n.t(k)),
        locale === "zh-CN" ? "已过期" : "Expired",
      )
      assert.equal(
        patchFailReasonText("over_regular_cap", (k) => i18n.t(k)),
        locale === "zh-CN" ? "未生效" : "Not Applied",
      )
    }
    assert.equal(
      visibleRejectionReason({
        decision: "not_reached",
        is_redacted: true,
        reason: "secret",
      }),
      null,
    )
    assert.equal(
      visibleRejectionReason({
        decision: "rejected",
        is_redacted: true,
        reason: "secret",
      }),
      null,
    )
    assert.equal(
      visibleRejectionReason({
        decision: "not_reached",
        is_redacted: false,
        reason: "secret",
      }),
      null,
    )
    assert.equal(
      visibleRejectionReason({
        decision: "rejected",
        is_redacted: false,
        reason: "  Busy  ",
      }),
      "Busy",
    )
    assert.equal(
      visibleRejectionReason({
        decision: "rejected",
        is_redacted: false,
        reason: "   ",
      }),
      null,
    )
  })
})
