import { createFileRoute } from "@tanstack/react-router"
import { useTranslation } from "react-i18next"
import { AdminPermissionBoundary } from "@/components/Admin/AdminTabs"
import { OnboardingLaunchpad } from "@/components/Onboarding/OnboardingLaunchpad"
import { OrgState } from "@/components/Profile/OrgState"
import { useOrg } from "@/hooks/useOrg"
import { i18n } from "@/i18n"

export const Route = createFileRoute("/_layout/onboarding")({
  component: OnboardingPage,
  head: () => ({
    meta: [{ title: i18n.t("setup.onboarding.launchpad.pageTitle") }],
  }),
})

function OnboardingPage() {
  const { t } = useTranslation()
  const { org, roles, isPending } = useOrg()
  if (isPending) return <p role="status">{t("common.status.loading")}</p>
  if (!org) return <OrgState />
  if (!roles.includes("org_admin")) return <AdminPermissionBoundary />
  return (
    <OnboardingLaunchpad
      orgId={org.id}
      orgName={org.name}
      employeeFields={org.employee_fields}
    />
  )
}
