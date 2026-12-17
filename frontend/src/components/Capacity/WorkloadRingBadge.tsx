import { useTranslation } from "react-i18next"
import { cn } from "@/lib/utils"

export type WorkloadRingState =
  | "unconfirmed"
  | "regular"
  | "elastic"
  | "over_limit"

export type WorkloadRingBadgeProps = {
  percent: number | null | undefined
  holdPercent?: number
  loadState?: WorkloadRingState
  previewLabel?: string
  appliedLabel?: string
  size?: number
  className?: string
}

const R = 16
const CIRC = 2 * Math.PI * R
const RING = { cx: 20, cy: 20, r: R, fill: "none" } as const
const VISUALS = {
  regular: [
    "#0d9488",
    "text-teal-700 dark:text-teal-400",
    "capacity.ring.regular",
  ],
  elastic: [
    "#f59e0b",
    "text-amber-600 dark:text-amber-400",
    "capacity.ring.elastic",
  ],
  over_limit: [
    "#dc2626",
    "text-red-600 dark:text-red-400",
    "capacity.ring.overLimit",
  ],
  unconfirmed: [
    "#94a3b8",
    "text-slate-500 dark:text-slate-400",
    "capacity.ring.unconfirmed",
  ],
  hold: ["#0284c7", "text-sky-600 dark:text-sky-400", "capacity.ring.hold"],
} as const

export function resolveWorkloadRingState(
  percent: number | null | undefined,
  isUnconfirmed = false,
): WorkloadRingState {
  if (isUnconfirmed || percent == null || Number.isNaN(percent))
    return "unconfirmed"
  if (percent > 100) return "over_limit"
  return percent > 70 ? "elastic" : "regular"
}

export function WorkloadRingBadge({
  percent,
  holdPercent = 0,
  loadState,
  previewLabel,
  appliedLabel,
  size = 44,
  className,
}: WorkloadRingBadgeProps) {
  const { t } = useTranslation()
  const state = loadState ?? resolveWorkloadRingState(percent)
  const pct =
    percent != null && !Number.isNaN(percent) ? Math.round(percent) : null
  const hold = holdPercent > 0 ? Math.round(holdPercent) : 0
  const hasHold = hold > 0 && state !== "over_limit"
  const isPreviewWithPct =
    state === "unconfirmed" &&
    Boolean(previewLabel || appliedLabel) &&
    pct != null
  const ringState = isPreviewWithPct ? resolveWorkloadRingState(pct) : state
  const [stroke, tone, labelKey] = VISUALS[hasHold ? "hold" : ringState]
  const dashed = hasHold || (state === "unconfirmed" && !isPreviewWithPct)
  const ratio =
    ringState === "over_limit" ? 1 : Math.max(0, Math.min(100, pct ?? 0)) / 100
  const base = pct != null ? Math.max(0, pct - hold) : 0
  const label =
    previewLabel ??
    appliedLabel ??
    (hasHold
      ? `${base > 0 ? `${base}+` : ""}${hold}% ${t(labelKey)}`
      : t(labelKey))

  return (
    <div
      data-testid="workload-ring-badge"
      data-load-state={state}
      data-has-hold={hasHold ? "true" : "false"}
      className={cn("inline-flex flex-col items-center gap-0.5", className)}
    >
      <div
        className="relative inline-flex items-center justify-center"
        style={{ width: size, height: size }}
      >
        <svg
          width={size}
          height={size}
          viewBox="0 0 40 40"
          className="-rotate-90"
          aria-hidden="true"
        >
          <circle {...RING} stroke="#e2e8f0" strokeWidth="3.5" />
          <circle
            {...RING}
            stroke={stroke}
            strokeWidth={
              state === "unconfirmed" && !isPreviewWithPct && !hasHold
                ? "3"
                : "3.5"
            }
            strokeLinecap={dashed ? "butt" : "round"}
            strokeDasharray={dashed ? "4 2" : `${CIRC}`}
            strokeDashoffset={dashed ? undefined : CIRC * (1 - ratio)}
          />
        </svg>
        <span className="absolute text-[11px] font-semibold tabular-nums leading-none text-foreground">
          {pct == null ||
          (state === "unconfirmed" && !isPreviewWithPct && !hasHold)
            ? "—"
            : `${pct}%`}
        </span>
      </div>
      <span
        className={cn(
          "max-w-[84px] truncate text-[10px] font-medium leading-tight",
          tone,
        )}
      >
        {label}
      </span>
    </div>
  )
}
