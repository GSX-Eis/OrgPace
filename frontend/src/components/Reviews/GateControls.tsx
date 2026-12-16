import { useId } from "react"
import { useTranslation } from "react-i18next"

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
  /** Only org admins can revoke from the audit log; others are told to ask one. */
  revocable?: "admin" | "request"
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
          {t(
            revocable === "admin"
              ? "reviews.gate.revokeNote"
              : "reviews.gate.revokeNoteRequest",
          )}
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
