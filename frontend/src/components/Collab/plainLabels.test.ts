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
  patchOpSummary,
  relationLabel,
} from "./plainLabels"

const FORBIDDEN_TERMS =
  /\b(WorldGraph|GraphPatch|RelationEdge|CommitmentEdge|WorkNode|SchedulingCore)\b/i
const ENUM_KEYS: CollabLabelKey[] = [
  "propose",
  "adjust",
  "feedback_response",
  "cancel",
  "pending",
  "committed",
  "failed",
  "withdrawn",
  "goal_owner",
  "self_consent",
  "manager_of_person",
  "approved",
  "rejected",
  "not_reached",
  "draft",
  "active",
  "completed",
  "cancelled",
  "execution",
  "co_design",
  "review_mentoring",
  "verification",
  "open",
  "in_progress",
  "done",
  "no_tasks",
  "on_track",
  "tasks_done",
  "overdue",
  "handed_over",
  "status_unknown",
]
const OPS: Record<string, unknown>[] = [
  {
    op: "add_work",
    work: {
      title: "API",
      window_start: "2026-12-01",
      window_end: "2026-12-05",
    },
  },
  { op: "remove_work" },
  { op: "split_work", new_works: [{}, {}] },
  {
    op: "merge_works",
    source_work_ids: ["w1", "w2"],
    merged_work: { title: "M" },
  },
  { op: "shift_work_window", delta_days: 3 },
  {
    op: "add_relation",
    relation: { relation_type: "work_dependency", kind: "finish_to_start" },
  },
  {
    op: "add_relation",
    relation: { relation_type: "person_collaboration", kind: "mentor_review" },
  },
  { op: "remove_relation" },
  { op: "upsert_commitment", commitment: { allocation_percent: 40 } },
  { op: "upsert_commitment", commitment: { person_redacted: true } },
  { op: "remove_commitment" },
  { op: "inject_rt_feedback", kind: "leave" },
  { op: "inject_rt_feedback", kind: "load_change" },
  { op: "inject_rt_feedback", kind: "work_delay", delay_days: 2 },
  { op: "inject_rt_feedback", kind: "person_offboard" },
  { op: "patch_meta", note: "Sync" },
  { op: "patch_meta", note_redacted: true },
  { op: "unknown", redacted: true },
]

afterEach(async () => {
  await setLocale("zh-CN", { invalidate: false })
})

describe("plainLabels and bilingual collab dictionary", () => {
  test("maps all enums and ops to plain language without graph jargon in zh-CN and en", async () => {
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
        ...OPS.map(patchOpSummary),
      ]
      for (const text of outputs) {
        assert.ok(text.trim().length > 0)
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
      assert.equal(
        collabLabel("mentor_review"),
        locale === "zh-CN" ? "老带新结对建议" : "Mentoring pairing suggestion",
      )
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
})
