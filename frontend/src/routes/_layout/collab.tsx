import { createFileRoute } from "@tanstack/react-router"
import { useTranslation } from "react-i18next"
import {
  useCapacityDisabled,
  useCapacitySettings,
} from "@/components/Capacity/shared"
import {
  SectionCard,
  WorkspacePage,
} from "@/components/Common/WorkbenchPrimitives"
import { OrgState } from "@/components/Profile/OrgState"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { useOrg } from "@/hooks/useOrg"
import i18n from "@/i18n"

export type CollabTab = "schedule" | "workload" | "dependency" | "approvals"

const COLLAB_TABS = new Set<CollabTab>([
  "schedule",
  "workload",
  "dependency",
  "approvals",
])

export const Route = createFileRoute("/_layout/collab")({
  component: CollabPage,
  validateSearch: (search: Record<string, unknown>) => ({
    ...(typeof search.goal === "string" && search.goal
      ? { goal: search.goal }
      : {}),
    ...(typeof search.tab === "string" &&
    COLLAB_TABS.has(search.tab as CollabTab)
      ? { tab: search.tab as CollabTab }
      : {}),
    ...(typeof search.patch === "string" && search.patch
      ? { patch: search.patch }
      : {}),
  }),
  head: () => ({ meta: [{ title: i18n.t("collab.pageTitle") }] }),
})

function CollabPage() {
  const { t } = useTranslation()
  const { org } = useOrg()
  const settings = useCapacitySettings(org?.id)
  const disabled = useCapacityDisabled(org?.id)
  const { goal, tab, patch } = Route.useSearch()

  if (!org) return <OrgState />
  if (disabled || settings.data?.enabled === false)
    return <p role="status">{t("collab.disabled")}</p>
  if (settings.isPending) return <ProfileLoading />
  if (settings.isError) return <ProfileError retry={() => settings.refetch()} />

  return (
    <WorkspacePage aria-label={t("collab.workbenchAria")}>
      <SectionCard
        className="space-y-2"
        data-collab-goal={goal ?? ""}
        data-collab-tab={tab ?? ""}
        data-collab-patch={patch ?? ""}
      >
        <h1 className="text-base font-semibold">{t("collab.shellTitle")}</h1>
        <p className="text-sm text-muted-foreground">{t("collab.shellDesc")}</p>
      </SectionCard>
    </WorkspacePage>
  )
}
