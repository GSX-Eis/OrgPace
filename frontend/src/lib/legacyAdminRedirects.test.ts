import { deepEqual, equal, match } from "node:assert/strict"
import { readFileSync } from "node:fs"
import { dirname, resolve } from "node:path"
import { test } from "node:test"
import { fileURLToPath } from "node:url"
import {
  findLegacyAdminRedirect,
  LEGACY_ADMIN_REDIRECTS,
  LEGACY_ADMIN_SUNSET_DATE,
  resolveLegacyPeopleTarget,
} from "./legacyAdminRedirects"

const CURRENT_DIR = dirname(fileURLToPath(import.meta.url))
const ROUTES_DIR = resolve(CURRENT_DIR, "../routes/_layout")
const SIDEBAR_DIR = resolve(CURRENT_DIR, "../components/Sidebar")

function legacyPathToRouteFile(legacyPath: string): string {
  if (legacyPath === "/admin") return "admin.index.tsx"
  const suffix = legacyPath.replace(/^\/admin\//, "").replace(/\//g, ".")
  return `admin.${suffix}.tsx`
}

test("legacyAdminRedirects defines all 19 unique legacy routes (11 daily + 8 admin)", () => {
  equal(LEGACY_ADMIN_REDIRECTS.length, 19)
  match(LEGACY_ADMIN_SUNSET_DATE, /^\d{4}-\d{2}-\d{2}$/)

  const legacyPaths = LEGACY_ADMIN_REDIRECTS.map((entry) => entry.legacyPath)
  equal(new Set(legacyPaths).size, 19)

  const dailyCount = LEGACY_ADMIN_REDIRECTS.filter(
    (entry) => entry.space === "daily",
  ).length
  const adminCount = LEGACY_ADMIN_REDIRECTS.filter(
    (entry) => entry.space === "admin",
  ).length
  equal(dailyCount, 11)
  equal(adminCount, 8)
})

test("legacyAdminRedirects has zero two-hop redirect chains and never leaks mode=admin", () => {
  const legacySet = new Set(LEGACY_ADMIN_REDIRECTS.map((e) => e.legacyPath))
  for (const entry of LEGACY_ADMIN_REDIRECTS) {
    const targetPathname = entry.canonicalPath.split("?")[0]
    equal(legacySet.has(targetPathname), false)
    equal(entry.canonicalPath.includes("mode=admin"), false)

    const routeSource = readFileSync(
      resolve(ROUTES_DIR, legacyPathToRouteFile(entry.legacyPath)),
      "utf8",
    )
    equal(routeSource.includes('to: "/admin/assistant"'), false)
    equal(routeSource.includes('mode: "admin"'), false)
    equal(routeSource.includes("migratedFrom"), true)
  }
})

test("none of the 19 legacy paths are referenced in sidebar navigation", () => {
  const navFiles = ["SpacePanel.tsx", "AppSidebar.tsx", "Main.tsx"]
  const navSource = navFiles
    .map((file) => readFileSync(resolve(SIDEBAR_DIR, file), "utf8"))
    .join("\n")
  for (const entry of LEGACY_ADMIN_REDIRECTS) {
    equal(navSource.includes(`"${entry.legacyPath}"`), false)
    equal(navSource.includes(`'${entry.legacyPath}'`), false)
  }
})

test("findLegacyAdminRedirect normalizes trailing slashes and query params", () => {
  equal(findLegacyAdminRedirect("/admin/")?.canonicalPath, "/assistant")
  equal(findLegacyAdminRedirect("/admin/bot?foo=1")?.space, "admin")
  equal(
    findLegacyAdminRedirect("/admin/appeals")?.canonicalPath,
    "/employees?filter=appeals",
  )
  equal(findLegacyAdminRedirect("/admin/rules"), undefined)
})

test("resolveLegacyPeopleTarget preserves tab and filter semantics", () => {
  deepEqual(resolveLegacyPeopleTarget({ tab: "org-chart" }), {
    to: "/org-chart",
  })
  deepEqual(resolveLegacyPeopleTarget({ tab: "import" }), {
    to: "/assistant",
  })
  deepEqual(resolveLegacyPeopleTarget({ tab: "roster" }), {
    to: "/assistant",
  })
  deepEqual(resolveLegacyPeopleTarget({ tab: "appeals" }), {
    to: "/employees",
    filter: "appeals",
  })
  deepEqual(resolveLegacyPeopleTarget({ filter: "roles" }), {
    to: "/employees",
    filter: "roles",
  })
  deepEqual(resolveLegacyPeopleTarget({ tab: "accounts" }), {
    to: "/employees",
    filter: undefined,
  })
})
