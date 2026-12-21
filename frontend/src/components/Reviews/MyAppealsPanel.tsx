import { useTranslation } from "react-i18next"
import type { AppealPublic } from "@/client"
import { AppealDetails } from "@/components/Admin/Disputes"
import { cn } from "@/lib/utils"

const statusTone: Record<AppealPublic["status"], string> = {
  open: "border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-300",
  reopened:
    "border-emerald-500/40 bg-emerald-500/10 text-emerald-800 dark:text-emerald-300",
  upheld: "border-surface-border bg-muted text-muted-foreground",
}

function formatTime(value: string) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}

/** Read-only list of appeals filed by the current user. Never renders decision buttons. */
export function MyAppealsPanel({
  appeals,
}: {
  appeals: readonly AppealPublic[]
}) {
  const { t } = useTranslation()
  return (
    <div className="space-y-3" data-testid="my-appeals-panel">
      <p
        role="note"
        data-testid="my-appeals-self-lock-notice"
        className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-900 dark:text-amber-200"
      >
        {t("reviews.myAppeals.selfLockNotice")}
      </p>
      {appeals.length === 0 ? (
        <p
          role="status"
          data-testid="my-appeals-empty"
          className="rounded-lg border border-surface-border bg-surface p-4 text-sm text-muted-foreground"
        >
          {t("reviews.myAppeals.empty")}
        </p>
      ) : (
        <div className="space-y-3">
          {appeals.map((appeal) => (
            <section
              key={appeal.id}
              data-testid={`my-appeal-card-${appeal.id}`}
              className="space-y-3 rounded-lg border border-surface-border bg-surface p-4"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="font-semibold wrap-anywhere">
                  {appeal.capability_name ?? t("reviews.workbench.kind.appeal")}
                </h2>
                <span
                  className={cn(
                    "rounded-full border px-2 py-0.5 text-xs font-medium",
                    statusTone[appeal.status],
                  )}
                >
                  {t(`reviews.myAppeals.status.${appeal.status}`)}
                </span>
              </div>
              <AppealDetails appeal={appeal} />
              <div className="space-y-1 text-xs text-muted-foreground">
                <p>
                  {t("reviews.myAppeals.submittedAt", {
                    time: formatTime(appeal.created_at),
                  })}
                </p>
                {appeal.resolved_at && (
                  <p>
                    {t("reviews.myAppeals.resolvedAt", {
                      time: formatTime(appeal.resolved_at),
                    })}
                  </p>
                )}
                {appeal.resolution_note && (
                  <p className="whitespace-pre-wrap break-words text-foreground">
                    {t("reviews.myAppeals.resolutionNote", {
                      note: appeal.resolution_note,
                    })}
                  </p>
                )}
              </div>
            </section>
          ))}
        </div>
      )}
    </div>
  )
}
