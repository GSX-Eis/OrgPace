import type { RedactedDepartmentSummary } from "@/client"
import {
  findLegacyAdminRedirect,
  LEGACY_ADMIN_REDIRECTS,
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
  q("assistant", "common.nav.items.aiAssistant", "/assistant", "org_admin"),
  q("inbox", "common.nav.items.inbox", "/inbox"),
  q("capacity-mine", "common.nav.items.myWorkload", "/capacity?tab=mine"),
  q("schedule", "common.nav.items.schedule", "/plan/schedule"),
  q("goals", "common.nav.items.goals", "/plan"),
  q("settings", "common.nav.spaces.settings", "/settings"),
  q("reviews", "common.nav.items.reviews", "/reviews", "dept_manager"),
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

export function visibleEntries(
  role: PaletteRole,
  ownEmployeeId?: string | null,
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
  return [...ENTRIES.slice(0, 5), ...own, ...ENTRIES.slice(5)].filter((e) =>
    allows(role, e.minRole),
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
  note: LegacyNote
  selectable: boolean
}

const PEOPLE_RE = /^\/admin\/people\/([^/?#\s]+)$/i

export function matchLegacy(query: string, role: PaletteRole): LegacyHit[] {
  const s = query.trim().toLowerCase().replace(/\/$/, "")
  if (!s.includes("admin")) return []
  const raw = query.trim().replace(/\/$/, "")
  const person = PEOPLE_RE.exec(raw.startsWith("/") ? raw : `/${raw}`)
  const entries = person
    ? [
        {
          legacyPath: `/admin/people/${person[1]}`,
          canonicalPath: `/employees/${encodeURIComponent(person[1])}`,
          space: "daily" as const,
          isPerson: true,
        },
      ]
    : LEGACY_ADMIN_REDIRECTS.filter(
        (e) => !e.legacyPath.includes("$") && e.legacyPath.includes(s),
      )
        .slice(0, 6)
        .map((e) => ({
          legacyPath: e.legacyPath,
          canonicalPath: (findLegacyAdminRedirect(e.legacyPath) ?? e)
            .canonicalPath,
          space: e.space,
          isPerson: false,
        }))
  return entries.map((e) => {
    const adminTarget = e.canonicalPath.startsWith("/admin/")
    const needManager =
      !e.isPerson &&
      e.canonicalPath.startsWith("/employees") &&
      !allows(role, "dept_manager")
    const blocked = adminTarget && role !== "org_admin"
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
      note,
      selectable: !blocked && !needManager,
    }
  })
}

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
const GOTO: Record<string, [string, PaletteRole]> = {
  i: ["/inbox", "employee"],
  l: ["/capacity?tab=mine", "employee"],
  s: ["/plan/schedule", "employee"],
  e: ["/employees", "dept_manager"],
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
): { armedAt: number | null; href?: string } {
  if (e.ctrlKey || e.metaKey || e.altKey || isTypingTarget(e.target))
    return { armedAt: null }
  const key = e.key.toLowerCase()
  if (armedAt !== null && now - armedAt <= GOTO_WINDOW_MS) {
    const hit = GOTO[key]
    if (hit && allows(role, hit[1])) return { armedAt: null, href: hit[0] }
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
