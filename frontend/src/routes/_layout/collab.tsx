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
import { CollabWorkbench } from "@/components/Collab/CollabWorkbench"
import {
  type CollabTab,
  type CommandCenterDestination,
  validateCollabSearch,
} from "@/components/CommandCenter/contextRouting"
import { OrgState } from "@/components/Profile/OrgState"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { useOrg } from "@/hooks/useOrg"
import i18n from "@/i18n"

export type { CollabTab }

export const Route = createFileRoute("/_layout/collab")({
  component: CollabRouteLayout,
  validateSearch: validateCollabSearch,
  head: () => ({ meta: [{ title: i18n.t("collab.pageTitle") }] }),
})

function CollabRouteLayout() {
  const childMatches = useChildMatches()
  return childMatches.length > 0 ? <Outlet /> : <CollabPage />
}

function CollabPage() {
  const { t } = useTranslation()
  const { org, roles } = useOrg()
  const settings = useCapacitySettings(org?.id)
  const disabled = useCapacityDisabled(org?.id)
  const { goal, tab, patch, draft, quarter, q, audit } = Route.useSearch()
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
      canManageAll={
        roles.includes("org_admin") || roles.includes("dept_manager")
      }
      selectedGoalId={goal}
      activeTab={tab}
      selectedPatchId={patch}
      draftCardId={draft}
      quarter={quarter}
      searchQuery={q}
      highlightedAuditId={audit}
      onSearchChange={(next) => void navigate({ to: "/collab", search: next })}
      onNavigateCommandCenter={(dest: CommandCenterDestination) =>
        void navigate(dest as Parameters<typeof navigate>[0])
      }
    />
  )
}
