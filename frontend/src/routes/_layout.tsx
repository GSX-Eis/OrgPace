import { useQuery } from "@tanstack/react-query"
import { createFileRoute, Link, Outlet, redirect } from "@tanstack/react-router"
import axios, { AxiosError } from "axios"
import {
  ArrowLeft,
  ChevronRight,
  Menu,
  PanelLeft,
  Search,
  ShieldAlert,
} from "lucide-react"
import { useTranslation } from "react-i18next"
import { AdminService, UsersService } from "@/client"
import { AssistantHeader } from "@/components/Chat/AssistantHeader"
import { LanguageSwitch } from "@/components/Common/LanguageSwitch"
import { TOPBAR_ACTIONS_ID } from "@/components/Common/TopbarSlot"
import { CommandPalette } from "@/components/Navigation/CommandPalette"
import { LegacyMigrationBanner } from "@/components/Navigation/LegacyMigrationBanner"
import {
  CMDK_OPEN_EVENT,
  SpacePanel,
  spaceTitleKeys,
  useWorkspaceNavigation,
} from "@/components/Sidebar/SpacePanel"
import { User } from "@/components/Sidebar/User"
import { Button } from "@/components/ui/button"
import {
  Sheet,
  SheetContent,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet"
import { SidebarProvider, useSidebar } from "@/components/ui/sidebar"
import useAuth, { clearAuthToken, isLoggedIn } from "@/hooks/useAuth"
import { useOrg } from "@/hooks/useOrg"
import { getLocale, syncUserLocale } from "@/i18n"
import { cn } from "@/lib/utils"
import { authReturnPath } from "@/utils"

export const Route = createFileRoute("/_layout")({
  component: Layout,
  beforeLoad: async ({ location }) => {
    if (
      location.pathname.replace(/\/$/, "") === "/employees" &&
      new URLSearchParams(location.searchStr).get("view") === "org-chart"
    )
      throw redirect({ to: "/org-chart", replace: true })
    const search = authReturnPath(location.pathname, location.searchStr)
      ? { next: location.href }
      : undefined
    if (!isLoggedIn()) {
      throw redirect({
        to: "/login",
        search,
      })
    }
    try {
      // The route guard handles auth errors without the global reload interceptor.
      const { data: user } = await UsersService.readUserMe({
        axios,
        headers: { "Accept-Language": getLocale() },
      })
      syncUserLocale(user.preferred_locale)
      if (user.must_change_password) {
        throw redirect({ to: "/change-password", search })
      }
    } catch (error) {
      if (
        error instanceof AxiosError &&
        [401, 403].includes(error.response?.status ?? 0)
      ) {
        if (error.response?.data?.detail?.code === "password_change_required") {
          throw redirect({ to: "/change-password", search })
        }
        clearAuthToken()
        throw redirect({ to: "/login", search })
      }
      throw error
    }
  },
})

function Layout() {
  return (
    <SidebarProvider>
      <Workspace />
    </SidebarProvider>
  )
}

function Workspace() {
  const { t } = useTranslation()
  const { user } = useAuth()
  const { org } = useOrg()
  const { open, openMobile, setOpenMobile, toggleSidebar, isMobile } =
    useSidebar()
  const navigation = useWorkspaceNavigation()
  const { space, pageTitle, isAssistant, dailyHome } = navigation
  const isAdminSpace = space === "admin"
  const impact = useQuery({
    queryKey: ["admin", "policy-impact", org?.id],
    queryFn: async () =>
      (await AdminService.getPolicyImpact({ path: { org_id: org!.id } })).data,
    enabled: Boolean(isAdminSpace && org && navigation.isAdmin),
    staleTime: 60_000,
    retry: false,
  }).data

  return (
    <>
      <CommandPalette />
      {open && !isMobile && (
        <aside
          id="workspace-navigation"
          className={cn(
            "sticky top-0 hidden h-dvh shrink-0 flex-col border-r md:flex",
            isAdminSpace
              ? "w-64 border-slate-800 bg-slate-950"
              : isAssistant
                ? "w-64 bg-sidebar"
                : "w-60 border-surface-border bg-workspace-panel",
          )}
        >
          <SpacePanel {...navigation} />
        </aside>
      )}
      <div
        className={`flex min-w-0 flex-1 flex-col ${isAssistant ? "h-dvh" : ""}`}
      >
        <div className="sticky top-0 z-10 shrink-0">
          {isAdminSpace && (
            <div
              data-testid="admin-context-bar"
              className="flex flex-wrap items-center justify-between gap-2 border-b-2 border-[#f59e0b] bg-gradient-to-r from-[#0f172a] to-[#1e293b] px-3 py-2 text-xs text-slate-100 md:px-4"
            >
              <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-0.5">
                <ShieldAlert
                  className="size-4 shrink-0 text-amber-400"
                  aria-hidden="true"
                />
                <span className="shrink-0 font-semibold text-amber-300">
                  {t("common.nav.adminContextTitle")}
                </span>
                <span className="min-w-0 text-[11px] text-slate-300 sm:text-xs">
                  {t(
                    impact
                      ? "common.nav.adminContextImpact"
                      : "common.nav.adminContextWarning",
                    {
                      orgName: org?.name ?? t("common.appTitle"),
                      employees: impact?.active_employees_count,
                      departments: impact?.department_count,
                    },
                  )}
                </span>
              </div>
              <Link
                to={dailyHome.to}
                search={dailyHome.search}
                data-testid="exit-admin-space"
                className="inline-flex shrink-0 items-center gap-1 rounded-md border border-slate-600 bg-slate-800/80 px-2.5 py-1 text-xs font-medium text-white hover:bg-slate-700"
              >
                <ArrowLeft className="size-3.5" aria-hidden="true" />
                {t("common.nav.exitAdminSpace")}
              </Link>
            </div>
          )}
          <header
            className={cn(
              "flex h-12 shrink-0 items-center gap-1 border-b px-1.5 sm:gap-2 sm:px-3 md:px-4",
              isAssistant
                ? "bg-background"
                : "border-surface-border bg-surface",
            )}
          >
            {isMobile ? (
              <Sheet open={openMobile} onOpenChange={setOpenMobile}>
                <SheetTrigger asChild>
                  <Button
                    size="icon-sm"
                    variant="ghost"
                    className="max-sm:size-7"
                    aria-label={t("common.nav.aria.openSpaceNav")}
                  >
                    <Menu aria-hidden="true" />
                  </Button>
                </SheetTrigger>
                <SheetContent
                  side="left"
                  aria-describedby={undefined}
                  className={cn(
                    "max-w-full gap-0 p-0",
                    isAdminSpace
                      ? "w-64 border-slate-800 bg-slate-950"
                      : isAssistant
                        ? "w-64 bg-sidebar"
                        : "w-60 border-surface-border bg-workspace-panel",
                  )}
                >
                  <SheetTitle className="sr-only">
                    {t("common.nav.aria.spaceNav")}
                  </SheetTitle>
                  <SpacePanel
                    {...navigation}
                    hideUser
                    onNavigate={() => setOpenMobile(false)}
                  />
                </SheetContent>
              </Sheet>
            ) : (
              <Button
                size="icon-sm"
                variant="ghost"
                aria-label={
                  open
                    ? t("common.nav.aria.collapseSpaceNav")
                    : t("common.nav.aria.expandSpaceNav")
                }
                aria-expanded={open}
                aria-controls={open ? "workspace-navigation" : undefined}
                onClick={toggleSidebar}
              >
                <PanelLeft aria-hidden="true" />
              </Button>
            )}
            <Button
              size="icon-sm"
              variant="ghost"
              data-testid="cmdk-topbar-trigger"
              aria-label={t("common.nav.cmdk.open")}
              onClick={() => window.dispatchEvent(new Event(CMDK_OPEN_EVENT))}
            >
              <Search aria-hidden="true" />
            </Button>
            {isAssistant ? (
              <>
                <AssistantHeader />
                <LanguageSwitch />
                {isMobile && <User user={user} compact />}
              </>
            ) : (
              <>
                <nav
                  aria-label={t("common.nav.aria.breadcrumb")}
                  className="flex min-w-0 shrink-0 items-center gap-1 whitespace-nowrap text-[13px] sm:shrink sm:gap-1.5"
                >
                  {space === "settings" ? (
                    <span
                      data-testid="personal-scope-badge"
                      className="inline-flex shrink-0 items-center rounded-full bg-blue-500/12 px-2 py-0.5 text-xs font-medium text-blue-700 dark:text-blue-300"
                    >
                      {t("common.nav.spaces.personalScope")}
                    </span>
                  ) : (
                    <span
                      className={cn(
                        "truncate text-muted-foreground",
                        pageTitle && "hidden sm:inline",
                      )}
                    >
                      {t(spaceTitleKeys[space])}
                    </span>
                  )}
                  {pageTitle && (
                    <>
                      <ChevronRight
                        aria-hidden="true"
                        className="hidden size-3 shrink-0 text-muted-foreground sm:inline"
                      />
                      <span
                        aria-current="page"
                        className="truncate font-semibold"
                      >
                        {pageTitle}
                      </span>
                    </>
                  )}
                </nav>
                <div className="ml-auto flex min-w-0 items-center gap-1 sm:gap-1.5 md:max-w-[75%] md:gap-2">
                  <div
                    id={TOPBAR_ACTIONS_ID}
                    className="flex min-w-0 items-center gap-0.5 empty:hidden max-sm:overflow-x-auto max-sm:[&>*]:shrink-0 max-sm:[&>a:has(>svg:only-child)]:size-7 max-sm:[&>a:has(>svg:only-child)]:p-0 max-sm:[&>button:has(>svg+span.sr-only)]:size-7 max-sm:[&>button:has(>svg+span.sr-only)]:p-0 sm:gap-1 md:gap-2"
                  />
                  <LanguageSwitch />
                  {isMobile && <User user={user} compact />}
                </div>
              </>
            )}
          </header>
        </div>
        {/* Keep the outlet mounted while the router resolves the next match. */}
        <main
          data-workspace={isAssistant ? undefined : ""}
          className={
            isAssistant
              ? "min-h-0 flex-1"
              : "min-w-0 flex-1 bg-canvas [&:not(:has([data-workspace-page]))]:p-3 md:[&:not(:has([data-workspace-page]))]:p-4"
          }
        >
          <div className={isAssistant ? "h-full min-h-0" : undefined}>
            <LegacyMigrationBanner />
            <Outlet />
          </div>
        </main>
      </div>
    </>
  )
}
