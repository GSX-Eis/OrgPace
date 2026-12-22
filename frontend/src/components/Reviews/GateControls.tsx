import { useId } from "react"
import { useTranslation } from "react-i18next"

export const REVOKE_NOTE = {
  admin: "reviews.gate.revokeNote",
  request: "reviews.gate.revokeNoteRequest",
  none: "reviews.gate.revokeNoteNone",
} as const

/** Reporting-line delegation badge: the original manager being acted for. */
export function ActingForBadge({ name }: { name?: string | null }) {
  const { t } = useTranslation()
  if (!name) return null
  return (
    <p
      data-testid="acting-for-badge"
      className="inline-block rounded-full border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-xs text-amber-800 dark:text-amber-200"
    >
      {t("reviews.gate.actingBanner", { name })}
    </p>
  )
}

/** Explicit second confirmation, plus the 24h audit-revoke disclosure when revocable. */
export function ConfirmApproveCheck({
  checked,
  onChange,
  revocable,
  disabled,
}: {
  checked: boolean
  onChange: (checked: boolean) => void
  /** Locked until the impact under review is available. */
  disabled?: boolean
  /**
   * Only org admins can revoke from the audit log; others are told to ask one.
   * "none": the decision cannot be revoked in one click (collaboration plans).
   */
  revocable?: "admin" | "request" | "none"
}) {
  const { t } = useTranslation()
  const id = useId()
  return (
    <div className="space-y-1 text-xs">
      <label htmlFor={id} className="flex items-start gap-2">
        <input
          id={id}
          type="checkbox"
          data-testid="approve-confirm-check"
          checked={checked}
          disabled={disabled}
          onChange={(e) => onChange(e.target.checked)}
          className="mt-0.5"
        />
        <span>{t("reviews.gate.confirmLabel")}</span>
      </label>
      {revocable && (
        <p data-testid="approve-revoke-note" className="text-muted-foreground">
          {t(REVOKE_NOTE[revocable])}
        </p>
      )}
    </div>
  )
}

export function RejectPrivacyNote({
  i18nKey = "reviews.gate.rejectPrivacy",
}: {
  i18nKey?: string
}) {
  const { t } = useTranslation()
  return (
    <p
      role="note"
      data-testid="reject-privacy-note"
      className="text-xs text-muted-foreground"
    >
      {t(i18nKey)}
    </p>
  )
}
