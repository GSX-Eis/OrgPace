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

const PLAN_ENTRY_IDS = new Set([
  "capacity-mine",
  "capacity-team",
  "schedule",
  "goals",
])

/** `canPlan` mirrors the sidebar: planning and workload entries vanish when the module is off. */
export function visibleEntries(
  role: PaletteRole,
  ownEmployeeId: string | null | undefined,
  canPlan: boolean,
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
  return [...ENTRIES.slice(0, 5), ...own, ...ENTRIES.slice(5)].filter(
    (e) => allows(role, e.minRole) && (canPlan || !PLAN_ENTRY_IDS.has(e.id)),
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

/** The legacy assistant route forwards `session` and `prompt`; keep that read-only locator. */
function keepAssistantParams(canonicalPath: string, qs: string): string {
  if (canonicalPath !== "/assistant") return canonicalPath
  const from = new URLSearchParams(qs)
  const kept = new URLSearchParams()
  for (const k of ["session", "prompt"]) {
    const v = from.get(k)
    if (v) kept.set(k, v)
  }
  return kept.size ? `/assistant?${kept}` : canonicalPath
}

/** Resolves a typed legacy link (with query) or an exact alias such as `work-records`. */
function legacyRows(raw: string): LegacyRow[] {
  const [pathPart, qs = ""] = raw.split("?")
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
      : raw.includes("/")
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
  const raw = query.trim().replace(/\/$/, "")
  if (!raw) return []
  return legacyRows(raw).map((e) => {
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
const GOTO: Record<string, [string, PaletteRole, boolean]> = {
  i: ["/inbox", "employee", false],
  l: ["/capacity?tab=mine", "employee", true],
  s: ["/plan/schedule", "employee", true],
  e: ["/employees", "dept_manager", false],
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
): { armedAt: number | null; href?: string } {
  if (e.ctrlKey || e.metaKey || e.altKey || isTypingTarget(e.target))
    return { armedAt: null }
  const key = e.key.toLowerCase()
  if (armedAt !== null && now - armedAt <= GOTO_WINDOW_MS) {
    const hit = GOTO[key]
    if (hit && allows(role, hit[1]) && (canPlan || !hit[2]))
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
