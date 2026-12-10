import {
  createFileRoute,
  Outlet,
  useChildMatches,
  useNavigate,
} from "@tanstack/react-router"
import { useTranslation } from "react-i18next"
import {
  useCapacityDisabled,
  useCapacitySettings,
} from "@/components/Capacity/shared"
import {
  type CommandCenterDestination,
  validatePlanSearch,
} from "@/components/CommandCenter/contextRouting"
import { PlanWorkspace } from "@/components/CommandCenter/PlanWorkspace"
import { OrgState } from "@/components/Profile/OrgState"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import useAuth from "@/hooks/useAuth"
import { useOrg } from "@/hooks/useOrg"
import i18n from "@/i18n"

export const Route = createFileRoute("/_layout/plan")({
  component: PlanRouteLayout,
  validateSearch: validatePlanSearch,
  head: () => ({
    meta: [{ title: i18n.t("common.nav.titles.commandCenterPlan") }],
  }),
})

function PlanRouteLayout() {
  const childMatches = useChildMatches()
  const { quarter, q, overview } = Route.useSearch()
  const navigate = useNavigate()
  if (childMatches.length > 0) return <Outlet />
  return (
    <PlanShell
      quarter={quarter}
      q={q}
      overview={overview}
      onUpdateSearch={(next) =>
        void navigate({
          to: "/plan",
          search: { ...next, ...(overview ? { overview } : {}) },
        })
      }
    />
  )
}

export function PlanShell({
  goalId,
  quarter,
  q,
  overview,
  focusDocs,
  onUpdateSearch,
}: {
  goalId?: string
  quarter?: string
  q?: string
  overview?: "1"
  focusDocs?: boolean
  onUpdateSearch: (next: { quarter?: string; q?: string }) => void
}) {
  const { t } = useTranslation()
  const { user } = useAuth()
  const { org, roles, managedDepartmentIds } = useOrg()
  const settings = useCapacitySettings(org?.id)
  const disabled = useCapacityDisabled(org?.id)
  const navigate = useNavigate()
  if (!org) return <OrgState />
  if (disabled || settings.data?.enabled === false)
    return <p role="status">{t("collab.disabled")}</p>
  if (settings.isPending) return <ProfileLoading />
  if (settings.isError) return <ProfileError retry={() => settings.refetch()} />

  const go = (dest: CommandCenterDestination) =>
    void navigate(dest as Parameters<typeof navigate>[0])
  return (
    <PlanWorkspace
      key={org.id}
      orgId={org.id}
      currentUserId={user?.id}
      roles={roles}
      managedDepartmentIds={managedDepartmentIds}
      goalId={goalId}
      quarter={quarter}
      q={q}
      overview={overview === "1"}
      focusDocs={focusDocs}
      onUpdateSearch={onUpdateSearch}
      onNavigate={go}
    />
  )
}
