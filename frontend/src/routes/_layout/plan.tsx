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
  const { quarter, q } = Route.useSearch()
  const navigate = useNavigate()
  if (childMatches.length > 0) return <Outlet />
  return (
    <PlanShell
      quarter={quarter}
      q={q}
      onUpdateSearch={(next) => void navigate({ to: "/plan", search: next })}
    />
  )
}

export function PlanShell({
  goalId,
  quarter,
  q,
  focusDocs,
  onUpdateSearch,
}: {
  goalId?: string
  quarter?: string
  q?: string
  focusDocs?: boolean
  onUpdateSearch: (next: { quarter?: string; q?: string }) => void
}) {
  const { t } = useTranslation()
  const { org } = useOrg()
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
      goalId={goalId}
      quarter={quarter}
      q={q}
      focusDocs={focusDocs}
      onUpdateSearch={onUpdateSearch}
      onNavigate={go}
    />
  )
}
