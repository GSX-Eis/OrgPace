import { deepEqual, equal } from "node:assert/strict"
import { afterEach, describe, test } from "node:test"
import { AxiosError, AxiosHeaders } from "axios"
import i18n, { setLocale } from "@/i18n"
import { Route } from "@/routes/_layout/collab"
import * as A from "./CollabApprovalPanel"
import * as W from "./CollabWorkbench"

const wf = "window_start=2026-12-01&window_end=2026-12-08"
const fd = (q: string) => {
  const f = new FormData()
  for (const [k, v] of new URLSearchParams(q)) f.set(k, v)
  return f
}
const err = (codes: string[]) =>
  new AxiosError("e", undefined, undefined, undefined, {
    status: 409,
    statusText: "",
    headers: new AxiosHeaders(),
    config: { headers: new AxiosHeaders() },
    data: { detail: { message: "Patch payload or scope is invalid", codes } },
  })
afterEach(() => setLocale("zh-CN", { invalidate: false }))

describe("CollabWorkbench", () => {
  test("URL params, payloads, and randomUUID fallback", () => {
    const v = Route.options.validateSearch as (x: unknown) => unknown
    const s = { goal: "g", tab: "workload", patch: "p" }
    deepEqual([v(s), v({ goal: "g", tab: "x", patch: "" })], [s, { goal: "g" }])
    const gs = [{ id: "1" }, { id: "2" }]
    const [rt, rg] = [W.resolveTab, W.resolveGoalId]
    equal(rt("dependency", "p"), "dependency")
    equal(rt(undefined, "p"), "approvals")
    equal(rt(), "schedule")
    deepEqual([rg(gs, "2"), rg(gs, "x"), rg([], "1")], ["2", "1", undefined])
    deepEqual(W.collabKeys.goals("o"), ["collab", "o", "goals"])
    const g = W.buildGoalInput(fd("title= Q1 &target_start=2026-12-01"))
    deepEqual([g.title, g.context_department_id, g.priority], ["Q1", null, 0])
    const p = W.buildAddWorkInput("g", fd(`title=A&${wf}`), "co_design", "w")
    const op = p.ops[0] as { op: string; work: Record<string, unknown> }
    deepEqual(
      [p.goal_id, op.op, op.work.work_kind],
      ["g", "add_work", "co_design"],
    )
    equal(op.work.allocation_percent, 50)
    const d = Object.getOwnPropertyDescriptor(crypto, "randomUUID")
    Object.defineProperty(crypto, "randomUUID", {
      value: undefined,
      configurable: true,
    })
    try {
      const m = W.buildAddWorkInput("g", fd(`title=M&${wf}`), "execution")
      const id = (m.ops[0] as { work: { work_id: string } }).work.work_id
      equal(typeof id === "string" && id.length > 0, true)
    } finally {
      d
        ? Object.defineProperty(crypto, "randomUUID", d)
        : Reflect.deleteProperty(crypto, "randomUUID")
    }
  })

  test("bilingual date-order check, localized 409 error, and retry", async () => {
    for (const loc of ["zh-CN", "en"] as const) {
      await setLocale(loc, { invalidate: false })
      const t = (k: string) => i18n.t(k)
      let shown: string | null = null
      let resets = 0
      let sent = 0
      const m = { reset: () => resets++, mutate: () => sent++ }
      const setErr = (e: string | null) => {
        shown = e
      }
      const run = (q: string) =>
        W.submitCollabForm(fd(q), ["window_start", "window_end"], t, m, setErr)
      run("window_start=2026-12-08&window_end=2026-12-01")
      deepEqual([shown, resets, sent], [t("collab.errDateOrder"), 1, 0])
      run(wf)
      deepEqual([shown, sent], [null, 1])
      const rej = W.collabErrorMessage(err(["patch_invalid"]), t)
      equal(rej, t("collab.errInvalid"))
      equal(rej?.includes("Patch payload"), false)
      if (loc === "zh-CN") equal(/[A-Za-z]/.test(rej ?? ""), false)
      equal(W.collabErrorMessage(err(["weird"]), t), t("common.errors.http409"))
      run(`${wf}&note=retry`)
      deepEqual([shown, sent, W.collabErrorMessage(null, t)], [null, 2, null])
    }
  })

  test("approval partitioning and done-commitment feedback filtering", () => {
    const base = {
      goal_id: "g1",
      kind: "propose" as const,
      status: "pending" as const,
      base_revision: 1,
      created_at: "2026-12-01T00:00:00Z",
    }
    const patches = [
      { ...base, id: "p1", proposed_by_user_id: "u2" },
      { ...base, id: "p2", proposed_by_user_id: "u1" },
      {
        ...base,
        id: "p3",
        proposed_by_user_id: "u3",
        status: "failed" as const,
      },
    ]
    const parts = A.partitionPatches([patches[0]], patches, "u1")
    deepEqual(
      [
        parts.pending.map((p) => p.id),
        parts.proposed.map((p) => p.id),
        parts.other.map((p) => p.id),
      ],
      [["p1"], ["p2"], ["p3"]],
    )

    const cmts = [
      { id: "c1", work_id: "w1", employee_id: "e2", status: "done" as const },
      { id: "c2", work_id: "w1", employee_id: "e1", status: "done" as const },
      { id: "c3", work_id: "w1", employee_id: "e2", status: "active" as const },
      {
        id: "c4",
        work_id: "w1",
        employee_id: "e3",
        status: "done" as const,
        person_redacted: true,
      },
      { work_id: "w1", employee_id: "e2", status: "done" as const },
    ]
    deepEqual(
      A.filterFeedbackCommitments(cmts, true, "e1").map((c) => c.id),
      ["c1"],
    )
    deepEqual(A.filterFeedbackCommitments(cmts, false, "e1"), [])
    deepEqual(
      A.extractWorkCapabilityKeys(
        [
          {
            id: "w1",
            title: "W1",
            window_start: "2026-12-01",
            window_end: "2026-12-05",
            work_kind: "execution",
            status: "done",
            required_capabilities: [{ key: "python" }, { key: "sql" }],
          },
        ],
        "w1",
      ),
      ["python", "sql"],
    )
  })
})
