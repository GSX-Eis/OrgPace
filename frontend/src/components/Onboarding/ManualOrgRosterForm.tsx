import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { AxiosError } from "axios"
import { useId, useState } from "react"
import { useTranslation } from "react-i18next"
import {
  AccountsService,
  type RosterImportPreview,
  RosterService,
} from "@/client"
import { SectionCard } from "@/components/Common/WorkbenchPrimitives"
import { RosterPreview } from "@/components/Roster/RosterPreview"
import { SetupError } from "@/components/Setup/SetupError"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { LoadingButton } from "@/components/ui/loading-button"
import { handleError } from "@/utils"

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

export type QuickOnboardInput = {
  employeeCode: string
  displayName: string
  department: string
  email: string
  title?: string
}

export function validateQuickOnboardInput(
  input: QuickOnboardInput,
): "errRequired" | "errEmailInvalid" | null {
  if (
    !input.employeeCode.trim() ||
    !input.displayName.trim() ||
    !input.department.trim() ||
    !input.email.trim()
  )
    return "errRequired"
  return EMAIL_RE.test(input.email.trim()) ? null : "errEmailInvalid"
}

const EMPTY_FORM: QuickOnboardInput = {
  employeeCode: "",
  displayName: "",
  department: "",
  email: "",
  title: "",
}

export function ManualOrgRosterForm({
  orgId,
  onCompleted,
}: {
  orgId: string
  onCompleted?: () => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const id = useId()
  const [preview, setPreview] = useState<RosterImportPreview | null>(null)
  const [massDeactivateAck, setMassDeactivateAck] = useState(false)
  const [rosterMsg, setRosterMsg] = useState("")
  const [form, setForm] = useState<QuickOnboardInput>(EMPTY_FORM)
  const [quickErr, setQuickErr] = useState("")
  const [quickSaved, setQuickSaved] = useState("")
  const [issuedCount, setIssuedCount] = useState<number | null>(null)
  const [issueErr, setIssueErr] = useState("")

  const unissued = useQuery({
    queryKey: ["accounts", orgId, "unissued-count"],
    queryFn: async () =>
      (
        await AccountsService.readAccounts({
          path: { org_id: orgId },
          query: { status: "none", employment_status: "active", limit: 1 },
        })
      ).data.count,
  })
  const refresh = () =>
    Promise.all(
      ["accounts", "employees", "setup"].map((k) =>
        client.invalidateQueries({ queryKey: [k, orgId] }),
      ),
    )

  const upload = useMutation({
    mutationFn: async (file: File) =>
      (
        await RosterService.uploadImport({
          path: { org_id: orgId },
          body: { file },
        })
      ).data,
    onSuccess: (data) => {
      setPreview(data)
      setMassDeactivateAck(false)
      setRosterMsg("")
    },
    onError: () => {
      setPreview(null)
      setMassDeactivateAck(false)
    },
  })

  const apply = useMutation({
    mutationFn: async (target: RosterImportPreview) =>
      (
        await RosterService.applyImport({
          path: { org_id: orgId, id: target.id },
          body: {
            base_revision: target.base_revision,
            confirm_mass_deactivation: target.requires_mass_deactivation_confirm
              ? massDeactivateAck
              : false,
          },
        })
      ).data,
    onSuccess: async (res) => {
      const count = Object.values(res.summary).reduce((s, v) => s + v, 0)
      setRosterMsg(t("setup.onboarding.roster.appliedSummary", { count }))
      setPreview(null)
      setMassDeactivateAck(false)
      await refresh()
    },
  })

  const quick = useMutation({
    mutationFn: async () => {
      const draft = (
        await RosterService.previewSingleChange({
          path: { org_id: orgId },
          body: {
            kind: "onboard",
            employee_code: form.employeeCode.trim(),
            display_name: form.displayName.trim(),
            department: form.department.trim(),
            email: form.email.trim(),
            title: form.title?.trim() || null,
          },
        })
      ).data
      if (!draft.can_apply) {
        setPreview(draft)
        return null
      }
      await RosterService.applyImport({
        path: { org_id: orgId, id: draft.id },
        body: {
          base_revision: draft.base_revision,
          confirm_mass_deactivation: false,
        },
      })
      return form.displayName.trim()
    },
    onSuccess: async (name) => {
      if (!name) return
      setQuickSaved(t("setup.onboarding.roster.quickSaved", { name }))
      setForm(EMPTY_FORM)
      setPreview(null)
      await refresh()
    },
  })

  const issue = useMutation({
    mutationFn: async () => {
      const res = await AccountsService.issueAccounts({
        path: { org_id: orgId },
        body: { regenerate_pending: false },
        responseType: "blob",
      })
      let filename = t("setup.onboarding.roster.fallbackFilename")
      const enc = /filename\*=UTF-8''([^;]+)/i.exec(
        res.headers["content-disposition"] ?? "",
      )?.[1]
      if (enc) {
        try {
          filename = decodeURIComponent(enc)
        } catch {
          // Keep fallback filename on malformed Content-Disposition.
        }
      }
      if (res.data instanceof Blob) {
        const url = URL.createObjectURL(res.data)
        const a = document.createElement("a")
        a.href = url
        a.download = filename
        a.click()
        setTimeout(() => URL.revokeObjectURL(url), 60_000)
      }
      return Number(res.headers["x-issued-count"] ?? 0)
    },
    onSuccess: async (count) => {
      setIssueErr("")
      setIssuedCount(count)
      await refresh()
      onCompleted?.()
    },
    onError: async (err) => {
      if (err instanceof AxiosError && err.response?.data instanceof Blob) {
        try {
          err.response.data = JSON.parse(await err.response.data.text())
        } catch {
          // Ignore non-JSON error Blob and use fallback message.
        }
      }
      if (
        err instanceof AxiosError &&
        typeof err.response?.data?.detail === "string"
      )
        setIssueErr(err.response.data.detail)
      else
        handleError.call(setIssueErr, err instanceof Error ? err : new Error())
    },
  })

  const busy =
    upload.isPending || apply.isPending || quick.isPending || issue.isPending
  const quickFields = [
    ["employeeCode", t("admin.personnel.fields.employee_code"), ""],
    ["displayName", t("admin.personnel.fields.display_name"), ""],
    [
      "department",
      t("admin.personnel.fields.department"),
      t("setup.onboarding.roster.departmentPlaceholder"),
    ],
    ["email", t("setup.onboarding.roster.emailLabel"), ""],
    ["title", t("setup.onboarding.roster.titleLabel"), ""],
  ] as const

  return (
    <SectionCard
      aria-label={t("setup.onboarding.roster.sectionAriaLabel")}
      className="space-y-4"
    >
      <div className="space-y-2">
        <h3 className="text-sm font-semibold">
          {t("setup.onboarding.roster.uploadHeading")}
        </h3>
        <div className="flex flex-wrap items-center gap-3">
          <Label htmlFor={`${id}-file`} className="sr-only">
            {t("setup.onboarding.roster.uploadLabel")}
          </Label>
          <Input
            id={`${id}-file`}
            type="file"
            accept=".csv,.xlsx"
            disabled={busy}
            className="max-w-sm"
            onChange={(e) => {
              const file = e.target.files?.[0]
              if (!file) return
              setPreview(null)
              setMassDeactivateAck(false)
              setRosterMsg("")
              upload.reset()
              upload.mutate(file)
              e.target.value = ""
            }}
          />
          {upload.isPending && (
            <span role="status" className="text-xs text-muted-foreground">
              {t("setup.onboarding.roster.uploading")}
            </span>
          )}
        </div>
        <SetupError error={upload.error ?? apply.error} />
        {preview && (
          <div className="space-y-3 rounded-lg border border-surface-border p-3">
            <RosterPreview preview={preview} />
            {preview.requires_mass_deactivation_confirm && (
              <label
                htmlFor={`${id}-mass-deactivate`}
                className="flex items-start gap-2 rounded-md border border-destructive/40 bg-destructive/5 p-3 text-sm"
              >
                <Checkbox
                  id={`${id}-mass-deactivate`}
                  checked={massDeactivateAck}
                  disabled={busy}
                  onCheckedChange={(v) => setMassDeactivateAck(v === true)}
                />
                <span>{t("setup.onboarding.roster.massDeactivateAck")}</span>
              </label>
            )}
            <div className="flex justify-end">
              <LoadingButton
                type="button"
                size="sm"
                loading={apply.isPending}
                disabled={
                  busy ||
                  !preview.can_apply ||
                  (preview.requires_mass_deactivation_confirm &&
                    !massDeactivateAck)
                }
                onClick={() => apply.mutate(preview)}
              >
                {t("setup.onboarding.roster.applyButton")}
              </LoadingButton>
            </div>
          </div>
        )}
        {rosterMsg && (
          <p role="status" className="text-sm text-primary">
            {rosterMsg}
          </p>
        )}
      </div>

      <form
        className="space-y-3 border-t border-surface-border pt-4"
        onSubmit={(e) => {
          e.preventDefault()
          setQuickSaved("")
          const errKey = validateQuickOnboardInput(form)
          if (errKey) {
            setQuickErr(t(`setup.onboarding.roster.${errKey}`))
            return
          }
          setQuickErr("")
          quick.mutate()
        }}
      >
        <h3 className="text-sm font-semibold">
          {t("setup.onboarding.roster.quickHeading")}
        </h3>
        <div className="grid gap-3 sm:grid-cols-2">
          {quickFields.map(([key, label, placeholder]) => (
            <div
              key={key}
              className={
                key === "title" ? "space-y-1.5 sm:col-span-2" : "space-y-1.5"
              }
            >
              <Label htmlFor={`${id}-${key}`}>{label}</Label>
              <Input
                id={`${id}-${key}`}
                type="text"
                inputMode={key === "email" ? "email" : undefined}
                placeholder={placeholder || undefined}
                value={form[key] ?? ""}
                disabled={busy}
                onChange={(e) =>
                  setForm((prev) => ({ ...prev, [key]: e.target.value }))
                }
              />
            </div>
          ))}
        </div>
        {quickErr && (
          <p role="alert" className="text-sm text-destructive">
            {quickErr}
          </p>
        )}
        <SetupError error={quick.error} />
        {quickSaved && (
          <p role="status" className="text-sm text-primary">
            {quickSaved}
          </p>
        )}
        <div className="flex justify-end">
          <LoadingButton
            type="submit"
            size="sm"
            variant="outline"
            loading={quick.isPending}
            disabled={busy}
          >
            {t("setup.onboarding.roster.quickSubmit")}
          </LoadingButton>
        </div>
      </form>

      <div className="space-y-2 border-t border-surface-border pt-4">
        <h3 className="text-sm font-semibold">
          {t("setup.onboarding.roster.accountsHeading")}
        </h3>
        {unissued.isPending && (
          <p role="status" className="text-xs text-muted-foreground">
            {t("setup.onboarding.roster.loadingAccounts")}
          </p>
        )}
        {unissued.isError && (
          <div className="space-y-2">
            <SetupError error={unissued.error} />
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => void unissued.refetch()}
            >
              {t("common.actions.retry")}
            </Button>
          </div>
        )}
        {unissued.isSuccess && (
          <p className="text-xs text-muted-foreground">
            {unissued.data > 0
              ? t("setup.onboarding.roster.unissuedCount", {
                  count: unissued.data,
                })
              : t("setup.onboarding.roster.allIssued")}
          </p>
        )}
        {issueErr && (
          <p role="alert" className="text-sm text-destructive">
            {issueErr}
          </p>
        )}
        {issuedCount !== null && (
          <p role="status" className="text-sm text-primary">
            {t("setup.onboarding.roster.issuedStatus", { count: issuedCount })}
          </p>
        )}
        <div className="flex justify-end">
          <LoadingButton
            type="button"
            size="sm"
            loading={issue.isPending}
            disabled={busy || !unissued.isSuccess || unissued.data <= 0}
            onClick={() => issue.mutate()}
          >
            {t("setup.onboarding.roster.issueButton")}
          </LoadingButton>
        </div>
      </div>
    </SectionCard>
  )
}
