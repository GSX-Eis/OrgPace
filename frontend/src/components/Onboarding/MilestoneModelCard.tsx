import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { ModelSettingService, type SetupPublic, SetupService } from "@/client"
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
  const [connectError, setConnectError] = useState<string | null>(null)
  const act = useMutation({
    mutationFn: async (mode: "complete" | "skip") => {
      if (mode === "skip") {
        return {
          rejected: false as const,
          setup: (
            await SetupService.skipStep({
              path: { org_id: orgId, key: "model" },
            })
          ).data,
        }
      }
      const check = (
        await ModelSettingService.settingTestModelSetting({
          path: { org_id: orgId },
        })
      ).data
      if (!check.ok) {
        return {
          rejected: true as const,
          message: check.message
            ? t("setup.onboarding.model.connectFailedWithReason", {
                message: check.message,
              })
            : t("setup.onboarding.model.connectFailed"),
        }
      }
      return {
        rejected: false as const,
        setup: (
          await SetupService.completeStep({
            path: { org_id: orgId, key: "model" },
          })
        ).data,
      }
    },
    onMutate: () => setConnectError(null),
    onSuccess: async (result, mode) => {
      if (result.rejected) {
        setConnectError(result.message)
        return
      }
      const data = result.setup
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
      <ModelSettingForm orgId={orgId} showTestLatency />
      {connectError && (
        <div
          role="alert"
          className="rounded-lg border border-destructive/40 p-4 text-sm text-destructive"
        >
          <p>{connectError}</p>
        </div>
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
