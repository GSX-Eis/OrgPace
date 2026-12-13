import { createFileRoute, useNavigate } from "@tanstack/react-router"
import { useTranslation } from "react-i18next"
import {
  useCapacityDisabled,
  useCapacitySettings,
} from "@/components/Capacity/shared"
import {
  type CommandCenterDestination,
  validateCollabSearch,
} from "@/components/CommandCenter/contextRouting"
import { ScheduleOverview } from "@/components/PlanCanvas/ScheduleOverview"
import { OrgState } from "@/components/Profile/OrgState"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { useOrg } from "@/hooks/useOrg"
import i18n from "@/i18n"

export const Route = createFileRoute("/_layout/plan/schedule")({
  component: PlanSchedulePage,
  validateSearch: validateCollabSearch,
  head: () => ({ meta: [{ title: i18n.t("collab.pageTitle") }] }),
})

function PlanSchedulePage() {
  const { t } = useTranslation()
  const { org } = useOrg()
  const settings = useCapacitySettings(org?.id)
  const disabled = useCapacityDisabled(org?.id)
  const { goal, tab, patch, draft, audit } = validateCollabSearch(
    Route.useSearch(),
  )
  const navigate = useNavigate()
  if (!org) return <OrgState />
  if (disabled || settings.data?.enabled === false)
    return <p role="status">{t("collab.disabled")}</p>
  if (settings.isPending) return <ProfileLoading />
  if (settings.isError) return <ProfileError retry={() => settings.refetch()} />

  return (
    <ScheduleOverview
      key={org.id}
      orgId={org.id}
      selectedGoalId={goal}
      activeTab={tab}
      selectedPatchId={patch}
      draftCardId={draft}
      highlightedAuditId={audit}
      onSearchChange={(next) =>
        void navigate({ to: "/plan/schedule", search: next })
      }
      onNavigateCommandCenter={(dest: CommandCenterDestination) =>
        void navigate(dest as Parameters<typeof navigate>[0])
      }
    />
  )
}
