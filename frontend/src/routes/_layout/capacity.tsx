import { createFileRoute, redirect } from "@tanstack/react-router"
import type { ReactNode } from "react"
import { useTranslation } from "react-i18next"
import { tabSearch } from "@/components/Admin/AdminTabs"
import { toMondayIso, toWindowMondayIso } from "@/components/Capacity/dateUtils"
import { MyWorkload } from "@/components/Capacity/MyWorkload"
import {
  useCapacityDisabled,
  useCapacitySettings,
} from "@/components/Capacity/shared"
import { TeamWorkload } from "@/components/Capacity/TeamWorkload"
import { OrgState } from "@/components/Profile/OrgState"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { resolveEffectiveCapacityTab } from "@/components/Sidebar/SpacePanel"
import { useOrg } from "@/hooks/useOrg"
import i18n from "@/i18n"

const RETIRED_COLLAB_TABS = new Set([
  "outgoing",
  "incoming",
  "projects",
  "borrows",
])

/** Invalid or overflowing dates are dropped silently; valid dates snap to their Monday. */
const weekParam = (value: unknown) =>
  typeof value === "string"
    ? (toWindowMondayIso(value, 8) ?? undefined)
    : undefined
const overloadWeekParam = (value: unknown) =>
  typeof value === "string" ? (toMondayIso(value) ?? undefined) : undefined

export const Route = createFileRoute("/_layout/capacity")({
  component: CapacityPage,
  validateSearch: (
    search: Record<string, unknown>,
  ): { tab?: string; week?: string; overloadWeek?: string } => ({
    ...tabSearch(search),
    week: weekParam(search.week),
    overloadWeek: overloadWeekParam(search.overloadWeek),
  }),
  beforeLoad: ({ search }) => {
    const { tab } = search
    if (tab === "assignments")
      throw redirect({
        to: "/capacity",
        search: { tab: "mine" },
        replace: true,
      })
    if (tab === "approvals")
      throw redirect({
        to: "/reviews",
        search: { type: "workload" },
        replace: true,
      })
    if (tab && RETIRED_COLLAB_TABS.has(tab))
      throw redirect({
        to: "/plan/schedule",
        replace: true,
      })
  },
  head: () => ({ meta: [{ title: i18n.t("capacity.pageTitle") }] }),
})

function CapacityPage() {
  const { t } = useTranslation()
  const { org, roles, employeeId } = useOrg()
  const settings = useCapacitySettings(org?.id)
  const disabled = useCapacityDisabled(org?.id)
  if (!org) return <OrgState />
  if (disabled || settings.data?.enabled === false)
    return <p role="status">{t("capacity.disabled")}</p>
  if (settings.isPending) return <ProfileLoading />
  if (settings.isError) return <ProfileError retry={() => settings.refetch()} />
  const manages = roles.includes("org_admin") || roles.includes("dept_manager")
  return (
    <CapacityWorkspace
      key={org.id}
      orgId={org.id}
      manages={manages}
      hasEmployee={!!employeeId}
    />
  )
}

function CapacityWorkspace({
  orgId,
  manages,
  hasEmployee,
}: {
  orgId: string
  manages: boolean
  hasEmployee: boolean
}) {
  const { t } = useTranslation()
  const { tab, week, overloadWeek } = Route.useSearch()
  const navigate = Route.useNavigate()
  let title = t("capacity.titles.plan")
  let isTeamView = false
  let view: ReactNode = null
  const effectiveTab = resolveEffectiveCapacityTab(tab, manages, hasEmployee)
  if (effectiveTab === "team") {
    title = t("capacity.titles.team")
    isTeamView = true
    view = (
      <TeamWorkload
        orgId={orgId}
        view={{ week, overloadWeek }}
        onViewChange={(next) =>
          navigate({ search: (prev) => ({ ...prev, ...next }), replace: true })
        }
      />
    )
  } else if (effectiveTab === "mine") {
    title = t("capacity.titles.mine")
    view = <MyWorkload orgId={orgId} />
  }
  return (
    <div data-workspace-page={isTeamView ? "" : undefined} className="min-w-0">
      <h1 className="sr-only">{title}</h1>
      {view}
    </div>
  )
}
