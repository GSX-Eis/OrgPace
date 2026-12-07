import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useId, useState } from "react"
import { useTranslation } from "react-i18next"
import {
  type ApprovalMode,
  ApprovalPolicyService,
  CapacityService,
  CollabService,
  DraftingSettingsService,
  type ImSettingPublic,
  ImSettingsService,
  type VisibilityMode,
} from "@/client"
import {
  timezoneIds,
  timezoneLabel,
} from "@/components/Admin/OrganizationTimezoneSettings"
import { SectionCard } from "@/components/Common/WorkbenchPrimitives"
import { SetupError } from "@/components/Setup/SetupError"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { LoadingButton } from "@/components/ui/loading-button"

export type GovernanceDraft = {
  requireManager: boolean
  ownerReviewDays: string
  timezone: string
  capacityEnabled: boolean
  capacityCap: string
  visibilityMode: VisibilityMode
  approvalMode: ApprovalMode
  collabRiskAck: boolean
  feishuEnabled: boolean
  feishuAppId: string
  feishuAppSecret: string
  feishuRiskAck: boolean
}

const isIntInRange = (raw: string | number, min: number, max: number) => {
  const s = String(raw).trim()
  const n = Number(s)
  return s !== "" && Number.isInteger(n) && n >= min && n <= max
}

export const isValidOwnerReviewDays = (raw: string | number) =>
  isIntInRange(raw, 1, 90)
export const isValidCapacityCap = (raw: string | number) =>
  isIntInRange(raw, 50, 100)
export const requiresCollabRiskConfirmation = (
  v: VisibilityMode,
  a: ApprovalMode,
) => v === "open" || a === "direct_consent"

export function validateGovernanceDraft(
  draft: GovernanceDraft,
  hasExistingFeishuCreds: boolean,
):
  | "errOwnerDays"
  | "errCapacityCap"
  | "errCollabRiskAck"
  | "errFeishuAck"
  | "errFeishuCreds"
  | null {
  if (!isValidOwnerReviewDays(draft.ownerReviewDays)) return "errOwnerDays"
  if (!isValidCapacityCap(draft.capacityCap)) return "errCapacityCap"
  if (
    requiresCollabRiskConfirmation(draft.visibilityMode, draft.approvalMode) &&
    !draft.collabRiskAck
  )
    return "errCollabRiskAck"
  if (draft.feishuEnabled) {
    if (!draft.feishuRiskAck) return "errFeishuAck"
    const hasId = draft.feishuAppId.trim() !== ""
    const hasSecret = draft.feishuAppSecret.trim() !== ""
    if (
      (!hasExistingFeishuCreds && (!hasId || !hasSecret)) ||
      (hasId && !hasSecret)
    )
      return "errFeishuCreds"
  }
  return null
}

function CheckOption({
  id,
  checked,
  disabled,
  label,
  onChange,
}: {
  id: string
  checked: boolean
  disabled: boolean
  label: string
  onChange: (checked: boolean) => void
}) {
  return (
    <label htmlFor={id} className="flex items-center gap-2 text-sm">
      <Checkbox
        id={id}
        checked={checked}
        disabled={disabled}
        onCheckedChange={(v) => onChange(v === true)}
      />
      {label}
    </label>
  )
}

type StepKey = "policy" | "timezone" | "capacity" | "collab" | "feishu"

export function ManualGovernanceForm({
  orgId,
  onCompleted,
}: {
  orgId: string
  onCompleted?: () => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const id = useId()
  const [overrides, setOverrides] = useState<Partial<GovernanceDraft>>({})
  const [savedSteps, setSavedSteps] = useState<
    Partial<Record<StepKey, boolean>>
  >({})
  const [err, setErr] = useState("")
  const [saved, setSaved] = useState(false)

  const settings = useQuery({
    queryKey: ["onboarding-governance", orgId],
    queryFn: async () => {
      const [pol, tz, cap, col, ims] = await Promise.all([
        ApprovalPolicyService.policyGetApprovalPolicy({
          path: { org_id: orgId },
        }),
        DraftingSettingsService.settingsGetOrgTimezone({
          path: { org_id: orgId },
        }),
        CapacityService.getCapacitySettings({ path: { org_id: orgId } }),
        CollabService.getCollabSettings({ path: { org_id: orgId } }),
        ImSettingsService.settingsGetImSettings({ path: { org_id: orgId } }),
      ])
      return {
        policy: pol.data,
        timezone: tz.data,
        capacity: cap.data,
        collab: col.data,
        imSettings: ims.data,
      }
    },
  })

  const feishu = settings.data?.imSettings.find(
    (x: ImSettingPublic) => x.platform === "feishu",
  )
  const draft: GovernanceDraft = {
    requireManager:
      overrides.requireManager ??
      settings.data?.policy.current.require_manager ??
      true,
    ownerReviewDays:
      overrides.ownerReviewDays ??
      String(settings.data?.policy.current.owner_review_days ?? 14),
    timezone:
      overrides.timezone ?? settings.data?.timezone.timezone ?? "Asia/Shanghai",
    capacityEnabled:
      overrides.capacityEnabled ?? settings.data?.capacity.enabled ?? true,
    capacityCap:
      overrides.capacityCap ??
      String(settings.data?.capacity.default_allocation_cap_percent ?? 70),
    visibilityMode:
      overrides.visibilityMode ??
      settings.data?.collab.visibility_mode ??
      "department_scoped",
    approvalMode:
      overrides.approvalMode ??
      settings.data?.collab.approval_mode ??
      "manager_routed",
    collabRiskAck: overrides.collabRiskAck ?? false,
    feishuEnabled: overrides.feishuEnabled ?? feishu?.enabled ?? false,
    feishuAppId: overrides.feishuAppId ?? "",
    feishuAppSecret: overrides.feishuAppSecret ?? "",
    feishuRiskAck: overrides.feishuRiskAck ?? false,
  }
  const update = (patch: Partial<GovernanceDraft>, step?: StepKey) => {
    setSaved(false)
    setErr("")
    setOverrides((prev) => ({ ...prev, ...patch }))
    if (step) setSavedSteps((prev) => ({ ...prev, [step]: false }))
  }

  const save = useMutation({
    mutationFn: async () => {
      const done = { ...savedSteps }
      const mark = async (step: StepKey, key: string) => {
        done[step] = true
        setSavedSteps({ ...done })
        await client.invalidateQueries({ queryKey: [key, orgId] })
      }
      if (!done.policy) {
        await ApprovalPolicyService.policyPutApprovalPolicy({
          path: { org_id: orgId },
          body: {
            require_manager: draft.requireManager,
            owner_review_days: Number(draft.ownerReviewDays.trim()),
            category_overrides:
              settings.data?.policy.current.category_overrides ?? {},
            no_approval_category_overrides:
              settings.data?.policy.current.no_approval_category_overrides ??
              {},
          },
        })
        await mark("policy", "approval-policy")
      }
      if (!done.timezone) {
        await DraftingSettingsService.settingsPutOrgTimezone({
          path: { org_id: orgId },
          body: { timezone: draft.timezone },
        })
        await mark("timezone", "org-timezone")
      }
      if (!done.capacity) {
        await CapacityService.putCapacitySettings({
          path: { org_id: orgId },
          body: {
            enabled: draft.capacityEnabled,
            default_allocation_cap_percent: Number(draft.capacityCap.trim()),
          },
        })
        await mark("capacity", "capacity")
      }
      if (!done.collab) {
        await CollabService.putCollabSettings({
          path: { org_id: orgId },
          body: {
            visibility_mode: draft.visibilityMode,
            approval_mode: draft.approvalMode,
          },
        })
        await mark("collab", "collab")
      }
      if (!done.feishu && (draft.feishuEnabled || feishu?.enabled)) {
        const credentials: Record<string, string> = {}
        if (draft.feishuAppId.trim())
          credentials.app_id = draft.feishuAppId.trim()
        if (draft.feishuAppSecret.trim())
          credentials.app_secret = draft.feishuAppSecret.trim()
        await ImSettingsService.settingsPutImSetting({
          path: { org_id: orgId, platform: "feishu" },
          body: {
            enabled: draft.feishuEnabled,
            email_auto_bind: feishu?.email_auto_bind ?? true,
            credentials,
            data_transfer_acknowledged: draft.feishuEnabled
              ? draft.feishuRiskAck
              : false,
          },
        })
        await mark("feishu", "im-settings")
      }
    },
    onSuccess: async () => {
      setOverrides({})
      setSavedSteps({})
      setSaved(true)
      onCompleted?.()
    },
    onSettled: async () => {
      await client.invalidateQueries({
        queryKey: ["onboarding-governance", orgId],
      })
      await client.invalidateQueries({ queryKey: ["setup", orgId] })
    },
  })

  const capOk = isValidCapacityCap(draft.capacityCap)
  const needsCollabAck = requiresCollabRiskConfirmation(
    draft.visibilityMode,
    draft.approvalMode,
  )
  const selectCls =
    "h-9 w-full rounded-md border border-input bg-background px-3 text-sm"

  const savedList = (
    [
      ["policy", t("setup.onboarding.governance.stepLabels.policy")],
      ["timezone", t("setup.onboarding.governance.stepLabels.timezone")],
      ["capacity", t("setup.onboarding.governance.stepLabels.capacity")],
      ["collab", t("setup.onboarding.governance.stepLabels.collab")],
      ["feishu", t("setup.onboarding.governance.stepLabels.feishu")],
    ] as const
  )
    .filter(([k]) => savedSteps[k])
    .map(([, label]) => label)

  return (
    <SectionCard
      aria-label={t("setup.onboarding.governance.sectionAriaLabel")}
      className="space-y-4"
    >
      {settings.isPending && (
        <p role="status" className="text-sm text-muted-foreground">
          {t("setup.onboarding.governance.loading")}
        </p>
      )}
      {savedList.length > 0 && !saved && (
        <p role="status" className="text-sm text-muted-foreground">
          {t("setup.onboarding.governance.partialSaved", {
            items: savedList.join(t("setup.preview.joinSeparator")),
          })}
        </p>
      )}
      <SetupError error={settings.error ?? save.error} />
      {!settings.isPending && !settings.error && (
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault()
            const key = validateGovernanceDraft(
              draft,
              feishu?.has_credentials ?? false,
            )
            if (key) {
              setErr(t(`setup.onboarding.governance.${key}`))
              return
            }
            setErr("")
            save.mutate()
          }}
        >
          <div className="space-y-3">
            <h3 className="text-sm font-semibold">
              {t("setup.onboarding.governance.approvalHeading")}
            </h3>
            <CheckOption
              id={`${id}-mgr`}
              checked={draft.requireManager}
              disabled={save.isPending}
              label={t("admin.approvalPolicy.requireManagerLabel")}
              onChange={(v) => update({ requireManager: v }, "policy")}
            />
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label htmlFor={`${id}-days`}>
                  {t("admin.approvalPolicy.ownerReviewDaysLabel")}
                </Label>
                <Input
                  id={`${id}-days`}
                  type="number"
                  min={1}
                  max={90}
                  step={1}
                  value={draft.ownerReviewDays}
                  disabled={save.isPending}
                  onChange={(e) =>
                    update({ ownerReviewDays: e.target.value }, "policy")
                  }
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor={`${id}-tz`}>{t("admin.timezone.label")}</Label>
                <select
                  id={`${id}-tz`}
                  value={draft.timezone}
                  disabled={save.isPending}
                  onChange={(e) =>
                    update({ timezone: e.target.value }, "timezone")
                  }
                  className={selectCls}
                >
                  {timezoneIds.map((zone) => (
                    <option key={zone} value={zone}>
                      {t("admin.timezone.optionWithId", {
                        label: timezoneLabel(zone),
                        value: zone,
                      })}
                    </option>
                  ))}
                  {!(timezoneIds as readonly string[]).includes(
                    draft.timezone,
                  ) && <option value={draft.timezone}>{draft.timezone}</option>}
                </select>
              </div>
            </div>
          </div>

          <div className="space-y-3 border-t border-surface-border pt-3">
            <h3 className="text-sm font-semibold">
              {t("setup.onboarding.governance.capacityHeading")}
            </h3>
            <CheckOption
              id={`${id}-cap-on`}
              checked={draft.capacityEnabled}
              disabled={save.isPending}
              label={t("capacity.settings.enableCheckbox")}
              onChange={(v) => update({ capacityEnabled: v }, "capacity")}
            />
            <div className="space-y-1.5 sm:max-w-xs">
              <Label htmlFor={`${id}-cap`}>
                {t("capacity.settings.defaultCapLabel")}
              </Label>
              <Input
                id={`${id}-cap`}
                type="number"
                min={50}
                max={100}
                step={1}
                value={draft.capacityCap}
                disabled={save.isPending}
                onChange={(e) =>
                  update({ capacityCap: e.target.value }, "capacity")
                }
              />
              <p className="text-xs text-muted-foreground">
                {capOk
                  ? t("capacity.settings.elasticHint", {
                      percent: 100 - Number(draft.capacityCap.trim()),
                    })
                  : t("setup.onboarding.governance.errCapacityCap")}
              </p>
            </div>
          </div>

          <div className="space-y-3 border-t border-surface-border pt-3">
            <h3 className="text-sm font-semibold">
              {t("collab.settings.sectionTitle")}
            </h3>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label htmlFor={`${id}-vis`}>
                  {t("collab.settings.visibilityLabel")}
                </Label>
                <select
                  id={`${id}-vis`}
                  value={draft.visibilityMode}
                  disabled={save.isPending}
                  onChange={(e) =>
                    update(
                      {
                        visibilityMode:
                          e.target.value === "open"
                            ? "open"
                            : "department_scoped",
                        collabRiskAck: false,
                      },
                      "collab",
                    )
                  }
                  className={selectCls}
                >
                  <option value="department_scoped">
                    {t("collab.settings.visibilityDepartmentScoped")}
                  </option>
                  <option value="open">
                    {t("collab.settings.visibilityOpen")}
                  </option>
                </select>
              </div>
              <div className="space-y-1.5">
                <Label htmlFor={`${id}-app`}>
                  {t("collab.settings.approvalLabel")}
                </Label>
                <select
                  id={`${id}-app`}
                  value={draft.approvalMode}
                  disabled={save.isPending}
                  onChange={(e) =>
                    update(
                      {
                        approvalMode:
                          e.target.value === "direct_consent"
                            ? "direct_consent"
                            : "manager_routed",
                        collabRiskAck: false,
                      },
                      "collab",
                    )
                  }
                  className={selectCls}
                >
                  <option value="manager_routed">
                    {t("collab.settings.approvalManagerRouted")}
                  </option>
                  <option value="direct_consent">
                    {t("collab.settings.approvalDirectConsent")}
                  </option>
                </select>
              </div>
            </div>
            {needsCollabAck && (
              <aside className="space-y-2 rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
                <p>{t("setup.onboarding.governance.collabRiskWarning")}</p>
                <CheckOption
                  id={`${id}-cack`}
                  checked={draft.collabRiskAck}
                  disabled={save.isPending}
                  label={t("setup.onboarding.governance.collabRiskAck")}
                  onChange={(v) => update({ collabRiskAck: v }, "collab")}
                />
              </aside>
            )}
          </div>

          <div className="space-y-3 border-t border-surface-border pt-3">
            <h3 className="text-sm font-semibold">
              {t("setup.onboarding.governance.feishuHeading")}
            </h3>
            <CheckOption
              id={`${id}-fs`}
              checked={draft.feishuEnabled}
              disabled={save.isPending}
              label={t("setup.onboarding.governance.feishuEnableLabel")}
              onChange={(v) =>
                update({ feishuEnabled: v, feishuRiskAck: false }, "feishu")
              }
            />
            {draft.feishuEnabled && (
              <div className="space-y-3 rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
                <p>{t("setup.onboarding.governance.feishuRiskWarning")}</p>
                {feishu?.has_credentials && (
                  <p className="text-xs text-muted-foreground">
                    {t("setup.onboarding.governance.feishuKeepExisting")}
                  </p>
                )}
                <div className="grid gap-3 sm:grid-cols-2">
                  {(
                    [
                      [
                        "feishuAppId",
                        t("admin.imPage.platforms.feishu.fields.app_id"),
                      ],
                      [
                        "feishuAppSecret",
                        t("admin.imPage.platforms.feishu.fields.app_secret"),
                      ],
                    ] as const
                  ).map(([field, label]) => (
                    <div key={field} className="space-y-1.5">
                      <Label htmlFor={`${id}-${field}`}>{label}</Label>
                      <Input
                        id={`${id}-${field}`}
                        type="password"
                        autoComplete="new-password"
                        value={draft[field]}
                        disabled={save.isPending}
                        onChange={(e) =>
                          update({ [field]: e.target.value }, "feishu")
                        }
                      />
                    </div>
                  ))}
                </div>
                <CheckOption
                  id={`${id}-fack`}
                  checked={draft.feishuRiskAck}
                  disabled={save.isPending}
                  label={t("setup.onboarding.governance.feishuRiskAck")}
                  onChange={(v) => update({ feishuRiskAck: v }, "feishu")}
                />
              </div>
            )}
          </div>

          {err && (
            <p role="alert" className="text-sm text-destructive">
              {err}
            </p>
          )}
          {saved && (
            <p role="status" className="text-sm text-primary">
              {t("setup.onboarding.governance.saved")}
            </p>
          )}
          <div className="flex justify-end">
            <LoadingButton type="submit" size="sm" loading={save.isPending}>
              {t("setup.onboarding.governance.saveButton")}
            </LoadingButton>
          </div>
        </form>
      )}
    </SectionCard>
  )
}
