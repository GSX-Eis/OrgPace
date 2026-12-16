import { useTranslation } from "react-i18next"
import { cn } from "@/lib/utils"

/** Before/after load bar with the 70% regular-quota marker and the >100% no-go zone. */
export function LoadImpactBar({
  before,
  after,
}: {
  before?: number | null
  after?: number | null
}) {
  const { t } = useTranslation()
  if (after == null) return null
  const zone = after > 100 ? "over" : after > 70 ? "elastic" : "regular"
  return (
    <div data-testid="load-impact-bar" data-zone={zone} className="space-y-1.5">
      <div className="flex flex-wrap items-baseline justify-between gap-1 text-xs">
        <span className="font-medium tabular-nums">
          {before == null
            ? `${after}%`
            : t("reviews.gate.load.change", { before, after })}{" "}
          <span
            className={cn(zone === "over" && "font-semibold text-destructive")}
          >
            {t(`reviews.gate.load.${zone}`)}
          </span>
        </span>
        <span className="text-muted-foreground">
          {t("reviews.gate.load.marker")}
        </span>
      </div>
      <div className="relative h-2 overflow-hidden rounded-full bg-muted">
        <div
          className={cn(
            "h-full rounded-full",
            zone === "over" ? "bg-destructive" : "bg-primary",
          )}
          style={{ width: `${Math.min(Math.max(after, 0), 100)}%` }}
        />
        <div
          aria-hidden="true"
          className="absolute inset-y-0 left-[70%] w-px bg-foreground/60"
        />
      </div>
    </div>
  )
}
