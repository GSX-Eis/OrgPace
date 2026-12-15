import { deepEqual, equal, match } from "node:assert/strict"
import { readdirSync, readFileSync } from "node:fs"
import { dirname, resolve } from "node:path"
import { test } from "node:test"
import { fileURLToPath } from "node:url"
import { Route as AccountsRoute } from "@/routes/_layout/admin.accounts"
import { Route as AssistantRoute } from "@/routes/_layout/admin.assistant"
import { Route as IndexRoute } from "@/routes/_layout/admin.index"
import { Route as DetailRoute } from "@/routes/_layout/admin.people.$employeeId"
import {
  findLegacyAdminRedirect,
  LEGACY_ADMIN_ASSISTANT_PATHS,
  LEGACY_ADMIN_REDIRECTS,
  LEGACY_ADMIN_SUNSET_DATE,
  resolveLegacyPeopleTarget,
} from "./legacyAdminRedirects"

const DIR = dirname(fileURLToPath(import.meta.url))
const ROUTES_DIR = resolve(DIR, "../routes/_layout")
const SIDEBAR_DIR = resolve(DIR, "../components/Sidebar")

async function loadRedirect(
  route: { options: { beforeLoad?: (ctx: never) => unknown } },
  ctx: object,
) {
  try {
    await route.options.beforeLoad!(ctx as never)
  } catch (e) {
    return (e as { options: Record<string, unknown> }).options
  }
  throw new Error("Expected redirect")
}

test("19 unique legacy routes (11 daily + 8 admin), zero chains, zero sidebar refs", () => {
  equal(LEGACY_ADMIN_REDIRECTS.length, 19)
  match(LEGACY_ADMIN_SUNSET_DATE, /^\d{4}-\d{2}-\d{2}$/)
  const legacySet = new Set(LEGACY_ADMIN_REDIRECTS.map((e) => e.legacyPath))
  equal(legacySet.size, 19)
  equal(LEGACY_ADMIN_REDIRECTS.filter((e) => e.space === "daily").length, 11)
  equal(LEGACY_ADMIN_REDIRECTS.filter((e) => e.space === "admin").length, 8)
  const files = readdirSync(SIDEBAR_DIR).filter(
    (f) => f.endsWith(".tsx") && !f.endsWith(".test.tsx"),
  )
  equal(files.includes("SpacePanel.tsx"), true)
  const nav = files
    .map((f) => readFileSync(resolve(SIDEBAR_DIR, f), "utf8"))
    .join("\n")
  for (const e of LEGACY_ADMIN_REDIRECTS) {
    equal(legacySet.has(e.canonicalPath.split("?")[0]), false)
    equal(e.canonicalPath.includes("mode=admin"), false)
    equal(
      nav.includes(`"${e.legacyPath}"`) || nav.includes(`'${e.legacyPath}'`),
      false,
    )
    const file =
      e.legacyPath === "/admin"
        ? "admin.index.tsx"
        : `admin.${e.legacyPath.slice(7).replace(/\//g, ".")}.tsx`
    const src = readFileSync(resolve(ROUTES_DIR, file), "utf8")
    equal(
      src.includes('to: "/admin/assistant"') || src.includes('mode: "admin"'),
      false,
    )
    equal(src.includes("migratedFrom"), true)
  }
})

test("shared query-aware resolver and actual route beforeLoad preserve filters, session, and templates", async () => {
  for (const [u, exp] of [
    ["/admin/", "/assistant"],
    ["/admin/bot?foo=1", "/admin/data-ai?tab=bot"],
    ["/admin/people?tab=org-chart", "/org-chart"],
    ["/admin/people?tab=import", "/assistant"],
    ["/admin/accounts?filter=account-only", "/employees?filter=account-only"],
  ])
    equal(findLegacyAdminRedirect(u)?.canonicalPath, exp)
  equal(findLegacyAdminRedirect("/admin/rules"), undefined)
  deepEqual(resolveLegacyPeopleTarget({ tab: "appeals" }), {
    to: "/employees",
    filter: "appeals",
  })

  const acc = await loadRedirect(AccountsRoute, {
    search: { filter: "account-only" },
  })
  equal(acc.to, "/employees")
  deepEqual(acc.search, { filter: "account-only" })
  deepEqual(acc.state, { migratedFrom: "/admin/accounts" })

  const s = {
    session: "00000000-0000-4000-8000-000000000001",
    prompt: "Synthetic",
  }
  const asst = await loadRedirect(AssistantRoute, { search: s })
  equal(asst.to, "/assistant")
  deepEqual(asst.search, s)
  deepEqual(asst.state, { migratedFrom: "/admin/assistant" })
  equal(LEGACY_ADMIN_ASSISTANT_PATHS.has("/admin/assistant"), true)

  const idx = await loadRedirect(IndexRoute, {})
  const idxState = idx.state as {
    migratedFrom?: string
    assistantRestart?: unknown
  }
  deepEqual(
    [idx.to, idxState.migratedFrom, typeof idxState.assistantRestart],
    ["/assistant", "/admin", "number"],
  )

  const det = await loadRedirect(DetailRoute, {
    params: { employeeId: "00000000-0000-4000-8000-000000000099" },
    search: {},
  })
  deepEqual(
    [det.to, det.state],
    ["/employees/$employeeId", { migratedFrom: "/admin/people/$employeeId" }],
  )
})
