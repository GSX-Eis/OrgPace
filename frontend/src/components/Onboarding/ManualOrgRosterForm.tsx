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

/** State-change notification only; downstream checks server setup milestones before advancing. */
export function ManualOrgRosterForm({
  orgId,
  onAccountsIssued,
  onChanged,
}: {
  orgId: string
  onAccountsIssued?: (count: number) => void
  onChanged?: () => void
}) {
  const { t } = useTranslation()
  const rt = (k: string, p?: Record<string, string | number>) =>
    p ? t(`setup.onboarding.roster.${k}`, p) : t(`setup.onboarding.roster.${k}`)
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
      setRosterMsg(rt("appliedSummary", { count }))
      setPreview(null)
      setMassDeactivateAck(false)
      await refresh()
      onChanged?.()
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
      setQuickSaved(rt("quickSaved", { name }))
      setForm(EMPTY_FORM)
      setPreview(null)
      await refresh()
      onChanged?.()
    },
  })

  const issue = useMutation({
    mutationFn: async () => {
      const res = await AccountsService.issueAccounts({
        path: { org_id: orgId },
        body: { regenerate_pending: false },
        responseType: "blob",
      })
      let filename = rt("fallbackFilename")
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
      if (onAccountsIssued) onAccountsIssued(count)
      else setIssuedCount(count)
      await refresh()
      onChanged?.()
    },
    onError: async (err) => {
      let detail: unknown
      if (err instanceof AxiosError) {
        let data = err.response?.data
        if (data instanceof Blob) {
          try {
            data = JSON.parse(await data.text())
          } catch {
            // Non-JSON Blob falls through to generic error handler.
          }
        }
        detail = data?.detail
      }
      if (typeof detail === "string") setIssueErr(detail)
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
      rt("departmentPlaceholder"),
    ],
    ["email", rt("emailLabel"), ""],
    ["title", rt("titleLabel"), ""],
  ] as const

  return (
    <SectionCard aria-label={rt("sectionAriaLabel")} className="space-y-4">
      <div className="space-y-2">
        <h3 className="text-sm font-semibold">{rt("uploadHeading")}</h3>
        <div className="flex flex-wrap items-center gap-3">
          <Label htmlFor={`${id}-file`} className="sr-only">
            {rt("uploadLabel")}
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
              {rt("uploading")}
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
                <span>{rt("massDeactivateAck")}</span>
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
                {rt("applyButton")}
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
            setQuickErr(rt(errKey))
            return
          }
          setQuickErr("")
          quick.mutate()
        }}
      >
        <h3 className="text-sm font-semibold">{rt("quickHeading")}</h3>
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
            {rt("quickSubmit")}
          </LoadingButton>
        </div>
      </form>

      <div className="space-y-2 border-t border-surface-border pt-4">
        <h3 className="text-sm font-semibold">{rt("accountsHeading")}</h3>
        {unissued.isPending && (
          <p role="status" className="text-xs text-muted-foreground">
            {rt("loadingAccounts")}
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
              ? rt("unissuedCount", { count: unissued.data })
              : rt("allIssued")}
          </p>
        )}
        {issueErr && (
          <p role="alert" className="text-sm text-destructive">
            {issueErr}
          </p>
        )}
        {issuedCount !== null && (
          <p role="status" className="text-sm text-primary">
            {rt("issuedStatus", { count: issuedCount })}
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
            {rt("issueButton")}
          </LoadingButton>
        </div>
      </div>
    </SectionCard>
  )
}
