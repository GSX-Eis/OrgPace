import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { AxiosError } from "axios"
import { ChevronDown, ChevronUp, Paperclip, Sparkles } from "lucide-react"
import { useEffect, useRef, useState } from "react"
import { useTranslation } from "react-i18next"
import {
  AdminAssistantService,
  type AdminSessionMessage,
  type AdminTurnInput,
  type AdminTurnResponse,
  type AttachmentPublic,
  CapabilityTemplatesService,
  type ChangeSetApplied,
  type ChangeSetPublic,
} from "@/client"
import {
  AdminAssistantMessageCards,
  displayInput,
} from "@/components/AdminAssistant/AdminAssistantPanel"
import { getAssistantTurn } from "@/components/Chat/assistantTurnStore"
import { ChatComposer } from "@/components/Chat/ChatComposer"
import { ChatMessages } from "@/components/Chat/ChatMessages"
import { useStreamingTurn } from "@/components/Chat/useStreamingTurn"
import { SetupError } from "@/components/Setup/SetupError"
import { useAdminConversations } from "@/components/Sidebar/AdminConversations"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { useAdminAvailability } from "@/hooks/useAdminAvailability"
import {
  getCurrentConversation,
  rememberConversation,
  useCurrentConversation,
} from "@/hooks/useCurrentConversation"
import type { PodMilestoneKey } from "./OnboardingLaunchpad"

type AdminPage = AdminTurnInput["page"]

const MILESTONE_PAGE: Record<PodMilestoneKey, AdminPage> = {
  capabilities: "/admin/rules?tab=dictionary",
  organization: "/admin/people?tab=roster",
  governance: "/admin/rules?tab=approval",
}

const ALL_MILESTONE_PAGES = new Set<string>(Object.values(MILESTONE_PAGE))

export const MILESTONE_FUNCTIONS: Record<
  PodMilestoneKey,
  ReadonlySet<string>
> = {
  capabilities: new Set([
    "apply_capability_template",
    "draft_dictionary_from_material",
    "update_capability_dictionary",
    "update_employee_fields",
  ]),
  organization: new Set([
    "draft_roster_from_material",
    "grant_role",
    "issue_accounts",
    "create_department",
    "rename_department",
    "move_department",
    "delete_department",
    "reset_password",
  ]),
  governance: new Set([
    "update_approval_policy",
    "update_org_timezone",
    "update_capacity_settings",
    "update_collab_settings",
    "update_im_setting",
    "update_update_settings",
  ]),
}

const STARTERS: Record<
  PodMilestoneKey,
  readonly { key: string; action: "send" | "upload" | "prefill" }[]
> = {
  capabilities: [
    { key: "techRnd", action: "send" },
    { key: "aiotHardware", action: "send" },
    { key: "uploadMaterial", action: "upload" },
    { key: "fromJira", action: "send" },
  ],
  organization: [
    { key: "uploadRoster", action: "upload" },
    { key: "pilotTeam", action: "send" },
    { key: "describeOrg", action: "prefill" },
    { key: "fromJira", action: "send" },
  ],
  governance: [
    { key: "standard", action: "send" },
    { key: "agile", action: "send" },
    { key: "fastLaunch", action: "send" },
  ],
}

const podMessageTimestamps = new Map<string, Set<string>>()

export function recordPodTimestamp(
  sessionId: string,
  milestoneKey: PodMilestoneKey,
  timestamp?: string,
) {
  if (!timestamp) return
  const key = `${sessionId}:${milestoneKey}`
  let set = podMessageTimestamps.get(key)
  if (!set) {
    set = new Set()
    podMessageTimestamps.set(key, set)
  }
  set.add(timestamp)
}

const isBootstrapCard = (
  card: Extract<
    AdminSessionMessage["payload"],
    { messages: unknown }
  >["messages"][number],
) => card.type === "setup_checklist" || card.type === "setup_form"

type MilestoneMessageEntry = Pick<AdminSessionMessage, "role" | "payload"> & {
  created_at?: string
}

type AssistantPayload = Extract<
  AdminSessionMessage["payload"],
  { messages: unknown }
>

export function canCompleteMilestoneFromCards(
  milestoneKey: PodMilestoneKey,
  target: ChangeSetPublic,
  milestoneMessages: ReadonlyArray<
    Pick<AdminSessionMessage, "role" | "payload">
  >,
  resolveCard: (cs: ChangeSetPublic) => ChangeSetPublic,
): boolean {
  const fnSet = MILESTONE_FUNCTIONS[milestoneKey]
  const extractCards = (
    entry: Pick<AdminSessionMessage, "role" | "payload">,
    onlyMilestone: boolean,
  ): ChangeSetPublic[] =>
    entry.role === "assistant" && "messages" in entry.payload
      ? entry.payload.messages.flatMap((c) =>
          c.type === "admin_change_set" &&
          (!onlyMilestone ||
            c.change_set.items.some((item) => fnSet.has(item.function)))
            ? [
                c.change_set.id === target.id
                  ? target
                  : resolveCard(c.change_set),
              ]
            : [],
        )
      : []
  const turnEntry = milestoneMessages.find(
    (entry) =>
      entry.role === "assistant" &&
      "messages" in entry.payload &&
      entry.payload.messages.some(
        (c) => c.type === "admin_change_set" && c.change_set.id === target.id,
      ),
  )
  const turnCards = turnEntry ? extractCards(turnEntry, false) : [target]
  if (!turnCards.some((c) => c.items.some((item) => fnSet.has(item.function))))
    return false
  if (turnCards.some((c) => c.id !== target.id && c.status === "draft"))
    return false
  if (milestoneKey !== "governance") {
    return turnCards.some(
      (c) =>
        c.status === "applied" &&
        c.items.some((item) => fnSet.has(item.function)),
    )
  }
  const allGovCards = milestoneMessages.flatMap((entry) =>
    extractCards(entry, true),
  )
  const cards = allGovCards.some((c) => c.id === target.id)
    ? allGovCards
    : [...allGovCards, target]
  return cards.some(
    (c) =>
      c.status === "applied" &&
      c.items.some((i) => i.function === "update_approval_policy"),
  )
}

export function filterMilestoneMessages(
  messages: ReadonlyArray<MilestoneMessageEntry>,
  milestoneKey: PodMilestoneKey,
  sessionId?: string,
) {
  const tracked = sessionId
    ? podMessageTimestamps.get(`${sessionId}:${milestoneKey}`)
    : undefined
  const targetPage = MILESTONE_PAGE[milestoneKey]
  const fnSet = MILESTONE_FUNCTIONS[milestoneKey]
  const changeSetFns = new Map<string, readonly string[]>()
  for (const entry of messages) {
    if (entry.role !== "assistant" || !("messages" in entry.payload)) continue
    for (const c of entry.payload.messages) {
      if (c.type === "admin_change_set") {
        changeSetFns.set(
          c.change_set.id,
          c.change_set.items.map((item) => item.function),
        )
      }
    }
  }
  const isMatchedSecret = (
    card: Extract<
      AssistantPayload["messages"][number],
      { type: "secret_input" }
    >,
    inOtherMilestonePage: boolean,
  ) => {
    if (inOtherMilestonePage) return false
    const fns = changeSetFns.get(card.change_set_id)
    if (!fns) return false
    return milestoneKey === "governance"
      ? fns.some((fn) => fnSet.has(fn)) && card.field !== "secret"
      : fns.includes("update_jira_connection") && card.field === "secret"
  }
  const matched = new Set<number>()
  const filteredCardsByIdx = new Map<number, AssistantPayload["messages"]>()
  let inMilestoneTurn = false
  let otherMilestonePage = false
  messages.forEach((entry, idx) => {
    if (entry.role === "user") {
      const page = "page" in entry.payload ? entry.payload.page : undefined
      otherMilestonePage = Boolean(
        page && page !== targetPage && ALL_MILESTONE_PAGES.has(page),
      )
      inMilestoneTurn = page
        ? page === targetPage
        : Boolean(entry.created_at && tracked?.has(entry.created_at))
      if (inMilestoneTurn) matched.add(idx)
      return
    }
    if (!("messages" in entry.payload)) return
    const filteredCards = entry.payload.messages.filter(
      (c) =>
        !isBootstrapCard(c) &&
        (c.type !== "secret_input" || isMatchedSecret(c, otherMilestonePage)),
    )
    if (filteredCards.length === 0) return
    if (
      inMilestoneTurn ||
      (entry.created_at && tracked?.has(entry.created_at))
    ) {
      matched.add(idx)
      filteredCardsByIdx.set(idx, filteredCards)
      return
    }
    const allowJiraSetupCards =
      (milestoneKey === "capabilities" || milestoneKey === "organization") &&
      !otherMilestonePage
    const hit = filteredCards.some(
      (c) =>
        (c.type === "admin_change_set" &&
          c.change_set.items.some(
            (item) =>
              fnSet.has(item.function) ||
              (allowJiraSetupCards &&
                item.function === "update_jira_connection"),
          )) ||
        c.type === "secret_input",
    )
    if (hit) {
      matched.add(idx)
      filteredCardsByIdx.set(idx, filteredCards)
      if (idx > 0 && messages[idx - 1]?.role === "user") matched.add(idx - 1)
    }
  })
  return messages.flatMap((entry, idx) => {
    if (!matched.has(idx)) return []
    if (!("messages" in entry.payload)) return [entry]
    const filteredCards = filteredCardsByIdx.get(idx)
    if (!filteredCards?.length) return []
    return [
      { ...entry, payload: { ...entry.payload, messages: filteredCards } },
    ]
  })
}

export const isSecretOnlyNotice = (response: AdminTurnResponse) =>
  response.messages.some(
    (m) =>
      m.type === "text" &&
      (m.text === "请用安全输入框填写" || // i18n-ignore: matches fixed backend prompt for secret input
        m.text === "Please enter it using the secure input box"),
  )

const invalidatePodQueries = (client: ReturnType<typeof useQueryClient>) =>
  client.invalidateQueries({
    predicate: (q) =>
      !["admin-assistant-messages", "chat-attachment"].includes(
        String(q.queryKey[0]),
      ),
  })

const setupSessionStorageKey = (orgId: string) =>
  `onboarding-setup-session:${orgId}`

export function useSetupAssistantSession(orgId: string, expired = false) {
  const client = useQueryClient()
  const sessions = useAdminConversations(orgId)
  const sessionStorageKey = setupSessionStorageKey(orgId)
  const rememberedId = useCurrentConversation(sessionStorageKey) || undefined
  const [expiredIds, setExpiredIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  )
  const expiredIdsRef = useRef<Set<string>>(new Set())
  const creatingRef = useRef<Promise<string> | null>(null)

  const isDead = (id?: string) =>
    Boolean(id && (expiredIds.has(id) || expiredIdsRef.current.has(id)))

  const entries = sessions.data?.data
  const setupEntryId = entries?.find(
    (e) => e.purpose === "setup" && !isDead(e.id),
  )?.id
  const validRememberedId =
    rememberedId && !isDead(rememberedId) ? rememberedId : undefined
  const activeCandidateId = setupEntryId ?? validRememberedId
  const sessionId = expired ? undefined : activeCandidateId

  const resetSession = (deadId?: string) => {
    if (deadId && !expiredIdsRef.current.has(deadId)) {
      expiredIdsRef.current.add(deadId)
      setExpiredIds(new Set(expiredIdsRef.current))
    }
    const stored = getCurrentConversation(sessionStorageKey)
    if (!deadId || stored === deadId) {
      rememberConversation(sessionStorageKey, "")
    }
  }

  const ensureSession = async (
    arg?: AbortSignal | { signal?: AbortSignal; forceNew?: boolean },
  ): Promise<string> => {
    const { signal, forceNew = false } =
      arg && "aborted" in arg ? { signal: arg, forceNew: false } : (arg ?? {})
    if (forceNew) {
      if (activeCandidateId && isDead(activeCandidateId)) {
        const stored = getCurrentConversation(sessionStorageKey)
        if (stored && !isDead(stored)) return stored
      }
      resetSession(activeCandidateId)
    } else if (!expired && sessionId) {
      return sessionId
    }
    if (!creatingRef.current) {
      const promise = (async () => {
        const list = (
          await AdminAssistantService.assistantListSessions({
            query: { org_id: orgId },
            signal,
          })
        ).data
        client.setQueryData(["conversation-history", orgId, true], list)
        const existing = list.data.find(
          (e) => e.purpose === "setup" && !isDead(e.id),
        )
        if (existing) return existing.id
        const currentStored = getCurrentConversation(sessionStorageKey)
        if (!forceNew && currentStored && !isDead(currentStored)) {
          return currentStored
        }
        const created = (
          await AdminAssistantService.assistantCreateSession({
            query: { org_id: orgId },
            signal,
          })
        ).data.session_id
        rememberConversation(sessionStorageKey, created)
        void client.invalidateQueries({
          queryKey: ["conversation-history", orgId, true],
        })
        return created
      })().finally(() => {
        if (creatingRef.current === promise) creatingRef.current = null
      })
      creatingRef.current = promise
    }
    return creatingRef.current
  }
  return { sessionId, ensureSession, resetSession }
}

export function EmbeddedAiPod({
  orgId,
  milestoneKey,
  onApplied,
  onSwitchToManual,
}: {
  orgId: string
  milestoneKey: PodMilestoneKey
  onApplied: (
    changeSet: ChangeSetPublic,
    oneTime: NonNullable<ChangeSetApplied["one_time"]>,
    canAdvance: boolean,
  ) => Promise<void>
  onSwitchToManual?: () => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const availability = useAdminAvailability()
  const storageKey = `onboarding-pod:${orgId}:${milestoneKey}`
  const [text, setText] = useState("")
  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState<Error | null>(null)
  const [showAllTemplates, setShowAllTemplates] = useState(false)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const pendingUploadPromptRef = useRef("")
  const composerId = `onboarding-pod-${milestoneKey}-input`

  const { sessionId, ensureSession, resetSession } =
    useSetupAssistantSession(orgId)
  const query = { org_id: orgId }
  const messageKey = ["admin-assistant-messages", orgId, sessionId]
  const activeTurn = getAssistantTurn(storageKey, sessionId)

  const history = useQuery({
    queryKey: messageKey,
    enabled:
      !!sessionId &&
      (activeTurn?.status !== "streaming" ||
        client.getQueryData(messageKey) !== undefined),
    staleTime: activeTurn?.status === "streaming" ? Infinity : 0,
    retry: false,
    queryFn: async ({ signal }) =>
      (
        await AdminAssistantService.assistantListMessages({
          query,
          path: { session_id: sessionId! },
          signal,
        })
      ).data,
  })
  const expired =
    history.error instanceof AxiosError &&
    history.error.response?.status === 404
  useEffect(() => {
    if (expired) {
      resetSession(sessionId)
      void client.invalidateQueries({
        queryKey: ["conversation-history", orgId, true],
      })
    }
  }, [expired, sessionId, resetSession, orgId, client])

  const templates = useQuery({
    queryKey: ["capability-templates"],
    enabled: milestoneKey === "capabilities" && showAllTemplates,
    queryFn: async () =>
      (await CapabilityTemplatesService.templatesReadTemplates()).data,
  })

  const stream = useStreamingTurn<AdminTurnInput, AdminTurnResponse>({
    storageKey,
    sessionId: expired ? undefined : sessionId,
    url: (id) => `/api/v1/admin-assistant/sessions/${id}/turns?org_id=${orgId}`,
    resolveSession: (signal) => ensureSession({ signal, forceNew: expired }),
    onComplete: (id, user, response, createdAt) => {
      recordPodTimestamp(id, milestoneKey, user.created_at)
      recordPodTimestamp(id, milestoneKey, createdAt)
      client.setQueryData<
        (Pick<AdminSessionMessage, "role" | "payload"> & {
          created_at?: string
        })[]
      >(["admin-assistant-messages", orgId, id], (previous = []) => [
        ...previous,
        ...(isSecretOnlyNotice(response)
          ? []
          : [
              {
                ...user,
                payload: {
                  ...user.payload,
                  page: MILESTONE_PAGE[milestoneKey],
                },
              },
            ]),
        { role: "assistant", payload: response, created_at: createdAt },
      ])
      void invalidatePodQueries(client)
    },
  })

  const send = useMutation({
    mutationFn: (body: { text: string; attachments?: AttachmentPublic[] }) => {
      const payload = {
        text: body.text,
        page: MILESTONE_PAGE[milestoneKey],
        attachments: body.attachments,
        attachment_ids: body.attachments?.map((item) => item.id),
      }
      return stream.run(
        {
          text: payload.text,
          page: payload.page,
          attachment_ids: payload.attachment_ids,
        },
        displayInput(payload, t("adminAssistant.secretHidden")),
      )
    },
  })

  const activeSessionId = stream.sessionId ?? (expired ? undefined : sessionId)
  const messages = filterMilestoneMessages(
    history.data ?? [],
    milestoneKey,
    activeSessionId,
  )
  const pendingMessage = stream.pendingUserMessage
  const unavailable = availability.data?.available === false
  const busy =
    (!!sessionId && history.isFetching) ||
    (history.isError && !expired) ||
    stream.isPending ||
    send.isPending ||
    uploading

  const uploadedCard = (response: AdminTurnResponse) => {
    if (!activeSessionId) return
    const now = new Date().toISOString()
    recordPodTimestamp(activeSessionId, milestoneKey, now)
    client.setQueryData(
      ["admin-assistant-messages", orgId, activeSessionId],
      [
        ...(history.data ?? []),
        { role: "assistant", payload: response, created_at: now },
      ],
    )
    void invalidatePodQueries(client)
  }

  const pt = (k: string, p?: Record<string, string | number>) =>
    p ? t(`setup.onboarding.aiPod.${k}`, p) : t(`setup.onboarding.aiPod.${k}`)

  const handleStarter = (
    starter: (typeof STARTERS)[PodMilestoneKey][number],
  ) => {
    if (busy || unavailable) return
    const prompt = pt(`${milestoneKey}.starters.${starter.key}.prompt`)
    if (starter.action === "send") {
      setUploadError(null)
      void send.mutateAsync({ text: prompt }).catch(() => {})
    } else if (starter.action === "prefill") {
      setText(prompt)
      if (typeof document !== "undefined")
        document.getElementById(composerId)?.focus()
    } else {
      pendingUploadPromptRef.current = prompt
      fileInputRef.current?.click()
    }
  }

  const handleQuickFile = async (file: File) => {
    setUploadError(null)
    setUploading(true)
    let id: string | undefined
    try {
      id = await ensureSession({ forceNew: expired })
      const attachment = (
        await AdminAssistantService.assistantUploadAttachment({
          query,
          path: { session_id: id },
          body: { file },
        })
      ).data
      await send.mutateAsync({
        text:
          pendingUploadPromptRef.current ||
          pt(`${milestoneKey}.uploadFallbackPrompt`),
        attachments: [attachment],
      })
    } catch (err) {
      if (err instanceof AxiosError && err.response?.status === 404) {
        resetSession(id ?? sessionId)
      }
      setUploadError(err instanceof Error ? err : new Error(String(err)))
    } finally {
      setUploading(false)
    }
  }

  return (
    <section
      aria-label={pt("ariaLabel")}
      className="space-y-4 rounded-xl border border-primary/30 bg-surface p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-start gap-2 text-sm">
          <Sparkles
            className="mt-0.5 size-4 shrink-0 text-primary"
            aria-hidden="true"
          />
          <p className="text-muted-foreground">{pt(`${milestoneKey}.hint`)}</p>
        </div>
        {onSwitchToManual && (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={onSwitchToManual}
          >
            {pt("switchToManual")}
          </Button>
        )}
      </div>
      {unavailable && (
        <p role="alert" className="rounded-lg border bg-muted/40 p-3 text-sm">
          {availability.data?.reason || t("adminAssistant.modelUnavailable")}
        </p>
      )}
      <input
        ref={fileInputRef}
        type="file"
        hidden
        aria-label={pt("uploadFileInputAria")}
        accept=".csv,.tsv,.xlsx,.xls,.txt,.md,.json,.yaml,.yml,.docx,.pdf"
        disabled={busy || unavailable}
        onChange={(e) => {
          const file = e.target.files?.[0]
          e.target.value = ""
          if (file) void handleQuickFile(file)
        }}
      />
      <div
        className={
          STARTERS[milestoneKey].length === 4
            ? "grid gap-2.5 sm:grid-cols-2"
            : "grid gap-2.5 sm:grid-cols-3"
        }
      >
        {STARTERS[milestoneKey].map((starter) => (
          <button
            key={starter.key}
            type="button"
            disabled={busy || unavailable}
            onClick={() => handleStarter(starter)}
            className="flex flex-col items-start gap-1 rounded-lg border border-surface-border bg-surface-muted/50 p-3 text-left transition-colors hover:border-primary/50 hover:bg-primary/5 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <span className="flex items-center gap-1.5 text-sm font-semibold">
              {starter.action === "upload" && (
                <Paperclip
                  className="size-3.5 text-primary"
                  aria-hidden="true"
                />
              )}
              {pt(`${milestoneKey}.starters.${starter.key}.title`)}
            </span>
            <span className="text-xs leading-relaxed text-muted-foreground">
              {pt(`${milestoneKey}.starters.${starter.key}.desc`)}
            </span>
          </button>
        ))}
      </div>
      {milestoneKey === "capabilities" && (
        <div className="space-y-2">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            aria-expanded={showAllTemplates}
            onClick={() => setShowAllTemplates((prev) => !prev)}
            className="h-7 px-2 text-xs text-muted-foreground"
          >
            {pt("capabilities.allTemplatesToggle", {
              count: templates.data?.length ?? 11,
            })}
            {showAllTemplates ? (
              <ChevronUp className="ml-1 size-3.5" aria-hidden="true" />
            ) : (
              <ChevronDown className="ml-1 size-3.5" aria-hidden="true" />
            )}
          </Button>
          {showAllTemplates && (
            <div className="space-y-2 rounded-lg border border-surface-border bg-surface-muted/40 p-3">
              {templates.isPending && (
                <p role="status" className="text-xs text-muted-foreground">
                  {t("setup.onboarding.dictionary.loading")}
                </p>
              )}
              <SetupError error={templates.error} />
              {templates.data && (
                <div className="flex flex-wrap gap-1.5">
                  {templates.data.map((tpl) => (
                    <Button
                      key={tpl.id}
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={busy || unavailable}
                      onClick={() => {
                        setUploadError(null)
                        void send
                          .mutateAsync({
                            text: pt("capabilities.templatePrompt", {
                              id: tpl.id,
                              name: tpl.name,
                            }),
                          })
                          .catch(() => {})
                      }}
                      className="h-auto gap-1.5 py-1 text-xs"
                    >
                      <span>{tpl.name}</span>
                      <Badge variant="secondary" className="px-1.5 text-[10px]">
                        {tpl.capability_count}
                      </Badge>
                    </Button>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      )}
      {(messages.length > 0 ||
        pendingMessage ||
        stream.text ||
        stream.tools.length > 0 ||
        stream.stopped) && (
        <div
          role="log"
          aria-label={pt("logAria")}
          aria-busy={busy}
          className="max-h-[32rem] space-y-4 overflow-y-auto rounded-lg border border-surface-border bg-surface-muted/30 p-3.5 text-sm"
        >
          <ChatMessages
            onDownload={async (id) =>
              (
                await AdminAssistantService.assistantDownloadAttachment({
                  query,
                  path: { session_id: activeSessionId!, attachment_id: id },
                })
              ).data
            }
            messages={pendingMessage ? [...messages, pendingMessage] : messages}
            text={stream.text}
            tools={stream.tools}
            stopped={stream.stopped}
            renderMessage={(entry, index) => (
              <div
                key={`${activeSessionId ?? "pod"}:${index}`}
                className="space-y-3"
              >
                {"messages" in entry.payload ? (
                  <AdminAssistantMessageCards
                    orgId={orgId}
                    sessionId={activeSessionId!}
                    messages={entry.payload.messages}
                    busy={busy}
                    suppressOneTime
                    onUploaded={uploadedCard}
                    onUploading={setUploading}
                    onChangeSetApplied={(data, oneTime) =>
                      void onApplied(
                        data,
                        oneTime,
                        canCompleteMilestoneFromCards(
                          milestoneKey,
                          data,
                          messages,
                          (cs) =>
                            client.getQueryData<ChangeSetPublic>([
                              "admin-change-set",
                              orgId,
                              cs.id,
                            ]) ?? cs,
                        ),
                      )
                    }
                    onChangeSetDiscarded={(data) => {
                      if (
                        canCompleteMilestoneFromCards(
                          milestoneKey,
                          data,
                          messages,
                          (cs) =>
                            client.getQueryData<ChangeSetPublic>([
                              "admin-change-set",
                              orgId,
                              cs.id,
                            ]) ?? cs,
                        )
                      ) {
                        void onApplied(data, [], true)
                      }
                    }}
                  />
                ) : (
                  entry.payload.text
                )}
              </div>
            )}
          />
        </div>
      )}
      {busy && (
        <p role="status" className="text-xs text-muted-foreground">
          {t("adminAssistant.thinking")}
        </p>
      )}
      <SetupError
        error={
          (!expired ? history.error : null) ??
          stream.error ??
          send.error ??
          uploadError
        }
      />
      <ChatComposer
        key={storageKey}
        draftKey={storageKey}
        id={composerId}
        label={pt("composerLabel")}
        placeholder={pt(`${milestoneKey}.placeholder`)}
        text={text}
        onChange={setText}
        onUpload={async (file) => {
          const id = await ensureSession({ forceNew: expired })
          return (
            await AdminAssistantService.assistantUploadAttachment({
              query,
              path: { session_id: id },
              body: { file },
            })
          ).data
        }}
        onSend={async (attachments) => {
          const payload = {
            text: text.trim() || t("adminAssistant.attachmentPrompt"),
            attachments,
          }
          setText("")
          return !!(await send.mutateAsync(payload))
        }}
        busy={stream.isPending}
        disabled={busy || unavailable}
        onStop={stream.stop}
      />
    </section>
  )
}
