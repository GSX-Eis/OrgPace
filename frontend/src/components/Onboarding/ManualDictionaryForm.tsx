import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { AxiosError } from "axios"
import { useId, useState } from "react"
import { useTranslation } from "react-i18next"
import {
  CapabilitiesService,
  CapabilityTemplatesService,
  type OrganizationPublic,
  OrgsService,
} from "@/client"
import { SectionCard } from "@/components/Common/WorkbenchPrimitives"
import { employeeFieldLabels } from "@/components/Roster/EmployeeFields"
import { SetupError } from "@/components/Setup/SetupError"
import { Badge } from "@/components/ui/badge"
import { Checkbox } from "@/components/ui/checkbox"
import { Label } from "@/components/ui/label"
import { LoadingButton } from "@/components/ui/loading-button"

const KEEP_CURRENT_DICTIONARY = "__keep__"

export type EmployeeFieldKey = NonNullable<
  OrganizationPublic["employee_fields"]
>[number]

export type ManualDictionaryFormProps = {
  orgId: string
  initialEmployeeFields?: ReadonlyArray<EmployeeFieldKey>
  showEmployeeFields?: boolean
  onCompleted?: () => void
}

export function ManualDictionaryForm({
  orgId,
  initialEmployeeFields,
  showEmployeeFields = true,
  onCompleted,
}: ManualDictionaryFormProps) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const id = useId()
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [overwriteAck, setOverwriteAck] = useState(false)
  const [overwriteErr, setOverwriteErr] = useState(false)
  const [fieldDraft, setFieldDraft] = useState<EmployeeFieldKey[] | null>(null)
  const [savedMode, setSavedMode] = useState<"activated" | "fields" | null>(
    null,
  )

  const current = useQuery({
    queryKey: ["capabilities", orgId],
    queryFn: async () =>
      (await CapabilitiesService.readCapabilities({ path: { org_id: orgId } }))
        .data,
    retry: false,
  })
  const missingDictionary =
    current.error instanceof AxiosError &&
    current.error.response?.status === 404
  const currentError = missingDictionary ? null : current.error
  const existing = current.data

  const templates = useQuery({
    queryKey: ["capability-templates"],
    queryFn: async () =>
      (await CapabilityTemplatesService.templatesReadTemplates()).data,
  })
  const list = templates.data ?? []
  const defaultTemplate = list.find((x) => x.recommended) ?? list[0]
  const effectiveSelectedId =
    selectedId ?? (existing ? KEEP_CURRENT_DICTIONARY : defaultTemplate?.id)
  const keepingCurrent =
    Boolean(existing) && effectiveSelectedId === KEEP_CURRENT_DICTIONARY
  const active = keepingCurrent
    ? undefined
    : (list.find((x) => x.id === effectiveSelectedId) ?? defaultTemplate)
  const needsOverwriteConfirm = Boolean(existing && !keepingCurrent)
  const fields = fieldDraft ?? [...(initialEmployeeFields ?? [])]

  const save = useMutation({
    mutationFn: async () => {
      if (keepingCurrent) {
        if (showEmployeeFields) {
          await OrgsService.updateEmployeeFields({
            path: { org_id: orgId },
            body: { fields },
          })
        }
        return "fields" as const
      }
      if (!active) return null
      if (existing && !overwriteAck) {
        throw new Error(t("setup.onboarding.dictionary.errOverwriteAck"))
      }
      await CapabilityTemplatesService.templatesActivateCapabilitySchema({
        path: { org_id: orgId },
        body: { template_id: active.id },
      })
      if (showEmployeeFields) {
        await OrgsService.updateEmployeeFields({
          path: { org_id: orgId },
          body: { fields },
        })
      }
      return "activated" as const
    },
    onSuccess: async (mode) => {
      if (!mode) return
      setSavedMode(mode)
      setOverwriteErr(false)
      if (mode === "activated") {
        setSelectedId(null)
        setOverwriteAck(false)
      }
      for (const queryKey of [
        ["capabilities", orgId],
        ["setup", orgId],
        ["memberships"],
      ]) {
        await client.invalidateQueries({ queryKey })
      }
      onCompleted?.()
    },
  })

  const ready = !templates.isPending && !current.isPending && !currentError

  return (
    <SectionCard
      aria-label={t("setup.onboarding.dictionary.sectionAriaLabel")}
      className="space-y-4"
    >
      {(templates.isPending || current.isPending) && (
        <p role="status" className="text-sm text-muted-foreground">
          {t("setup.onboarding.dictionary.loading")}
        </p>
      )}
      <SetupError error={templates.error ?? currentError ?? save.error} />
      {ready && (existing || active) && (
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault()
            setSavedMode(null)
            if (needsOverwriteConfirm && !overwriteAck) {
              setOverwriteErr(true)
              return
            }
            setOverwriteErr(false)
            save.mutate()
          }}
        >
          {existing && (
            <div
              role="status"
              className="rounded-lg border border-primary/30 bg-primary/5 px-3 py-2 text-sm font-medium text-foreground"
            >
              {t("setup.onboarding.dictionary.activeSummary", {
                version: existing.schema_version.version,
                count: existing.data.length,
              })}
            </div>
          )}
          <div className="space-y-1.5">
            <Label htmlFor={`${id}-tpl`}>
              {t("setup.onboarding.dictionary.templateLabel")}
            </Label>
            <select
              id={`${id}-tpl`}
              value={effectiveSelectedId ?? ""}
              disabled={save.isPending}
              onChange={(e) => {
                setSelectedId(e.target.value)
                setOverwriteAck(false)
                setOverwriteErr(false)
                setSavedMode(null)
              }}
              className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
            >
              {existing && (
                <option value={KEEP_CURRENT_DICTIONARY}>
                  {t("setup.onboarding.dictionary.keepCurrentOption")}
                </option>
              )}
              {list.map((item) => (
                <option key={item.id} value={item.id}>
                  {`${item.name} · ${item.industry} (${t("setup.onboarding.dictionary.capabilityCount", { count: item.capability_count })})`}
                </option>
              ))}
            </select>
          </div>
          {active && (
            <div className="space-y-2 rounded-lg border border-surface-border bg-surface-muted p-3 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{active.name}</span>
                {active.recommended && (
                  <Badge>
                    {t("setup.onboarding.dictionary.recommendedBadge")}
                  </Badge>
                )}
                <Badge variant="outline">{active.industry}</Badge>
                <Badge variant="secondary">
                  {t("setup.onboarding.dictionary.capabilityCount", {
                    count: active.capability_count,
                  })}
                </Badge>
              </div>
              <p className="text-xs text-muted-foreground">
                {active.description}
              </p>
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-xs text-muted-foreground">
                  {t("setup.onboarding.dictionary.categoriesLabel")}:
                </span>
                {active.categories.map((cat) => (
                  <Badge key={cat} variant="outline" className="text-[11px]">
                    {cat}
                  </Badge>
                ))}
              </div>
            </div>
          )}
          {needsOverwriteConfirm && existing && (
            <div className="space-y-2 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-sm text-amber-800 dark:text-amber-300">
              <p className="text-xs">
                {t("setup.onboarding.dictionary.overwriteWarning", {
                  version: existing.schema_version.version,
                })}
              </p>
              <label
                htmlFor={`${id}-overwrite-ack`}
                className="flex items-start gap-2 text-xs font-medium"
              >
                <Checkbox
                  id={`${id}-overwrite-ack`}
                  checked={overwriteAck}
                  disabled={save.isPending}
                  onCheckedChange={(checked) => {
                    setOverwriteAck(checked === true)
                    if (checked === true) setOverwriteErr(false)
                  }}
                />
                <span>{t("setup.onboarding.dictionary.overwriteAck")}</span>
              </label>
            </div>
          )}
          {showEmployeeFields && (
            <div className="space-y-2">
              <p className="text-sm font-medium">
                {t("setup.onboarding.dictionary.extendedFieldsLabel")}
              </p>
              <div className="grid gap-2 sm:grid-cols-3">
                {(
                  Object.entries(employeeFieldLabels) as [
                    EmployeeFieldKey,
                    string,
                  ][]
                ).map(([field, label]) => (
                  <label
                    key={field}
                    htmlFor={`${id}-f-${field}`}
                    className="flex items-center gap-2 rounded-md border border-surface-border bg-surface-muted/60 px-3 py-2 text-sm"
                  >
                    <Checkbox
                      id={`${id}-f-${field}`}
                      checked={fields.includes(field)}
                      disabled={save.isPending}
                      onCheckedChange={(checked) => {
                        setSavedMode(null)
                        setFieldDraft(
                          checked === true
                            ? [...new Set([...fields, field])]
                            : fields.filter((f) => f !== field),
                        )
                      }}
                    />
                    {label}
                  </label>
                ))}
              </div>
            </div>
          )}
          {overwriteErr && (
            <p role="alert" className="text-sm text-destructive">
              {t("setup.onboarding.dictionary.errOverwriteAck")}
            </p>
          )}
          {savedMode && (
            <p role="status" className="text-sm text-primary">
              {t(
                savedMode === "fields"
                  ? "setup.onboarding.dictionary.fieldsSaved"
                  : "setup.onboarding.dictionary.saved",
              )}
            </p>
          )}
          <div className="flex justify-end">
            <LoadingButton
              type="submit"
              size="sm"
              loading={save.isPending}
              disabled={
                save.isPending ||
                (keepingCurrent && !showEmployeeFields) ||
                (needsOverwriteConfirm && !overwriteAck)
              }
            >
              {save.isPending
                ? t(
                    keepingCurrent
                      ? "setup.onboarding.dictionary.savingFields"
                      : "setup.onboarding.dictionary.saving",
                  )
                : t(
                    keepingCurrent
                      ? "setup.onboarding.dictionary.saveFieldsOnlyButton"
                      : "setup.onboarding.dictionary.saveButton",
                  )}
            </LoadingButton>
          </div>
        </form>
      )}
    </SectionCard>
  )
}
