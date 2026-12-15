export type LegacyRedirectSpace = "daily" | "admin"
export type LegacyRedirectRole = "any" | "dept_manager" | "org_admin"

export interface LegacyAdminRedirectEntry {
  legacyPath: string
  canonicalPath: string
  space: LegacyRedirectSpace
  requiredRole: LegacyRedirectRole
}

declare module "@tanstack/react-router" {
  interface HistoryState {
    migratedFrom?: string
  }
}

export const LEGACY_ADMIN_SUNSET_DATE = "2027-03-31"

const RAW_REDIRECTS: readonly [
  string,
  string,
  LegacyRedirectSpace,
  LegacyRedirectRole,
][] = [
  ["/admin", "/assistant", "daily", "any"],
  ["/admin/assistant", "/assistant", "daily", "any"],
  ["/admin/profile-imports", "/assistant", "daily", "any"],
  ["/admin/progress", "/assistant", "daily", "any"],
  ["/admin/roster", "/assistant", "daily", "any"],
  ["/admin/accounts", "/employees", "daily", "dept_manager"],
  ["/admin/appeals", "/employees?filter=appeals", "daily", "dept_manager"],
  [
    "/admin/identities",
    "/employees?filter=identities",
    "daily",
    "dept_manager",
  ],
  ["/admin/people", "/employees", "daily", "dept_manager"],
  ["/admin/roles", "/employees?filter=roles", "daily", "dept_manager"],
  ["/admin/people/$employeeId", "/employees/$employeeId", "daily", "any"],
  ["/admin/assistants", "/admin/data-ai?tab=sources", "admin", "org_admin"],
  ["/admin/bot", "/admin/data-ai?tab=bot", "admin", "org_admin"],
  ["/admin/connections", "/admin/data-ai?tab=im", "admin", "org_admin"],
  ["/admin/drafting", "/admin/data-ai?tab=model", "admin", "org_admin"],
  ["/admin/im", "/admin/data-ai?tab=im", "admin", "org_admin"],
  ["/admin/model", "/admin/data-ai?tab=model", "admin", "org_admin"],
  ["/admin/sources", "/admin/data-ai?tab=sources", "admin", "org_admin"],
  [
    "/admin/work-records",
    "/admin/data-ai?tab=work-records",
    "admin",
    "org_admin",
  ],
]

export const LEGACY_ADMIN_REDIRECTS: readonly LegacyAdminRedirectEntry[] =
  RAW_REDIRECTS.map(([legacyPath, canonicalPath, space, requiredRole]) => ({
    legacyPath,
    canonicalPath,
    space,
    requiredRole,
  }))

const REDIRECT_BY_LEGACY_PATH = new Map<string, LegacyAdminRedirectEntry>(
  LEGACY_ADMIN_REDIRECTS.map((entry) => [entry.legacyPath, entry]),
)

const PEOPLE_FILTER_TABS = new Set(["roles", "identities", "appeals"])

export function findLegacyAdminRedirect(
  legacyPath: string,
): LegacyAdminRedirectEntry | undefined {
  const normalized = legacyPath.split("?")[0].replace(/\/$/, "") || "/"
  return REDIRECT_BY_LEGACY_PATH.get(normalized)
}

export function resolveLegacyPeopleTarget(search: {
  tab?: string
  filter?: string
}): { to: "/org-chart" | "/assistant" | "/employees"; filter?: string } {
  if (search.tab === "org-chart") return { to: "/org-chart" }
  if (search.tab === "import" || search.tab === "roster")
    return { to: "/assistant" }
  const filter =
    search.filter ??
    (search.tab && PEOPLE_FILTER_TABS.has(search.tab) ? search.tab : undefined)
  return { to: "/employees", filter }
}
