import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { describe, test } from "node:test"

const frontendDir = path.resolve(import.meta.dirname, "../../..")

describe("Capacity Approvals NERE-2790", () => {
  test("approval needs the full authorized load baseline of every requested week, return stays usable", () => {
    const script = `import { mock } from "bun:test"; import { equal } from "node:assert/strict"; import { createElement } from "react"; import { renderToStaticMarkup } from "react-dom/server";
const R = await import("react"), tr = await import("react-i18next"), RQ = await import("@tanstack/react-query");
let q, note = "";
mock.module("react", () => ({ ...R, useState: (v) => [v === false ? true : v === "" ? note : v, () => {}] }));
mock.module("react-i18next", () => ({ ...tr, useTranslation: () => ({ t: (k) => k }) }));
mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ roles: ["dept_manager"] }) }));
mock.module("@tanstack/react-query", () => ({ ...RQ, useQuery: () => q, useQueryClient: () => ({}), useMutation: () => ({ isPending: false, mutate: () => { throw new Error("mutate called"); } }) }));
const { Approvals } = await import("./src/components/Capacity/Approvals.tsx");
const req = { id: "r1", employee_id: "e1", requested_percent: 85, reason: "UAT", start_week: "2027-02-01", end_week: "2027-02-08", status: "pending" };
const wk = (week_start, other_percent, platform_percent) => ({ week_start, other_percent, platform_percent });
const ok = (weeks) => ({ isPending: false, isError: false, data: { data: [{ employee_id: "e1", weeks }] } });
const html = (r = req) => renderToStaticMarkup(createElement(Approvals, { orgId: "o1", pendingWorkloads: [r] }));
const off = (h, label) => (h.split("<button").find((s) => s.includes(">" + label + "</button>")) ?? "").includes('disabled=""');
const APPROVE = "capacity.approvals.approve", RETURN = "capacity.approvals.return";
// The 8-week cache misses the last requested week: never approvable on partial data.
q = ok([wk("2027-02-01", 35, 10)]);
let h = html(); equal(off(h, APPROVE), true); equal(h.includes("capacity.approvals.baseUnavailable"), true);
// Both weeks known: the worst week (85 + 30) is over 100, so it stays locked even when confirmed.
q = ok([wk("2027-02-01", 35, 10), wk("2027-02-08", 20, 30)]);
h = html(); equal(off(h, APPROVE), true); equal(h.includes("reviews.gate.lockOverCap"), true);
q = ok([wk("2027-02-01", 35, 10), wk("2027-02-08", 20, 10)]);
equal(off(html(), APPROVE), false);
// Legacy request without weeks uses the current (first) week; a missing row is no baseline.
equal(off(html({ ...req, start_week: null, end_week: null }), APPROVE), false);
q = { isPending: false, isError: false, data: { data: [] } };
equal(off(html(), APPROVE), true);
// Loading and failed baselines keep approval locked and say so.
q = { isPending: true, isError: false, data: undefined };
h = html(); equal(off(h, APPROVE), true); equal(h.includes("capacity.approvals.baseLoading"), true);
q = { isPending: false, isError: true, data: undefined };
h = html(); equal(off(h, APPROVE), true); equal(h.includes("capacity.approvals.baseUnavailable"), true);
// Return needs a real reason, even while the baseline is unavailable.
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
