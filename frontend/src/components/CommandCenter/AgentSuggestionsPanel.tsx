import { useMutation, useQueryClient } from "@tanstack/react-query"
import { ClipboardList, RotateCcw, Zap } from "lucide-react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  CollabService,
  type DispatchSuggestionOut,
  type ProjectLoadSummaryOut,
} from "@/client"
import {
  collabErrorMessage,
  collabKeys,
} from "@/components/Collab/CollabWorkbench"
import { formatDispatchRole } from "@/components/CommandCenter/DispatchAuditDrawer"
import { SectionCard } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"

export function partitionSuggestions(
  suggestions: readonly DispatchSuggestionOut[],
  visibleProjectIds: ReadonlySet<string>,
) {
  return {
    visible: suggestions.filter((s) => visibleProjectIds.has(s.project_id)),
    pendingCount: suggestions.filter((s) => s.status === "pending").length,
  }
}

export function AgentSuggestionsPanel({
  orgId,
  visibleProjects,
  loadByProjectId,
  suggestions,
  auditCount,
  isPending,
  isError,
  onRetry,
  onOpenAudit,
}: {
  orgId: string
  visibleProjects: readonly {
    id: string
    title: string
    auto_execute_enabled?: boolean
  }[]
  loadByProjectId: ReadonlyMap<string, ProjectLoadSummaryOut>
  suggestions: readonly DispatchSuggestionOut[]
  auditCount: number
  isPending: boolean
  isError: boolean
  onRetry: () => void
  onOpenAudit: () => void
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const inv = async () => {
    const keys = [collabKeys.all(orgId), ["inbox", orgId]] as const
    await Promise.all(keys.map((queryKey) => qc.cancelQueries({ queryKey })))
    await Promise.all(
      keys.map((queryKey) => qc.invalidateQueries({ queryKey })),
    )
  }
  const onError = (err: unknown) =>
    toast.error(collabErrorMessage(err, t) ?? t("common.errors.fallback"))

  const toggleMut = useMutation({
    mutationFn: ({
      projectId,
      enabled,
    }: {
      projectId: string
      enabled: boolean
    }) =>
      CollabService.toggleProjectAutoExecute({
        path: { org_id: orgId, project_id: projectId },
        body: { enabled },
      }).then((r) => r.data),
    onSuccess: async (res) => {
      await inv()
      if ((res.auto_executed_count ?? 0) > 0) {
        toast.success(
          t("collab.dispatch.autoToggleAppliedToast", {
            count: res.auto_executed_count,
          }),
          {
            action: {
              label: t("collab.dispatch.viewAudit"),
              onClick: onOpenAudit,
            },
          },
        )
      } else {
        toast.success(
          t(
            res.auto_execute_enabled
              ? "collab.dispatch.autoEnabledToast"
              : "collab.dispatch.autoDisabledToast",
          ),
        )
      }
    },
    onError,
  })

  const actMut = useMutation({
    mutationFn: ({
      kind,
      id,
    }: {
      kind: "adopt" | "ignore" | "restore"
      id: string
    }) => {
      const path = { org_id: orgId, suggestion_id: id }
      return (
        kind === "adopt"
          ? CollabService.adoptDispatchSuggestion({ path })
          : kind === "ignore"
            ? CollabService.ignoreDispatchSuggestion({ path })
            : CollabService.restoreDispatchSuggestion({ path })
      ).then((r) => r.data)
    },
    onSuccess: async (_res, { kind }) => {
      await inv()
      if (kind === "adopt") {
        toast.success(t("collab.dispatch.adoptedToast"), {
          action: {
            label: t("collab.dispatch.viewAudit"),
            onClick: onOpenAudit,
          },
        })
      } else {
        toast.success(
          t(
            kind === "ignore"
              ? "collab.dispatch.ignoredToast"
              : "collab.dispatch.restoredToast",
          ),
        )
      }
    },
    onError,
  })

  const busy = toggleMut.isPending || actMut.isPending
  const { visible } = partitionSuggestions(
    suggestions,
    new Set(visibleProjects.map((p) => p.id)),
  )

  return (
    <SectionCard
      className="space-y-3 p-3"
      data-testid="agent-suggestions-panel"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="flex items-center gap-1.5 text-sm font-semibold">
          <Zap aria-hidden="true" className="size-4 text-primary" />
          {t("collab.dispatch.panelTitle")}
        </h2>
        <Button
          type="button"
          size="sm"
          variant="outline"
          data-testid="dispatch-audit-open-btn"
          className="h-7 gap-1 px-2 text-xs"
          onClick={onOpenAudit}
        >
          <ClipboardList aria-hidden="true" className="size-3.5" />
          {t("collab.dispatch.auditBtn", { count: auditCount })}
        </Button>
      </div>
      <p className="rounded-md border border-surface-border bg-muted/40 px-2.5 py-2 text-xs text-muted-foreground">
        {t("collab.dispatch.whitelistNotice")}
      </p>
      {visibleProjects.length > 0 && (
        <div className="space-y-1.5">
          {visibleProjects.map((p) => {
            const enabled =
              loadByProjectId.get(p.id)?.auto_execute_enabled ??
              p.auto_execute_enabled ??
              false
            return (
              <div
                key={p.id}
                className="flex items-center justify-between gap-2 rounded-md border border-surface-border bg-muted/20 px-2.5 py-1.5 text-xs"
              >
                <span className="truncate font-medium">
                  {p.title} · {t("collab.dispatch.autoExecuteLabel")}
                </span>
                <button
                  type="button"
                  role="switch"
                  aria-checked={enabled}
                  aria-label={t("collab.dispatch.autoExecuteAria", {
                    title: p.title,
                  })}
                  data-testid={`auto-execute-toggle-${p.id}`}
                  disabled={busy}
                  onClick={() =>
                    toggleMut.mutate({ projectId: p.id, enabled: !enabled })
                  }
                  className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors disabled:opacity-50 ${enabled ? "bg-primary" : "bg-muted-foreground/30"}`}
                >
                  <span
                    className={`inline-block size-4 rounded-full bg-white shadow-xs transition-transform ${enabled ? "translate-x-4" : "translate-x-0.5"}`}
                  />
                </button>
              </div>
            )
          })}
        </div>
      )}
      {isPending ? (
        <ProfileLoading />
      ) : isError ? (
        <ProfileError retry={onRetry} />
      ) : !visible.length ? (
        <p className="py-4 text-center text-xs text-muted-foreground">
          {t("collab.dispatch.emptySuggestions")}
        </p>
      ) : (
        <ul className="space-y-3">
          {visible.map((s) => (
            <li
              key={s.id}
              data-testid={`dispatch-suggestion-${s.id}`}
              data-suggestion-kind={s.suggestion_kind}
              data-suggestion-project={s.project_id}
              data-suggestion-status={s.status}
              className={`overflow-hidden rounded-lg border border-surface-border bg-background ${s.status !== "pending" ? "opacity-80" : ""}`}
            >
              <div
                className={`h-1 w-full ${s.is_critical ? "bg-red-500" : "bg-amber-500"}`}
              />
              <div className="space-y-2 p-3 text-xs">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Badge
                    variant={s.is_critical ? "destructive" : "secondary"}
                    className="text-[10px]"
                  >
                    {t(`collab.dispatch.kinds.${s.suggestion_kind}`)}
                  </Badge>
                  {!s.auto_executable && (
                    <Badge variant="outline" className="text-[10px]">
                      {t("collab.dispatch.manualOnlyBadge")}
                    </Badge>
                  )}
                  {s.project_title && (
                    <span className="ml-auto truncate text-[11px] text-muted-foreground">
                      {s.project_title}
                    </span>
                  )}
                </div>
                <p className="text-sm font-semibold">{s.action_summary}</p>
                {s.reason && (
                  <p className="text-muted-foreground">
                    <span className="font-medium text-foreground">
                      {t("collab.dispatch.reasonLabel")}：
                    </span>
                    {s.reason}
                  </p>
                )}
                {s.expected_benefit && (
                  <p className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1.5 text-emerald-700 dark:text-emerald-300">
                    {t("collab.dispatch.benefitLabel", {
                      benefit: s.expected_benefit,
                    })}
                  </p>
                )}
                {(s.affected_people?.length ?? 0) > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-muted-foreground">
                      {t("collab.dispatch.affectedLabel")}：
                    </span>
                    {s.affected_people!.map((p) => {
                      const r = formatDispatchRole(p.role, t)
                      return (
                        <span
                          key={`${p.employee_id}-${p.role ?? ""}`}
                          className="inline-flex items-center gap-1 rounded-full border border-surface-border bg-muted/40 px-2 py-0.5 text-[11px]"
                        >
                          <span
                            aria-hidden="true"
                            data-initial={p.display_name.slice(0, 1)}
                            className="inline-flex size-4 items-center justify-center rounded-full bg-primary/15 text-[10px] font-semibold text-primary before:content-[attr(data-initial)]"
                          />
                          <span>
                            {r ? `${p.display_name} (${r})` : p.display_name}
                          </span>
                        </span>
                      )
                    })}
                  </div>
                )}
                {s.status === "pending" ? (
                  <div className="flex gap-2 pt-1">
                    <Button
                      type="button"
                      size="sm"
                      data-testid={`adopt-suggestion-${s.id}`}
                      disabled={busy}
                      className="h-7 flex-1 text-xs"
                      onClick={() => actMut.mutate({ kind: "adopt", id: s.id })}
                    >
                      {t("collab.dispatch.adoptBtn")}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      data-testid={`ignore-suggestion-${s.id}`}
                      disabled={busy}
                      className="h-7 flex-1 text-xs"
                      onClick={() =>
                        actMut.mutate({ kind: "ignore", id: s.id })
                      }
                    >
                      {t("collab.dispatch.ignoreBtn")}
                    </Button>
                  </div>
                ) : (
                  <div className="flex items-center justify-between gap-2 border-t border-surface-border pt-2 text-[11px]">
                    <span
                      className={
                        s.status === "auto_executed"
                          ? "font-medium text-primary"
                          : s.status === "adopted"
                            ? "font-medium text-emerald-700 dark:text-emerald-300"
                            : "text-muted-foreground"
                      }
                    >
                      {t(
                        s.status === "auto_executed"
                          ? "collab.dispatch.statusAuto"
                          : s.status === "adopted"
                            ? "collab.dispatch.statusAdopted"
                            : "collab.dispatch.statusIgnored",
                      )}
                    </span>
                    {s.status === "ignored" ? (
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        data-testid={`restore-suggestion-${s.id}`}
                        disabled={busy}
                        className="h-6 px-2 text-[11px]"
                        onClick={() =>
                          actMut.mutate({ kind: "restore", id: s.id })
                        }
                      >
                        <RotateCcw aria-hidden="true" className="size-3" />
                        {t("collab.dispatch.restoreBtn")}
                      </Button>
                    ) : (
                      <button
                        type="button"
                        className="text-primary underline"
                        onClick={onOpenAudit}
                      >
                        {t("collab.dispatch.viewAudit")}
                      </button>
                    )}
                  </div>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </SectionCard>
  )
}
