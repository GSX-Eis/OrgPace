import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { afterEach, describe, test } from "node:test"
import i18n, { setLocale } from "@/i18n"

afterEach(() => setLocale("zh-CN", { invalidate: false }))

describe("Onboarding manual fallback forms", () => {
  test("bilingual setup.onboarding.dictionary keys exist in zh-CN and en", async () => {
    for (const loc of ["zh-CN", "en"] as const) {
      await setLocale(loc, { invalidate: false })
      for (const k of [
        "setup.onboarding.dictionary.templateLabel",
        "setup.onboarding.dictionary.saveButton",
      ]) {
        const val = i18n.t(k)
        equal(Boolean(val) && val !== k, true, `${loc} missing ${k}`)
      }
    }
  })

  test("ManualDictionaryForm loads 11 templates, selects and saves fields", () => {
    const frontendDir = path.resolve(import.meta.dirname, "../../..")
    const script = `import { mock } from "bun:test";
import { deepEqual, equal } from "node:assert/strict";
import { renderToStaticMarkup } from "react-dom/server";
const [R, RQ] = await Promise.all([import("react"), import("@tanstack/react-query")]);
let states = [], si = 0, calls = [], completed = 0;
mock.module("react", () => ({
  ...R,
  useState: (i) => { const x = si++; if (!(x in states)) states[x] = typeof i === "function" ? i() : i; return [states[x], (v) => { states[x] = typeof v === "function" ? v(states[x]) : v; }]; },
  useId: () => "t",
}));
const i18n = (await import("./src/i18n/index.ts")).default;
await i18n.changeLanguage("zh-CN");
mock.module("react-i18next", () => ({ useTranslation: () => ({ t: (k, p) => i18n.t(k, p) }) }));
const templates = Array.from({ length: 11 }, (_, idx) => ({
  id: "tpl-" + idx, name: "模板" + idx, industry: "行业" + idx, description: "描述" + idx,
  capability_count: 10 + idx, categories: ["研发", "协作"], recommended: idx === 0,
}));
mock.module("@tanstack/react-query", () => ({
  ...RQ,
  useQueryClient: () => ({ invalidateQueries: async () => {} }),
  useMutation: (o) => ({ isPending: false, error: null, mutate: (a) => { Promise.resolve(o.mutationFn(a)).then((d) => o.onSuccess?.(d)); } }),
  useQuery: (o) => o.queryKey[0] === "capability-templates"
    ? { isPending: false, error: null, data: templates }
    : { isPending: false, error: null, data: undefined },
}));
mock.module("@/client", () => ({
  CapabilityTemplatesService: { templatesReadTemplates: async () => ({ data: templates }), templatesActivateCapabilitySchema: async (p) => { calls.push(["activate", p.body.template_id]); return { data: {} }; } },
  OrgsService: { updateEmployeeFields: async (p) => { calls.push(["fields", p.body.fields]); return { data: {} }; } },
}));
const find = (n, p) => { if (!n || typeof n !== "object") return null; if (Array.isArray(n)) { for (const c of n) { const h = find(c, p); if (h) return h; } return null; } return p(n) ? n : find(n.props?.children, p); };
const { ManualDictionaryForm } = await import("./src/components/Onboarding/ManualDictionaryForm.tsx");
const { Checkbox } = await import("./src/components/ui/checkbox.tsx");

let d = ManualDictionaryForm({ orgId: "o1", onCompleted: () => { completed++; } });
equal(renderToStaticMarkup(d).includes("模板10"), true);
find(d, (e) => e.type === "select").props.onChange({ target: { value: "tpl-2" } });
si = 0; d = ManualDictionaryForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(d, (e) => e.type === Checkbox && e.props?.id === "t-f-job_family").props.onCheckedChange(true);
si = 0; d = ManualDictionaryForm({ orgId: "o1", onCompleted: () => { completed++; } });
find(d, (e) => e.type === "form").props.onSubmit({ preventDefault: () => {} });
await new Promise((r) => setTimeout(r, 10));
deepEqual(calls, [["activate", "tpl-2"], ["fields", ["job_family"]]]);
equal(completed, 1);
si = 0;
equal(renderToStaticMarkup(ManualDictionaryForm({ orgId: "o1", showEmployeeFields: false })).includes("t-f-job_family"), false);
`
    const res = spawnSync(process.execPath, ["-e", script], {
      cwd: frontendDir,
      encoding: "utf8",
    })
    equal(res.status, 0, res.stderr || res.stdout)
  })
})
