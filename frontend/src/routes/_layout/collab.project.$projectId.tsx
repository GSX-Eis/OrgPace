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

export const Route = createFileRoute("/_layout/collab/project/$projectId")({
  component: CollabProjectPage,
  validateSearch: (search: Record<string, unknown>) => {
    const { tab, quarter, q } = validateCollabSearch(search)
    return {
      ...(tab ? { tab } : {}),
      ...(quarter ? { quarter } : {}),
      ...(q ? { q } : {}),
    }
  },
  head: () => ({ meta: [{ title: i18n.t("collab.pageTitle") }] }),
})

function CollabProjectPage() {
  const { t } = useTranslation()
  const { org, roles } = useOrg()
  const settings = useCapacitySettings(org?.id)
  const disabled = useCapacityDisabled(org?.id)
  const { projectId } = Route.useParams()
  const { tab, quarter, q } = Route.useSearch()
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
      focusedProjectId={projectId}
      activeTab={tab}
      quarter={quarter}
      searchQuery={q}
      onSearchChange={(next) => {
        if (next.patch || next.draft) {
          void navigate({
            to: "/collab",
            search: { ...next, goal: next.goal || projectId },
          })
          return
        }
        void navigate({
          to: "/collab/project/$projectId",
          params: { projectId: next.goal || projectId },
          search: { tab: next.tab, quarter: next.quarter, q: next.q },
        })
      }}
      onNavigateCommandCenter={(dest: CommandCenterDestination) =>
        void navigate(dest as Parameters<typeof navigate>[0])
      }
    />
  )
}
