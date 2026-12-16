import assert from "node:assert/strict"
import fs from "node:fs"
import path from "node:path"
import { afterEach, describe, test } from "node:test"
import { setLocale } from "@/i18n"
import { checkI18n } from "../../../scripts/check-i18n"
import { RAW_KEY_RE } from "../../../tests/utils/copy"
import {
  approvalDecisionLabel,
  type CollabLabelKey,
  collabLabel,
  hasRedactedOp,
  patchFailReasonText,
  patchOpSummary,
  patchWorkTitles,
  rejectionReasonEntry,
  relationLabel,
  roleInWorkLabel,
  safePersonName,
  safeTitle,
  scheduleSpan,
  spanOffsets,
  visibleRejectionReason,
  weekQuotaMetrics,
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
    "发起协作邀请（分配 40%）",
    "Collaboration invitation (40% allocation)",
  ],
  [
    { op: "upsert_commitment", commitment: { person_redacted: true } },
    "发起协作邀请（其他部门的细节已隐藏）",
    "Collaboration invitation (other department details hidden)",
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

  test("safePersonName, roleInWorkLabel, scheduleSpan, spanOffsets, and weekQuotaMetrics enforce redaction, roles, and quota math", async () => {
    for (const loc of ["zh-CN", "en"] as const) {
      await setLocale(loc, { invalidate: false })
      const names = { "u-1": "Alice" }
      assert.equal(safePersonName("u-1", names), "Alice")
      assert.equal(
        safePersonName("redacted", names),
        loc === "zh-CN"
          ? "其他部门员工（细节已隐藏）"
          : "Other department employee (details hidden)",
      )
      assert.equal(
        safePersonName("u-hidden", names),
        loc === "zh-CN"
          ? "其他部门员工（细节已隐藏）"
          : "Other department employee (details hidden)",
      )
      assert.equal(
        roleInWorkLabel("execution"),
        loc === "zh-CN" ? "独立负责" : "Independent Lead",
      )
      assert.equal(
        roleInWorkLabel("co_design"),
        loc === "zh-CN" ? "联合共创" : "Co-creation",
      )
      assert.equal(
        roleInWorkLabel("co_create"),
        loc === "zh-CN" ? "联合共创" : "Co-creation",
      )
      assert.equal(
        roleInWorkLabel("mentor_review"),
        loc === "zh-CN" ? "指导 Review" : "Mentor Review",
      )
    }
    assert.equal(safeTitle("w-1", { "w-1": "API" }, "Fallback"), "API")
    assert.equal(safeTitle("w-x", { "w-1": "API" }, "Fallback"), "Fallback")
    const gs = scheduleSpan({
      goal_id: "g1",
      target_start: "2026-12-01",
      target_end: "2026-12-10",
      milestone_start: "2026-12-01",
      milestone_end: "2026-12-12",
      projected_delivery_date: "2026-12-12",
      works: [],
    })
    assert.deepEqual(gs, {
      minMs: Date.parse("2026-12-01"),
      spanMs: 12 * 86_400_000,
    })
    const span = spanOffsets(
      "2026-12-01",
      "2026-12-02",
      Date.parse("2026-12-01"),
      4 * 86_400_000,
    )
    assert.deepEqual(span, { leftPct: 0, widthPct: 50 })
  })

  test("gantt offsets stay inside the displayed calendar", () => {
    const start = Date.parse("2026-12-01")
    const total = 100 * 86_400_000
    const last = spanOffsets("2027-03-10", "2027-03-10", start, total)
    assert.ok(last.widthPct > 0)
    assert.ok(last.leftPct + last.widthPct <= 100)
    assert.equal(
      spanOffsets("2027-03-11", "2027-03-12", start, total).widthPct,
      0,
    )
  })

  test("zero elastic use stays zero when regular capacity is exceeded", () => {
    const base = {
      person_id: "p",
      week_start: "2026-11-30",
      regular_used_percent: 70,
      total_load_percent: 110,
      regular_cap_percent: 70,
      elastic_cap_percent: 100,
      free_regular_percent: 0,
      is_overloaded: true,
      is_insufficient_data: false,
      used_forecast: false,
      committed_work_percent: 110,
      work_loads: [],
    }
    for (const used of [0, 30]) {
      const m = weekQuotaMetrics({ ...base, elastic_used_percent: used })
      assert.deepEqual(m, {
        elCap: 30,
        elUsed: used,
        regPct: 100,
        elPct: (used / 30) * 100,
      })
    }
  })

  test("privacy notice, redacted labels, and reason attribution match contract", async () => {
    const { default: i18n } = await import("@/i18n")
    const notice = {
      "zh-CN": "拒绝理由仅对申请人/被邀请员工可见，不写入能力画像或考核",
      en: "The reason is visible only to the requester or invited employee and is never written to a capability profile or evaluation.",
    } as const
    for (const loc of ["zh-CN", "en"] as const) {
      await setLocale(loc, { invalidate: false })
      const nr = loc === "zh-CN" ? "未达成" : "Not reached"
      assert.equal(i18n.t("reviews.gate.rejectPrivacy"), notice[loc])
      assert.equal(approvalDecisionLabel("not_reached", false), nr)
      assert.equal(approvalDecisionLabel("rejected", true), nr)
      assert.equal(
        patchFailReasonText("not_reached", (k) => i18n.t(k)),
        nr,
      )
      assert.equal(
        patchFailReasonText("expired", (k) => i18n.t(k)),
        loc === "zh-CN" ? "已过期" : "Expired",
      )
      assert.equal(
        patchFailReasonText("over_regular_cap", (k) => i18n.t(k)),
        loc === "zh-CN" ? "未生效" : "Not Applied",
      )
    }
    for (const [d, red, r, uid, exp] of [
      ["not_reached", true, "s", "u2", null],
      ["rejected", true, "s", "u2", null],
      ["rejected", false, " ", "u1", null],
      [
        "rejected",
        false,
        "Busy",
        "u1",
        { key: "collab.myRejectionReason", reason: "Busy" },
      ],
      [
        "rejected",
        false,
        "Scope",
        "u2",
        { key: "collab.otherRejectionReason", reason: "Scope" },
      ],
    ] as const) {
      assert.equal(
        visibleRejectionReason({ decision: d, is_redacted: red, reason: r }),
        exp?.reason ?? null,
      )
      assert.deepEqual(
        rejectionReasonEntry(
          { decision: d, is_redacted: red, reason: r, approver_user_id: uid },
          "u1",
        ),
        exp,
      )
    }
  })

  test("raw key detection covers all resource namespaces", () => {
    const zhDir = path.resolve(import.meta.dirname, "../../i18n/locales/zh-CN")
    const namespaces = fs
      .readdirSync(zhDir)
      .filter((f) => f.endsWith(".json"))
      .map((f) => f.slice(0, -5))
    const cases: [string, boolean][] = [
      ["settings.password.title", true],
      ["collab.goalWindow", true],
      ["capacity.Include 30%", false],
      ...namespaces.map((ns): [string, boolean] => [`${ns}.sampleKey`, true]),
    ]
    for (const [sample, expected] of cases) {
      assert.equal(RAW_KEY_RE.test(sample), expected, sample)
    }
  })

  test("CB4: patchOpSummary shows commitment facts and redaction", async () => {
    type R = Record<string, unknown>
    const names = { p1: "Bob", p2: "Alice" }
    const ctx = { workTitles: { w1: "API", w2: "QA" }, personNames: names }
    const say = (op: R) => patchOpSummary(op, ctx)
    const h = (s: string, k: string) => assert.equal(s.includes(k), true)
    const c = { person_id: "p1", allocation_percent: 40 }
    const u = (work_id: string, start_date: string, end_date: string, o?: R) =>
      say({
        op: "upsert_commitment",
        commitment: { ...c, work_id, start_date, end_date, ...o },
      })
    for (const loc of ["zh-CN", "en"] as const) {
      await setLocale(loc, { invalidate: false })
      const a = u("w1", "2026-12-01", "2026-12-05", { person_name: "Bob" })
      const b = u("w2", "2026-12-08", "2026-12-12", {
        role_in_work: "co_design",
      })
      const r = u("w1", "2026-12-01", "2026-12-05", { person_redacted: true })
      assert.notEqual(a, b)
      for (const k of ["Bob", "40%", "API", "2026-12-01"]) h(a, k)
      for (const k of ["Bob", "40%", "QA", "2026-12-08", "2026-12-12"]) h(b, k)
      h(r, "API")
      assert.equal(r.includes("40%"), false)
      h(say({ op: "remove_work", work_id: "w1" }), "API")
      h(say({ op: "shift_work_window", work_id: "w2", delta_days: 3 }), "QA")
      h(say({ op: "split_work", source_work_id: "w1" }), "API")
      h(say({ op: "merge_works", source_work_ids: ["w1", "w2"] }), "API + QA")
      const wd = {
        relation_type: "work_dependency",
        source_id: "w1",
        target_id: "w2",
      }
      const pc = {
        relation_type: "person_collaboration",
        source_id: "p2",
        target_id: "redacted",
        person_redacted: true,
      }
      h(say({ op: "add_relation", relation: wd }), "API → QA")
      h(say({ op: "add_relation", relation: pc }), "Alice")
    }
    const wt = patchWorkTitles([
      { op: "add_work", work: { work_id: "1", title: "A" } },
      { op: "split_work", new_works: [{ work_id: "2", title: "B" }] },
      { op: "merge_works", merged_work: { work_id: "3", title: "C" } },
      { op: "add_work", redacted: true, work: { work_id: "4", title: "X" } },
    ])
    assert.deepEqual(wt, { 1: "A", 2: "B", 3: "C" })
    const hr = hasRedactedOp({ new_commitments: [{ person_redacted: true }] })
    assert.equal(hr, true)
  })
})
