import { useQuery } from "@tanstack/react-query"
import { Link, useLocation, useNavigate } from "@tanstack/react-router"
import {
  ArrowLeft,
  ArrowRight,
  Bell,
  BookOpen,
  Building2,
  ChartGantt,
  Database,
  FileText,
  Gauge,
  Inbox,
  Link2,
  type LucideIcon,
  Network,
  Plus,
  Rocket,
  Search,
  Settings,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  SquareCheck,
  Target,
  UserRound,
  Users,
} from "lucide-react"
import { useTranslation } from "react-i18next"
import { CapacityService } from "@/client"
import { SessionHistory } from "@/components/Bot/SessionHistory"
import { capacityKeys } from "@/components/Capacity/queries"
import {
  resolveWorkloadRingState,
  type WorkloadRingState,
} from "@/components/Capacity/WorkloadRingBadge"
import { discardAssistantTurn } from "@/components/Chat/assistantTurnStore"
import { AdminConversations } from "@/components/Sidebar/AdminConversations"
import { shouldShowHistory } from "@/components/Sidebar/spaceHistory"
import { User } from "@/components/Sidebar/User"
import { Button } from "@/components/ui/button"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
} from "@/components/ui/select"
import {
  type AssistantMode,
  useAssistantWorkspace,
} from "@/hooks/useAssistantWorkspace"
import useAuth from "@/hooks/useAuth"
import {
  rememberConversation,
  useCurrentConversation,
} from "@/hooks/useCurrentConversation"
import { useInbox } from "@/hooks/useInbox"
import { useOrg } from "@/hooks/useOrg"
import { usePendingApprovals } from "@/hooks/usePendingApprovals"
import { useSetup } from "@/hooks/useSetup"
import { cn } from "@/lib/utils"

export const spaceTitleKeys = {
  daily: "common.nav.spaces.daily",
  admin: "common.nav.spaces.admin",
  settings: "common.nav.spaces.settings",
} as const

export type Space = keyof typeof spaceTitleKeys
export const CMDK_OPEN_EVENT = "orgpace:open-cmdk"

const ADMIN_PATHS = new Set([
  "/admin/rules",
  "/admin/data-ai",
  "/admin/audit",
  "/onboarding",
])
const DATA_AI_TABS: Record<string, string> = {
  sources: "sources",
  "work-records": "workRecords",
  model: "model",
  bot: "builtInBot",
  im: "imChannels",
}
const WORKLOAD_META: Record<WorkloadRingState, [string, string]> = {
  regular: ["bg-teal-500/12 text-teal-700 dark:text-teal-300", "regular"],
  elastic: ["bg-amber-500/15 text-amber-700 dark:text-amber-300", "elastic"],
  over_limit: ["bg-red-500/15 text-red-700 dark:text-red-300", "overLimit"],
  unconfirmed: ["bg-muted text-muted-foreground", "unconfirmed"],
}

type NavDest = {
  to: string
  search?: { tab: string } | { mode: AssistantMode }
}
type WorkloadPill = { label: string; state: WorkloadRingState }
type Item = {
  title: string
  icon: LucideIcon
  to: string
  search?:
    | { tab: string }
    | { mode: AssistantMode }
    | { section: "account" | "integrations" | "preferences" }
  badge?: number
  dot?: boolean
  shortcut?: string
  tag?: string
  workload?: WorkloadPill
}
type Group = { title?: string; items: Item[] }

export function resolveEffectiveCapacityTab(
  tab: unknown,
  manages: boolean,
  hasEmployee: boolean,
): "team" | "mine" | null {
  if (manages && (tab === "team" || !hasEmployee)) return "team"
  return hasEmployee ? "mine" : null
}

export const resolveCanPlan = (
  capacityEnabled: boolean | undefined,
  employeeId: string | null | undefined,
  manages: boolean,
) => Boolean(capacityEnabled && (employeeId || manages))

export function resolveNavSpace(pathname: string, isAdmin: boolean): Space {
  const path = pathname.replace(/\/$/, "") || "/"
  if (path === "/settings" || path === "/oauth/consent") return "settings"
  return isAdmin && ADMIN_PATHS.has(path) ? "admin" : "daily"
}

export function resolveDailyHomeDestination(p: {
  isAdmin: boolean
  managesEmployees: boolean
  hasEmployee: boolean
  hasOrg: boolean
  assistantSearch?: { mode: AssistantMode }
}): NavDest {
  if (p.isAdmin || p.hasEmployee)
    return { to: "/assistant", search: p.assistantSearch }
  if (p.managesEmployees) return { to: "/employees" }
  return { to: p.hasOrg ? "/inbox" : "/assistant" }
}

const mk = (
  to: string,
  title: string,
  icon: LucideIcon,
  extra?: Partial<Omit<Item, "to" | "title" | "icon">>,
): Item => ({ to, title, icon, ...extra })

const group = (title: string, items: (Item | false | undefined)[]): Group => ({
  title,
  items: items.filter((i): i is Item => Boolean(i)),
})

export function useWorkspaceNavigation() {
  const { t } = useTranslation()
  const { org, roles, employeeId } = useOrg()
  const setup = useSetup()
  const inbox = useInbox()
  const { capacity, totalCount: pending } = usePendingApprovals()
  const { pathname, search } = useLocation()
  const path = pathname.replace(/\/$/, "") || "/"
  const isAdmin = roles.includes("org_admin")
  const manages = isAdmin || roles.includes("dept_manager")
  const isAssistant = path === "/assistant"
  const { searchMode } = useAssistantWorkspace()
  const assistantSearch = searchMode ? { mode: searchMode } : undefined
  const ownProfile = employeeId ? `/employees/${employeeId}` : undefined
  const unread = inbox.data?.unread_count ?? 0
  const canPlan = resolveCanPlan(capacity.data?.enabled, employeeId, manages)
  const w0 = useQuery({
    queryKey: capacityKeys.workloadMe(org?.id ?? ""),
    queryFn: async () =>
      (await CapacityService.getMyWorkload({ path: { org_id: org!.id } })).data,
    enabled: Boolean(canPlan && org?.id && employeeId),
    retry: false,
    staleTime: 60_000,
  }).data?.weeks?.[0]

  const pill: WorkloadPill | undefined = w0
    ? (() => {
        const unconfirmed =
          w0.status !== "confirmed" || w0.other_percent == null
        const pct = unconfirmed
          ? null
          : Math.round((w0.other_percent ?? 0) + w0.platform_percent)
        const state: WorkloadRingState = unconfirmed
          ? "unconfirmed"
          : pct! > w0.capacity_percent
            ? "over_limit"
            : resolveWorkloadRingState(pct, false)
        const tier = t(`common.nav.workloadTier.${WORKLOAD_META[state][1]}`)
        return { state, label: pct == null ? tier : `${pct}% ${tier}` }
      })()
    : undefined

  const incomplete = Boolean(
    isAdmin && setup.data && setup.data.all_milestones_completed !== true,
  )
  const ti = (k: string) => t(`common.nav.items.${k}`)
  const tg = (k: string) => t(`common.nav.groups.${k}`)
  const tb = (
    to: string,
    tab: string,
    k: string,
    icon: LucideIcon,
    x?: Partial<Item>,
  ) => mk(to, ti(k), icon, { search: { tab }, ...x })

  const groups: Record<Space, Group[]> = {
    daily: [
      group(tg("assistantAndInbox"), [
        (isAdmin || Boolean(employeeId)) &&
          mk("/assistant", ti("aiAssistant"), Sparkles, {
            search: assistantSearch,
          }),
        Boolean(org) &&
          mk("/inbox", ti("inbox"), Inbox, { badge: unread, shortcut: "G I" }),
        (manages || pending > 0) &&
          mk("/reviews", ti("reviews"), SquareCheck, { badge: pending }),
      ]),
      ...(canPlan
        ? [
            group(tg("goalsAndSchedule"), [
              mk("/plan", ti("goals"), Target),
              mk("/plan/schedule", ti("schedule"), ChartGantt, {
                shortcut: "G S",
              }),
            ]),
            group(tg("workload"), [
              Boolean(employeeId) &&
                tb("/capacity", "mine", "myWorkload", Gauge, {
                  workload: pill,
                }),
              manages && tb("/capacity", "team", "teamWorkload", Users),
            ]),
          ]
        : []),
      group(tg("membersAndOrg"), [
        Boolean(ownProfile) && mk(ownProfile!, ti("myProfile"), UserRound),
        manages &&
          mk("/employees", ti("employees"), Users, { shortcut: "G E" }),
        manages && mk("/org-chart", ti("orgChart"), Network),
      ]),
    ],
    admin: isAdmin
      ? [
          group(tg("capabilitiesAndRules"), [
            tb("/admin/rules", "approval", "approvalRules", ShieldCheck),
            tb("/admin/rules", "capacity", "capacityRules", SlidersHorizontal),
            tb("/admin/rules", "reminders", "reminders", Bell),
            tb("/admin/rules", "dictionary", "dictionary", BookOpen, {
              tag: t("common.nav.readOnlyArchive"),
            }),
          ]),
          group(tg("dataAndAi"), [
            tb("/admin/data-ai", "sources", "dataAiCenter", Database),
            mk("/admin/audit", ti("auditLogs"), FileText),
            mk("/onboarding", ti("onboardingGuide"), Rocket, {
              dot: incomplete,
            }),
          ]),
        ]
      : [],
    settings: [
      group(tg("personal"), [
        mk("/settings", ti("accountSecurity"), UserRound, {
          search: { section: "account" },
        }),
        mk("/settings", ti("integrations"), Link2, {
          search: { section: "integrations" },
        }),
        mk("/settings", ti("preferences"), SlidersHorizontal, {
          search: { section: "preferences" },
        }),
      ]),
    ],
  }

  const effectiveTab =
    path === "/capacity"
      ? resolveEffectiveCapacityTab(search.tab, manages, Boolean(employeeId))
      : null
  const space = resolveNavSpace(path, isAdmin)
  const pagePath = isAssistant
    ? "/assistant"
    : path.startsWith("/reviews/")
      ? "/reviews"
      : path === "/plan/schedule" ||
          path === "/collab" ||
          path.startsWith("/collab/")
        ? "/plan/schedule"
        : path.startsWith("/plan/")
          ? "/plan"
          : path
  const candidates = groups[space]
    .flatMap((g) => g.items)
    .filter((i) => i.to === pagePath)
  const active =
    candidates.find(
      (i) =>
        !i.search ||
        ("tab" in i.search
          ? path === "/capacity"
            ? i.search.tab === effectiveTab
            : path === "/admin/data-ai" || i.search.tab === search.tab
          : "section" in i.search
            ? i.search.section === (search.section ?? "account")
            : true),
    ) ?? candidates[0]

  const dataAiKey =
    typeof search.tab === "string"
      ? (DATA_AI_TABS[search.tab] ?? "sources")
      : "sources"
  const pageTitle =
    path === "/capacity"
      ? t("common.nav.titles.capacityAndWorkload")
      : path === "/admin/data-ai"
        ? ti(dataAiKey)
        : (active?.title ??
          (path.startsWith("/employees/")
            ? t("common.nav.titles.employeeDetail")
            : pagePath === "/plan/schedule"
              ? ti("schedule")
              : pagePath === "/plan"
                ? ti("goals")
                : path === "/find-people"
                  ? t("common.nav.titles.findPeople")
                  : path === "/oauth/consent"
                    ? t("common.nav.titles.oauthConsent")
                    : undefined))

  return {
    space,
    isAdmin,
    pageTitle,
    isAssistant,
    groups: groups[space],
    active,
    dailyHome: resolveDailyHomeDestination({
      isAdmin,
      managesEmployees: manages,
      hasEmployee: Boolean(employeeId),
      hasOrg: Boolean(org),
      assistantSearch,
    }),
    adminEntry: isAdmin
      ? { to: "/admin/rules", search: { tab: "approval" } as const }
      : undefined,
  }
}

export function SpacePanel({
  space,
  isAdmin,
  groups,
  active,
  isAssistant,
  dailyHome,
  adminEntry,
  hideUser,
  onNavigate,
  onOpenCommandPalette,
}: Pick<
  ReturnType<typeof useWorkspaceNavigation>,
  | "space"
  | "isAdmin"
  | "groups"
  | "active"
  | "isAssistant"
  | "dailyHome"
  | "adminEntry"
> & {
  hideUser?: boolean
  onNavigate?: () => void
  onOpenCommandPalette?: () => void
}) {
  const { t } = useTranslation()
  const { user } = useAuth()
  const { org, memberships, setOrg } = useOrg()
  const { mode, searchMode, storageKey } = useAssistantWorkspace()
  const { pathname, search } = useLocation()
  const navigate = useNavigate()
  const remembered = useCurrentConversation(storageKey)
  const session =
    pathname === "/assistant" && typeof search.session === "string"
      ? search.session
      : undefined
  const showHistory = shouldShowHistory(space, isAssistant) && org && storageKey
  const admin = space === "admin"
  const orgBadge = (
    <span
      className={cn(
        "flex size-7 shrink-0 items-center justify-center rounded-md text-xs font-semibold",
        admin
          ? "bg-amber-500/20 text-amber-300 ring-1 ring-amber-400/40"
          : "bg-foreground text-background",
      )}
    >
      {org?.name.slice(0, 1) || t("common.orgFallback")}
    </span>
  )
  const linkCls = admin
    ? "text-slate-300 hover:bg-slate-800/80 hover:text-white aria-[current=page]:bg-amber-500/15 aria-[current=page]:font-semibold aria-[current=page]:text-amber-200"
    : "text-muted-foreground hover:bg-sidebar-accent hover:text-foreground aria-[current=page]:bg-blue-50 aria-[current=page]:font-semibold aria-[current=page]:text-blue-700 dark:aria-[current=page]:bg-blue-500/15 dark:aria-[current=page]:text-blue-300"

  const trailing = (item: Item) =>
    item.tag ? (
      <span
        aria-hidden="true"
        className="ml-auto shrink-0 rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300"
      >
        {item.tag}
      </span>
    ) : item.workload ? (
      <span
        aria-hidden="true"
        data-testid="my-workload-badge"
        data-load-state={item.workload.state}
        className={cn(
          "ml-auto shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-medium tabular-nums",
          WORKLOAD_META[item.workload.state][0],
        )}
      >
        {item.workload.label}
      </span>
    ) : item.badge || item.shortcut ? (
      <span className="ml-auto flex shrink-0 items-center gap-1.5">
        {!!item.badge && (
          <span className="rounded-full bg-primary/10 px-1.5 text-xs tabular-nums text-primary">
            {item.badge}
          </span>
        )}
        {item.shortcut && (
          <span
            aria-hidden="true"
            className="font-mono text-[10px] text-muted-foreground/70"
          >
            {item.shortcut}
          </span>
        )}
      </span>
    ) : null

  return (
    <div
      data-nav-space={space}
      className={cn(
        "flex h-full min-h-0 flex-col",
        admin && "bg-slate-950 text-slate-100",
      )}
    >
      <div
        className={cn(
          "flex h-12 shrink-0 items-center gap-2 border-b px-3",
          admin ? "border-slate-800" : "border-surface-border",
        )}
      >
        {memberships.length > 1 ? (
          <Select
            value={org?.id}
            onValueChange={(id) => {
              setOrg(id)
              if (pathname !== "/oauth/consent") navigate({ to: "/" })
            }}
          >
            <SelectTrigger
              aria-label={t("common.nav.aria.switchOrg")}
              title={org?.name}
              className={cn(
                "h-8 min-w-0 flex-1 gap-2 border-0 bg-transparent px-1 shadow-none",
                admin && "text-slate-100",
              )}
            >
              {orgBadge}
              <span className="truncate text-sm font-semibold">
                {org?.name}
              </span>
            </SelectTrigger>
            <SelectContent>
              {memberships.map(({ org: m }) => (
                <SelectItem key={m.id} value={m.id}>
                  {m.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        ) : (
          <div
            className="flex min-w-0 flex-1 items-center gap-2"
            title={org?.name}
            role="img"
            aria-label={org?.name || t("common.nav.aria.organization")}
          >
            {orgBadge}
            <span className="truncate text-sm font-semibold">
              {org?.name || t("common.appTitle")}
            </span>
          </div>
        )}
        <span
          className={cn(
            "shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium",
            admin
              ? "bg-amber-500/15 text-amber-300 ring-1 ring-amber-400/30"
              : space === "settings"
                ? "bg-blue-500/12 text-blue-700 dark:text-blue-300"
                : "bg-muted text-muted-foreground",
          )}
        >
          {t(spaceTitleKeys[space])}
        </span>
      </div>

      {space === "daily" && (
        <div className="shrink-0 px-2.5 pt-2.5 pb-1">
          <button
            type="button"
            data-testid="cmdk-trigger"
            onClick={() => {
              onOpenCommandPalette?.()
              if (typeof window !== "undefined")
                window.dispatchEvent(new CustomEvent(CMDK_OPEN_EVENT))
            }}
            className="flex h-8 w-full items-center gap-2 rounded-md border border-surface-border bg-surface px-2.5 text-xs text-muted-foreground hover:bg-sidebar-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
          >
            <Search className="size-3.5 shrink-0" aria-hidden="true" />
            <span className="truncate">{t("common.nav.cmdkPlaceholder")}</span>
            <span
              aria-hidden="true"
              className="ml-auto rounded border border-surface-border bg-muted/60 px-1 py-0.5 font-mono text-[10px] leading-none"
            >
              ⌘K
            </span>
          </button>
        </div>
      )}

      <nav
        aria-label={t("common.nav.aria.spaceNav")}
        className={cn(
          "min-h-0 flex-1 px-2 py-2",
          showHistory ? "flex flex-col" : "overflow-y-auto",
        )}
      >
        <div
          className={cn(
            "shrink-0",
            showHistory && "max-h-[58%] overflow-y-auto",
          )}
        >
          {groups
            .filter((g) => g.items.length)
            .map(({ title, items }) => (
              <div className="mb-3 shrink-0" key={title ?? space}>
                {title && (
                  <p
                    className={cn(
                      "mb-1 px-2 text-[11px] font-medium",
                      admin ? "text-slate-400" : "text-muted-foreground",
                    )}
                  >
                    {title}
                  </p>
                )}
                <ul className="space-y-0.5">
                  {items.map((item) => (
                    <li
                      key={`${item.to}:${item.title}`}
                      className="flex items-center gap-1"
                    >
                      <Link
                        to={item.to}
                        search={item.search}
                        activeOptions={{ exact: true }}
                        aria-current={item === active ? "page" : undefined}
                        onClick={onNavigate}
                        className={cn(
                          "flex min-h-8 min-w-0 flex-1 items-center gap-2 rounded-md px-2.5 py-1 text-[13px] focus-visible:outline-2 focus-visible:outline-ring",
                          linkCls,
                        )}
                      >
                        <item.icon
                          className="size-3.5 shrink-0"
                          aria-hidden="true"
                        />
                        <span className="truncate">{item.title}</span>
                        {item.dot && (
                          <span
                            aria-hidden="true"
                            data-testid="onboarding-progress-dot"
                            className="size-2 shrink-0 rounded-full bg-rose-500"
                          />
                        )}
                        {trailing(item)}
                      </Link>
                      {item.to === "/assistant" && storageKey && (
                        <Button
                          variant="ghost"
                          size="icon-sm"
                          aria-label={t("common.nav.newConversation")}
                          title={t("common.nav.newConversation")}
                          onClick={() => {
                            discardAssistantTurn(storageKey)
                            rememberConversation(storageKey, "")
                            navigate({
                              to: "/assistant",
                              search: { mode: searchMode },
                              state: { assistantRestart: Date.now() },
                            })
                            onNavigate?.()
                          }}
                        >
                          <Plus aria-hidden="true" />
                        </Button>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
        </div>
        {showHistory && (
          <div className="mt-1 flex min-h-0 flex-1 flex-col border-t border-surface-border pt-2">
            <h2 className="mb-1 shrink-0 px-2 text-[11px] font-medium text-muted-foreground">
              {t("common.nav.recentConversations")}
            </h2>
            {mode === "admin" ? (
              <AdminConversations
                orgId={org.id}
                selected={
                  isAssistant ? (session ?? remembered ?? undefined) : undefined
                }
                onSelect={onNavigate}
              />
            ) : (
              <SessionHistory
                orgId={org.id}
                currentId={
                  pathname === "/assistant"
                    ? (session ?? remembered)
                    : undefined
                }
                explicitMode={searchMode === "personal"}
                onSelect={onNavigate}
              />
            )}
          </div>
        )}
      </nav>

      <div
        className={cn(
          "shrink-0 space-y-1.5 border-t px-2 py-2",
          admin ? "border-slate-800" : "border-surface-border",
        )}
      >
        {admin || space === "settings" ? (
          <Link
            to={dailyHome.to}
            search={dailyHome.search}
            onClick={onNavigate}
            className={cn(
              "flex min-h-8 w-full items-center gap-2 rounded-md border px-2.5 py-1.5 text-xs font-medium",
              admin
                ? "border-slate-700 bg-slate-900 text-slate-100 hover:bg-slate-800"
                : "border-surface-border bg-surface text-foreground hover:bg-sidebar-accent",
            )}
          >
            <ArrowLeft className="size-3.5 shrink-0" aria-hidden="true" />
            <span className="truncate">{t("common.nav.exitAdminSpace")}</span>
          </Link>
        ) : (
          <>
            <Link
              to="/settings"
              onClick={onNavigate}
              className="flex min-h-8 w-full items-center gap-2 rounded-md px-2.5 py-1 text-[13px] text-muted-foreground hover:bg-sidebar-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
            >
              <Settings className="size-3.5 shrink-0" aria-hidden="true" />
              <span className="truncate">
                {t("common.nav.spaces.settings")}
              </span>
              <span
                aria-hidden="true"
                className="ml-auto shrink-0 rounded-full bg-blue-500/10 px-1.5 py-0.5 text-[10px] font-medium text-blue-700 dark:text-blue-300"
              >
                {t("common.nav.selfBadge")}
              </span>
            </Link>
            {isAdmin && adminEntry ? (
              <Link
                to={adminEntry.to}
                search={adminEntry.search}
                data-testid="enter-admin-space"
                onClick={onNavigate}
                className="flex min-h-8 w-full items-center gap-2 rounded-md border border-amber-500/30 bg-amber-500/8 px-2.5 py-1.5 text-[13px] font-medium text-amber-800 hover:bg-amber-500/15 dark:text-amber-300"
              >
                <Building2 className="size-3.5 shrink-0" aria-hidden="true" />
                <span className="truncate">
                  {t("common.nav.enterAdminSpace")}
                </span>
                <ArrowRight
                  className="ml-auto size-3.5 shrink-0"
                  aria-hidden="true"
                />
              </Link>
            ) : (
              <p
                data-testid="non-admin-space-hint"
                className="px-2.5 py-1 text-[11px] leading-snug text-muted-foreground"
              >
                {t("common.nav.nonAdminSpaceHint")}
              </p>
            )}
          </>
        )}
        {!hideUser && <User user={user} />}
      </div>
    </div>
  )
}
