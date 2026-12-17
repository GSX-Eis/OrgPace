import { type ReactNode, useState } from "react"
import { useTranslation } from "react-i18next"
import type { DisplacedProjectOut, PatchRequiredApprovalOut } from "@/client"
import { SideDrawer } from "@/components/Common/WorkbenchPrimitives"
import { Button } from "@/components/ui/button"
import {
  approveHardLock,
  canConfirmApprove,
  freshGate,
  gateFor,
  isBlankReason,
} from "./approvalGates"
import { ConfirmApproveCheck, RejectPrivacyNote } from "./GateControls"
import {
  ApprovalChain,
  type ImpactLoad,
  ImpactPreview,
  sectionBox,
} from "./ImpactPreview"

export type ApprovalDrawerProps = {
  open: boolean
  onOpenChange: (open: boolean) => void
  title: ReactNode
  /** Identifies the reviewed object; confirmation and draft reset when it changes. */
  requestKey: string
  /**
   * What the confirmation covers (shown impact, chain). When it changes under
   * the same `requestKey` only the confirmation resets, never a reject draft.
   */
  confirmKey?: string
  /** Reporting-line delegation: the original manager being acted for. */
  actingForName?: string | null
  /** The viewer is the subject of the request (own request or appeal). */
  ownRequest?: boolean
  /** Replaces the default own-request explanation. */
  ownNotice?: string
  load?: ImpactLoad & { exceedsHardCap?: boolean }
  displaced?: DisplacedProjectOut[]
  /** Goals whose missing owner sign is the viewer's own pending signature. */
  signableGoalId?: string | null | readonly string[]
  /**
   * Every week of the object with the hard flags the host resolved (redacted
   * weeks included), so no week can be dropped from the lock check.
   */
  loadImpacts?: ReadonlyArray<{
    after_percent?: number | null
    exceeds_hard_cap?: boolean
  }>
  /** Locks approval while the impact is loading, failed or unavailable. */
  approveDisabled?: boolean
  /** Heading of the `children` section. */
  childrenTitle?: string
  /** Replaces the confirm/approve/reject controls; `null` shows none. */
  decision?: ReactNode
  /** Rendered below the decision controls. */
  footer?: ReactNode
  /** Cross-department data is redacted (`department_scoped`). */
  redacted?: boolean
  requesterProject?: string
  requestedPercent?: number
  chain?: PatchRequiredApprovalOut[]
  /** 24h audit-log revoke disclosure: by an org admin, on request, or "none" (not revocable in one click). */
  revocable?: "admin" | "request" | "none"
  rejectNoteKey?: string
  busy?: boolean
  onApprove: () => void
  onReject: (reason: string) => void
  /** Version diff and pre-approval employee feedback. */
  children?: ReactNode
}

/** A redacted object's title can name other people: show the requester project only. */
export const drawerTitle = (
  p: Pick<ApprovalDrawerProps, "title" | "redacted" | "requesterProject">,
  fallback: string,
) => (p.redacted ? (p.requesterProject ?? fallback) : p.title)

/** Shared 420px review drawer. Opening, scrolling and closing never mutate. */
export function ApprovalReviewDrawer({
  open,
  onOpenChange,
  title,
  ...body
}: ApprovalDrawerProps) {
  const { t } = useTranslation()
  return (
    <SideDrawer
      title={drawerTitle({ title, ...body }, t("reviews.gate.impactHeading"))}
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
  requestKey,
  confirmKey,
  actingForName,
  ownRequest,
  ownNotice,
  load,
  displaced = [],
  signableGoalId,
  loadImpacts = [],
  approveDisabled,
  childrenTitle,
  decision,
  footer,
  redacted,
  requesterProject,
  requestedPercent,
  chain = [],
  revocable,
  rejectNoteKey,
  busy,
  onApprove,
  onReject,
  children,
}: Omit<ApprovalDrawerProps, "open" | "onOpenChange" | "title">) {
  const { t } = useTranslation()
  const [raw, setRaw] = useState(() => freshGate(requestKey, confirmKey))
  const gate = gateFor(raw, requestKey, confirmKey)
  if (gate !== raw) setRaw(gate)
  const patch = (next: Partial<typeof gate>) => setRaw({ ...gate, ...next })
  const lock = approveHardLock(
    [
      { after_percent: load?.after, exceeds_hard_cap: load?.exceedsHardCap },
      ...loadImpacts,
    ],
    displaced,
    signableGoalId,
  )
  const locked = ownRequest || busy
  // Redacted objects keep their children hidden; the visible weeks and the
  // reporting-line banner stay. Only a lock whose cause is hidden says so.
  const shown = !redacted
  const over100 = [
    load?.after,
    ...loadImpacts.map((i) => i.after_percent),
  ].some((n) => (n ?? 0) > 100)
  const lockKey =
    lock === "goalOwnerMissing"
      ? "lockGoalOwner"
      : over100
        ? "lockOverCap"
        : redacted
          ? "lockRestricted"
          : "lockHardCap"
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
          <p>{ownNotice ?? t("reviews.gate.selfBody")}</p>
        </div>
      )}
      {(load?.after != null || displaced.length > 0 || redacted) && (
        <ImpactPreview
          load={load}
          displaced={displaced}
          redacted={redacted}
          requesterProject={requesterProject}
          requestedPercent={requestedPercent}
        />
      )}
      <ApprovalChain chain={chain} />
      {shown && children && (
        <section
          className={sectionBox}
          aria-label={childrenTitle ?? t("reviews.gate.diffHeading")}
        >
          <h3 className="font-semibold">
            {childrenTitle ?? t("reviews.gate.diffHeading")}
          </h3>
          {children}
        </section>
      )}
      {decision !== undefined ? (
        decision
      ) : (
        <section className={sectionBox}>
          <ConfirmApproveCheck
            checked={gate.confirmed}
            onChange={(confirmed) => patch({ confirmed })}
            revocable={revocable}
          />
          {lock && (
            <p role="alert" className="text-xs text-destructive">
              {t(`reviews.gate.${lockKey}`)}
            </p>
          )}
          <Button
            data-testid="drawer-approve-btn"
            disabled={
              locked ||
              approveDisabled ||
              !canConfirmApprove(gate.confirmed, lock)
            }
            onClick={onApprove}
          >
            {t("reviews.gate.approveBtn")}
          </Button>
          <Button
            variant="outline"
            data-testid="drawer-reject-toggle"
            disabled={locked}
            onClick={() => patch({ rejecting: !gate.rejecting })}
          >
            {t("reviews.gate.rejectToggle")}
          </Button>
          {gate.rejecting && (
            <form
              data-testid="drawer-reject-form"
              className="space-y-2"
              onSubmit={(e) => {
                e.preventDefault()
                if (!isBlankReason(gate.reason)) onReject(gate.reason.trim())
              }}
            >
              <label className="block space-y-1 text-xs">
                <span>{t("reviews.gate.rejectReasonLabel")}</span>
                <textarea
                  required
                  maxLength={500}
                  value={gate.reason}
                  onChange={(e) => patch({ reason: e.target.value })}
                  className="min-h-16 w-full rounded-md border bg-background p-2 text-sm"
                />
              </label>
              <RejectPrivacyNote i18nKey={rejectNoteKey} />
              <Button
                type="submit"
                variant="destructive"
                data-testid="drawer-reject-confirm"
                disabled={locked || isBlankReason(gate.reason)}
              >
                {t("reviews.gate.rejectConfirm")}
              </Button>
            </form>
          )}
        </section>
      )}
      {footer}
    </div>
  )
}
