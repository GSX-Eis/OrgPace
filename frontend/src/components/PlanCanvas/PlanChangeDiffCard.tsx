import { useState } from "react"
import { useTranslation } from "react-i18next"
import type {
  PlanChangeCard,
  PlanCompareCard,
  PlanCompareWorkDiff,
  PlanDiffItem,
} from "@/client"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { formatDaysPerWeek } from "./planCanvasHelpers"

/** A critical-path project still lacks its goal_owner approval: confirming is hard-locked. */
const missingOwnerProjects = (card: PlanChangeCard | PlanCompareCard) =>
  card.type === "plan_change_card"
    ? (card.displaced_projects ?? []).filter(
        (d) =>
          (d.is_critical_path || (d.delay_workdays ?? 0) > 0) &&
          d.goal_owner_approval_missing !== false,
      )
    : []
export const isCriticalMissingOwner = (
  card: PlanChangeCard | PlanCompareCard,
) => missingOwnerProjects(card).length > 0
/** Cross-project impact could not be verified: fail closed, never confirmable. */
export const isImpactUnverified = (card: PlanChangeCard | PlanCompareCard) =>
  card.type === "plan_change_card" && Boolean(card.impact_unverified)
/** Single source of truth for hard-locking the confirm action of a card. */
export const isConfirmLocked = (card: PlanChangeCard | PlanCompareCard) =>
  isCriticalMissingOwner(card) || isImpactUnverified(card)

export function PlanChangeDiffCard({
  card,
  busy = false,
  needsElastic = false,
  onConfirm,
  onCancel,
  onSwap,
}: {
  card: PlanChangeCard | PlanCompareCard
  busy?: boolean
  needsElastic?: boolean
  onConfirm?: (
    optionKey?: "fastest" | "balanced" | "mentoring",
    allowElastic?: boolean,
  ) => void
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
  const [useElastic, setUseElastic] = useState(false)
  const isPending = card.status === "pending"
  const pending = isPending && Boolean(onConfirm)
  const ownerLocked = isCriticalMissingOwner(card)
  const confirmLocked = isConfirmLocked(card)

  const OPT_KEYS = {
    fastest: "collab.planCanvas.sideChatQuickFastest",
    balanced: "collab.planCanvas.sideChatQuickBalanced",
    mentoring: "collab.planCanvas.sideChatQuickMentoring",
  } as const

  const effortLabel = (pct?: number | null) => {
    if (!pct || pct <= 0) return t("collab.planCanvas.ownerUnassigned")
    if (pct === 10) return t("collab.planCanvas.halfDayPerWeek")
    return t("collab.planCanvas.daysPerWeek", {
      days: formatDaysPerWeek(pct),
    })
  }

  const assigneeLabel = (
    st?: "assigned" | "unassigned" | "redacted" | null,
    name?: string | null,
  ) =>
    st === "assigned" && name
      ? name
      : st === "redacted"
        ? t("collab.planCanvas.diffRedactedMember")
        : t("collab.planCanvas.workUnassigned")

  const formatWorkDiff = (wd: PlanCompareWorkDiff) => {
    const who = assigneeLabel(wd.assignee_state, wd.assignee_name)
    const m = wd.mentor_name
      ? ` (${t("collab.planCanvas.mentorLabel", { name: wd.mentor_name })})`
      : ""
    return `${wd.work_title} (${wd.window_start}→${wd.window_end}): ${who}${m}`
  }

  const formatDiff = (d: PlanDiffItem) => {
    if (d.kind === "project_title")
      return {
        label: t("collab.planCanvas.diffLabelTitle"),
        before: d.before,
        after: d.after,
      }
    if (d.kind === "project_dates")
      return {
        label: t("collab.planCanvas.diffLabelDates"),
        before: d.before_window ?? d.before,
        after: d.after_window ?? d.after,
      }
    if (d.kind === "stage") {
      const rename =
        d.change_type === "updated" &&
        d.before_title &&
        d.after_title &&
        d.before_title !== d.after_title
      const fmt = (
        win?: string | null,
        goal?: string | null,
        ttl?: string | null,
      ) => {
        const body = goal
          ? `${win ?? ""} · ${t("collab.planCanvas.diffStageGoal", { goal })}`
          : (win ?? "")
        return ttl ? (body ? `${ttl} · ${body}` : ttl) : body
      }
      return {
        label: d.label,
        before:
          d.change_type === "added"
            ? t("collab.planCanvas.diffNone")
            : fmt(
                d.before_window,
                d.before_stage_goal,
                rename ? d.before_title : null,
              ) || d.before,
        after:
          d.change_type === "removed"
            ? t("collab.planCanvas.diffRemoved")
            : fmt(
                d.after_window,
                d.after_stage_goal,
                rename ? d.after_title : null,
              ) || d.after,
      }
    }
    if (d.kind === "work") {
      const rename =
        d.change_type === "updated" &&
        Boolean(
          d.before_title && d.after_title && d.before_title !== d.after_title,
        )
      const side = (px: "before" | "after") => {
        const ttl = px === "before" ? d.before_title : d.after_title
        const win = px === "before" ? d.before_window : d.after_window
        const st =
          px === "before" ? d.before_assignee_state : d.after_assignee_state
        const nm =
          px === "before" ? d.before_assignee_name : d.after_assignee_name
        const mn = px === "before" ? d.before_mentor_name : d.after_mentor_name
        const al =
          px === "before"
            ? d.before_allocation_percent
            : d.after_allocation_percent
        const stTitle =
          px === "before"
            ? (d.before_stage_title ??
              (d.after_stage_title ? undefined : d.stage_title))
            : (d.after_stage_title ?? d.stage_title)
        const m = mn
          ? `, ${t("collab.planCanvas.mentorLabel", { name: mn })}`
          : ""
        const head = `${stTitle ? `${stTitle} / ` : ""}${rename && ttl ? `${ttl} · ` : ""}${win ?? ""}`
        if (st == null && al == null && !mn) {
          return (
            (rename && ttl ? head : px === "before" ? d.before : d.after) ||
            head
          )
        }
        return `${head} · ${assigneeLabel(st, nm)}${m}, ${effortLabel(al)}`
      }
      return {
        label: d.label,
        before:
          d.change_type === "added"
            ? t("collab.planCanvas.diffNone")
            : side("before"),
        after:
          d.change_type === "removed"
            ? t("collab.planCanvas.diffRemoved")
            : side("after"),
      }
    }
    if (d.kind === "summary") {
      const rename =
        d.change_type === "updated" &&
        Boolean(
          d.before_title && d.after_title && d.before_title !== d.after_title,
        )
      const side = (px: "before" | "after") => {
        const ttl = px === "before" ? d.before_title : d.after_title
        const win = px === "before" ? d.before_window : d.after_window
        const sideText = (px === "before" ? d.before : d.after) ?? ""
        return (
          [rename ? ttl : null, win, sideText || null]
            .filter(Boolean)
            .join(" · ") || sideText
        )
      }
      return {
        label: d.label,
        before:
          d.change_type === "added"
            ? t("collab.planCanvas.diffNone")
            : side("before"),
        after:
          d.change_type === "removed"
            ? t("collab.planCanvas.diffRemoved")
            : side("after"),
      }
    }
    return { label: d.label, before: d.before, after: d.after }
  }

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

  const isDiffCard = card.type === "plan_change_card" || !("options" in card)
  const elasticNode =
    pending && needsElastic ? (
      <label className="flex items-center gap-1.5 pt-1 text-[11px] font-medium text-amber-800">
        <input
          type="checkbox"
          checked={useElastic}
          disabled={busy}
          data-testid={`plan-diff-elastic-${card.card_id}`}
          onChange={(e) => setUseElastic(e.target.checked)}
        />
        <span>{t("collab.planCanvas.diffElasticCheckbox")}</span>
      </label>
    ) : null
  const lockNode =
    isPending && ownerLocked && card.type === "plan_change_card" ? (
      <p
        role="alert"
        data-testid={`plan-diff-owner-lock-${card.card_id}`}
        className="rounded border border-red-300 bg-red-50 p-1.5 text-[11px] font-medium text-red-800"
      >
        {t("collab.planCanvas.diffOwnerLock", {
          projects: missingOwnerProjects(card)
            .map((d) => d.project_name)
            .join("、"),
        })}
      </p>
    ) : null
  const unverifiedNode =
    isPending &&
    isImpactUnverified(card) &&
    card.type === "plan_change_card" ? (
      <p
        role="alert"
        data-testid={`plan-diff-unverified-lock-${card.card_id}`}
        className="rounded border border-red-300 bg-red-50 p-1.5 text-[11px] font-medium text-red-800"
      >
        {t("collab.planCanvas.diffUnverifiedLock")}
      </p>
    ) : null
  const footerNode = pending && (
    <div className="flex flex-wrap items-center gap-1.5 pt-1">
      <Button
        type="button"
        size="sm"
        className="h-7 px-2.5 text-xs"
        disabled={busy || confirmLocked}
        data-testid={`plan-${isDiffCard ? "diff" : "compare"}-confirm-${card.card_id}`}
        onClick={() =>
          onConfirm?.(isDiffCard ? undefined : selectedKey, useElastic)
        }
      >
        {t("collab.planCanvas.diffConfirm")}
      </Button>
      {isDiffCard && onSwap && (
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
          data-testid={`plan-${isDiffCard ? "diff" : "compare"}-cancel-${card.card_id}`}
          className="px-1 text-[11px] text-muted-foreground underline hover:text-foreground"
          onClick={onCancel}
        >
          {t("collab.planCanvas.diffCancel")}
        </button>
      )}
    </div>
  )

  if (isDiffCard) {
    return (
      <section
        data-testid={`plan-diff-card-${card.card_id}`}
        className="space-y-2 rounded-lg border border-indigo-200 bg-background p-2.5 text-xs"
      >
        <p className="font-semibold text-foreground">
          {t("collab.planCanvas.diffCardTitle")}
        </p>
        <div className="space-y-1.5">
          {card.diffs.map((d, idx) => {
            const f = formatDiff(d)
            return (
              <div key={idx} className="space-y-0.5">
                <span className="font-medium">{f.label}：</span>
                <span className="text-muted-foreground line-through">
                  {f.before}
                </span>
                {" → "}
                <span className="font-semibold text-emerald-700">
                  {f.after}
                </span>
              </div>
            )
          })}
        </div>
        {[
          [
            t("collab.planCanvas.diffStartDate"),
            card.before_start_date,
            card.after_start_date,
          ],
          [
            t("collab.planCanvas.diffEndDate"),
            card.before_end_date,
            card.after_end_date,
          ],
        ]
          .filter(([, b, a]) => b && a)
          .map(([lbl, b, a]) => (
            <p key={lbl} className="text-[11px]">
              {lbl}
              <span className="text-muted-foreground line-through">{b}</span>
              {" → "}
              <span className="font-semibold text-emerald-700">{a}</span>
            </p>
          ))}
        {((card.consent_people?.length ?? 0) > 0 ||
          (card.notice_only_people?.length ?? 0) > 0 ||
          (card.affected_people ?? []).length > 0) && (
          <p className="text-[11px] text-muted-foreground">
            {t("collab.planCanvas.diffAffected", {
              people:
                (card.consent_people?.length ?? 0) > 0 ||
                (card.notice_only_people?.length ?? 0) > 0
                  ? [
                      ...(card.consent_people ?? []).map((name) =>
                        t("collab.planCanvas.diffConsentSuffix", { name }),
                      ),
                      ...(card.notice_only_people ?? []),
                    ].join(t("collab.planCanvas.diffListSep"))
                  : card.affected_people?.join(
                      t("collab.planCanvas.diffListSep"),
                    ),
            })}
          </p>
        )}
        {statusNode}
        {lockNode}
        {unverifiedNode}
        {elasticNode}
        {footerNode}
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
          const lines =
            (opt.work_diffs?.length ?? 0) > 0
              ? opt.work_diffs!.map(formatWorkDiff)
              : (opt.differences ?? [])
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
              {lines.length > 0 && (
                <p className="text-[11px] text-foreground/80">
                  {lines.join(" · ")}
                </p>
              )}
            </button>
          )
        })}
      </div>
      {statusNode}
      {elasticNode}
      {footerNode}
    </section>
  )
}
