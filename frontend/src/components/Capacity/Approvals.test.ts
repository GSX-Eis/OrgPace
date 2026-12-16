import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { describe, test } from "node:test"

const frontendDir = path.resolve(import.meta.dirname, "../../..")

describe("Capacity Approvals NERE-2792", () => {
  test("approval needs the full authorized preview of every requested week, return stays usable", () => {
    const script = `import { mock } from "bun:test"; import { equal } from "node:assert/strict"; import { createElement } from "react"; import { renderToStaticMarkup } from "react-dom/server";
const R = await import("react"), tr = await import("react-i18next"), RQ = await import("@tanstack/react-query"), GC = { ...(await import("./src/components/Reviews/GateControls.tsx")) }, RealCheck = GC.ConfirmApproveCheck;
let q, roles = ["dept_manager"], slots = [], idx = 0, gate = null;
// Hook slots persist across renders like real state: [0] return note, [1] the preview the approval tick belongs to.
mock.module("react", () => ({ ...R, useState: (init) => { const i = idx++; if (!(i in slots)) slots[i] = init; return [slots[i], (v) => { slots[i] = typeof v === "function" ? v(slots[i]) : v; }]; } }));
mock.module("react-i18next", () => ({ ...tr, useTranslation: () => ({ t: (k) => k }) }));
mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ roles }) }));
mock.module("@/components/Reviews/GateControls", () => ({ ...GC, ConfirmApproveCheck: (p) => { gate = p; return createElement(RealCheck, p); } }));
mock.module("@tanstack/react-query", () => ({ ...RQ, useQuery: () => q, useQueryClient: () => ({}), useMutation: () => ({ isPending: false, mutate: () => { throw new Error("mutate called"); } }) }));
const { Approvals } = await import("./src/components/Capacity/Approvals.tsx");
const req = { id: "r1", employee_id: "e1", requested_percent: 85, reason: "UAT", start_week: "2027-02-01", end_week: "2027-02-08", status: "pending" };
const wk = (week_start, other_percent, platform_percent) => ({ week_start, other_percent, platform_percent });
const ok = (weeks, over = {}) => ({ isPending: false, isError: false, data: { request_id: "r1", employee_id: "e1", start_week: "2027-02-01", end_week: "2027-02-08", weeks, ...over } });
const html = (r = req) => { idx = 0; gate = null; return renderToStaticMarkup(createElement(Approvals, { orgId: "o1", pendingWorkloads: [r] })); };
const fresh = () => { slots = []; };
const tick = (r = req) => { html(r); gate?.onChange(true); };
const off = (h, label) => (h.split("<button").find((s) => s.includes(">" + label + "</button>")) ?? "").includes('disabled=""');
const APPROVE = "capacity.approvals.approve", RETURN = "capacity.approvals.return";
const two = (a, b) => [wk("2027-02-01", 35, a), wk("2027-02-08", 20, b)];
// Partial weeks: never approvable, and there is no tick to give.
fresh(); q = ok([wk("2027-02-01", 35, 10)]);
let h = html(); equal(off(h, APPROVE), true); equal(h.includes("capacity.approvals.baseUnavailable"), true); equal(gate, null);
// Preview of another request or another range is not this request's baseline.
q = ok(two(10, 10), { request_id: "other" }); tick(); equal(off(html(), APPROVE), true);
q = ok(two(10, 10), { end_week: "2027-02-15" }); tick(); equal(off(html(), APPROVE), true);
// Every week known: 85 + 30 = 115 stays locked after the tick, 85 + 10 = 95 needs the tick first.
fresh(); q = ok(two(10, 30)); tick(); h = html(); equal(off(h, APPROVE), true); equal(h.includes("reviews.gate.lockOverCap"), true);
fresh(); q = ok(two(10, 10)); h = html(); equal(off(h, APPROVE), true); equal(h.includes("load-impact-bar"), true);
tick(); equal(off(html(), APPROVE), false);
// The tick cannot be given while the preview loads, and a new preview or a failed refresh voids it.
fresh(); q = { isPending: true, isError: false, data: undefined };
h = html(); equal(off(h, APPROVE), true); equal(h.includes("capacity.approvals.baseLoading"), true); equal(gate, null); equal(h.includes("approve-revoke-note"), true);
q = ok(two(10, 10)); tick(); equal(off(html(), APPROVE), false);
q = { ...q, isError: true }; h = html(); equal(off(h, APPROVE), true); equal(h.includes("common.actions.retry"), true); equal(h.includes("load-impact-bar"), false);
q = ok(two(15, 15)); equal(off(html(), APPROVE), true); tick(); equal(off(html(), APPROVE), false);
// A voided tick must not revive when the same preview comes back (failed refresh, changed preview, partial weeks).
for (const interrupted of [{ ...ok(two(10, 10)), isError: true }, ok(two(15, 15)), ok([wk("2027-02-01", 35, 10)])]) {
  fresh(); q = ok(two(10, 10)); tick(); equal(off(html(), APPROVE), false);
  q = interrupted; equal(off(html(), APPROVE), true);
  q = ok(two(10, 10)); equal(off(html(), APPROVE), true); equal(gate.checked, false);
  tick(); equal(off(html(), APPROVE), false);
}
// Every week of a 10-week request is needed (the old 8-week cache would have let these through).
const weeks = Array.from({ length: 10 }, (_, i) => wk(new Date(Date.UTC(2027, 1, 1 + 7 * i)).toISOString().slice(0, 10), 20, 10));
const bounds = { end_week: weeks[9].week_start }, ten = { ...req, ...bounds };
for (const [rows, locked] of [[weeks.slice(0, 9), true], [weeks.map((w, i) => (i === 8 ? { ...w, platform_percent: 30 } : w)), true], [weeks, false]]) {
  fresh(); q = ok(rows, bounds); tick(ten); equal(off(html(ten), APPROVE), locked);
}
// Legacy request without weeks uses the single week the server resolved for it.
const legacy = { ...req, start_week: null, end_week: null };
fresh(); q = ok([wk("2027-02-01", 35, 10)], { end_week: "2027-02-01" }); tick(legacy); equal(off(html(legacy), APPROVE), false);
fresh(); q = ok([]); tick(legacy); equal(off(html(legacy), APPROVE), true);
// First failure: locked, with a retry.
fresh(); q = { isPending: false, isError: true, data: undefined };
h = html(); equal(off(h, APPROVE), true); equal(h.includes("capacity.approvals.baseUnavailable"), true); equal(h.includes("common.actions.retry"), true);
// Reporting-line delegate without the team matrix: the request-scoped preview alone allows approval (70 + 10 = 80).
roles = ["employee"]; fresh();
const delegated = { ...req, requested_percent: 70, end_week: req.start_week, on_behalf_of_name: "原主管" };
q = ok([wk("2027-02-01", 30, 10)], { end_week: "2027-02-01" });
tick(delegated); h = html(delegated); equal(h.includes("acting-for-badge"), true); equal(off(h, APPROVE), false);
q = { isPending: false, isError: true, error: { status: 403 }, data: undefined }; equal(off(html(delegated), APPROVE), true);
roles = ["dept_manager"];
// Return needs a real reason, even while the baseline is unavailable; blank reasons never reach mutate.
for (const note of ["", "   \\n\\t "]) { fresh(); html(); slots[0] = note; equal(off(html(), RETURN), true); }
fresh(); html(); slots[0] = "reason"; equal(off(html(), RETURN), false);
process.exit(0);`
    const run = spawnSync("bun", ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(run.status, 0, `${run.stdout}\n${run.stderr}`)
  })
})
