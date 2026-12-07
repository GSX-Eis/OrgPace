import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { type SetupPublic, SetupService } from "@/client"
import { ModelSettingForm } from "@/components/Model/ModelSettingForm"
import { SetupError } from "@/components/Setup/SetupError"
import { Button } from "@/components/ui/button"
import { LoadingButton } from "@/components/ui/loading-button"

export function MilestoneModelCard({
  orgId,
  modelStatus,
  onCompleted,
  onSkipped,
}: {
  orgId: string
  modelStatus: SetupPublic["model_status"]
  onCompleted: (next: SetupPublic) => void
  onSkipped: (next: SetupPublic) => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [tested, setTested] = useState<{
    ok: boolean
    message: string
    latencyMs: number
  } | null>(null)
  const act = useMutation({
    mutationFn: async (mode: "complete" | "skip") =>
      (
        await (mode === "skip"
          ? SetupService.skipStep
          : SetupService.completeStep)({
          path: { org_id: orgId, key: "model" },
        })
      ).data,
    onSuccess: async (data, mode) => {
      client.setQueryData(["setup", orgId], data)
      await Promise.all(
        [
          ["admin-overview", orgId],
          ["admin-assistant-availability", orgId],
          ["conversation-history", orgId, true],
        ].map((queryKey) => client.invalidateQueries({ queryKey })),
      )
      if (mode === "skip") onSkipped(data)
      else onCompleted(data)
    },
  })
  return (
    <section
      aria-label={t("setup.onboarding.model.aria")}
      className="space-y-3"
    >
      <p className="text-xs text-muted-foreground">
        {t("setup.onboarding.model.desc")}
      </p>
      <ModelSettingForm orgId={orgId} onTested={setTested} />
      {tested && (
        <p
          role="status"
          className={
            tested.ok
              ? "text-xs font-medium text-emerald-700 dark:text-emerald-300"
              : "text-xs font-medium text-destructive"
          }
        >
          {t(
            tested.ok
              ? "setup.onboarding.model.latencyPassed"
              : "setup.onboarding.model.latencyFailed",
            { ms: tested.latencyMs, message: tested.message },
          )}
        </p>
      )}
      <SetupError error={act.error} />
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-surface-border pt-3">
        <div>
          {modelStatus === "pending" && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={act.isPending}
              onClick={() => act.mutate("skip")}
            >
              {t("setup.onboarding.model.skipButton")}
            </Button>
          )}
        </div>
        <LoadingButton
          type="button"
          size="sm"
          loading={act.isPending && act.variables === "complete"}
          disabled={act.isPending}
          onClick={() => act.mutate("complete")}
        >
          {t("setup.onboarding.model.enableAndNext")}
        </LoadingButton>
      </div>
    </section>
  )
}
