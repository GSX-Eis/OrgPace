import { createFileRoute, useNavigate } from "@tanstack/react-router"
import { validatePlanSearch } from "@/components/CommandCenter/contextRouting"
import i18n from "@/i18n"
import { PlanShell } from "./plan"

export const Route = createFileRoute("/_layout/plan/goal/$goalId")({
  component: PlanGoalPage,
  validateSearch: (s: Record<string, unknown>) => ({
    ...validatePlanSearch(s),
    ...(s.focus === "docs" ? { focus: "docs" as const } : {}),
  }),
  head: () => ({
    meta: [{ title: i18n.t("common.nav.titles.commandCenterPlan") }],
  }),
})

function PlanGoalPage() {
  const { goalId } = Route.useParams()
  const { quarter, q, focus } = Route.useSearch()
  const navigate = useNavigate()
  return (
    <PlanShell
      goalId={goalId}
      quarter={quarter}
      q={q}
      focusDocs={focus === "docs"}
      onUpdateSearch={(next) =>
        void navigate({
          to: "/plan/goal/$goalId",
          params: { goalId },
          search: next,
        })
      }
    />
  )
}
