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
  EnterprisePolicyWriteGate,
  type PolicyDiffRow,
  usePolicyGate,
} from "@/components/Admin/EnterprisePolicyWriteGate"
import {
  timezoneIds,
  timezoneLabel,
} from "@/components/Admin/OrganizationTimezoneSettings"
import { capacityKeys } from "@/components/Capacity/queries"
import { formatCapacityPercent } from "@/components/Capacity/shared"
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

type StepKey = "policy" | "timezone" | "capacity" | "collab" | "feishu"

/** Server-side values of the enterprise rules guarded by the contract-3 write gate. */
export type GovernancePolicyBaseline = {
  requireManager: boolean
  ownerReviewDays: number
  capacityEnabled: boolean
  capacityCap: number
  visibilityMode: VisibilityMode
  approvalMode: ApprovalMode
}

const POLICY_STEPS = new Set<StepKey>(["policy", "capacity", "collab"])

const policyOf = (d: GovernanceDraft): GovernancePolicyBaseline => ({
  requireManager: d.requireManager,
  ownerReviewDays: Number(d.ownerReviewDays.trim()),
  capacityEnabled: d.capacityEnabled,
  capacityCap: Number(d.capacityCap.trim()),
  visibilityMode: d.visibilityMode,
  approvalMode: d.approvalMode,
})

/** Which enterprise rule writes one save performs. Untouched configured rules are never rewritten. */
export type GovernanceWrites = {
  policy: boolean
  capacity: boolean
  collab: boolean
}

/** The first save of a never-initialised approval policy (`version` 0) writes it even when unedited. */
export const governanceWrites = (
  draft: GovernanceDraft,
  base: GovernancePolicyBaseline,
  policyVersion: number,
): GovernanceWrites => {
  const p = policyOf(draft)
  return {
    policy:
      policyVersion === 0 ||
      p.requireManager !== base.requireManager ||
      p.ownerReviewDays !== base.ownerReviewDays,
    capacity:
      p.capacityEnabled !== base.capacityEnabled ||
      p.capacityCap !== base.capacityCap,
    collab:
      p.visibilityMode !== base.visibilityMode ||
      p.approvalMode !== base.approvalMode,
  }
}

const NOT_SET = "—"

const NO_WRITES: GovernanceWrites = {
  policy: false,
  capacity: false,
  collab: false,
}

export const hasGovernanceWrites = (w: GovernanceWrites) =>
  w.policy || w.capacity || w.collab

/** Identifies one pending rule diff (draft values against the server values). */
export const governancePolicyKey = (
  draft: GovernanceDraft,
  base: GovernancePolicyBaseline,
  writes: GovernanceWrites,
) => JSON.stringify([policyOf(draft), base, writes])

const inRange = (raw: string | number, min: number, max: number) => {
  const s = String(raw).trim()
  const n = Number(s)
  return s !== "" && Number.isInteger(n) && n >= min && n <= max
}
export const isValidOwnerReviewDays = (raw: string | number) =>
  inRange(raw, 1, 90)
export const isValidCapacityCap = (raw: string | number) =>
  inRange(raw, 50, 100)
export const requiresCollabRiskConfirmation = (
  v: VisibilityMode,
  a: ApprovalMode,
) => v === "open" || a === "direct_consent"

export function validateGovernanceDraft(
  draft: GovernanceDraft,
  hasExistingFeishuCreds: boolean,
  checkFeishu = true,
) {
  if (!isValidOwnerReviewDays(draft.ownerReviewDays))
    return "errOwnerDays" as const
  if (!isValidCapacityCap(draft.capacityCap)) return "errCapacityCap" as const
  if (
    requiresCollabRiskConfirmation(draft.visibilityMode, draft.approvalMode) &&
    !draft.collabRiskAck
  )
    return "errCollabRiskAck" as const
  if (checkFeishu && draft.feishuEnabled) {
    if (!draft.feishuRiskAck) return "errFeishuAck" as const
    const hasId = draft.feishuAppId.trim() !== ""
    const hasSecret = draft.feishuAppSecret.trim() !== ""
    if (
      (!hasExistingFeishuCreds && (!hasId || !hasSecret)) ||
      (hasId && !hasSecret)
    )
      return "errFeishuCreds" as const
  }
  return null
}

function CheckOption(p: {
  id: string
  checked: boolean
  disabled: boolean
  label: string
  onChange: (v: boolean) => void
}) {
  return (
    <label htmlFor={p.id} className="flex items-center gap-2 text-sm">
      <Checkbox
        id={p.id}
        checked={p.checked}
        disabled={p.disabled}
        onCheckedChange={(v) => p.onChange(v === true)}
      />
      {p.label}
    </label>
  )
}

function SelectRow(p: {
  id: string
  label: string
  value: string
  disabled: boolean
  options: ReadonlyArray<[string, string]>
  onValueChange: (v: string) => void
}) {
  return (
    <div className="space-y-1.5">
      <Label htmlFor={p.id}>{p.label}</Label>
      <select
        id={p.id}
        value={p.value}
        disabled={p.disabled}
        onChange={(e) => p.onValueChange(e.target.value)}
        className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
      >
        {p.options.map(([val, text]) => (
          <option key={val} value={val}>
            {text}
          </option>
        ))}
      </select>
    </div>
  )
}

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
  const [savedSteps, setSavedSteps] = useState<Record<string, boolean>>({})
  const [err, setErr] = useState("")
  const [saved, setSaved] = useState(false)

  const settings = useQuery({
    queryKey: ["onboarding-governance", orgId],
    queryFn: async () => {
      const path = { org_id: orgId }
      const [pol, tz, cap, col, ims] = await Promise.all([
        ApprovalPolicyService.policyGetApprovalPolicy({ path }),
        DraftingSettingsService.settingsGetOrgTimezone({ path }),
        CapacityService.getCapacitySettings({ path }),
        CollabService.getCollabSettings({ path }),
        ImSettingsService.settingsGetImSettings({ path }),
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

  const d = settings.data
  const feishu = d?.imSettings.find(
    (x: ImSettingPublic) => x.platform === "feishu",
  )
  const draft: GovernanceDraft = {
    requireManager:
      overrides.requireManager ?? d?.policy.current.require_manager ?? true,
    ownerReviewDays:
      overrides.ownerReviewDays ??
      String(d?.policy.current.owner_review_days ?? 14),
    timezone: overrides.timezone ?? d?.timezone.timezone ?? "Asia/Shanghai",
    capacityEnabled: overrides.capacityEnabled ?? d?.capacity.enabled ?? true,
    capacityCap:
      overrides.capacityCap ??
      String(d?.capacity.default_allocation_cap_percent ?? 70),
    visibilityMode:
      overrides.visibilityMode ??
      d?.collab.visibility_mode ??
      "department_scoped",
    approvalMode:
      overrides.approvalMode ?? d?.collab.approval_mode ?? "manager_routed",
    collabRiskAck: overrides.collabRiskAck ?? false,
    feishuEnabled: overrides.feishuEnabled ?? feishu?.enabled ?? false,
    feishuAppId: overrides.feishuAppId ?? "",
    feishuAppSecret: overrides.feishuAppSecret ?? "",
    feishuRiskAck: overrides.feishuRiskAck ?? false,
  }
  const baseline: GovernancePolicyBaseline | null = d
    ? {
        requireManager: d.policy.current.require_manager ?? true,
        ownerReviewDays: d.policy.current.owner_review_days ?? 14,
        capacityEnabled: d.capacity.enabled ?? true,
        capacityCap: d.capacity.default_allocation_cap_percent ?? 70,
        visibilityMode: d.collab.visibility_mode ?? "department_scoped",
        approvalMode: d.collab.approval_mode ?? "manager_routed",
      }
    : null
  const policyVersion = d?.policy.current.version ?? 0
  const writes = baseline
    ? governanceWrites(draft, baseline, policyVersion)
    : null
  // Settings outside the enterprise rules are written only when actually edited.
  const timezoneChanged = draft.timezone !== d?.timezone.timezone
  const feishuEdited =
    draft.feishuEnabled !== (feishu?.enabled ?? false) ||
    (draft.feishuEnabled &&
      (draft.feishuAppId.trim() !== "" || draft.feishuAppSecret.trim() !== ""))
  // Derived on every render, so a refreshed server value re-opens the gate too.
  const gate = usePolicyGate<GovernanceDraft>(orgId, {
    changes: writes && hasGovernanceWrites(writes) ? draft : null,
    key: baseline && writes ? governancePolicyKey(draft, baseline, writes) : "",
  })
  const update = (patch: Partial<GovernanceDraft>, step?: StepKey) => {
    setSaved(false)
    setErr("")
    setOverrides((prev) => ({ ...prev, ...patch }))
    if (step) setSavedSteps((prev) => ({ ...prev, [step]: false }))
    // Every rule edit re-arms the confirmation.
    if (step && POLICY_STEPS.has(step)) gate.rearm()
  }
  const policyBlocked = Boolean(gate.changes) && !gate.canSubmit

  const save = useMutation({
    mutationFn: async () => {
      const done = { ...savedSteps }
      const w = writes ?? NO_WRITES
      const org = { org_id: orgId }
      const run = async (
        step: StepKey,
        key: readonly unknown[],
        fn: () => Promise<unknown>,
        write = true,
      ) => {
        if (done[step] || !write) return
        await fn()
        done[step] = true
        setSavedSteps({ ...done })
        await client.invalidateQueries({ queryKey: key })
      }
      await run(
        "policy",
        ["approval-policy", orgId],
        () =>
          ApprovalPolicyService.policyPutApprovalPolicy({
            path: org,
            body: {
              require_manager: draft.requireManager,
              owner_review_days: Number(draft.ownerReviewDays.trim()),
              category_overrides: d?.policy.current.category_overrides ?? {},
              no_approval_category_overrides:
                d?.policy.current.no_approval_category_overrides ?? {},
            },
          }),
        w.policy,
      )
      await run(
        "timezone",
        ["org-timezone", orgId],
        () =>
          DraftingSettingsService.settingsPutOrgTimezone({
            path: org,
            body: { timezone: draft.timezone },
          }),
        timezoneChanged,
      )
      await run(
        "capacity",
        capacityKeys.settings(orgId),
        async () => {
          const { data } = await CapacityService.putCapacitySettings({
            path: org,
            body: {
              enabled: draft.capacityEnabled,
              default_allocation_cap_percent: Number(draft.capacityCap.trim()),
            },
          })
          client.setQueryData?.(capacityKeys.settings(orgId), data)
          client.removeQueries?.({ queryKey: capacityKeys.all(orgId) })
        },
        w.capacity,
      )
      await run(
        "collab",
        ["collab", orgId],
        () =>
          CollabService.putCollabSettings({
            path: org,
            body: {
              visibility_mode: draft.visibilityMode,
              approval_mode: draft.approvalMode,
            },
          }),
        w.collab,
      )
      if (feishuEdited) {
        // Credential inputs are hidden while Feishu is off; they never travel with a disable.
        const appId = draft.feishuEnabled ? draft.feishuAppId.trim() : ""
        const appSecret = draft.feishuEnabled
          ? draft.feishuAppSecret.trim()
          : ""
        await run("feishu", ["im-settings", orgId], () =>
          ImSettingsService.settingsPutImSetting({
            path: { org_id: orgId, platform: "feishu" },
            body: {
              enabled: draft.feishuEnabled,
              email_auto_bind: feishu?.email_auto_bind ?? true,
              credentials: {
                ...(appId ? { app_id: appId } : {}),
                ...(appSecret ? { app_secret: appSecret } : {}),
              },
              data_transfer_acknowledged: draft.feishuEnabled
                ? draft.feishuRiskAck
                : false,
            },
          }),
        )
      }
    },
    onSuccess: async () => {
      setOverrides({})
      setSavedSteps({})
      gate.rearm()
      setSaved(true)
      onCompleted?.()
    },
    onSettled: async () => {
      await Promise.all([
        client.invalidateQueries({
          queryKey: ["onboarding-governance", orgId],
        }),
        client.invalidateQueries({ queryKey: ["setup", orgId] }),
      ])
    },
  })

  const gt = (k: string, p?: Record<string, string | number>) =>
    p
      ? t(`setup.onboarding.governance.${k}`, p)
      : t(`setup.onboarding.governance.${k}`)
  const tzOptions: Array<[string, string]> = timezoneIds.map((z) => [
    z,
    t("admin.timezone.optionWithId", { label: timezoneLabel(z), value: z }),
  ])
  if (!tzOptions.some(([z]) => z === draft.timezone))
    tzOptions.push([draft.timezone, draft.timezone])
  const savedList = (
    ["policy", "timezone", "capacity", "collab", "feishu"] as const
  )
    .filter((k) => savedSteps[k])
    .map((k) => gt(`stepLabels.${k}`))
  const setVis = (v: string) =>
    update(
      {
        visibilityMode: v === "open" ? "open" : "department_scoped",
        collabRiskAck: false,
      },
      "collab",
    )
  const setApp = (v: string) =>
    update(
      {
        approvalMode:
          v === "direct_consent" ? "direct_consent" : "manager_routed",
        collabRiskAck: false,
      },
      "collab",
    )

  const yesNo = (v: boolean, yes: string, no: string) => t(v ? yes : no)
  const visibilityText = (v: VisibilityMode) =>
    t(
      v === "open"
        ? "collab.settings.visibilityOpen"
        : "collab.settings.visibilityDepartmentScoped",
    )
  const approvalText = (v: ApprovalMode) =>
    t(
      v === "direct_consent"
        ? "collab.settings.approvalDirectConsent"
        : "collab.settings.approvalManagerRouted",
    )
  const days = (n: number | string) =>
    t("admin.approvalPolicy.summary.daysCount", { days: n })
  // A never-initialised approval policy has no earlier values; the gate shows what the first save sets.
  const initialPolicy = policyVersion === 0
  const policyRows: PolicyDiffRow[] =
    gate.changes && baseline
      ? [
          [
            t("admin.approvalPolicy.requireManagerLabel"),
            initialPolicy
              ? NOT_SET
              : yesNo(
                  baseline.requireManager,
                  "admin.approvalPolicy.requiredYes",
                  "admin.approvalPolicy.requiredNo",
                ),
            yesNo(
              draft.requireManager,
              "admin.approvalPolicy.requiredYes",
              "admin.approvalPolicy.requiredNo",
            ),
          ],
          [
            t("admin.approvalPolicy.ownerReviewDaysLabel"),
            initialPolicy ? NOT_SET : days(baseline.ownerReviewDays),
            days(draft.ownerReviewDays.trim()),
          ],
          [
            t("capacity.settings.featureLabel"),
            yesNo(
              baseline.capacityEnabled,
              "capacity.settings.enabled",
              "capacity.settings.disabled",
            ),
            yesNo(
              draft.capacityEnabled,
              "capacity.settings.enabled",
              "capacity.settings.disabled",
            ),
          ],
          [
            t("capacity.settings.defaultCapLabel"),
            formatCapacityPercent(baseline.capacityCap),
            formatCapacityPercent(Number(draft.capacityCap.trim()) || 0),
          ],
          [
            t("collab.settings.visibilityLabel"),
            visibilityText(baseline.visibilityMode),
            visibilityText(draft.visibilityMode),
          ],
          [
            t("collab.settings.approvalLabel"),
            approvalText(baseline.approvalMode),
            approvalText(draft.approvalMode),
          ],
        ]
      : []

  return (
    <SectionCard aria-label={gt("sectionAriaLabel")} className="space-y-4">
      {settings.isPending && (
        <p role="status" className="text-sm text-muted-foreground">
          {gt("loading")}
        </p>
      )}
      {savedList.length > 0 && !saved && (
        <p role="status" className="text-sm text-muted-foreground">
          {gt("partialSaved", {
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
            if (policyBlocked) return
            const key = validateGovernanceDraft(
              draft,
              feishu?.has_credentials ?? false,
              feishuEdited,
            )
            if (key) {
              setErr(gt(key))
              return
            }
            setErr("")
            save.mutate()
          }}
        >
          <div className="space-y-3">
            <h3 className="text-sm font-semibold">{gt("approvalHeading")}</h3>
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
              <SelectRow
                id={`${id}-tz`}
                label={t("admin.timezone.label")}
                value={draft.timezone}
                disabled={save.isPending}
                options={tzOptions}
                onValueChange={(v) => update({ timezone: v }, "timezone")}
              />
            </div>
          </div>

          <div className="space-y-3 border-t border-surface-border pt-3">
            <h3 className="text-sm font-semibold">{gt("capacityHeading")}</h3>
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
                {isValidCapacityCap(draft.capacityCap)
                  ? t("capacity.settings.elasticHint", {
                      percent: 100 - Number(draft.capacityCap.trim()),
                    })
                  : gt("errCapacityCap")}
              </p>
            </div>
          </div>

          <div className="space-y-3 border-t border-surface-border pt-3">
            <h3 className="text-sm font-semibold">
              {t("collab.settings.sectionTitle")}
            </h3>
            <div className="grid gap-3 sm:grid-cols-2">
              <SelectRow
                id={`${id}-vis`}
                label={t("collab.settings.visibilityLabel")}
                value={draft.visibilityMode}
                disabled={save.isPending}
                options={[
                  [
                    "department_scoped",
                    t("collab.settings.visibilityDepartmentScoped"),
                  ],
                  ["open", t("collab.settings.visibilityOpen")],
                ]}
                onValueChange={setVis}
              />
              <SelectRow
                id={`${id}-app`}
                label={t("collab.settings.approvalLabel")}
                value={draft.approvalMode}
                disabled={save.isPending}
                options={[
                  [
                    "manager_routed",
                    t("collab.settings.approvalManagerRouted"),
                  ],
                  [
                    "direct_consent",
                    t("collab.settings.approvalDirectConsent"),
                  ],
                ]}
                onValueChange={setApp}
              />
            </div>
            {requiresCollabRiskConfirmation(
              draft.visibilityMode,
              draft.approvalMode,
            ) && (
              <aside className="space-y-2 rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
                <p>{gt("collabRiskWarning")}</p>
                <CheckOption
                  id={`${id}-cack`}
                  checked={draft.collabRiskAck}
                  disabled={save.isPending}
                  label={gt("collabRiskAck")}
                  onChange={(v) => update({ collabRiskAck: v }, "collab")}
                />
              </aside>
            )}
          </div>

          <div className="space-y-3 border-t border-surface-border pt-3">
            <h3 className="text-sm font-semibold">{gt("feishuHeading")}</h3>
            <CheckOption
              id={`${id}-fs`}
              checked={draft.feishuEnabled}
              disabled={save.isPending}
              label={gt("feishuEnableLabel")}
              onChange={(v) =>
                update({ feishuEnabled: v, feishuRiskAck: false }, "feishu")
              }
            />
            {draft.feishuEnabled && (
              <div className="space-y-3 rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
                <p>{gt("feishuRiskWarning")}</p>
                {feishu?.has_credentials && (
                  <p className="text-xs text-muted-foreground">
                    {gt("feishuKeepExisting")}
                  </p>
                )}
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="space-y-1.5">
                    <Label htmlFor={`${id}-feishuAppId`}>
                      {t("admin.imPage.platforms.feishu.fields.app_id")}
                    </Label>
                    <Input
                      id={`${id}-feishuAppId`}
                      type="password"
                      autoComplete="new-password"
                      value={draft.feishuAppId}
                      disabled={save.isPending}
                      onChange={(e) =>
                        update({ feishuAppId: e.target.value }, "feishu")
                      }
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor={`${id}-feishuAppSecret`}>
                      {t("admin.imPage.platforms.feishu.fields.app_secret")}
                    </Label>
                    <Input
                      id={`${id}-feishuAppSecret`}
                      type="password"
                      autoComplete="new-password"
                      value={draft.feishuAppSecret}
                      disabled={save.isPending}
                      onChange={(e) =>
                        update({ feishuAppSecret: e.target.value }, "feishu")
                      }
                    />
                  </div>
                </div>
                <CheckOption
                  id={`${id}-fack`}
                  checked={draft.feishuRiskAck}
                  disabled={save.isPending}
                  label={gt("feishuRiskAck")}
                  onChange={(v) => update({ feishuRiskAck: v }, "feishu")}
                />
              </div>
            )}
          </div>
          <EnterprisePolicyWriteGate
            gate={gate}
            rows={policyRows}
            disabled={save.isPending}
          />
          {err && (
            <p role="alert" className="text-sm text-destructive">
              {err}
            </p>
          )}
          {saved && (
            <p role="status" className="text-sm text-primary">
              {gt("saved")}
            </p>
          )}
          <div className="flex justify-end">
            <LoadingButton
              type="submit"
              size="sm"
              loading={save.isPending}
              disabled={policyBlocked}
            >
              {gt("saveButton")}
            </LoadingButton>
          </div>
        </form>
      )}
    </SectionCard>
  )
}
