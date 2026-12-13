import { createFileRoute } from "@tanstack/react-router"
import i18n from "@/i18n"
import { PlanShell } from "./plan"

export const Route = createFileRoute("/_layout/plan/goal/$goalId")({
  component: PlanGoalPage,
  head: () => ({
    meta: [{ title: i18n.t("common.nav.titles.commandCenterPlan") }],
  }),
})

function PlanGoalPage() {
  const { goalId } = Route.useParams()
  return <PlanShell goalId={goalId} />
}
