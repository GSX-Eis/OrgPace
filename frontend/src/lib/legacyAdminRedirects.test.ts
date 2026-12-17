import { deepEqual, equal, match } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import { readdirSync, readFileSync } from "node:fs"
import { dirname, resolve } from "node:path"
import { test } from "node:test"
import { fileURLToPath } from "node:url"
import { Route as AccountsRoute } from "@/routes/_layout/admin.accounts"
import { Route as AppealsRoute } from "@/routes/_layout/admin.appeals"
import { Route as AssistantRoute } from "@/routes/_layout/admin.assistant"
import { Route as DetailRoute } from "@/routes/_layout/admin.people.$employeeId"
import {
  findLegacyAdminRedirect,
  LEGACY_ADMIN_ASSISTANT_PATHS,
  LEGACY_ADMIN_REDIRECTS,
  LEGACY_ADMIN_SUNSET_DATE,
  resolveLegacyMigrationLink,
} from "./legacyAdminRedirects"

const DIR = dirname(fileURLToPath(import.meta.url))
const FRONTEND_DIR = resolve(DIR, "../..")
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
    equal(
      legacySet.has(e.canonicalPath.split("?")[0]) ||
        e.canonicalPath.includes("mode=admin"),
      false,
    )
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

test("people aliases use the actual destination's minimum role and share route targets", async () => {
  for (const [u, path, role] of [
    ["/admin/people?tab=import", "/assistant", "any"],
    ["/admin/people?tab=roster", "/assistant", "any"],
    ["/admin/people?tab=org-chart", "/org-chart", "dept_manager"],
    ["/admin/people?tab=accounts", "/employees", "dept_manager"],
    ["/admin/appeals", "/reviews?type=appeals", "org_admin"],
    [
      "/admin/accounts?filter=account-only",
      "/employees?filter=account-only",
      "dept_manager",
    ],
  ] as const) {
    const r = findLegacyAdminRedirect(u)
    deepEqual([r?.canonicalPath, r?.requiredRole], [path, role])
  }
  equal(findLegacyAdminRedirect("/admin/rules"), undefined)
  const acc = await loadRedirect(AccountsRoute, {
    search: { filter: "account-only" },
  })
  deepEqual(
    [acc.to, acc.search, acc.state],
    [
      "/employees",
      { filter: "account-only" },
      { migratedFrom: "/admin/accounts" },
    ],
  )
  const appeals = await loadRedirect(AppealsRoute, {})
  deepEqual(
    [appeals.to, appeals.search, appeals.state],
    ["/reviews", { type: "appeals" }, { migratedFrom: "/admin/appeals" }],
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

test("parameterized detail banner keeps 0 UUID in DOM and admin canonical link works in a new tab", async () => {
  const uuid = "01a27800-dead-beef-0000-000000000099"
  const link = resolveLegacyMigrationLink({
    migratedFrom: "/admin/people/$employeeId",
    pathname: `/employees/${uuid}`,
    searchStr: "?tab=account",
    origin: "https://orgpace.example",
    isAdmin: false,
  })
  deepEqual(
    [link.isParameterized, link.displayCanonicalPath, link.fallbackDisplayHref],
    [true, "/employees/$employeeId", undefined],
  )
  equal(link.displayCanonicalPath.includes(uuid), false)
  equal(link.copyHref, `https://orgpace.example/employees/${uuid}?tab=account`)
  const banner = readFileSync(
    resolve(DIR, "../components/Navigation/LegacyMigrationBanner.tsx"),
    "utf8",
  )
  equal(
    banner.includes("window.location.href") ||
      banner.includes("{resolved.copyHref}"),
    false,
  )

  const session = "00000000-0000-4000-8000-000000000001"
  const asst = await loadRedirect(AssistantRoute, {
    search: { session, prompt: "Synthetic" },
  })
  equal(
    LEGACY_ADMIN_ASSISTANT_PATHS.has("/admin/assistant") &&
      asst.to === "/assistant",
    true,
  )
  const script = `import { mock } from "bun:test"
const router = { ...(await import("@tanstack/react-router")) }, react = { ...(await import("react")) }
let location, roles
mock.module("@tanstack/react-router", () => ({ ...router, useLocation: () => location }))
mock.module("react", () => ({ ...react, useLayoutEffect: () => {} }))
mock.module("@/hooks/useAuth", () => ({ default: () => ({ user: { id: "u1" } }) }))
mock.module("@/hooks/useOrg", () => ({ useOrg: () => ({ org: { id: "o1" }, employeeId: "e1", roles }) }))
const { resolveLegacyMigrationLink } = await import("@/lib/legacyAdminRedirects")
const { useAssistantWorkspace } = await import("@/hooks/useAssistantWorkspace")
for (const [role, isAdmin, expMode, expPrefix] of [["org_admin", true, "admin", "admin-assistant:"], ["employee", false, "personal", "bot-session:"]]) {
  roles = [role]
  const u = new URL(resolveLegacyMigrationLink({ migratedFrom: "/admin/assistant", pathname: "/assistant", searchStr: "?session=${session}", origin: "https://orgpace.example", isAdmin }).copyHref)
  if (!isAdmin && u.searchParams.get("mode") === "admin") throw new Error("leaked mode=admin")
  if (u.searchParams.get("session") !== "${session}") throw new Error("lost session")
  location = { pathname: u.pathname, search: Object.fromEntries(u.searchParams), state: {} }
  const ws = useAssistantWorkspace()
  if (ws.mode !== expMode || !ws.storageKey?.startsWith(expPrefix)) throw new Error(role + ":" + ws.mode)
}`
  const r = spawnSync(process.execPath, ["-e", script], {
    cwd: FRONTEND_DIR,
    encoding: "utf8",
  })
  equal(r.status, 0, r.stderr || r.stdout)
})
