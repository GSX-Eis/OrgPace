import { useQuery } from "@tanstack/react-query"
import { Lock } from "lucide-react"
import { useTranslation } from "react-i18next"
import { CapacityService } from "@/client"
import { Button } from "@/components/ui/button"
import { capacityKeys } from "./queries"
import { formatDepartmentPath } from "./workloadMatrixHelpers"

/** Department-level cross-department borrow context shown above the schedule. */
export function BorrowContextBanner({
  orgId,
  departmentId,
  weekStart,
  onClear,
}: {
  orgId: string
  departmentId: string
  weekStart?: string
  onClear: () => void
}) {
  const { t } = useTranslation()
  const workloads = useQuery({
    queryKey: capacityKeys.workloadTeam(orgId, weekStart),
    queryFn: async () =>
      (
        await CapacityService.listWorkloads({
          path: { org_id: orgId },
          query: { from_week: weekStart, weeks: 8 },
        })
      ).data,
  })
  const dept = workloads.data?.redacted_department_summaries?.find(
    (item) => item.department_id === departmentId,
  )
  return (
    <section
      data-testid="schedule-borrow-context-banner"
      aria-label={t("capacity.team.borrowBannerTitle")}
      className="space-y-2 border-b bg-slate-50/90 px-3 py-2 text-xs dark:bg-slate-900/50"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="flex items-center gap-1.5 font-semibold">
          <Lock className="size-3.5 text-muted-foreground" aria-hidden="true" />
          {dept
            ? t("capacity.team.borrowDialogTitle", {
                dept: formatDepartmentPath(
                  dept.department_path,
                  dept.department_name,
                  t("capacity.gantt.unassignedDept"),
                ),
              })
            : t("capacity.team.borrowBannerTitle")}
        </p>
        <Button type="button" size="sm" variant="ghost" onClick={onClear}>
          {t("capacity.team.borrowBannerClear")}
        </Button>
      </div>
      {dept ? (
        <p className="tabular-nums text-muted-foreground">
          {dept.load_min_percent != null && dept.load_max_percent != null
            ? t("capacity.team.redactedLoadRange", {
                min: Math.round(dept.load_min_percent),
                max: Math.round(dept.load_max_percent),
              })
            : t("capacity.team.redactedLoadUnknown")}
          {" · "}
          {t("capacity.team.redactedBorrowable", {
            count: dept.available_borrow_count ?? 0,
          })}
        </p>
      ) : (
        <p className="text-muted-foreground">
          {t("capacity.team.borrowBannerFallback")}
        </p>
      )}
      <ul className="list-disc space-y-0.5 pl-4 text-muted-foreground">
        <li>{t("capacity.team.borrowDualSignManager")}</li>
        <li>{t("capacity.team.borrowDualSignSelf")}</li>
      </ul>
      <p className="font-medium text-amber-800 dark:text-amber-300">
        {t("capacity.team.borrowSingleSignBlocked")}
      </p>
      <p className="text-muted-foreground">
        {t("capacity.team.borrowBannerGuide")}
      </p>
    </section>
  )
}
