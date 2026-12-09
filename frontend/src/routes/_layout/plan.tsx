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
import { CommandCenterTopbar } from "@/components/CommandCenter/CommandCenterTopbar"
import {
  type CommandCenterDestination,
  planGoalToCollabTarget,
  switchViewTarget,
  validatePlanSearch,
} from "@/components/CommandCenter/contextRouting"
import {
  SectionCard,
  WorkspacePage,
} from "@/components/Common/WorkbenchPrimitives"
import { OrgState } from "@/components/Profile/OrgState"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Button } from "@/components/ui/button"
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
  onUpdateSearch,
}: {
  goalId?: string
  quarter?: string
  q?: string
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
    <WorkspacePage className="space-y-4">
      <CommandCenterTopbar
        activeView="plan"
        quarter={quarter}
        searchQuery={q}
        onQuarterChange={(next) => onUpdateSearch({ quarter: next, q })}
        onSearchQueryChange={(next) => onUpdateSearch({ quarter, q: next })}
        contextChip={
          goalId ? { kind: "goal", id: goalId, label: goalId } : null
        }
        onClearContext={() =>
          go({ to: "/plan", search: { quarter, q }, href: "/plan" })
        }
        onSwitchView={(view) =>
          go(
            switchViewTarget(view, {
              view: "plan",
              selectedPlanGoalId: goalId,
              quarter,
              q,
            }),
          )
        }
      />
      <SectionCard className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h1 className="text-base font-semibold">
              {t("collab.commandCenter.planShellTitle")}
            </h1>
            <p className="text-xs text-muted-foreground">
              {goalId
                ? t("collab.commandCenter.planShellSelected", { goalId })
                : t("collab.commandCenter.planShellOverview")}
            </p>
          </div>
          <Button
            type="button"
            size="sm"
            onClick={() =>
              go(
                goalId
                  ? planGoalToCollabTarget(goalId, { quarter, q })
                  : switchViewTarget("collab", { view: "plan", quarter, q }),
              )
            }
          >
            {t("collab.commandCenter.goToCollab")}
          </Button>
        </div>
        <p className="text-sm text-muted-foreground">
          {t("collab.commandCenter.planShellHint")}
        </p>
      </SectionCard>
    </WorkspacePage>
  )
}
