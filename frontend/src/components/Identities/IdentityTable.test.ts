import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { describe, test } from "node:test"
import { resolveIdentitySource } from "./IdentityTable"

describe("IdentityTable and UnmatchedIdentities", () => {
  test("resolveIdentitySource keeps selection before load and falls back to all sources when missing", () => {
    for (const [sel, rows, loaded, expected] of [
      ["jira", [], false, "jira"],
      ["", [{ source: "csv" }], true, ""],
      ["jira", [{ source: "csv" }, { source: "jira" }], true, "jira"],
      ["jira", [{ source: "csv" }], true, ""],
      ["jira", [], true, ""],
    ] as const) {
      equal(resolveIdentitySource(sel, rows, loaded), expected)
    }
  })

  test("UnmatchedIdentities queries all sources by default and IdentityTable falls back when source is unavailable", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test";
import { deepEqual, equal } from "node:assert/strict";
const [R, RQ] = await Promise.all([import("react"), import("@tanstack/react-query")]);
let states = [], si = 0, queries = [];
const effects = [], reqs = [];
mock.module("react", () => ({ ...R, useState: (i) => { const x = si++; if (!(x in states)) states[x] = typeof i === "function" ? i() : i; return [states[x], (v) => { states[x] = typeof v === "function" ? v(states[x]) : v }]; }, useEffect: (fn) => effects.push(fn) }));
const csvRows = [{ id: "1", source: "csv", source_label: "CSV", external_id: "csv-1", record_count: 1 }];
mock.module("@tanstack/react-query", () => ({ ...RQ, useQueryClient: () => ({ invalidateQueries: async () => {} }), useQuery: (o) => { queries.push(o); if (o.queryKey[2] === "summary") return { isPending: false, isError: false, isSuccess: true, data: csvRows }; if (o.queryKey[2] === "unmatched-count") return { isPending: false, isError: false, isSuccess: true, data: 1 }; return { isPending: false, isError: false, isSuccess: true, data: { data: csvRows, count: 1 } }; }, useMutation: () => ({ isPending: false, isSuccess: false, error: null, reset: () => {}, mutate: () => {} }) }));
(await import("./src/client/index.ts")).ExternalIdentitiesService.identitiesGetIdentities = async (o) => { reqs.push(o); return { data: { data: csvRows, count: 1 } }; };
const i18n = (await import("./src/i18n/index.ts")).default;
await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
mock.module("@/components/AdminAssistant/usePageDraft", () => ({ usePageDraft: () => ({ draft: null, blocked: false, error: null }) }));
const [{ UnmatchedIdentities }, { IdentityTable }] = await Promise.all([import("./src/components/Identities/UnmatchedIdentities.tsx"), import("./src/components/Identities/IdentityTable.tsx")]);
const find = (n, p) => { if (!n || typeof n !== "object") return null; if (Array.isArray(n)) { for (const c of n) { const h = find(c, p); if (h) return h; } return null; } return p(n) ? n : find(n.props?.children, p); };
const txt = (n) => (n == null || typeof n === "boolean" ? "" : typeof n === "string" || typeof n === "number" ? String(n) : Array.isArray(n) ? n.map(txt).join("") : txt(n.props?.children));
const dlg = UnmatchedIdentities({ orgId: "o1", initiallyOpen: true });
await queries.find((q) => q.queryKey[2] === "unmatched-count").queryFn();
equal("source" in (reqs[0]?.query ?? {}), false);
equal(reqs[0]?.query?.status, "unlinked");
const dlgTxt = txt(dlg);
equal(dlgTxt.includes("1 个外部账号未匹配"), true);
equal(dlgTxt.includes("未匹配外部账号"), true);
equal(/jira/i.test(dlgTxt.split("部分外部账号")[0]), false);
equal(find(dlg, (n) => n.type === IdentityTable).props.initialSource, undefined);
states = []; si = 0; queries = []; reqs.length = 0; effects.length = 0;
const tbl = IdentityTable({ orgId: "o1", initialSource: "jira" });
equal(find(tbl, (n) => n.type === "select" && n.props?.["aria-label"] === i18n.t("sources.identities.table.sourceFilterAriaLabel")).props.value, "");
const pq = queries.find((q) => q.queryKey[2] === "unlinked");
deepEqual(pq.queryKey, ["identities", "o1", "unlinked", "", "", 0, undefined]);
await pq.queryFn();
equal(reqs[0].query.source, undefined);
for (const fn of effects) fn();
si = 0; queries = [];
IdentityTable({ orgId: "o1", initialSource: "jira" });
equal(queries.find((q) => q.queryKey[2] === "unlinked").queryKey[3], "");`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })

  test("unmatched count and title describe all sources in both locales", async () => {
    const { default: zh } = await import(
      "../../i18n/locales/zh-CN/sources.json"
    )
    const { default: en } = await import("../../i18n/locales/en/sources.json")
    // CSV-only: Jira=0, CSV=1, total=1.
    for (const messages of [zh, en]) {
      const copy = messages.identities.unmatched
      const text = copy.triggerCount.replace("{{count}}", "1")
      equal(text.includes("1"), true)
      equal(/jira/i.test(text), false)
      equal(/jira/i.test(copy.dialogTitle), false)
    }
  })
})
