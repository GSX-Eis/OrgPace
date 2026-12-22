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
import { PlanCanvasShell } from "@/components/PlanCanvas/PlanCanvasShell"
import { PlanListPage } from "@/components/PlanCanvas/PlanListPage"
import { canManagePlans } from "@/components/PlanCanvas/planCanvasHelpers"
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
  if (childMatches.length > 0) return <Outlet />
  return <PlanShell />
}

export function PlanShell({ goalId }: { goalId?: string }) {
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
  return goalId ? (
    <PlanCanvasShell
      key={`${org.id}:${goalId}`}
      orgId={org.id}
      goalId={goalId}
      onNavigate={go}
    />
  ) : (
    <PlanListPage
      key={`${org.id}:${user?.id ?? ""}`}
      orgId={org.id}
      userId={user?.id}
      canCreate={canManagePlans(roles, managedDepartmentIds)}
      onNavigate={go}
    />
  )
}
