import { createFileRoute, Navigate, useLocation } from "@tanstack/react-router"
import { useTranslation } from "react-i18next"
import { useCapacitySettings } from "@/components/Capacity/shared"
import { OrgState } from "@/components/Profile/OrgState"
import { SetupError } from "@/components/Setup/SetupError"
import { useOrg } from "@/hooks/useOrg"
import { useSetup } from "@/hooks/useSetup"

export const Route = createFileRoute("/_layout/")({ component: Home })

function Home() {
  const { t } = useTranslation()
  const pathname = useLocation({ select: (location) => location.pathname })
  const { org, roles, employeeId } = useOrg()
  const setup = useSetup()
  const capacity = useCapacitySettings(org?.id)
  // This route can still render while the next page is loading.
  if (pathname !== "/") return null
  if (!org) return <OrgState />
  const managesEmployees =
    roles.includes("org_admin") || roles.includes("dept_manager")
  const canPlan = Boolean(
    capacity.data?.enabled && (employeeId || managesEmployees),
  )
  if (roles.includes("org_admin")) {
    if (setup.isPending || capacity.isPending)
      return <p role="status">{t("common.status.loading")}</p>
    if (setup.isError) return <SetupError error={setup.error} />
    if (!setup.data.completed) return <Navigate to="/onboarding" replace />
    return canPlan ? (
      <Navigate to="/collab" replace />
    ) : (
      <Navigate to="/assistant" search={{ mode: "admin" }} replace />
    )
  }
  if (employeeId || roles.includes("dept_manager")) {
    if (capacity.isPending)
      return <p role="status">{t("common.status.loading")}</p>
    if (canPlan) return <Navigate to="/collab" replace />
    if (employeeId) return <Navigate to="/assistant" replace />
    return <Navigate to="/employees" replace />
  }
  return <p>{t("common.nav.noEmployeeOrAdmin")}</p>
}
