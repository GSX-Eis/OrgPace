import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import {
  CapacityService,
  type CapacitySettingsInput,
  CollabService,
  type CollabSettingsInput,
} from "@/client"
import {
  EnterprisePolicyWriteGate,
  isPolicyWriteBlocked,
  type PolicyDiffRow,
  usePolicyGate,
} from "@/components/Admin/EnterprisePolicyWriteGate"
import { RulesLayout } from "@/components/Admin/RulesLayout"
import { SectionCard } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { SetupError } from "@/components/Setup/SetupError"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { useOrg } from "@/hooks/useOrg"
import { ForecastPolicyPanel } from "./ForecastPolicyPanel"
import { capacityKeys } from "./queries"
import { formatCapacityPercent, useCapacitySettings } from "./shared"

export function CapacitySettings() {
  const { org } = useOrg()
  return org && <SettingsForm key={org.id} orgId={org.id} />
}

function SettingsForm({ orgId }: { orgId: string }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const settings = useCapacitySettings(orgId)
  const collabSettingsKey = ["collab", orgId, "settings"] as const
  const collabSettings = useQuery({
    queryKey: collabSettingsKey,
    queryFn: async () =>
      (await CollabService.getCollabSettings({ path: { org_id: orgId } })).data,
    retry: false,
  })
  const {
    changes,
    setChanges,
    confirmed: capacityConfirmed,
    setConfirmed: setCapacityConfirmed,
  } = usePolicyGate<CapacitySettingsInput>()
  const [capInput, setCapInput] = useState<string | null>(null)
  const {
    changes: collabChanges,
    setChanges: setCollabChanges,
    confirmed: collabConfirmed,
    setConfirmed: setCollabConfirmed,
  } = usePolicyGate<CollabSettingsInput>()
  const save = useMutation({
    mutationFn: (body: CapacitySettingsInput) =>
      CapacityService.putCapacitySettings({ path: { org_id: orgId }, body }),
    onSuccess: ({ data }) => {
      client.setQueryData(capacityKeys.settings(orgId), data)
      client.removeQueries({ queryKey: capacityKeys.all(orgId) })
      client.invalidateQueries({ queryKey: ["collab", orgId] })
      client.invalidateQueries({ queryKey: ["audit", orgId] })
      setChanges(null)
      setCapInput(null)
    },
  })
  const saveCollab = useMutation({
    mutationFn: (body: CollabSettingsInput) =>
      CollabService.putCollabSettings({ path: { org_id: orgId }, body }),
    onSuccess: ({ data }) => {
      client.setQueryData(collabSettingsKey, data)
      client.invalidateQueries({ queryKey: ["collab", orgId] })
      client.invalidateQueries({ queryKey: ["audit", orgId] })
      setCollabChanges(null)
    },
  })
  if (settings.isPending) return <ProfileLoading />
  if (settings.isError) return <ProfileError retry={() => settings.refetch()} />
  const savedCap = settings.data.default_allocation_cap_percent ?? 70
  const savedVisibility = collabSettings.data?.visibility_mode
  const savedApproval = collabSettings.data?.approval_mode
  const summaryFallback = collabSettings.isError
    ? t("collab.settings.summaryError")
    : t("common.status.loading")
  const modeText = (
    val: string | undefined,
    a: [string, string],
    b: [string, string],
  ) => (val ? (val === a[0] ? t(a[1]) : t(b[1])) : summaryFallback)
  const visOptions: [[string, string], [string, string]] = [
    ["open", "collab.settings.visibilityOpen"],
    ["department_scoped", "collab.settings.visibilityDepartmentScoped"],
  ]
  const appOptions: [[string, string], [string, string]] = [
    ["direct_consent", "collab.settings.approvalDirectConsent"],
    ["manager_routed", "collab.settings.approvalManagerRouted"],
  ]
  const currentCollab: CollabSettingsInput = collabChanges ?? {
    visibility_mode: savedVisibility ?? "department_scoped",
    approval_mode: savedApproval ?? "manager_routed",
  }
  const current: CapacitySettingsInput = changes ?? {
    ...settings.data,
    default_allocation_cap_percent: savedCap,
  }
  const displayCap =
    capInput ?? String(current.default_allocation_cap_percent ?? 70)
  const parsedCap = Number(displayCap)
  const validCap =
    displayCap !== "" &&
    Number.isInteger(parsedCap) &&
    parsedCap >= 50 &&
    parsedCap <= 100
  const capacityRows: PolicyDiffRow[] = changes
    ? [
        [
          t("capacity.settings.featureLabel"),
          t(
            settings.data.enabled
              ? "capacity.settings.enabled"
              : "capacity.settings.disabled",
          ),
          t(
            current.enabled
              ? "capacity.settings.enabled"
              : "capacity.settings.disabled",
          ),
        ],
        [
          t("capacity.settings.defaultCapLabel"),
          formatCapacityPercent(savedCap),
          formatCapacityPercent(current.default_allocation_cap_percent ?? 70),
        ],
      ]
    : []
  const collabRows: PolicyDiffRow[] = collabChanges
    ? [
        [
          t("collab.settings.visibilityLabel"),
          modeText(savedVisibility, ...visOptions),
          modeText(currentCollab.visibility_mode, ...visOptions),
        ],
        [
          t("collab.settings.approvalLabel"),
          modeText(savedApproval, ...appOptions),
          modeText(currentCollab.approval_mode, ...appOptions),
        ],
      ]
    : []
  return (
    <RulesLayout
      summary={[
        [
          t("capacity.settings.featureLabel"),
          settings.data.enabled
            ? t("capacity.settings.enabled")
            : t("capacity.settings.disabled"),
        ],
        [
          t("capacity.settings.quotaLabel"),
          `${formatCapacityPercent(savedCap)} / ${formatCapacityPercent(100 - savedCap)}`,
        ],
        [
          t("collab.settings.summaryVisibility"),
          modeText(savedVisibility, ...visOptions),
        ],
        [
          t("collab.settings.summaryApproval"),
          modeText(savedApproval, ...appOptions),
        ],
      ]}
      history={
        <SectionCard
          aria-label={t("capacity.settings.impactAria")}
          className="space-y-2 p-3"
        >
          <h2 className="text-sm font-semibold">
            {t("capacity.settings.impactAria")}
          </h2>
          <p className="text-sm text-muted-foreground">
            {t("capacity.settings.impactDesc")}
          </p>
        </SectionCard>
      }
    >
      <SectionCard className="space-y-3 p-3">
        <h2 className="text-sm font-semibold">
          {t("capacity.settings.cardTitle")}
        </h2>
        <form
          aria-label={t("capacity.settings.formAria")}
          className="space-y-3"
          onSubmit={(event) => {
            event.preventDefault()
            if (!capacityConfirmed || !validCap) return
            save.mutate(current)
          }}
        >
          <fieldset disabled={save.isPending} className="min-w-0 space-y-3">
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={current.enabled}
                onChange={(event) =>
                  setChanges({ ...current, enabled: event.target.checked })
                }
              />
              {t("capacity.settings.enableCheckbox")}
            </label>
            <div className="space-y-2">
              <Label htmlFor="default-allocation-cap">
                {t("capacity.settings.defaultCapLabel")}
              </Label>
              <Input
                id="default-allocation-cap"
                type="number"
                min={50}
                max={100}
                step={1}
                required
                className="w-full sm:max-w-xs"
                value={displayCap}
                onChange={(event) => {
                  const raw = event.target.value
                  setCapInput(raw)
                  const num = Number(raw)
                  setChanges({
                    ...current,
                    default_allocation_cap_percent: Number.isInteger(num)
                      ? num
                      : (current.default_allocation_cap_percent ?? 70),
                  })
                }}
              />
              <p className="text-xs text-muted-foreground">
                {validCap
                  ? t("capacity.settings.elasticHint", {
                      percent: 100 - parsedCap,
                    })
                  : t("capacity.settings.capError")}
              </p>
            </div>
            <SetupError error={save.error} />
            <EnterprisePolicyWriteGate
              orgId={orgId}
              dirty={Boolean(changes)}
              confirmed={capacityConfirmed}
              onConfirmedChange={setCapacityConfirmed}
              rows={capacityRows}
              disabled={save.isPending}
            />
            <Button
              size="sm"
              type="submit"
              disabled={isPolicyWriteBlocked(
                Boolean(changes),
                capacityConfirmed,
                !validCap,
              )}
            >
              {save.isPending
                ? t("capacity.common.saving")
                : t("capacity.settings.saveBtn")}
            </Button>
          </fieldset>
          {save.isSuccess && !changes && (
            <p role="status">{t("capacity.settings.savedStatus")}</p>
          )}
        </form>
        <form
          aria-label={t("collab.settings.sectionTitle")}
          className="space-y-3 border-surface-border border-t pt-3"
          onSubmit={(event) => {
            event.preventDefault()
            if (!collabConfirmed) return
            saveCollab.mutate(currentCollab)
          }}
        >
          <h3 className="text-sm font-semibold">
            {t("collab.settings.sectionTitle")}
          </h3>
          <fieldset
            disabled={
              collabSettings.isPending ||
              collabSettings.isError ||
              saveCollab.isPending
            }
            className="min-w-0 space-y-3"
          >
            {[
              {
                id: "collab-visibility-mode",
                label: t("collab.settings.visibilityLabel"),
                value: currentCollab.visibility_mode,
                options: visOptions,
                onChange: (v: string) =>
                  setCollabChanges({
                    ...currentCollab,
                    visibility_mode:
                      v === "open" ? "open" : "department_scoped",
                  }),
              },
              {
                id: "collab-approval-mode",
                label: t("collab.settings.approvalLabel"),
                value: currentCollab.approval_mode,
                options: appOptions,
                onChange: (v: string) =>
                  setCollabChanges({
                    ...currentCollab,
                    approval_mode:
                      v === "direct_consent"
                        ? "direct_consent"
                        : "manager_routed",
                  }),
              },
            ].map((field) => (
              <div key={field.id} className="space-y-2">
                <Label htmlFor={field.id}>{field.label}</Label>
                <Select
                  value={collabSettings.data ? field.value : ""}
                  onValueChange={field.onChange}
                >
                  <SelectTrigger
                    id={field.id}
                    size="sm"
                    className="w-full sm:max-w-md"
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {field.options.map(([val, key]) => (
                      <SelectItem key={val} value={val}>
                        {t(key)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            ))}
            <SetupError error={collabSettings.error || saveCollab.error} />
            <EnterprisePolicyWriteGate
              orgId={orgId}
              dirty={Boolean(collabChanges)}
              confirmed={collabConfirmed}
              onConfirmedChange={setCollabConfirmed}
              rows={collabRows}
              disabled={saveCollab.isPending}
            />
            <Button
              size="sm"
              type="submit"
              disabled={isPolicyWriteBlocked(
                Boolean(collabChanges),
                collabConfirmed,
                saveCollab.isPending,
              )}
            >
              {saveCollab.isPending
                ? t("capacity.common.saving")
                : t("collab.settings.saveBtn")}
            </Button>
          </fieldset>
          {collabSettings.isError && (
            <Button
              size="sm"
              type="button"
              variant="outline"
              onClick={() => collabSettings.refetch()}
            >
              {t("common.actions.retry")}
            </Button>
          )}
          {saveCollab.isSuccess && !collabChanges && (
            <p role="status">{t("collab.settings.savedStatus")}</p>
          )}
        </form>
      </SectionCard>
      {settings.data.enabled && (
        <ForecastPolicyPanel orgId={orgId} mode="admin" />
      )}
    </RulesLayout>
  )
}
