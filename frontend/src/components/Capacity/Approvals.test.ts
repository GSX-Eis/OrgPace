import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { describe, test } from "node:test"

const frontendDir = path.resolve(import.meta.dirname, "../../..")

describe("Capacity Approvals NERE-2792", () => {
  test("approval needs the full authorized preview of every requested week, return stays usable", () => {
    const script = `import { mock } from "bun:test"; import { equal } from "node:assert/strict"; import { createElement } from "react"; import { renderToStaticMarkup } from "react-dom/server";
const R = await import("react"), tr = await import("react-i18next"), RQ = await import("@tanstack/react-query");
let q, note = "", roles = ["dept_manager"];
mock.module("react", () => ({ ...R, useState: (v) => [v === false ? true : v === "" ? note : v, () => {}] }));
mock.module("react-i18next", () => ({ ...tr, useTranslation: () => ({ t: (k) => k }) }));
mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ roles }) }));
mock.module("@tanstack/react-query", () => ({ ...RQ, useQuery: () => q, useQueryClient: () => ({}), useMutation: () => ({ isPending: false, mutate: () => { throw new Error("mutate called"); } }) }));
const { Approvals } = await import("./src/components/Capacity/Approvals.tsx");
const req = { id: "r1", employee_id: "e1", requested_percent: 85, reason: "UAT", start_week: "2027-02-01", end_week: "2027-02-08", status: "pending" };
const wk = (week_start, other_percent, platform_percent) => ({ week_start, other_percent, platform_percent });
const ok = (weeks, over = {}) => ({ isPending: false, isError: false, data: { request_id: "r1", employee_id: "e1", start_week: "2027-02-01", end_week: "2027-02-08", weeks, ...over } });
const html = (r = req) => renderToStaticMarkup(createElement(Approvals, { orgId: "o1", pendingWorkloads: [r] }));
const off = (h, label) => (h.split("<button").find((s) => s.includes(">" + label + "</button>")) ?? "").includes('disabled=""');
const APPROVE = "capacity.approvals.approve", RETURN = "capacity.approvals.return";
const two = (a, b) => [wk("2027-02-01", 35, a), wk("2027-02-08", 20, b)];
// Partial weeks (beyond the old 8-week cache): never approvable, even though 85 + 10 looks fine.
q = ok([wk("2027-02-01", 35, 10)]);
let h = html(); equal(off(h, APPROVE), true); equal(h.includes("capacity.approvals.baseUnavailable"), true);
// Preview of another request or another range is not this request's baseline.
q = ok(two(10, 10), { request_id: "other" }); equal(off(html(), APPROVE), true);
q = ok(two(10, 10), { end_week: "2027-02-15" }); equal(off(html(), APPROVE), true);
// Every week known: worst week 85 + 30 = 115 stays locked after confirming, 85 + 10 = 95 is approvable.
q = ok(two(10, 30)); h = html(); equal(off(h, APPROVE), true); equal(h.includes("reviews.gate.lockOverCap"), true);
q = ok(two(10, 10)); h = html(); equal(off(h, APPROVE), false); equal(h.includes("load-impact-bar"), true);
// Legacy request without weeks uses the single week the server resolved for it.
const legacy = { ...req, start_week: null, end_week: null };
q = ok([wk("2027-02-01", 35, 10)], { end_week: "2027-02-01" }); equal(off(html(legacy), APPROVE), false);
q = ok([]); equal(off(html(legacy), APPROVE), true);
// Loading, first failure and a failed refresh that keeps the cached data all lock approval.
q = { isPending: true, isError: false, data: undefined };
h = html(); equal(off(h, APPROVE), true); equal(h.includes("capacity.approvals.baseLoading"), true);
q = { isPending: false, isError: true, data: undefined };
h = html(); equal(off(h, APPROVE), true); equal(h.includes("capacity.approvals.baseUnavailable"), true); equal(h.includes("common.actions.retry"), true);
q = { ...ok(two(10, 10)), isError: true, error: new Error("refresh failed") };
h = html(); equal(off(h, APPROVE), true); equal(h.includes("common.actions.retry"), true); equal(h.includes("load-impact-bar"), false);
// Reporting-line delegate without the team matrix: the request-scoped preview alone allows approval (70 + 10 = 80).
roles = ["employee"];
const delegated = { ...req, requested_percent: 70, end_week: req.start_week, on_behalf_of_name: "原主管" };
q = ok([wk("2027-02-01", 30, 10)], { end_week: "2027-02-01" });
h = html(delegated); equal(h.includes("acting-for-badge"), true); equal(off(h, APPROVE), false);
q = { isPending: false, isError: true, error: { status: 403 }, data: undefined };
equal(off(html(delegated), APPROVE), true);
roles = ["dept_manager"];
// Return needs a real reason, even while the baseline is unavailable; blank reasons never reach mutate.
for (note of ["", "   \\n\\t "]) equal(off(html(), RETURN), true);
note = "reason"; equal(off(html(), RETURN), false);
process.exit(0);`
    const run = spawnSync("bun", ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(run.status, 0, `${run.stdout}\n${run.stderr}`)
  })
})
