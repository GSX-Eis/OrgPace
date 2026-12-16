import { useTranslation } from "react-i18next"
import type { DisplacedProjectOut, PatchRequiredApprovalOut } from "@/client"
import {
  chainStatusLabel,
  sanitizeDisplacedProject,
} from "@/components/Collab/CollabApprovalPanel"
import { collabLabel } from "@/components/Collab/plainLabels"
import { LoadImpactBar } from "./LoadImpactBar"

export const sectionBox =
  "space-y-2 rounded-md border border-surface-border p-3 text-sm"

export type ImpactLoad = { before?: number | null; after?: number | null }
export type ImpactWeek = {
  employee_id?: string | null
  employee_name?: string | null
  week_start: string
  before_percent?: number | null
  after_percent?: number | null
}

/** Load bar plus affected projects. Redacted views only show the requester's project and required percent. */
export function ImpactPreview({
  load,
  weeks = [],
  displaced = [],
  redacted,
  requesterProject,
  requestedPercent,
}: {
  load?: ImpactLoad
  /** Visible weeks, one bar each. */
  weeks?: ImpactWeek[]
  displaced?: DisplacedProjectOut[]
  redacted?: boolean
  requesterProject?: string
  requestedPercent?: number
}) {
  const { t } = useTranslation()
  return (
    <section
      className={sectionBox}
      aria-label={t("reviews.gate.impactHeading")}
    >
      <h3 className="font-semibold">{t("reviews.gate.impactHeading")}</h3>
      {redacted ? (
        <div className="space-y-1 text-xs" data-testid="redacted-impact">
          {requesterProject && <p>{requesterProject}</p>}
          {requestedPercent != null && (
            <p>
              {t("reviews.gate.requestedPercent", {
                percent: requestedPercent,
              })}
            </p>
          )}
          <p className="text-muted-foreground">
            {t("collabApproval.redactedChainHint")}
          </p>
        </div>
      ) : (
        <>
          <LoadImpactBar before={load?.before} after={load?.after} />
          {weeks.map((w, i) => (
            <div
              key={`${w.employee_id ?? ""}-${w.week_start}-${i}`}
              data-testid="week-impact"
            >
              {(w.week_start || w.employee_name) && (
                <p className="text-xs text-muted-foreground">
                  {[w.employee_name, w.week_start].filter(Boolean).join(" · ")}
                </p>
              )}
              <LoadImpactBar
                before={w.before_percent}
                after={w.after_percent}
              />
            </div>
          ))}
          <ul className="space-y-1 text-xs">
            {displaced
              .map((d) => sanitizeDisplacedProject(d, false))
              .map((d) => (
                <li key={d.goalId} data-testid="displaced-project">
                  {d.projectName}
                  {d.isCriticalPath && (
                    <span className="ml-1 text-amber-700">
                      {t("collabApproval.criticalPathBadge")}
                    </span>
                  )}
                  {d.delayWorkdays > 0 && (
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
        </>
      )}
    </section>
  )
}

/** Per-signer approval states, with the "single signature is not enough" rule. */
export function ApprovalChain({
  chain,
}: {
  chain: PatchRequiredApprovalOut[]
}) {
  const { t } = useTranslation()
  if (!chain.length) return null
  return (
    <section className={sectionBox} aria-label={t("reviews.gate.chainHeading")}>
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
  )
}
