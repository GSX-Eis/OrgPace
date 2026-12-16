import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { test } from "node:test"

const frontendDir = path.resolve(import.meta.dirname, "../../..")

test("NERE-2781: drawer keeps one confirmation per reviewed object and never decides on open/switch", () => {
  const script = `import { mock } from "bun:test"; import { equal } from "node:assert/strict";
const R = await import("react"); let si = 0; const st = [];
mock.module("react", () => ({ ...R, useState: (v) => { const i = si++; if (!(i in st)) st[i] = typeof v === "function" ? v() : v; return [st[i], (n) => { st[i] = n; }]; } }));
const RI = await import("react-i18next"); mock.module("react-i18next", () => ({ ...RI, useTranslation: () => ({ t: (k) => k }) }));
const { DrawerBody } = await import("./src/components/Reviews/ApprovalReviewDrawer.tsx");
const calls = { approve: 0, reject: 0 };
const render = (key, load, extra = {}) => { si = 0; return DrawerBody({ requestKey: key, load, onApprove: () => calls.approve++, onReject: () => calls.reject++, ...extra }); };
const find = (n, pred) => { if (!n || typeof n !== "object") return null; if (Array.isArray(n)) { for (const c of n) { const r = find(c, pred); if (r) return r; } return null; } if (pred(n)) return n; return find(n.props?.children, pred); };
const approve = (t) => find(t, (n) => n.props?.["data-testid"] === "drawer-approve-btn");
const tick = (t) => find(t, (n) => n.type?.name === "ConfirmApproveCheck").props.onChange(true);
equal(approve(render("a", { before: 40, after: 60 })).props.disabled, true);
tick(render("a", { before: 40, after: 60 }));
equal(approve(render("a", { before: 40, after: 60 })).props.disabled, false);
equal(approve(render("b", { before: 40, after: 85 })).props.disabled, true);
equal(approve(render("a", { before: 40, after: 60 })).props.disabled, true);
tick(render("c", { before: 40, after: 105 }));
equal(approve(render("c", { before: 40, after: 105 })).props.disabled, true);
tick(render("d", { before: 40, after: 60 }, { ownRequest: true }));
equal(approve(render("d", { before: 40, after: 60 }, { ownRequest: true })).props.disabled, true);
equal(calls.approve + calls.reject, 0);`
  const res = spawnSync(process.execPath, ["-e", script], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(res.status, 0, res.stderr || res.stdout)
})
