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
const EMPLOYEE_FILTERS = new Set([
  "appeals",
  "identities",
  "roles",
  "account-only",
])

const APPEALS_QUEUE = "/reviews?type=appeals"

const MAP: Record<string, string> = {
  "/admin": "/assistant",
  "/admin/assistant": "/assistant",
  "/admin/profile-imports": "/assistant",
  "/admin/progress": "/assistant",
  "/admin/roster": "/assistant",
  "/admin/accounts": "/employees",
  "/admin/appeals": APPEALS_QUEUE,
  "/admin/identities": "/employees?filter=identities",
  "/admin/people": "/employees",
  "/admin/roles": "/employees?filter=roles",
  "/admin/people/$employeeId": "/employees/$employeeId",
  "/admin/assistants": "/admin/data-ai?tab=sources",
  "/admin/bot": "/admin/data-ai?tab=bot",
  "/admin/connections": "/admin/data-ai?tab=im",
  "/admin/drafting": "/admin/data-ai?tab=model",
  "/admin/im": "/admin/data-ai?tab=im",
  "/admin/model": "/admin/data-ai?tab=model",
  "/admin/sources": "/admin/data-ai?tab=sources",
  "/admin/work-records": "/admin/data-ai?tab=work-records",
}

export function requiredRoleForCanonicalPath(
  canonicalPath: string,
): LegacyRedirectRole {
  if (canonicalPath.startsWith("/admin/") || canonicalPath === APPEALS_QUEUE)
    return "org_admin"
  if (
    (canonicalPath.startsWith("/employees") && !canonicalPath.includes("$")) ||
    canonicalPath.startsWith("/org-chart")
  )
    return "dept_manager"
  return "any"
}

export const LEGACY_ADMIN_REDIRECTS: readonly LegacyAdminRedirectEntry[] =
  Object.entries(MAP).map(([legacyPath, canonicalPath]) => ({
    legacyPath,
    canonicalPath,
    space: canonicalPath.startsWith("/admin/") ? "admin" : "daily",
    requiredRole: requiredRoleForCanonicalPath(canonicalPath),
  }))

export const LEGACY_ADMIN_ASSISTANT_PATHS = new Set(
  LEGACY_ADMIN_REDIRECTS.filter(
    (e) => e.canonicalPath === "/assistant" || e.legacyPath === "/admin/people",
  ).map((e) => e.legacyPath),
)

const BY_PATH = new Map(LEGACY_ADMIN_REDIRECTS.map((e) => [e.legacyPath, e]))

export const parseEmployeeFilter = (v: unknown): string | undefined =>
  typeof v === "string" && EMPLOYEE_FILTERS.has(v) ? v : undefined

export function resolveLegacyPeopleTarget(s: {
  tab?: string
  filter?: string
}): { to: "/org-chart" | "/assistant" | "/employees"; filter?: string } {
  if (s.tab === "org-chart") return { to: "/org-chart" }
  if (s.tab === "import" || s.tab === "roster") return { to: "/assistant" }
  return {
    to: "/employees",
    filter:
      parseEmployeeFilter(s.filter) ??
      (s.tab !== "account-only" ? parseEmployeeFilter(s.tab) : undefined),
  }
}

export function findLegacyAdminRedirect(
  legacyUrl: string,
): LegacyAdminRedirectEntry | undefined {
  const [rawPath, qs = ""] = legacyUrl.split("?")
  const path = rawPath.replace(/\/$/, "") || "/"
  const base = BY_PATH.get(path)
  if (!base || !qs) return base
  const p = new URLSearchParams(qs)
  if (path === "/admin/people") {
    const r = resolveLegacyPeopleTarget({
      tab: p.get("tab") ?? undefined,
      filter: p.get("filter") ?? undefined,
    })
    const canonicalPath = r.filter ? `${r.to}?filter=${r.filter}` : r.to
    return {
      ...base,
      canonicalPath,
      requiredRole: requiredRoleForCanonicalPath(canonicalPath),
    }
  }
  const f =
    path === "/admin/accounts"
      ? parseEmployeeFilter(p.get("filter"))
      : undefined
  return f
    ? {
        ...base,
        canonicalPath: `/employees?filter=${f}`,
        requiredRole: requiredRoleForCanonicalPath(`/employees?filter=${f}`),
      }
    : base
}

export function resolveLegacyMigrationLink(input: {
  migratedFrom: string
  pathname: string
  searchStr: string
  origin: string
  isAdmin: boolean
}) {
  const entry = findLegacyAdminRedirect(input.migratedFrom)
  const space: LegacyRedirectSpace =
    entry?.space ?? (input.pathname.startsWith("/admin/") ? "admin" : "daily")
  if (entry?.canonicalPath.includes("$")) {
    return {
      isParameterized: true,
      displayCanonicalPath: entry.canonicalPath,
      copyHref: `${input.origin}${input.pathname}${input.searchStr}`,
      fallbackDisplayHref: undefined as string | undefined,
      space,
    }
  }
  const params = new URLSearchParams(input.searchStr.replace(/^\?/, ""))
  if (
    input.pathname === "/assistant" &&
    LEGACY_ADMIN_ASSISTANT_PATHS.has(input.migratedFrom)
  ) {
    if (input.isAdmin && !params.has("mode")) params.set("mode", "admin")
    else if (!input.isAdmin && params.get("mode") === "admin")
      params.delete("mode")
  }
  const qs = params.toString()
  const displayCanonicalPath = qs ? `${input.pathname}?${qs}` : input.pathname
  const copyHref = `${input.origin}${displayCanonicalPath}`
  return {
    isParameterized: false,
    displayCanonicalPath,
    copyHref,
    fallbackDisplayHref: copyHref as string | undefined,
    space,
  }
}

/** The legacy assistant route and the command palette must read `prompt` / `session` the same way. */
export const validateAssistantSearch = (
  search: Record<string, unknown>,
): { prompt?: string; session?: string } => ({
  prompt: typeof search.prompt === "string" ? search.prompt : undefined,
  session: typeof search.session === "string" ? search.session : undefined,
})
