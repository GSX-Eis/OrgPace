import { type ReactNode, useState } from "react"
import { useTranslation } from "react-i18next"
import type { DisplacedProjectOut, PatchRequiredApprovalOut } from "@/client"
import {
  chainStatusLabel,
  sanitizeDisplacedProject,
} from "@/components/Collab/CollabApprovalPanel"
import { collabLabel } from "@/components/Collab/plainLabels"
import { SideDrawer } from "@/components/Common/WorkbenchPrimitives"
import { Button } from "@/components/ui/button"
import {
  approveHardLock,
  canConfirmApprove,
  isBlankReason,
} from "./approvalGates"
import { ConfirmApproveCheck, RejectPrivacyNote } from "./GateControls"
import { LoadImpactBar } from "./LoadImpactBar"

export type ApprovalDrawerProps = {
  open: boolean
  onOpenChange: (open: boolean) => void
  title: ReactNode
  /** Reporting-line delegation: the original manager being acted for. */
  actingForName?: string | null
  /** The viewer is the subject of the request (own request or appeal). */
  ownRequest?: boolean
  load?: {
    before?: number | null
    after?: number | null
    exceedsHardCap?: boolean
  }
  displaced?: DisplacedProjectOut[]
  /** Cross-department data is redacted (`department_scoped`). */
  redacted?: boolean
  chain?: PatchRequiredApprovalOut[]
  /** Approval can be revoked within 24h from the audit log. */
  revocable?: boolean
  busy?: boolean
  onApprove: () => void
  onReject: (reason: string) => void
  /** Version diff and pre-approval employee feedback. */
  children?: ReactNode
}

const box = "space-y-2 rounded-md border border-surface-border p-3 text-sm"

/** Shared 420px review drawer. Opening, scrolling and closing never mutate. */
export function ApprovalReviewDrawer({
  open,
  onOpenChange,
  title,
  ...body
}: ApprovalDrawerProps) {
  return (
    <SideDrawer
      title={title}
      open={open}
      onOpenChange={onOpenChange}
      modal
      showOverlay
      className="sm:max-w-[420px]"
    >
      <DrawerBody {...body} />
    </SideDrawer>
  )
}

export function DrawerBody({
  actingForName,
  ownRequest,
  load,
  displaced = [],
  redacted,
  chain = [],
  revocable,
  busy,
  onApprove,
  onReject,
  children,
}: Omit<ApprovalDrawerProps, "open" | "onOpenChange" | "title">) {
  const { t } = useTranslation()
  const [confirmed, setConfirmed] = useState(false)
  const [rejecting, setRejecting] = useState(false)
  const [reason, setReason] = useState("")
  const lock = approveHardLock(
    [{ after_percent: load?.after, exceeds_hard_cap: load?.exceedsHardCap }],
    displaced,
  )
  const locked = ownRequest || busy
  const rows = displaced.map((d) =>
    sanitizeDisplacedProject(d, Boolean(redacted)),
  )
  return (
    <div className="space-y-3">
      {actingForName && !ownRequest && (
        <div
          data-testid="acting-for-banner"
          className="rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-200"
        >
          <p className="font-medium">
            {t("reviews.gate.actingBanner", { name: actingForName })}
          </p>
          <p>{t("reviews.gate.actingSource")}</p>
        </div>
      )}
      {ownRequest && (
        <div
          role="alert"
          data-testid="self-approval-forbidden"
          className="rounded-md border border-destructive/50 bg-destructive/10 p-3 text-xs text-destructive"
        >
          <p className="font-semibold">
            {t("reviews.gate.selfTitle")} · SelfApprovalForbidden
          </p>
          <p>{t("reviews.gate.selfBody")}</p>
        </div>
      )}
      {(load?.after != null || displaced.length > 0) && (
        <section className={box} aria-label={t("reviews.gate.impactHeading")}>
          <h3 className="font-semibold">{t("reviews.gate.impactHeading")}</h3>
          <LoadImpactBar before={load?.before} after={load?.after} />
          <ul className="space-y-1 text-xs">
            {rows.map((d) => (
              <li key={d.goalId} data-testid="displaced-project">
                {d.projectName}
                {!redacted && d.isCriticalPath && (
                  <span className="ml-1 text-amber-700">
                    {t("collabApproval.criticalPathBadge")}
                  </span>
                )}
                {!redacted && d.delayWorkdays > 0 && (
                  <span className="ml-1">
                    {t("collabApproval.delayWorkdays", {
                      days: d.delayWorkdays,
                    })}
                  </span>
                )}
                {d.goalOwnerMissing && (
                  <span className="ml-1 text-destructive">
                    {t("collabApproval.goalOwnerMissing")}
                  </span>
                )}
              </li>
            ))}
          </ul>
          {redacted && (
            <p className="text-xs text-muted-foreground">
              {t("collabApproval.redactedChainHint")}
            </p>
          )}
        </section>
      )}
      {chain.length > 0 && (
        <section className={box} aria-label={t("reviews.gate.chainHeading")}>
          <h3 className="font-semibold">{t("reviews.gate.chainHeading")}</h3>
          <ul className="space-y-1 text-xs">
            {chain.map((a, i) => (
              <li key={`${a.approval_role}-${i}`} data-testid="chain-row">
                {t("collab.approvalLine", {
                  role: collabLabel(a.approval_role),
                  status: chainStatusLabel(
                    a.approval_role,
                    a.decision,
                    Boolean(a.is_redacted),
                    t,
                  ),
                })}
              </li>
            ))}
          </ul>
          <p className="text-xs text-muted-foreground">
            {t("reviews.gate.singleSign")}
          </p>
        </section>
      )}
      {children && (
        <section className={box} aria-label={t("reviews.gate.diffHeading")}>
          <h3 className="font-semibold">{t("reviews.gate.diffHeading")}</h3>
          {children}
        </section>
      )}
      <section className={box}>
        <ConfirmApproveCheck
          checked={confirmed}
          onChange={setConfirmed}
          revocable={revocable}
        />
        {lock && (
          <p role="alert" className="text-xs text-destructive">
            {t(
              `reviews.gate.${lock === "overCap" ? "lockOverCap" : "lockGoalOwner"}`,
            )}
          </p>
        )}
        <Button
          data-testid="drawer-approve-btn"
          disabled={locked || !canConfirmApprove(confirmed, lock)}
          onClick={onApprove}
        >
          {t("reviews.gate.approveBtn")}
        </Button>
        <Button
          variant="outline"
          data-testid="drawer-reject-toggle"
          disabled={locked}
          onClick={() => setRejecting((v) => !v)}
        >
          {t("reviews.gate.rejectToggle")}
        </Button>
        {rejecting && (
          <form
            data-testid="drawer-reject-form"
            className="space-y-2"
            onSubmit={(e) => {
              e.preventDefault()
              if (!isBlankReason(reason)) onReject(reason.trim())
            }}
          >
            <label className="block space-y-1 text-xs">
              <span>{t("reviews.gate.rejectReasonLabel")}</span>
              <textarea
                required
                maxLength={500}
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                className="min-h-16 w-full rounded-md border bg-background p-2 text-sm"
              />
            </label>
            <RejectPrivacyNote />
            <Button
              type="submit"
              variant="destructive"
              data-testid="drawer-reject-confirm"
              disabled={locked || isBlankReason(reason)}
            >
              {t("reviews.gate.rejectConfirm")}
            </Button>
          </form>
        )}
      </section>
    </div>
  )
}
