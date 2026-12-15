import { Link } from "@tanstack/react-router"
import { ArrowLeft, ShieldAlert } from "lucide-react"
import type { ComponentType } from "react"
import { useTranslation } from "react-i18next"
import { OrgState } from "@/components/Profile/OrgState"
import { resolveDailyHomeDestination } from "@/components/Sidebar/SpacePanel"
import { Button } from "@/components/ui/button"
import { useAssistantWorkspace } from "@/hooks/useAssistantWorkspace"
import { useOrg } from "@/hooks/useOrg"

export function tabSearch(search: Record<string, unknown>): { tab?: string } {
  return { tab: typeof search.tab === "string" ? search.tab : undefined }
}

/** `copy` re-words the card for non-admin pages (e.g. the employee list) that reuse the same boundary layout. */
export function AdminPermissionBoundary({
  message,
  copy,
}: {
  message?: string
  copy?: { description: string }
}) {
  const { t } = useTranslation()
  const { org, roles, employeeId } = useOrg()
  const { searchMode } = useAssistantWorkspace()
  const isAdmin = roles.includes("org_admin")
  const dailyHome = resolveDailyHomeDestination({
    isAdmin,
    managesEmployees: isAdmin || roles.includes("dept_manager"),
    hasEmployee: Boolean(employeeId),
    hasOrg: Boolean(org),
    assistantSearch: searchMode ? { mode: searchMode } : undefined,
  })
  return (
    <div
      role="alert"
      data-testid="admin-permission-boundary"
      className="mx-auto my-8 flex max-w-lg items-start gap-3 rounded-xl border border-amber-500/30 bg-surface p-6 shadow-sm"
    >
      <ShieldAlert
        className="mt-0.5 size-5 shrink-0 text-amber-600 dark:text-amber-400"
        aria-hidden="true"
      />
      <div className="min-w-0 flex-1 space-y-2">
        {!copy && (
          <span className="inline-flex rounded-full bg-amber-500/12 px-2 py-0.5 text-[11px] font-medium text-amber-700 dark:text-amber-300">
            {t("admin.permissionBoundary.spaceBadge")}
          </span>
        )}
        <h1 className="text-base font-semibold">
          {message ?? t("admin.common.orgAdminRequired")}
        </h1>
        <p className="text-sm text-muted-foreground">
          {copy?.description ?? t("admin.permissionBoundary.description")}
        </p>
        {!copy && (
          <p className="text-xs text-muted-foreground">
            {t("admin.permissionBoundary.readOnlyDictionaryHint")}
          </p>
        )}
        <Button asChild size="sm" className="mt-1">
          <Link to={dailyHome.to} search={dailyHome.search}>
            <ArrowLeft className="size-3.5" aria-hidden="true" />
            {t("admin.permissionBoundary.backToDaily")}
          </Link>
        </Button>
      </div>
    </div>
  )
}

export function AdminSection({
  sections,
  tab,
  deniedMessage,
  navPath,
  navLabel,
}: {
  sections: { value: string; title?: string; component: ComponentType }[]
  tab?: string
  deniedMessage?: string
  navPath?: string
  navLabel?: string
}) {
  const { org, roles } = useOrg()
  if (!org) return <OrgState />
  if (deniedMessage && !roles.includes("org_admin"))
    return <AdminPermissionBoundary message={deniedMessage} />
  const {
    title,
    component: Content,
    value,
  } = sections.find((section) => section.value === tab) ?? sections[0]
  return (
    <div className="min-w-0 space-y-3" key={`${org.id}:${value}`}>
      {navPath && sections.length > 1 && (
        <nav
          aria-label={navLabel}
          className="flex flex-wrap gap-1 border-b border-surface-border pb-2"
        >
          {sections.map((s) => (
            <Link
              key={s.value}
              to={navPath}
              search={{ tab: s.value }}
              aria-current={s.value === value ? "page" : undefined}
              className="rounded-md px-3 py-1.5 text-sm text-muted-foreground hover:bg-muted hover:text-foreground aria-[current=page]:bg-primary/10 aria-[current=page]:font-semibold aria-[current=page]:text-primary"
            >
              {s.title ?? s.value}
            </Link>
          ))}
        </nav>
      )}
      {title && !navPath && <h1 className="sr-only">{title}</h1>}
      <Content />
    </div>
  )
}
