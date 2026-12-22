import { useMutation, useQueryClient } from "@tanstack/react-query"
import { Undo2 } from "lucide-react"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import {
  CapacityService,
  type CarryOverPlanItem,
  type CarryOverPreview,
  type CarryOverRevertPreview,
} from "@/client"
import { SetupError } from "@/components/Setup/SetupError"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { Label } from "@/components/ui/label"
import { invalidateWorkloadMutation } from "./queries"
import {
  effectiveWeekCap,
  formatCapacityPercent,
  formatDateOptional,
  weekLabel,
} from "./shared"
import {
  CARRY_OVER_MAX_ROWS,
  carryOverPreviewSignature,
  deriveCarryOverPreviewState,
  INVALIDATED_CARRY_OVER_SIGNATURE,
  resolveCappedRingState,
} from "./workloadMatrixHelpers"

export const carryOverMutationKey = (orgId: string) =>
  ["capacity", orgId, "carry-over-mutation"] as const

export function TeamWorkloadCarryOverControls({
  orgId,
  selectedPlanItems,
  platformByEmployee,
  capByEmployee,
  regularCapPercent = 70,
  reversibleCount,
  latestBatch,
  isFetching,
  onClearSelection,
  onCommitted,
  onReverted,
  onBeforeOpen,
  onMessage,
}: {
  orgId: string
  selectedPlanItems: CarryOverPlanItem[]
  platformByEmployee?: Map<string, number>
  capByEmployee?: Map<string, number>
  regularCapPercent?: number
  reversibleCount: number
  latestBatch: CarryOverPreview["latest_batch"]
  isFetching: boolean
  onClearSelection: () => void
  onCommitted: (items: CarryOverPlanItem[]) => void
  onReverted: () => void
  onBeforeOpen: () => void
  onMessage: (message: string) => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [previewItems, setPreviewItems] = useState<CarryOverPlanItem[] | null>(
    null,
  )
  const [confirmChecked, setConfirmChecked] = useState(false)
  const [revertDialogOpen, setRevertDialogOpen] = useState(false)
  const [revertPreview, setRevertPreview] =
    useState<CarryOverRevertPreview | null>(null)
  const [previewSignature, setPreviewSignature] = useState<string | null>(null)

  const sep = t("capacity.common.listSeparator")

  const confirm = useMutation({
    mutationKey: carryOverMutationKey(orgId),
    mutationFn: (items: CarryOverPlanItem[]) =>
      CapacityService.commitCapacityCarryOver({
        path: { org_id: orgId },
        body: {
          items: items.map((item) => ({
            employee_id: item.employee_id,
            week_start: item.target_week_start,
            baseline_week_start: item.baseline_week_start,
            other_percent: item.other_percent,
          })),
        },
      }),
    onSuccess: (response, submittedItems) => {
      setPreviewItems(null)
      setPreviewSignature(null)
      setConfirmChecked(false)
      onCommitted(submittedItems)
      onMessage(
        t("capacity.team.carrySuccess", { count: response.data.items.length }),
      )
      void invalidateWorkloadMutation(client, orgId, { inbox: true })
    },
  })

  const previewRevert = useMutation({
    mutationFn: async () =>
      (
        await CapacityService.previewCapacityCarryOverRevert({
          path: { org_id: orgId },
        })
      ).data,
    onSuccess: (data) => {
      setRevertPreview(data)
    },
  })

  const revert = useMutation({
    mutationKey: carryOverMutationKey(orgId),
    mutationFn: (batchId: string) =>
      CapacityService.revertCapacityCarryOver({
        path: { org_id: orgId },
        body: { batch_id: batchId },
      }),
    onSuccess: (response) => {
      const weeks = Array.from(
        new Set(response.data.items.map((item) => weekLabel(item.week_start))),
      ).join(sep)
      setRevertDialogOpen(false)
      setRevertPreview(null)
      onReverted()
      onMessage(
        t("capacity.team.revertSuccess", {
          name: response.data.created_by_name,
          weeks,
          count: response.data.items.length,
        }),
      )
      void invalidateWorkloadMutation(client, orgId, { inbox: true })
    },
    onError: () => {
      void invalidateWorkloadMutation(client, orgId)
    },
  })

  const openDiffModal = (items: CarryOverPlanItem[]) => {
    if (!items.length || items.length > CARRY_OVER_MAX_ROWS || isFetching)
      return
    confirm.reset()
    setConfirmChecked(false)
    onBeforeOpen()
    setPreviewItems(items)
    setPreviewSignature(
      carryOverPreviewSignature(items, platformByEmployee, capByEmployee),
    )
  }

  const { isPreviewStale, effectiveConfirmed } = deriveCarryOverPreviewState({
    previewItems,
    previewSignature,
    selectedPlanItems,
    platformByEmployee,
    capByEmployee,
    isFetching,
    confirmChecked,
  })
  // latch: once stale, stay voided until the user previews again
  if (previewItems && isPreviewStale) {
    if (confirmChecked) setConfirmChecked(false)
    if (previewSignature !== INVALIDATED_CARRY_OVER_SIGNATURE)
      setPreviewSignature(INVALIDATED_CARRY_OVER_SIGNATURE)
  }
  const overLimitSelection = selectedPlanItems.length > CARRY_OVER_MAX_ROWS
  const totalOf = (item: CarryOverPlanItem) =>
    item.other_percent + (platformByEmployee?.get(item.employee_id) ?? 0)

  const tierLabel = (item: CarryOverPlanItem) => {
    const cap = effectiveWeekCap(capByEmployee?.get(item.employee_id))
    const state = resolveCappedRingState(
      totalOf(item),
      Math.min(cap, regularCapPercent),
      cap,
    )
    if (state === "over_limit") return t("capacity.ring.overLimit")
    if (state === "elastic") return t("capacity.ring.elastic")
    return t("capacity.ring.regular")
  }

  return (
    <>
      <Dialog
        open={!!previewItems}
        onOpenChange={(open) => {
          if (confirm.isPending) return
          if (!open) {
            setPreviewItems(null)
            setPreviewSignature(null)
            setConfirmChecked(false)
          } else {
            openDiffModal(selectedPlanItems)
          }
        }}
      >
        <DialogTrigger asChild>
          <Button
            size="sm"
            variant="outline"
            aria-label={t("capacity.team.carryOverBtn")}
            title={
              overLimitSelection
                ? t("capacity.team.carryOverLimit")
                : selectedPlanItems.length === 0
                  ? t("capacity.team.carryOverNeedSelection")
                  : undefined
            }
            disabled={
              selectedPlanItems.length === 0 ||
              overLimitSelection ||
              isFetching ||
              confirm.isPending ||
              revert.isPending
            }
          >
            {t("capacity.team.carryOverBtn")}
          </Button>
        </DialogTrigger>
        {previewItems && (
          <DialogContent
            className="flex max-h-[90dvh] max-w-2xl flex-col"
            showCloseButton={false}
          >
            <DialogHeader>
              <DialogTitle>{t("capacity.team.carryOverTitle")}</DialogTitle>
              <DialogDescription>
                {t("capacity.team.carryOverDesc", {
                  count: previewItems.length,
                })}
              </DialogDescription>
            </DialogHeader>
            <div className="rounded-md border border-teal-500/40 bg-teal-500/10 p-3 text-xs text-teal-900 dark:text-teal-200">
              {t("capacity.team.carryOverAtomicGuarantee", {
                count: previewItems.length,
              })}
            </div>
            <div className="min-h-0 overflow-auto rounded-md border">
              <table
                aria-label={t("capacity.team.carryOverAffectedAria")}
                className="w-full text-left text-xs"
              >
                <thead className="border-b bg-muted/60">
                  <tr>
                    <th className="px-3 py-2 font-medium">
                      {t("capacity.team.diffColEmployee")}
                    </th>
                    <th className="px-3 py-2 font-medium">
                      {t("capacity.team.diffColDept")}
                    </th>
                    <th className="px-3 py-2 font-medium">
                      {t("capacity.team.diffColBaseline")}
                    </th>
                    <th className="px-3 py-2 font-medium">
                      {t("capacity.team.diffColChange")}
                    </th>
                    <th className="px-3 py-2 font-medium">
                      {t("capacity.team.diffColPlatform")}
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {previewItems.map((item) => (
                    <tr key={item.employee_id}>
                      <td className="px-3 py-2 font-medium">
                        {item.employee_name}
                      </td>
                      <td className="px-3 py-2 text-muted-foreground">
                        {item.department_name ??
                          t("capacity.gantt.unassignedDept")}
                      </td>
                      <td className="px-3 py-2 tabular-nums">
                        {t("capacity.team.diffBaselineValue", {
                          week: weekLabel(item.baseline_week_start),
                          percent: formatCapacityPercent(item.other_percent),
                        })}
                      </td>
                      <td className="px-3 py-2 tabular-nums">
                        <span className="text-muted-foreground">
                          {item.before_state === "stale"
                            ? t("capacity.workload.statusStale")
                            : t("capacity.gantt.unconfirmed")}
                        </span>{" "}
                        →{" "}
                        <span className="font-semibold text-foreground">
                          {formatCapacityPercent(totalOf(item))}{" "}
                          {tierLabel(item)}
                        </span>
                        <span className="block text-[11px] text-muted-foreground">
                          {weekLabel(item.target_week_start)}（
                          {item.target_week_start}）
                        </span>
                      </td>
                      <td className="px-3 py-2 text-muted-foreground">
                        {t("capacity.team.diffPlatformZeroChange")}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="rounded-md border bg-muted/40 p-2.5 text-xs text-muted-foreground">
              {t("capacity.team.carryOverRevertDisclosure")}
            </div>
            <div className="flex items-start gap-2 rounded-md border p-2.5">
              <Checkbox
                id="carry-over-confirm-checkbox"
                checked={effectiveConfirmed}
                disabled={confirm.isPending || isFetching || isPreviewStale}
                onCheckedChange={(val) => setConfirmChecked(val === true)}
              />
              <Label
                htmlFor="carry-over-confirm-checkbox"
                className="cursor-pointer text-xs leading-relaxed font-normal"
              >
                {t("capacity.team.carryOverConfirmCheckLabel")}
              </Label>
            </div>
            {isPreviewStale && (
              <div
                role="alert"
                data-testid="carry-over-preview-stale"
                className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-500/50 bg-amber-500/10 p-2.5 text-xs text-amber-900 dark:text-amber-200"
              >
                <span>{t("capacity.team.carryOverPreviewStale")}</span>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={
                    isFetching ||
                    confirm.isPending ||
                    selectedPlanItems.length === 0 ||
                    overLimitSelection
                  }
                  onClick={() => openDiffModal(selectedPlanItems)}
                >
                  {t("capacity.team.carryOverRepreview")}
                </Button>
              </div>
            )}
            <SetupError error={confirm.error} />
            <DialogFooter>
              <DialogClose asChild>
                <Button variant="outline" disabled={confirm.isPending}>
                  {t("capacity.common.cancel")}
                </Button>
              </DialogClose>
              <Button
                disabled={
                  !effectiveConfirmed ||
                  confirm.isPending ||
                  isFetching ||
                  isPreviewStale ||
                  previewItems.length === 0 ||
                  previewItems.length > CARRY_OVER_MAX_ROWS
                }
                onClick={() => {
                  if (
                    !effectiveConfirmed ||
                    isPreviewStale ||
                    isFetching ||
                    !previewItems.length ||
                    previewItems.length > CARRY_OVER_MAX_ROWS
                  )
                    return
                  confirm.mutate(previewItems)
                }}
              >
                {confirm.isPending
                  ? t("capacity.team.confirming")
                  : t("capacity.team.confirmCarryOverCount", {
                      count: previewItems.length,
                    })}
              </Button>
            </DialogFooter>
          </DialogContent>
        )}
      </Dialog>

      <Dialog
        open={revertDialogOpen}
        onOpenChange={(open) => {
          if (revert.isPending) return
          setRevertDialogOpen(open)
          if (!open) {
            setRevertPreview(null)
            revert.reset()
            previewRevert.reset()
          }
        }}
      >
        <Button
          size="sm"
          variant={latestBatch ? "secondary" : "outline"}
          aria-label={t("capacity.team.revertAria")}
          title={
            latestBatch
              ? t("capacity.team.revertTitleAvailable", {
                  count: reversibleCount,
                })
              : t("capacity.team.revertTitleEmpty")
          }
          disabled={
            !reversibleCount ||
            revert.isPending ||
            confirm.isPending ||
            isFetching
          }
          onClick={() => {
            onBeforeOpen()
            revert.reset()
            setRevertPreview(null)
            setRevertDialogOpen(true)
            previewRevert.mutate()
          }}
        >
          <Undo2 aria-hidden="true" />
          <span>
            {revert.isPending
              ? t("capacity.team.reverting")
              : latestBatch
                ? t("capacity.team.revertBtnWithOperator", {
                    name: latestBatch.created_by_name,
                  })
                : t("capacity.team.revertBtn")}
          </span>
        </Button>
        <DialogContent
          className="flex max-h-[90dvh] flex-col"
          showCloseButton={false}
        >
          <DialogHeader>
            <DialogTitle>{t("capacity.team.revertDialogTitle")}</DialogTitle>
            <DialogDescription>
              {t("capacity.team.revertDialogDesc")}
            </DialogDescription>
          </DialogHeader>
          {previewRevert.isPending && (
            <p className="text-sm text-muted-foreground">
              {t("capacity.team.revertLoading")}
            </p>
          )}
          <SetupError error={previewRevert.error} />
          {!previewRevert.isPending &&
            !previewRevert.isError &&
            revertPreview &&
            !revertPreview.latest_batch && (
              <p className="text-sm text-muted-foreground">
                {t("capacity.team.revertEmpty")}
              </p>
            )}
          {!previewRevert.isPending && revertPreview?.latest_batch && (
            <div className="min-h-0 space-y-3 overflow-y-auto">
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 rounded-md border bg-muted/30 p-3 text-sm">
                <dt className="text-muted-foreground">
                  {t("capacity.team.revertOperator")}
                </dt>
                <dd className="font-medium">
                  {t("capacity.team.revertOperatorValue", {
                    name: revertPreview.latest_batch.created_by_name,
                    date: formatDateOptional(
                      revertPreview.latest_batch.created_at,
                    ),
                  })}
                </dd>
                <dt className="text-muted-foreground">
                  {t("capacity.team.revertDepts")}
                </dt>
                <dd>
                  {revertPreview.latest_batch.department_names.length
                    ? revertPreview.latest_batch.department_names.join(sep)
                    : t("capacity.gantt.unassignedDept")}
                </dd>
                <dt className="text-muted-foreground">
                  {t("capacity.team.revertEmployees")}
                </dt>
                <dd>
                  {t("capacity.team.revertEmployeesValue", {
                    names: revertPreview.latest_batch.employee_names.join(sep),
                    count: revertPreview.latest_batch.employee_names.length,
                  })}
                </dd>
                <dt className="text-muted-foreground">
                  {t("capacity.team.revertWeeks")}
                </dt>
                <dd>
                  {revertPreview.latest_batch.week_starts
                    .map((w) =>
                      t("capacity.team.revertWeekItem", {
                        week: weekLabel(w),
                        date: w,
                      }),
                    )
                    .join(sep)}
                </dd>
              </dl>
              <ul
                aria-label={t("capacity.team.revertItemsAria")}
                className="divide-y rounded-md border px-3"
              >
                {revertPreview.latest_batch.items.map((item) => (
                  <li
                    key={`${item.employee_id}-${item.week_start}`}
                    className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm"
                  >
                    <div className="min-w-0">
                      <p className="font-medium break-words">
                        {item.employee_name}
                        {item.department_name
                          ? ` · ${item.department_name}`
                          : ""}
                      </p>
                      <p className="text-xs text-muted-foreground">
                        {t("capacity.team.revertWeekItem", {
                          week: weekLabel(item.week_start),
                          date: item.week_start,
                        })}
                      </p>
                    </div>
                    <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
                      {formatCapacityPercent(item.other_percent)} →{" "}
                      {item.before_percent == null
                        ? t("capacity.gantt.unconfirmed")
                        : formatCapacityPercent(item.before_percent)}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <SetupError error={revert.error} />
          <DialogFooter>
            <DialogClose asChild>
              <Button variant="outline" disabled={revert.isPending}>
                {t("capacity.common.cancel")}
              </Button>
            </DialogClose>
            {revert.isError && (
              <Button
                variant="outline"
                disabled={previewRevert.isPending || revert.isPending}
                onClick={() => {
                  revert.reset()
                  previewRevert.mutate()
                }}
              >
                {t("capacity.team.refreshAndRetry")}
              </Button>
            )}
            <Button
              variant="destructive"
              disabled={
                previewRevert.isPending ||
                revert.isPending ||
                !revertPreview?.latest_batch
              }
              onClick={() => {
                const batchId = revertPreview?.latest_batch?.id
                if (batchId) revert.mutate(batchId)
              }}
            >
              {revert.isPending
                ? t("capacity.team.reverting")
                : t("capacity.team.confirmRevert")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {selectedPlanItems.length > 0 && (
        <div
          data-testid="carry-over-floating-dock"
          className="fixed bottom-4 left-1/2 z-40 flex w-[min(92vw,760px)] -translate-x-1/2 flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-700 bg-slate-900 px-4 py-3 text-slate-50 shadow-xl"
        >
          <div className="min-w-0 space-y-0.5">
            <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
              <Badge className="bg-teal-600 text-white hover:bg-teal-600">
                {t("capacity.team.dockSelectedCount", {
                  count: selectedPlanItems.length,
                })}
              </Badge>
              <span className="truncate">
                {selectedPlanItems
                  .slice(0, 4)
                  .map((i) => i.employee_name)
                  .join(sep)}
                {selectedPlanItems.length > 4
                  ? t("capacity.team.carryOverMore", {
                      count: selectedPlanItems.length,
                    })
                  : ""}
              </span>
            </div>
            <p className="text-xs text-slate-300">
              {t("capacity.team.carryOverAtomicGuarantee", {
                count: selectedPlanItems.length,
              })}
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="text-slate-200 hover:bg-slate-800 hover:text-white"
              onClick={onClearSelection}
            >
              {t("capacity.team.dockClearBtn")}
            </Button>
            <Button
              type="button"
              size="sm"
              className="bg-teal-600 text-white hover:bg-teal-500"
              disabled={confirm.isPending || isFetching || overLimitSelection}
              title={
                overLimitSelection
                  ? t("capacity.team.carryOverLimit")
                  : undefined
              }
              onClick={() => openDiffModal(selectedPlanItems)}
            >
              {t("capacity.team.dockPreviewBtn")}
            </Button>
          </div>
        </div>
      )}
    </>
  )
}
