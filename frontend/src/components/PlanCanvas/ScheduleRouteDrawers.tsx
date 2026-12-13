import { useMutation, useQuery } from "@tanstack/react-query"
import { AxiosError } from "axios"
import type { ReactNode } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import { CollabService, type DraftCardOut } from "@/client"
import { collabErrorMessage } from "@/components/Collab/collabShared"
import {
  patchSummaryLines,
  patchWorkTitles,
} from "@/components/Collab/plainLabels"
import { SideDrawer } from "@/components/Common/WorkbenchPrimitives"
import { ProfileError, ProfileLoading } from "@/components/Profile/QueryState"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { getLocale } from "@/i18n"

const UUID_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const ACTION_KEYS: Record<string, string> = {
  collab_dispatch_adopted: "audit.actions.collab_dispatch_adopted",
  collab_dispatch_auto_executed: "audit.actions.collab_dispatch_auto_executed",
  collab_dispatch_auto_toggled: "audit.actions.collab_dispatch_auto_toggled",
}

function DrawerShell({
  title,
  testId,
  onClose,
  children,
}: {
  title: string
  testId: string
  onClose: () => void
  children: ReactNode
}) {
  return (
    <SideDrawer
      open
      modal={false}
      showOverlay={false}
      onOpenChange={(o) => !o && onClose()}
      title={title}
    >
      <div data-testid={testId} className="space-y-3 text-xs">
        {children}
      </div>
    </SideDrawer>
  )
}

export function DraftGroupDrawer({
  orgId,
  draftCardId,
  onClose,
  onSubmitted,
}: {
  orgId: string
  draftCardId: string
  onClose: () => void
  onSubmitted: (goalId?: string, patchId?: string) => Promise<void> | void
}) {
  const { t } = useTranslation()
  const path = { org_id: orgId, card_id: draftCardId }
  const dq = useQuery({
    queryKey: ["collab", orgId, "draft-card", draftCardId] as const,
    queryFn: () =>
      CollabService.getCollabDraftCard({ path }).then((r) => r.data),
    retry: false,
  })
  const card = dq.data
  const submittable = card?.submittable !== false
  const pq = useQuery({
    queryKey: ["collab", orgId, "draft-preview", draftCardId] as const,
    queryFn: () =>
      CollabService.previewCollabDraftCard({ path }).then((r) => r.data),
    enabled: Boolean(card && submittable),
    retry: false,
  })
  const sub = useMutation({
    mutationFn: (c: DraftCardOut) =>
      CollabService.submitCollabDraftCard({
        path: { org_id: orgId, card_id: c.card_id },
      }),
    onSuccess: async ({ data }, c) => {
      toast.success(t("collab.planCanvas.draftSubmitted"))
      const p = "patches" in data ? data.patches[0] : data
      const gid =
        c.goal_id ??
        p?.goal_id ??
        ("patches" in data
          ? data.patches.find((x) => x.goal_id)?.goal_id
          : undefined)
      await onSubmitted(gid ?? undefined, p?.id)
    },
  })
  const pv = pq.data
  const bad = Boolean(
    pv && (!pv.committable || !pv.is_feasible || pv.hard_findings?.length),
  )
  const held =
    !submittable ||
    Boolean(pv && (pv.verdict === "withheld" || pv.feasibility?.withheld))
  const pvErr = !submittable || pq.isError || bad || held
  const notFound =
    dq.error instanceof AxiosError &&
    [403, 404].includes(dq.error.response?.status ?? 0)
  const ops = card?.ops ?? []
  const members = card?.is_group ? (card.members ?? []) : []
  const opLines = (list: typeof ops, fb?: string | null) =>
    (list.length
      ? patchSummaryLines(list, { workTitles: patchWorkTitles(list, {}) })
      : fb
        ? [fb]
        : []
    ).map((l, i) => (
      <div key={i} className="text-muted-foreground">
        · {l}
      </div>
    ))
  const alertEl = (msg: string | null | undefined) => (
    <p role="alert" className="text-destructive">
      {msg}
    </p>
  )
  const previewKey = bad
    ? "draftPreviewBlocked"
    : pv?.soft_risks?.length
      ? "draftPreviewSoftRisk"
      : "draftPreviewFeasible"
  return (
    <DrawerShell
      title={t("collab.planCanvas.draftGroupTitle")}
      testId="schedule-draft-drawer"
      onClose={onClose}
    >
      {dq.isPending ? (
        <ProfileLoading />
      ) : dq.isError || !card ? (
        alertEl(
          notFound
            ? t("collab.planCanvas.draftNotFound")
            : collabErrorMessage(dq.error, t),
        )
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="font-semibold text-sm">{card.title}</h2>
            {card.is_group && (
              <Badge variant="secondary">
                {t("collab.groupBadge", { count: members.length })}
              </Badge>
            )}
            {card.allow_elastic && (
              <Badge variant="secondary">{t("collab.elasticBadge")}</Badge>
            )}
          </div>
          {card.goal_title && (
            <p className="text-muted-foreground">{card.goal_title}</p>
          )}
          {card.is_group
            ? members.map((m, idx) => (
                <div
                  key={m.goal_id ?? `new-${idx}`}
                  className="space-y-1 rounded-md border border-surface-border bg-background/80 p-2"
                >
                  <div className="font-medium">{m.goal_title}</div>
                  {opLines(m.ops ?? [], m.note)}
                </div>
              ))
            : opLines(ops, card.summary_lines?.join("；") ?? card.note)}
          {pq.isPending ? (
            <p className="text-muted-foreground">...</p>
          ) : pq.isError ? (
            alertEl(collabErrorMessage(pq.error, t))
          ) : (
            pv && (
              <p
                role={pvErr && !held ? "alert" : "status"}
                className={bad ? "text-destructive" : "text-emerald-700"}
              >
                {t(`collab.planCanvas.${previewKey}`)}
              </p>
            )
          )}
          {sub.isError && alertEl(collabErrorMessage(sub.error, t))}
          <div className="flex gap-2">
            <Button
              size="sm"
              data-testid="schedule-draft-submit-btn"
              disabled={sub.isPending || pq.isPending || pvErr}
              onClick={() => sub.mutate(card)}
            >
              {t("collab.planCanvas.draftSubmitBtn")}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              disabled={sub.isPending}
              onClick={onClose}
            >
              {t("common.actions.cancel")}
            </Button>
          </div>
        </>
      )}
    </DrawerShell>
  )
}

export function DispatchRecordDrawer({
  orgId,
  highlightedAuditId,
  onClose,
}: {
  orgId: string
  highlightedAuditId: string
  onClose: () => void
}) {
  const { t } = useTranslation()
  const q = useQuery({
    queryKey: ["collab", orgId, "dispatch-audit", highlightedAuditId] as const,
    queryFn: () =>
      CollabService.listDispatchAudits({
        path: { org_id: orgId },
        query: UUID_RE.test(highlightedAuditId)
          ? { audit_id: highlightedAuditId, limit: 20 }
          : { limit: 20 },
      }).then((r) => r.data),
    retry: false,
  })
  const forbidden =
    q.error instanceof AxiosError && q.error.response?.status === 403
  const items = q.data?.items ?? []
  const hit = items.find((i) => i.id === highlightedAuditId)
  const fmt = (iso: string) =>
    Number.isNaN(Date.parse(iso))
      ? iso
      : new Intl.DateTimeFormat(getLocale(), {
          dateStyle: "short",
          timeStyle: "medium",
        }).format(new Date(iso))
  const statusMsg = (msg: string) => (
    <p role="status" className="text-muted-foreground">
      {msg}
    </p>
  )
  return (
    <DrawerShell
      title={t("collab.planCanvas.auditDrawerTitle")}
      testId="schedule-audit-drawer"
      onClose={onClose}
    >
      {forbidden ? (
        statusMsg(t("collab.planCanvas.auditForbidden"))
      ) : q.isPending ? (
        <ProfileLoading />
      ) : q.isError ? (
        <ProfileError retry={() => void q.refetch()} />
      ) : !hit ? (
        statusMsg(t("collab.planCanvas.auditNotFound"))
      ) : (
        <ul className="space-y-2">
          {items.map((item) => {
            const hl = item.id === highlightedAuditId
            const meta = [
              item.affected_projects?.map((p) => p.title).join("、"),
              item.affected_people?.map((p) => p.display_name).join("、"),
            ].filter(Boolean)
            return (
              <li
                key={item.id}
                data-audit-highlighted={hl ? "true" : undefined}
                className={`space-y-1 rounded-md border p-2.5 ${hl ? "border-primary bg-primary/5" : "border-surface-border"}`}
              >
                <div className="flex items-center justify-between gap-2 font-medium">
                  <span>
                    {ACTION_KEYS[item.action]
                      ? t(ACTION_KEYS[item.action])
                      : item.action}
                  </span>
                  <span className="text-[11px] text-muted-foreground">
                    {fmt(item.timestamp)}
                  </span>
                </div>
                {meta.map((line, i) => (
                  <p key={i} className="text-muted-foreground">
                    {line}
                  </p>
                ))}
              </li>
            )
          })}
        </ul>
      )}
    </DrawerShell>
  )
}
