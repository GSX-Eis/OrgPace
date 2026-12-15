import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { AxiosError } from "axios"
import { Sparkles } from "lucide-react"
import { useRef, useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  type AttachmentPublic,
  BotService,
  CollabService,
  type GoalDetail,
  type PlanAiApplyOut,
  type PlanChangeCard,
  type ScheduleConflictAlertOut,
  type SessionMessage,
  type TurnInput,
  type TurnResponse,
  type UserMessage,
} from "@/client"
import { BotMessage } from "@/components/Bot/BotMessage"
import { ChatComposer } from "@/components/Chat/ChatComposer"
import { ChatMessages } from "@/components/Chat/ChatMessages"
import { useStreamingTurn } from "@/components/Chat/useStreamingTurn"
import {
  collabErrorMessage,
  collabKeys,
} from "@/components/Collab/collabShared"
import { Button } from "@/components/ui/button"
import { PlanChangeDiffCard } from "./PlanChangeDiffCard"

type ChatEntry = Pick<SessionMessage, "role" | "payload"> &
  Partial<Pick<SessionMessage, "created_at">>

const QUICK_COMPARE = [
  { key: "fastest", i18n: "collab.planCanvas.sideChatQuickFastest" },
  { key: "balanced", i18n: "collab.planCanvas.sideChatQuickBalanced" },
  { key: "mentoring", i18n: "collab.planCanvas.sideChatQuickMentoring" },
] as const

const msgKey = (orgId: string, scopeId: string, sid: string) =>
  ["plan-side-chat-messages", orgId, scopeId, sid] as const

export function PlanSideChat({
  orgId,
  goalId,
  detail,
  alertCount = 0,
  conflictAlerts = [],
  onApplied,
  onScheduleMutated,
  onChangeCardPreview,
  onChangeCardSettled,
}: {
  orgId: string
  goalId?: string
  detail?: GoalDetail
  alertCount?: number
  conflictAlerts?: readonly ScheduleConflictAlertOut[]
  onApplied?: (updated: GoalDetail, highlightedIds: string[]) => void
  onScheduleMutated?: () => void
  onChangeCardPreview?: (card: PlanChangeCard) => void
  onChangeCardSettled?: (cardId: string) => void
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [collapsed, setCollapsed] = useState(false)
  const [text, setText] = useState("")
  const [ignoredWids, setIgnoredWids] = useState<string[]>([])
  const [ignoredConflicts, setIgnoredConflicts] = useState<string[]>([])
  const [elasticCardIds, setElasticCardIds] = useState<Set<string>>(
    () => new Set(),
  )
  const lastTurnRef = useRef<TurnResponse | null>(null)
  const stuckAddCardsRef = useRef<Set<string>>(new Set())
  const excludedByWorkRef = useRef<Map<string, string[]>>(new Map())
  const cardTargetRef = useRef<
    Map<string, { goalId: string; sessionId: string }>
  >(new Map())
  const isOverview = !goalId || !detail
  const isWatch = !isOverview && detail.status === "active"
  const scopeId = goalId ?? "schedule-overview"
  const storageKey = `plan-side:${orgId}:${scopeId}`

  const sessionQ = useQuery({
    queryKey: ["plan-side-chat-session", orgId, scopeId] as const,
    queryFn: async () => {
      const s = (
        await BotService.createSession({
          query: goalId
            ? { org_id: orgId, goal_id: goalId }
            : { org_id: orgId },
        })
      ).data
      const msgs = (
        await BotService.listMessages({
          path: { session_id: s.session_id },
          query: { org_id: orgId },
        })
      ).data
      qc.setQueryData(msgKey(orgId, scopeId, s.session_id), msgs)
      return s.session_id
    },
  })
  const sessionId = sessionQ.data ?? ""
  const messagesQ = useQuery<ChatEntry[]>({
    queryKey: msgKey(orgId, scopeId, sessionId),
    enabled: false,
  })
  const messages = messagesQ.data ?? []

  const stream = useStreamingTurn<TurnInput, TurnResponse>({
    storageKey,
    sessionId: sessionId || undefined,
    url: (id) => `/api/v1/bot/sessions/${id}/turns?org_id=${orgId}`,
    onComplete: (id, user, response, created_at) => {
      lastTurnRef.current = response
      qc.setQueryData<ChatEntry[]>(msgKey(orgId, scopeId, id), (prev = []) => [
        ...prev,
        user,
        { role: "assistant", payload: response, created_at },
      ])
    },
  })

  const sendPrompt = async (
    rawText: string,
    attachments: AttachmentPublic[] = [],
  ): Promise<TurnResponse | null> => {
    if (!sessionId || stream.isPending) return null
    const clean = rawText.trim()
    if (!clean && !attachments.length) return null
    lastTurnRef.current = null
    try {
      await stream.run(
        {
          text: clean,
          attachment_ids: attachments.map((a) => a.id),
        },
        { text: clean, attachments } satisfies UserMessage,
      )
      return lastTurnRef.current
    } catch (e) {
      toast.error(collabErrorMessage(e, t) ?? t("common.errors.fallback"))
      return null
    }
  }

  const updateCardStatus = (
    cardId: string,
    status: "confirmed" | "cancelled",
    selectedKey?: "fastest" | "balanced" | "mentoring",
    resultText?: string,
  ) => {
    qc.setQueryData<ChatEntry[]>(
      msgKey(orgId, scopeId, sessionId),
      (prev = []) =>
        prev.map((entry) =>
          "messages" in entry.payload
            ? {
                ...entry,
                payload: {
                  ...entry.payload,
                  messages: entry.payload.messages.map((item) =>
                    (item.type === "plan_change_card" ||
                      item.type === "plan_compare_card") &&
                    item.card_id === cardId
                      ? {
                          ...item,
                          status,
                          result: resultText ?? item.result,
                          ...(item.type === "plan_compare_card" && selectedKey
                            ? { selected_key: selectedKey }
                            : {}),
                        }
                      : item,
                  ),
                },
              }
            : entry,
        ),
    )
  }

  const applyMut = useMutation({
    mutationFn: async (vars: {
      cardId: string
      action: "confirm" | "cancel"
      optionKey?: "fastest" | "balanced" | "mentoring"
      allowElastic?: boolean
    }): Promise<PlanAiApplyOut> => {
      const tgt = cardTargetRef.current.get(vars.cardId)
      const gid = tgt?.goalId ?? goalId
      const sid = tgt?.sessionId ?? sessionId
      if (!gid || !sid) throw new Error("Missing target goal or session")
      return (
        await CollabService.applyPlanAiChanges({
          path: { org_id: orgId, goal_id: gid },
          body: {
            session_id: sid,
            card_id: vars.cardId,
            action: vars.action,
            option_key: vars.optionKey ?? null,
            ...(tgt || !detail ? {} : { expected_revision: detail.revision }),
            allow_elastic: vars.allowElastic ?? false,
          },
        })
      ).data
    },
    onSuccess: async (res, vars) => {
      updateCardStatus(
        vars.cardId,
        vars.action === "confirm" ? "confirmed" : "cancelled",
        vars.optionKey,
      )
      onChangeCardSettled?.(vars.cardId)
      const tgt = cardTargetRef.current.get(vars.cardId)
      const gid = tgt?.goalId ?? goalId
      if (vars.action === "confirm" && res.goal) {
        onApplied?.(res.goal, res.highlighted_work_ids ?? [])
        onScheduleMutated?.()
        await Promise.all([
          ...(gid
            ? [qc.invalidateQueries({ queryKey: collabKeys.goal(orgId, gid) })]
            : []),
          qc.invalidateQueries({ queryKey: collabKeys.goals(orgId) }),
        ])
      }
    },
    onError: (err, vars) => {
      if (err instanceof AxiosError && err.response?.status === 409) {
        if (
          (
            err.response.data as { detail?: { codes?: string[] } } | undefined
          )?.detail?.codes?.includes("over_regular_cap")
        ) {
          setElasticCardIds((prev) => new Set([...prev, vars.cardId]))
          return void toast.error(t("collab.planCanvas.diffElasticPrompt"))
        }
        toast.error(t("collab.planCanvas.sideChatApplyConflict"))
        if (goalId) {
          void qc.invalidateQueries({
            queryKey: collabKeys.goal(orgId, goalId),
          })
        }
        return
      }
      toast.error(collabErrorMessage(err, t) ?? t("common.errors.fallback"))
    },
  })

  const pushBotMsg = (msg: TurnResponse["messages"][number]) =>
    sessionId &&
    qc.setQueryData<ChatEntry[]>(
      msgKey(orgId, scopeId, sessionId),
      (p = []) => [
        ...p,
        { role: "assistant", payload: { messages: [msg], steps: [] } },
      ],
    )

  const conflictMut = useMutation({
    mutationFn: async (a: ScheduleConflictAlertOut) => {
      if (!a.target_goal_id || !a.target_work_id)
        throw new Error("Missing target work")
      const s = (
        await BotService.createSession({
          query: { org_id: orgId, goal_id: a.target_goal_id },
        })
      ).data
      const card = (
        await CollabService.previewStuckAction({
          path: { org_id: orgId, goal_id: a.target_goal_id },
          body: {
            session_id: s.session_id,
            work_id: a.target_work_id,
            action: "shift_week",
          },
        })
      ).data
      return { card, goalId: a.target_goal_id, sessionId: s.session_id }
    },
    onSuccess: ({ card, goalId: tg, sessionId: ts }) => {
      if (card.card_id)
        cardTargetRef.current.set(card.card_id, { goalId: tg, sessionId: ts })
      pushBotMsg({ ...card, type: "plan_change_card" })
      onChangeCardPreview?.(card)
    },
    onError: (err) =>
      toast.error(collabErrorMessage(err, t) ?? t("common.errors.fallback")),
  })

  const stuckMut = useMutation({
    mutationFn: async (v: {
      workId: string
      action: "delay_next_stage" | "add_person"
      excludeCandidateIds?: string[]
    }) => {
      if (!goalId) throw new Error("Missing goalId")
      return (
        await CollabService.previewStuckAction({
          path: { org_id: orgId, goal_id: goalId },
          body: {
            session_id: sessionId,
            work_id: v.workId,
            action: v.action,
            ...(v.excludeCandidateIds?.length
              ? { exclude_candidate_ids: v.excludeCandidateIds }
              : {}),
          },
        })
      ).data
    },
    onSuccess: (card, v) => {
      if (v.action === "add_person" && card.card_id) {
        stuckAddCardsRef.current.add(card.card_id)
        excludedByWorkRef.current.set(v.workId, [
          ...new Set([
            ...(excludedByWorkRef.current.get(v.workId) ?? []),
            ...(card.candidate_ids ?? []),
          ]),
        ])
      }
      pushBotMsg({ ...card, type: "plan_change_card" })
      onChangeCardPreview?.(card)
    },
    onError: (err) =>
      toast.error(collabErrorMessage(err, t) ?? t("common.errors.fallback")),
  })

  const swapCard = (
    oldCid: string,
    wid: string | null | undefined,
    m: {
      stuck_action?: "add_person" | "delay_next_stage" | "shift_week" | null
      change_kind?:
        | "add_person"
        | "replace_person"
        | "remove_person"
        | "delay_next_stage"
        | null
      replace_employee_ids?: string[]
      candidate_ids?: string[]
      diffs: { label: string; before?: string | null; after?: string | null }[]
    },
  ) => {
    if (applyMut.isPending || stream.isPending || stuckMut.isPending) return
    if (
      wid &&
      (stuckAddCardsRef.current.has(oldCid) || m.stuck_action === "add_person")
    ) {
      const nextEx = [
        ...new Set([
          ...(excludedByWorkRef.current.get(wid) ?? []),
          ...(m.candidate_ids ?? []),
        ]),
      ]
      excludedByWorkRef.current.set(wid, nextEx)
      return void stuckMut
        .mutateAsync({
          workId: wid,
          action: "add_person",
          excludeCandidateIds: nextEx,
        })
        .then((nc) => {
          if (nc?.card_id)
            void applyMut.mutateAsync({ cardId: oldCid, action: "cancel" })
        })
        .catch(() => {})
    }
    const ttl = m.diffs[0]?.label ?? detail?.title ?? ""
    const oldBefore = m.diffs[0]?.before
    const oldAfter = m.diffs[0]?.after
    const isReplaceCard =
      m.change_kind === "replace_person" ||
      Boolean(oldBefore && oldAfter && !oldAfter.startsWith(`${oldBefore} + `))
    void sendPrompt(
      t("collab.planCanvas.sideChatSwapPrompt", {
        title: ttl,
        cardId: oldCid,
        workId: wid ?? "new",
      }),
    ).then((resp) => {
      const matched = resp?.messages?.some((x) => {
        if (
          x.type !== "plan_change_card" ||
          x.card_id === oldCid ||
          (goalId && x.goal_id !== goalId)
        ) {
          return false
        }
        const workOk = wid
          ? x.target_work_id === wid
          : x.diffs?.[0]?.label === ttl
        if (
          !workOk ||
          x.stuck_action === "add_person" ||
          x.stuck_action === "delay_next_stage"
        ) {
          return false
        }
        if (isReplaceCard) {
          if (x.change_kind !== "replace_person") {
            return false
          }
          if (
            (x.diffs?.length ?? 0) !== (m.diffs.length || 1) ||
            (wid && (x.diffs ?? []).some((d) => d.work_id && d.work_id !== wid))
          ) {
            return false
          }
          const nextCands = x.candidate_ids ?? []
          const oldCands = m.candidate_ids ?? []
          if (
            nextCands.length === 0 ||
            (oldCands.length > 0 &&
              !nextCands.some((id) => !oldCands.includes(id)))
          ) {
            return false
          }
          const oldReplaced = m.replace_employee_ids ?? []
          if (oldReplaced.length > 0) {
            const nextReplaced = x.replace_employee_ids ?? []
            if (
              nextReplaced.length !== oldReplaced.length ||
              !oldReplaced.every((id) => nextReplaced.includes(id))
            ) {
              return false
            }
          }
          const nextDiff = x.diffs?.[0]
          if (
            oldBefore &&
            oldAfter &&
            (!nextDiff ||
              nextDiff.before !== oldBefore ||
              !nextDiff.after ||
              nextDiff.after.startsWith(`${oldBefore} +`) ||
              nextDiff.after === oldAfter)
          ) {
            return false
          }
        }
        return true
      })
      if (matched) {
        void applyMut.mutateAsync({ cardId: oldCid, action: "cancel" })
      }
    })
  }

  if (collapsed) {
    return (
      <div className="shrink-0">
        <Button
          type="button"
          variant="outline"
          size="sm"
          data-testid="plan-side-chat-expand"
          onClick={() => setCollapsed(false)}
        >
          <Sparkles
            aria-hidden="true"
            className="mr-1.5 size-3.5 text-violet-600"
          />
          {t(
            isOverview
              ? "collab.planCanvas.scheduleWatchExpand"
              : isWatch
                ? "collab.planCanvas.sideWatchExpand"
                : "collab.planCanvas.sideChatExpand",
          )}
        </Button>
      </div>
    )
  }

  const stageCount = Math.max(detail?.stages?.length ?? 0, 1)
  const workCount = (detail?.works ?? []).filter((w) => !w.is_stage).length
  const activeAlert = isWatch
    ? (detail?.stuck_alerts ?? []).find((a) => !ignoredWids.includes(a.work_id))
    : undefined
  const activeConflict = isOverview
    ? conflictAlerts.find(
        (a) => !ignoredConflicts.includes(`${a.person_id}:${a.week_start}`),
      )
    : undefined
  const headerTitleKey = isOverview
    ? "collab.planCanvas.scheduleWatchTitle"
    : isWatch
      ? "collab.planCanvas.sideWatchTitle"
      : "collab.planCanvas.sideChatTitle"
  const placeholderKey = isOverview
    ? "collab.planCanvas.scheduleWatchPlaceholder"
    : isWatch
      ? "collab.planCanvas.sideWatchPlaceholder"
      : "collab.planCanvas.sideChatPlaceholder"

  return (
    <aside
      data-testid="plan-side-chat"
      aria-label={t(headerTitleKey)}
      className="flex max-h-[680px] w-full shrink-0 flex-col gap-2.5 rounded-lg border border-surface-border bg-muted/20 p-3 lg:w-80"
    >
      <div className="flex items-center justify-between border-b pb-2">
        <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-violet-800 dark:text-violet-300">
          <Sparkles aria-hidden="true" className="size-3.5" />
          {t(headerTitleKey)}
        </span>
        <button
          type="button"
          data-testid="plan-side-chat-collapse"
          onClick={() => setCollapsed(true)}
          className="text-xs text-muted-foreground underline hover:text-foreground"
        >
          {t("collab.planCanvas.sideChatCollapse")}
        </button>
      </div>

      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto pr-1 text-xs">
        <div
          data-testid="plan-side-opening"
          className="space-y-2 rounded-lg border bg-background p-2.5"
        >
          {isOverview ? (
            activeConflict ? (
              <>
                <p className="leading-5">
                  {activeConflict.target_goal_title &&
                  activeConflict.target_work_title
                    ? t("collab.planCanvas.scheduleConflictMsg", {
                        name: activeConflict.person_name,
                        week: activeConflict.week_start.slice(5),
                        count: activeConflict.project_count,
                        load: activeConflict.total_load_percent,
                        project: activeConflict.target_goal_title,
                        work: activeConflict.target_work_title,
                      })
                    : t("collab.planCanvas.scheduleConflictMsgGeneric", {
                        name: activeConflict.person_name,
                        week: activeConflict.week_start.slice(5),
                        load: activeConflict.total_load_percent,
                      })}
                </p>
                <div className="flex flex-wrap gap-1.5">
                  {activeConflict.target_goal_id &&
                    activeConflict.target_work_id && (
                      <button
                        type="button"
                        disabled={!sessionId || conflictMut.isPending}
                        data-testid="schedule-conflict-preview"
                        onClick={() => conflictMut.mutate(activeConflict)}
                        className="rounded-full border border-violet-300 bg-background px-2.5 py-0.5 text-[11px] text-violet-800 hover:bg-violet-50 disabled:opacity-50"
                      >
                        {t("collab.planCanvas.scheduleSeeChangeBtn")}
                      </button>
                    )}
                  <button
                    type="button"
                    data-testid="schedule-conflict-ignore"
                    onClick={() => {
                      setIgnoredConflicts((p) => [
                        ...p,
                        `${activeConflict.person_id}:${activeConflict.week_start}`,
                      ])
                      pushBotMsg({
                        type: "text",
                        text: t("collab.planCanvas.scheduleIgnoredReply"),
                      })
                    }}
                    className="rounded-full border border-border bg-background px-2.5 py-0.5 text-[11px] text-muted-foreground hover:bg-muted"
                  >
                    {t("collab.planCanvas.scheduleNotNowBtn")}
                  </button>
                </div>
              </>
            ) : (
              <p className="leading-5 text-muted-foreground">
                {t("collab.planCanvas.scheduleWatchNoAlerts")}
              </p>
            )
          ) : isWatch ? (
            activeAlert ? (
              <>
                <p className="leading-5">⚠ {activeAlert.message}</p>
                <div className="flex flex-wrap gap-1.5">
                  {activeAlert.next_stage_id && (
                    <button
                      type="button"
                      disabled={!sessionId || stuckMut.isPending}
                      data-testid="plan-side-stuck-delay"
                      onClick={() =>
                        stuckMut.mutate({
                          workId: activeAlert.work_id,
                          action: "delay_next_stage",
                        })
                      }
                      className="rounded-full border border-violet-300 bg-background px-2.5 py-0.5 text-[11px] text-violet-800 hover:bg-violet-50 disabled:opacity-50"
                    >
                      {t("collab.planCanvas.stuckDelayBtn", {
                        stage: activeAlert.next_stage_title ?? "",
                      })}
                    </button>
                  )}
                  <button
                    type="button"
                    disabled={!sessionId || stuckMut.isPending}
                    data-testid="plan-side-stuck-add"
                    onClick={() =>
                      stuckMut.mutate({
                        workId: activeAlert.work_id,
                        action: "add_person",
                      })
                    }
                    className="rounded-full border border-violet-300 bg-background px-2.5 py-0.5 text-[11px] text-violet-800 hover:bg-violet-50 disabled:opacity-50"
                  >
                    {t("collab.planCanvas.stuckAddPersonBtn")}
                  </button>
                  <button
                    type="button"
                    data-testid="plan-side-stuck-ignore"
                    onClick={() => {
                      setIgnoredWids((p) => [...p, activeAlert.work_id])
                      pushBotMsg({
                        type: "text",
                        text: t("collab.planCanvas.stuckIgnoredReply"),
                      })
                    }}
                    className="rounded-full border border-border bg-background px-2.5 py-0.5 text-[11px] text-muted-foreground hover:bg-muted"
                  >
                    {t("collab.planCanvas.stuckIgnoreBtn")}
                  </button>
                </div>
              </>
            ) : (
              <p className="leading-5 text-muted-foreground">
                {t("collab.planCanvas.sideWatchNoAlerts")}
              </p>
            )
          ) : (
            <>
              <p className="leading-5">
                {t("collab.planCanvas.sideChatOpening", {
                  title: detail?.title ?? "",
                  stages: stageCount,
                  works: workCount,
                })}
                {alertCount > 0 &&
                  ` ${t("collab.planCanvas.sideChatOpeningAlerts", { count: alertCount })}`}
              </p>
              <div className="flex flex-wrap gap-1.5">
                {QUICK_COMPARE.map((q) => (
                  <button
                    key={q.key}
                    type="button"
                    disabled={!sessionId || stream.isPending}
                    data-testid={`plan-side-quick-${q.key}`}
                    onClick={() => void sendPrompt(t(q.i18n))}
                    className="rounded-full border border-violet-300 bg-background px-2.5 py-0.5 text-[11px] text-violet-800 hover:bg-violet-50 disabled:opacity-50"
                  >
                    {t(q.i18n)}
                  </button>
                ))}
              </div>
            </>
          )}
        </div>

        <ChatMessages
          messages={messages}
          text={stream.text}
          tools={stream.tools}
          stopped={stream.stopped}
          onDownload={(id) =>
            BotService.downloadAttachment({
              path: { session_id: sessionId, attachment_id: id },
              query: { org_id: orgId },
            }).then((r) => r.data)
          }
          renderMessage={(entry) => {
            if (!("messages" in entry.payload)) {
              return <p className="whitespace-pre-wrap">{entry.payload.text}</p>
            }
            return (
              <div className="space-y-2">
                {entry.payload.messages.map((m, idx) =>
                  m.type === "plan_change_card" ||
                  m.type === "plan_compare_card" ? (
                    <PlanChangeDiffCard
                      key={m.card_id ?? idx}
                      card={m}
                      busy={applyMut.isPending}
                      needsElastic={Boolean(
                        m.card_id && elasticCardIds.has(m.card_id),
                      )}
                      onConfirm={(opt, allowElastic) =>
                        m.card_id &&
                        applyMut.mutate({
                          cardId: m.card_id,
                          action: "confirm",
                          optionKey: opt,
                          allowElastic,
                        })
                      }
                      onCancel={() =>
                        m.card_id &&
                        applyMut.mutate({
                          cardId: m.card_id,
                          action: "cancel",
                        })
                      }
                      onSwap={
                        m.type === "plan_change_card" &&
                        m.card_id &&
                        m.target_work_id
                          ? (wid) => swapCard(m.card_id!, wid, m)
                          : undefined
                      }
                    />
                  ) : (
                    <BotMessage
                      key={idx}
                      message={m}
                      disabled={true}
                      onAction={() => {}}
                    />
                  ),
                )}
              </div>
            )
          }}
        />
      </div>

      <ChatComposer
        draftKey={storageKey}
        id={`plan-side-input-${scopeId}`}
        label={t(headerTitleKey)}
        placeholder={t(placeholderKey)}
        text={text}
        onChange={setText}
        busy={stream.isPending}
        disabled={!sessionId || sessionQ.isError}
        onStop={stream.stop}
        onUpload={(file) =>
          BotService.uploadAttachment({
            path: { session_id: sessionId },
            query: { org_id: orgId },
            body: { file },
          }).then((r) => r.data)
        }
        onSend={async (atts) => {
          const ok = await sendPrompt(text, atts)
          if (ok) setText("")
          return Boolean(ok)
        }}
      />
    </aside>
  )
}
