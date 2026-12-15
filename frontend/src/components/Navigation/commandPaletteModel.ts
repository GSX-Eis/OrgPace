import { defaultParseSearch } from "@tanstack/react-router"
import type { RedactedDepartmentSummary, WeekLoad } from "@/client"
import { resolveWorkloadRingState } from "@/components/Capacity/WorkloadRingBadge"
import {
  findLegacyAdminRedirect,
  LEGACY_ADMIN_REDIRECTS,
  validateAssistantSearch,
} from "@/lib/legacyAdminRedirects"

export type PaletteRole = "employee" | "dept_manager" | "org_admin"
export type PaletteGroup = "quick" | "lowFreq"

export interface PaletteEntry {
  id: string
  labelKey: string
  href: string
  minRole: PaletteRole
  group: PaletteGroup
  keywords?: string[]
  keywordKeys?: string[]
}

const RANK: Record<PaletteRole, number> = {
  employee: 0,
  dept_manager: 1,
  org_admin: 2,
}

export function resolvePaletteRole(roles: readonly string[]): PaletteRole {
  if (roles.includes("org_admin")) return "org_admin"
  return roles.includes("dept_manager") ? "dept_manager" : "employee"
}

const allows = (role: PaletteRole, min: PaletteRole) => RANK[role] >= RANK[min]

const q = (
  id: string,
  labelKey: string,
  href: string,
  minRole: PaletteRole = "employee",
): PaletteEntry => ({ id, labelKey, href, minRole, group: "quick" })
const low = (
  id: string,
  labelKey: string,
  href: string,
  minRole: PaletteRole,
  keywords?: string[],
  keywordKeys?: string[],
): PaletteEntry => ({
  id,
  labelKey,
  href,
  minRole,
  group: "lowFreq",
  keywords,
  keywordKeys,
})

const ENTRIES: readonly PaletteEntry[] = [
  q("assistant", "common.nav.items.aiAssistant", "/assistant"),
  q("inbox", "common.nav.items.inbox", "/inbox"),
  q("capacity-mine", "common.nav.items.myWorkload", "/capacity?tab=mine"),
  q("schedule", "common.nav.items.schedule", "/plan/schedule"),
  q("goals", "common.nav.items.goals", "/plan"),
  q("settings", "common.nav.spaces.settings", "/settings"),
  q("reviews", "common.nav.items.reviews", "/reviews"),
  q(
    "capacity-team",
    "common.nav.items.teamWorkload",
    "/capacity?tab=team",
    "dept_manager",
  ),
  q("employees", "common.nav.items.employees", "/employees", "dept_manager"),
  q("org-chart", "common.nav.items.orgChart", "/org-chart", "dept_manager"),
  low(
    "dictionary",
    "common.nav.cmdk.items.dictionary",
    "/admin/rules?tab=dictionary",
    "employee",
    ["dictionary", "data-ai", "audit", "rules"],
    ["common.nav.groups.orgAdmin", "common.nav.items.approvalRules"],
  ),
  low(
    "enter-admin",
    "common.nav.cmdk.items.enterAdmin",
    "/admin/rules?tab=approval",
    "org_admin",
    ["admin"],
  ),
  low(
    "approval-rules",
    "common.nav.items.approvalRules",
    "/admin/rules?tab=approval",
    "org_admin",
  ),
  low(
    "data-ai",
    "common.nav.items.dataAiCenter",
    "/admin/data-ai?tab=sources",
    "org_admin",
    ["data-ai"],
  ),
  low("audit", "common.nav.items.auditLogs", "/admin/audit", "org_admin", [
    "audit",
  ]),
  low(
    "onboarding",
    "common.nav.items.onboardingGuide",
    "/onboarding",
    "org_admin",
  ),
]

const PLAN_ENTRY_IDS = new Set([
  "capacity-mine",
  "capacity-team",
  "schedule",
  "goals",
])

/**
 * Mirrors the sidebar's visibility rules (`SpacePanel`): planning and workload entries vanish when the
 * module is off, the assistant needs an admin or a bound employee, approvals need a manager or a pending item,
 * and "my workload" needs a bound employee.
 */
export function visibleEntries(
  role: PaletteRole,
  ownEmployeeId: string | null | undefined,
  canPlan: boolean,
  pendingApprovals = 0,
): PaletteEntry[] {
  const own: PaletteEntry[] = ownEmployeeId
    ? [
        q(
          "profile",
          "common.nav.items.myProfile",
          `/employees/${ownEmployeeId}`,
        ),
      ]
    : []
  const manages = role !== "employee"
  const extra: Record<string, boolean> = {
    assistant: role === "org_admin" || Boolean(ownEmployeeId),
    reviews: manages || pendingApprovals > 0,
    "capacity-mine": Boolean(ownEmployeeId),
  }
  return [...ENTRIES.slice(0, 5), ...own, ...ENTRIES.slice(5)].filter(
    (e) =>
      allows(role, e.minRole) &&
      (canPlan || !PLAN_ENTRY_IDS.has(e.id)) &&
      (extra[e.id] ?? true),
  )
}

export function matchEntries(
  entries: readonly PaletteEntry[],
  query: string,
  textsOf: (e: PaletteEntry) => string[],
): PaletteEntry[] {
  const s = query.trim().toLowerCase()
  if (!s) return entries.filter((e) => e.group === "quick")
  return entries.filter((e) =>
    [...textsOf(e), e.href, ...(e.keywords ?? [])].some((t) =>
      t.toLowerCase().includes(s),
    ),
  )
}

export type LegacyNote = "isolated" | "adminOnly" | "needManager" | null
export interface LegacyHit {
  legacyPath: string
  href: string
  space: "daily" | "admin"
  /** Value for the router `migratedFrom` state, as the legacy route itself would set it. */
  migratedFrom: string
  note: LegacyNote
  selectable: boolean
}

const PEOPLE_RE = /^\/admin\/people\/([^/?#\s]+)$/i

interface LegacyRow {
  legacyPath: string
  canonicalPath: string
  space: "daily" | "admin"
  requiredRole: PaletteRole | "any"
  migratedFrom: string
  isPerson: boolean
}

/** The legacy assistant route forwards `session` and `prompt`; read them with the router's own parser and validator. */
function keepAssistantParams(canonicalPath: string, qs: string): string {
  if (canonicalPath !== "/assistant") return canonicalPath
  const from = validateAssistantSearch(defaultParseSearch(`?${qs}`))
  const kept = new URLSearchParams()
  for (const k of ["prompt", "session"] as const) {
    const v = from[k]
    if (v !== undefined) kept.set(k, v)
  }
  return kept.size ? `/assistant?${kept}` : canonicalPath
}

/** Resolves a typed legacy link (with query) or an exact alias such as `work-records`. */
function legacyRows(pathPart: string, qs: string): LegacyRow[] {
  const raw = `${pathPart}${qs ? `?${qs}` : ""}`
  const path = pathPart.startsWith("/") ? pathPart : `/${pathPart}`
  const person = PEOPLE_RE.exec(path)
  if (person)
    return [
      {
        legacyPath: raw,
        canonicalPath: `/employees/${encodeURIComponent(person[1])}${qs ? `?${qs}` : ""}`,
        space: "daily",
        requiredRole: "any",
        migratedFrom: "/admin/people/$employeeId",
        isPerson: true,
      },
    ]
  const lower = path.toLowerCase()
  const link = `${lower}${qs ? `?${qs}` : ""}`
  const exact = findLegacyAdminRedirect(link)
  const entries = exact
    ? [
        {
          ...exact,
          canonicalPath: keepAssistantParams(exact.canonicalPath, qs),
          legacyPath: link,
          migratedFrom: exact.legacyPath,
        },
      ]
    : lower.includes("admin")
      ? LEGACY_ADMIN_REDIRECTS.filter(
          (e) => !e.legacyPath.includes("$") && e.legacyPath.includes(lower),
        ).slice(0, 6)
      : pathPart.includes("/")
        ? []
        : LEGACY_ADMIN_REDIRECTS.filter(
            (e) => !e.legacyPath.includes("$") && e.legacyPath.endsWith(link),
          )
  return entries.map((e) => ({
    ...e,
    migratedFrom: "migratedFrom" in e ? e.migratedFrom : e.legacyPath,
    isPerson: false,
  }))
}

export function matchLegacy(query: string, role: PaletteRole): LegacyHit[] {
  // A URL fragment is never part of the path or the query.
  const typed = query.trim().split("#")[0]
  const cut = typed.indexOf("?")
  // Only the path is normalised; the query keeps every `?` and trailing `/` untouched, like the legacy route.
  const pathPart = (cut < 0 ? typed : typed.slice(0, cut)).replace(/\/$/, "")
  if (!pathPart) return []
  return legacyRows(pathPart, cut < 0 ? "" : typed.slice(cut + 1)).map((e) => {
    const blocked =
      (e.requiredRole === "org_admin" ||
        e.canonicalPath.startsWith("/admin/")) &&
      role !== "org_admin"
    const needManager =
      e.requiredRole === "dept_manager" && !allows(role, "dept_manager")
    const note: LegacyNote = blocked
      ? "adminOnly"
      : needManager
        ? "needManager"
        : e.isPerson && role !== "org_admin"
          ? "isolated"
          : null
    return {
      legacyPath: e.legacyPath,
      href: e.canonicalPath,
      space: e.space,
      migratedFrom: e.migratedFrom,
      note,
      selectable: !blocked && !needManager,
    }
  })
}

/** True while an IME is composing; Enter/arrows then belong to the IME, not the palette. */
export function isImeEvent(e: {
  key: string
  keyCode?: number
  nativeEvent?: { isComposing?: boolean }
}): boolean {
  return (
    Boolean(e.nativeEvent?.isComposing) ||
    e.key === "Process" ||
    e.keyCode === 229
  )
}

/**
 * Employee hits may be shown only for a fresh, successful lookup of the current query: while refreshing or
 * after a failure nothing identifiable is left in the DOM, so a transferred-out person never lingers.
 */
export const isPeopleSettled = (
  p: { isSuccess: boolean; fetchStatus: string; isError: boolean },
  debounced: string,
  query: string,
) =>
  // `idle` excludes both `fetching` and a refresh `paused` by a lost connection.
  p.isSuccess &&
  p.fetchStatus === "idle" &&
  !p.isError &&
  debounced === query.trim()

const TIER_KEYS = {
  regular: "regular",
  elastic: "elastic",
  over_limit: "overLimit",
  unconfirmed: "unconfirmed",
} as const

/** Same rule as the sidebar pill: a confirmed week gives `pct` plus a tier, anything else only the tier. */
export function workloadBadge(week: WeekLoad | undefined) {
  if (!week) return null
  const unconfirmed = week.status !== "confirmed" || week.other_percent == null
  const pct = unconfirmed
    ? null
    : Math.round((week.other_percent ?? 0) + week.platform_percent)
  const state = unconfirmed
    ? "unconfirmed"
    : pct! > week.capacity_percent
      ? "over_limit"
      : resolveWorkloadRingState(pct, false)
  return { pct, tierKey: TIER_KEYS[state] }
}

/** A pending or failed lookup counts as a hit so the isolation card never flashes. */
export const employeeMatchCount = (settled: boolean, count: number) =>
  settled ? count : 1

export interface KeyEventLike {
  key: string
  ctrlKey?: boolean
  metaKey?: boolean
  altKey?: boolean
  target?: object | null
}

interface TargetLike {
  tagName?: string
  isContentEditable?: boolean
  getAttribute?: (n: string) => string | null
}

export const GOTO_WINDOW_MS = 800
/** Per key: target, minimum role, needs the planning module, needs a bound employee. */
const GOTO: Record<string, [string, PaletteRole, boolean, boolean]> = {
  i: ["/inbox", "employee", false, false],
  l: ["/capacity?tab=mine", "employee", true, true],
  s: ["/plan/schedule", "employee", true, false],
  e: ["/employees", "dept_manager", false, false],
}

export function isTypingTarget(target: KeyEventLike["target"]): boolean {
  if (!target) return false
  const t = target as TargetLike
  const tag = (t.tagName ?? "").toUpperCase()
  return (
    ["INPUT", "TEXTAREA", "SELECT"].includes(tag) ||
    Boolean(t.isContentEditable) ||
    ["", "true", "plaintext-only"].includes(
      t.getAttribute?.("contenteditable") ?? "false",
    )
  )
}

/** One step of the G-then-X state machine; `armedAt` is the timestamp of the last bare `g`. */
export function gotoStep(
  armedAt: number | null,
  e: KeyEventLike,
  now: number,
  role: PaletteRole,
  canPlan: boolean,
  hasEmployee = true,
): { armedAt: number | null; href?: string } {
  if (e.ctrlKey || e.metaKey || e.altKey || isTypingTarget(e.target))
    return { armedAt: null }
  const key = e.key.toLowerCase()
  if (armedAt !== null && now - armedAt <= GOTO_WINDOW_MS) {
    const hit = GOTO[key]
    if (
      hit &&
      allows(role, hit[1]) &&
      (canPlan || !hit[2]) &&
      (hasEmployee || !hit[3])
    )
      return { armedAt: null, href: hit[0] }
  }
  return { armedAt: key === "g" ? now : null }
}

export interface RedactedCard {
  name: string
  path: string
  range: string | null
  borrowable: number
}

const formatRange = (min?: number | null, max?: number | null) =>
  min == null || max == null
    ? null
    : min === max
      ? `${Math.round(min)}%`
      : `${Math.round(min)}–${Math.round(max)}%`

/** Whitelist projection: only department-level aggregates ever reach the DOM. */
export function matchRedactedSummaries(
  query: string,
  summaries: readonly RedactedDepartmentSummary[] = [],
): RedactedCard[] {
  const s = query.trim().toLowerCase()
  if (!s) return []
  return summaries
    .filter((d) =>
      [d.department_name, ...(d.department_path ?? [])].some((n) =>
        n.toLowerCase().includes(s),
      ),
    )
    .map((d) => ({
      name: d.department_name,
      path: (d.department_path ?? [d.department_name]).join(" / "),
      range: formatRange(d.load_min_percent, d.load_max_percent),
      borrowable: d.available_borrow_count ?? 0,
    }))
}

export function shouldShowRedactedCard(p: {
  role: PaletteRole
  query: string
  summaryMatches: number
  entryMatches: number
  employeeMatches: number
}): boolean {
  if (p.role === "org_admin" || !p.query.trim()) return false
  return (
    p.summaryMatches > 0 || (p.entryMatches === 0 && p.employeeMatches === 0)
  )
}
