import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useId, useState } from "react"
import { useTranslation } from "react-i18next"
import {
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
  const [fieldDraft, setFieldDraft] = useState<EmployeeFieldKey[] | null>(null)
  const [saved, setSaved] = useState(false)

  const templates = useQuery({
    queryKey: ["capability-templates"],
    queryFn: async () =>
      (await CapabilityTemplatesService.templatesReadTemplates()).data,
  })
  const list = templates.data ?? []
  const active =
    list.find((x) => x.id === selectedId) ??
    list.find((x) => x.recommended) ??
    list[0]
  const fields = fieldDraft ?? [...(initialEmployeeFields ?? [])]

  const save = useMutation({
    mutationFn: async () => {
      if (!active) return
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
    },
    onSuccess: async () => {
      setSaved(true)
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

  return (
    <SectionCard
      aria-label={t("setup.onboarding.dictionary.sectionAriaLabel")}
      className="space-y-4"
    >
      {templates.isPending && (
        <p role="status" className="text-sm text-muted-foreground">
          {t("setup.onboarding.dictionary.loading")}
        </p>
      )}
      <SetupError error={templates.error ?? save.error} />
      {active && (
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault()
            setSaved(false)
            save.mutate()
          }}
        >
          <div className="space-y-1.5">
            <Label htmlFor={`${id}-tpl`}>
              {t("setup.onboarding.dictionary.templateLabel")}
            </Label>
            <select
              id={`${id}-tpl`}
              value={active.id}
              disabled={save.isPending}
              onChange={(e) => {
                setSelectedId(e.target.value)
                setSaved(false)
              }}
              className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
            >
              {list.map((item) => (
                <option key={item.id} value={item.id}>
                  {`${item.name} · ${item.industry} (${t("setup.onboarding.dictionary.capabilityCount", { count: item.capability_count })})`}
                </option>
              ))}
            </select>
          </div>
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
                        setSaved(false)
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
          {saved && (
            <p role="status" className="text-sm text-primary">
              {t("setup.onboarding.dictionary.saved")}
            </p>
          )}
          <div className="flex justify-end">
            <LoadingButton type="submit" size="sm" loading={save.isPending}>
              {save.isPending
                ? t("setup.onboarding.dictionary.saving")
                : t("setup.onboarding.dictionary.saveButton")}
            </LoadingButton>
          </div>
        </form>
      )}
    </SectionCard>
  )
}
