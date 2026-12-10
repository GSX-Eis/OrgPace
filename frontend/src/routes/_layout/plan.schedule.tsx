import { createFileRoute, useNavigate } from "@tanstack/react-router"
import { useTranslation } from "react-i18next"
import {
  useCapacityDisabled,
  useCapacitySettings,
} from "@/components/Capacity/shared"
import { CollabWorkbench } from "@/components/Collab/CollabWorkbench"
import {
  type CommandCenterDestination,
  validateCollabSearch,
} from "@/components/CommandCenter/contextRouting"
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
  const { project, goal, tab, patch, draft, quarter, q, audit, work } =
    validateCollabSearch(Route.useSearch())
  const navigate = useNavigate()
  if (!org) return <OrgState />
  if (disabled || settings.data?.enabled === false)
    return <p role="status">{t("collab.disabled")}</p>
  if (settings.isPending) return <ProfileLoading />
  if (settings.isError) return <ProfileError retry={() => settings.refetch()} />

  return (
    <CollabWorkbench
      key={org.id}
      orgId={org.id}
      focusedProjectId={project}
      selectedGoalId={goal}
      activeTab={tab}
      selectedPatchId={patch}
      draftCardId={draft}
      quarter={quarter}
      searchQuery={q}
      highlightedAuditId={audit}
      workId={work}
      onSearchChange={(next) =>
        void navigate({ to: "/plan/schedule", search: next })
      }
      onNavigateCommandCenter={(dest: CommandCenterDestination) =>
        void navigate(dest as Parameters<typeof navigate>[0])
      }
    />
  )
}
