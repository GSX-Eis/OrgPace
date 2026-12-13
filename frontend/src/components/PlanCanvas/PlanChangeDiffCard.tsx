import { useState } from "react"
import { useTranslation } from "react-i18next"
import type { PlanChangeCard, PlanCompareCard } from "@/client"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"

export function PlanChangeDiffCard({
  card,
  busy = false,
  onConfirm,
  onCancel,
  onSwap,
}: {
  card: PlanChangeCard | PlanCompareCard
  busy?: boolean
  onConfirm?: (optionKey?: "fastest" | "balanced" | "mentoring") => void
  onCancel?: () => void
  onSwap?: (workId?: string | null) => void
}) {
  const { t } = useTranslation()
  const [selectedKey, setSelectedKey] = useState<
    "fastest" | "balanced" | "mentoring"
  >(
    card.type === "plan_compare_card"
      ? (card.selected_key ?? card.options[0]?.key ?? "fastest")
      : "fastest",
  )
  const pending = card.status === "pending" && Boolean(onConfirm)

  const OPT_KEYS = {
    fastest: "collab.planCanvas.sideChatQuickFastest",
    balanced: "collab.planCanvas.sideChatQuickBalanced",
    mentoring: "collab.planCanvas.sideChatQuickMentoring",
  } as const
  const statusNode =
    card.status !== "pending" || card.result ? (
      <p role="status" className="text-[11px] text-emerald-700">
        {card.status === "confirmed"
          ? t("collab.planCanvas.diffConfirmed")
          : card.status === "cancelled"
            ? t("collab.planCanvas.diffCancelled")
            : card.result}
      </p>
    ) : null

  if (card.type === "plan_change_card" || !("options" in card)) {
    return (
      <section
        data-testid={`plan-diff-card-${card.card_id}`}
        className="space-y-2 rounded-lg border border-indigo-200 bg-background p-2.5 text-xs"
      >
        <p className="font-semibold text-foreground">
          {t("collab.planCanvas.diffCardTitle")}
        </p>
        <div className="space-y-1.5">
          {card.diffs.map((d, idx) => (
            <div key={idx} className="space-y-0.5">
              <span className="font-medium">{d.label}：</span>
              <span className="text-muted-foreground line-through">
                {d.before}
              </span>
              {" → "}
              <span className="font-semibold text-emerald-700">{d.after}</span>
            </div>
          ))}
        </div>
        {card.before_end_date && card.after_end_date && (
          <p className="text-[11px]">
            {t("collab.planCanvas.diffEndDate")}
            <span className="text-muted-foreground line-through">
              {card.before_end_date}
            </span>
            {" → "}
            <span className="font-semibold text-emerald-700">
              {card.after_end_date}
            </span>
          </p>
        )}
        {(card.affected_people ?? []).length > 0 && (
          <p className="text-[11px] text-muted-foreground">
            {t("collab.planCanvas.diffAffected", {
              people: card.affected_people?.join("、"),
            })}
          </p>
        )}
        {statusNode}
        {pending && (
          <div className="flex flex-wrap items-center gap-1.5 pt-1">
            <Button
              type="button"
              size="sm"
              className="h-7 px-2.5 text-xs"
              disabled={busy}
              data-testid={`plan-diff-confirm-${card.card_id}`}
              onClick={() => onConfirm?.()}
            >
              {t("collab.planCanvas.diffConfirm")}
            </Button>
            {onSwap && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-7 px-2 text-xs"
                disabled={busy}
                data-testid={`plan-diff-swap-${card.card_id}`}
                onClick={() => onSwap(card.target_work_id)}
              >
                {t("collab.planCanvas.diffSwap")}
              </Button>
            )}
            {onCancel && (
              <button
                type="button"
                disabled={busy}
                data-testid={`plan-diff-cancel-${card.card_id}`}
                className="px-1 text-[11px] text-muted-foreground underline hover:text-foreground"
                onClick={onCancel}
              >
                {t("collab.planCanvas.diffCancel")}
              </button>
            )}
          </div>
        )}
      </section>
    )
  }

  return (
    <section
      data-testid={`plan-compare-card-${card.card_id}`}
      className="space-y-2 rounded-lg border border-indigo-200 bg-background p-2.5 text-xs"
    >
      <p className="font-semibold text-foreground">
        {t("collab.planCanvas.compareCardTitle")}
      </p>
      <div className="space-y-1.5">
        {card.options.map((opt) => {
          const active = (card.selected_key ?? selectedKey) === opt.key
          return (
            <button
              key={opt.key}
              type="button"
              disabled={!pending || busy}
              data-testid={`plan-compare-option-${card.card_id}-${opt.key}`}
              onClick={() => setSelectedKey(opt.key)}
              className={cn(
                "w-full space-y-1 rounded-md border p-2 text-left transition-colors",
                active
                  ? "border-blue-500 bg-blue-50/70"
                  : "border-border bg-surface hover:border-blue-300",
              )}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold">
                  {t(OPT_KEYS[opt.key]) || opt.label}
                </span>
                {active && (
                  <span className="rounded bg-blue-600 px-1.5 py-0.5 text-[10px] text-white">
                    {t("collab.planCanvas.compareSelected")}
                  </span>
                )}
              </div>
              <p className="text-[11px] text-muted-foreground">
                {t("collab.planCanvas.compareOptSummary", {
                  days: opt.duration_days,
                  peak:
                    opt.peak_load_percent != null
                      ? `${opt.peak_load_percent}%`
                      : t("collab.planCanvas.compareUnknown"),
                  mentors: opt.mentor_pair_count ?? 0,
                  unassigned: opt.unassigned_count ?? 0,
                })}
              </p>
              {(opt.differences?.length ?? 0) > 0 && (
                <p className="text-[11px] text-foreground/80">
                  {opt.differences?.join(" · ")}
                </p>
              )}
            </button>
          )
        })}
      </div>
      {statusNode}
      {pending && (
        <div className="flex flex-wrap items-center gap-1.5 pt-1">
          <Button
            type="button"
            size="sm"
            className="h-7 px-2.5 text-xs"
            disabled={busy}
            data-testid={`plan-compare-confirm-${card.card_id}`}
            onClick={() => onConfirm?.(selectedKey)}
          >
            {t("collab.planCanvas.diffConfirm")}
          </Button>
          {onCancel && (
            <button
              type="button"
              disabled={busy}
              data-testid={`plan-compare-cancel-${card.card_id}`}
              className="px-1 text-[11px] text-muted-foreground underline hover:text-foreground"
              onClick={onCancel}
            >
              {t("collab.planCanvas.diffCancel")}
            </button>
          )}
        </div>
      )}
    </section>
  )
}
