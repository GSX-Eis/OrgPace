import { createFileRoute, Link, useLocation } from "@tanstack/react-router"
import { useCallback, useMemo, useRef, useState } from "react"
import { useTranslation } from "react-i18next"
import { AdminAssistantPanel } from "@/components/AdminAssistant/AdminAssistantPanel"
import {
  acceptRtTrigger,
  type RtTriggerState,
  readRtEvent,
} from "@/components/Bot/assistantSearch"
import { BotConversation } from "@/components/Bot/BotPanel"
import { FeishuProjectDraft } from "@/components/Bot/ProjectDraftMessage"
import { useBotConversations } from "@/components/Bot/SessionHistory"
import { OrgState } from "@/components/Profile/OrgState"
import { PeopleSearchFallback } from "@/components/Profile/PeopleSearchFallback"
import { useAdminConversations } from "@/components/Sidebar/AdminConversations"
import { Button } from "@/components/ui/button"
import {
  type AssistantMode,
  useAssistantWorkspace,
} from "@/hooks/useAssistantWorkspace"
import { useOrg } from "@/hooks/useOrg"
import i18n from "@/i18n"

const assistantSearch = (
  search: Record<string, unknown>,
  searchStr?: string,
): {
  mode?: AssistantMode
  prompt?: string
  session?: string
  draft?: string
  org?: string
  find?: boolean
  collab_goal?: string
  rt_event?: string
} => ({
  mode:
    search.mode === "admin" || search.mode === "personal"
      ? search.mode
      : undefined,
  prompt: typeof search.prompt === "string" ? search.prompt : undefined,
  session: typeof search.session === "string" ? search.session : undefined,
  draft: typeof search.draft === "string" ? search.draft : undefined,
  org: typeof search.org === "string" ? search.org : undefined,
  find: search.find === true ? true : undefined,
  collab_goal:
    typeof search.collab_goal === "string" && search.collab_goal
      ? search.collab_goal
      : undefined,
  rt_event: readRtEvent(search.rt_event, searchStr),
})

export const Route = createFileRoute("/_layout/assistant")({
  component: AssistantPage,
  validateSearch: (search) => assistantSearch(search),
  head: () => ({ meta: [{ title: i18n.t("bot.pageTitle") }] }),
})

function AssistantPage() {
  const { t } = useTranslation()
  const { memberships, roles, managedDepartmentIds } = useOrg()
  const { org, employeeId, mode, searchMode, storageKey } =
    useAssistantWorkspace()
  const location = useLocation()
  const {
    prompt,
    session,
    draft,
    org: linkedOrg,
    find,
    collab_goal,
    rt_event,
  } = assistantSearch(location.search, location.searchStr)
  const rtPrompt = collab_goal
    ? t("bot.rtFeedbackBanner.prompt", {
        goalId: collab_goal,
        rtEventSuffix: rt_event
          ? t("bot.rtFeedbackBanner.eventRef", { event: rt_event })
          : "",
      })
    : undefined
  const personal = mode === "personal"
  const canBotReschedule = personal && Boolean(employeeId)
  const effectivePrompt = prompt ?? (canBotReschedule ? rtPrompt : undefined)
  const prefill = useMemo(
    () => ({ text: effectivePrompt ?? "" }),
    [effectivePrompt],
  )
  const rtScope =
    collab_goal && storageKey && org?.id
      ? `${org.id}|${storageKey}|${collab_goal}|${rt_event ?? ""}`
      : undefined
  const nextTriggerNonce = useRef(0)
  const [rtTrigger, setRtTrigger] = useState<RtTriggerState>()
  const [botBusy, setBotBusy] = useState(false)
  const [botSessionId, setBotSessionId] = useState("")
  const [prevScope, setPrevScope] = useState(rtScope)
  if (prevScope !== rtScope) {
    setPrevScope(rtScope)
    setRtTrigger(undefined)
  }
  const handleTriggerConsumed = useCallback((nonce: number) => {
    setRtTrigger((current) => (current?.nonce === nonce ? undefined : current))
  }, [])
  const isOrgAdmin = roles.includes("org_admin")
  const canFindPeople = isOrgAdmin || roles.includes("dept_manager")
  const historyOrgId = canFindPeople && !draft ? org?.id : undefined
  const useAdminHistory = isOrgAdmin && (!personal || !employeeId)
  const botHistory = useBotConversations(
    useAdminHistory ? undefined : historyOrgId,
    0,
  )
  const adminHistory = useAdminConversations(
    useAdminHistory ? historyOrgId : undefined,
    0,
  )
  const modelAvailable = (useAdminHistory ? adminHistory : botHistory).data
    ?.model_available
  if (!org) return <OrgState />
  if (draft) {
    const membership = memberships.find((item) => item.org.id === linkedOrg)
    return membership?.employee_id ? (
      <FeishuProjectDraft key={draft} orgId={membership.org.id} draft={draft} />
    ) : (
      <p role="alert">{t("bot.cannotOpenProjectDraft")}</p>
    )
  }
  return (
    <section
      aria-label={
        personal ? t("bot.assistantAria") : t("adminAssistant.assistantAria")
      }
      className="flex h-full min-h-0 min-w-0 flex-col"
    >
      {canFindPeople &&
        (modelAvailable === false ? (
          <PeopleSearchFallback
            key={`${org.id}:${find ?? false}`}
            orgId={org.id}
            timezone={org.timezone ?? "Asia/Shanghai"}
            initiallyOpen={find ?? false}
            isOrgAdmin={isOrgAdmin}
            managedDepartmentIds={managedDepartmentIds}
          />
        ) : find ? (
          <div className="shrink-0 border-b px-4 py-3 md:px-6">
            <h2 className="text-sm font-semibold">
              {t("bot.findPeopleHeading")}
            </h2>
            <p className="mt-1 text-sm text-muted-foreground">
              {t("bot.findPeopleDesc")}
            </p>
          </div>
        ) : null)}
      {collab_goal && storageKey && rtPrompt && (
        <section
          aria-label={t("bot.rtFeedbackBanner.aria")}
          className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b bg-amber-500/10 px-4 py-3 text-sm md:px-6"
        >
          <div className="min-w-0 space-y-0.5">
            <h2 className="font-semibold">{t("bot.rtFeedbackBanner.title")}</h2>
            <p className="text-xs text-muted-foreground">
              {canBotReschedule
                ? t("bot.rtFeedbackBanner.desc")
                : t("bot.rtFeedbackBanner.adminNoEmployeeDesc")}
            </p>
          </div>
          {canBotReschedule ? (
            <Button
              size="sm"
              disabled={botBusy || !rtScope || !botSessionId}
              onClick={() => {
                if (!rtScope) return
                const accepted = acceptRtTrigger(
                  {
                    text: rtPrompt,
                    nonce: nextTriggerNonce.current + 1,
                    scope: rtScope,
                  },
                  { busy: botBusy, sessionId: botSessionId },
                )
                if (!accepted) return
                nextTriggerNonce.current = accepted.nonce
                setRtTrigger(accepted)
              }}
            >
              {t("bot.rtFeedbackBanner.startBtn")}
            </Button>
          ) : (
            <Button size="sm" variant="outline" asChild>
              <Link to="/collab" search={{ goal: collab_goal }}>
                {t("bot.rtFeedbackBanner.goToCollabBtn")}
              </Link>
            </Button>
          )}
        </section>
      )}
      {!storageKey ? (
        <p role="alert" className="p-4">
          {personal
            ? t("bot.noEmployeeIdentity")
            : t("adminAssistant.adminRequired")}
        </p>
      ) : personal && employeeId ? (
        <BotConversation
          key={storageKey}
          orgId={org.id}
          employeeId={employeeId}
          storageKey={storageKey}
          selectedSession={session}
          restart={location.state.assistantRestart}
          mode={searchMode}
          prompt={effectivePrompt}
          triggerTurn={rtTrigger}
          triggerScope={rtScope}
          onTriggerConsumed={handleTriggerConsumed}
          onBusyChange={setBotBusy}
          onSessionChange={setBotSessionId}
        />
      ) : (
        <AdminAssistantPanel
          key={storageKey}
          orgId={org.id}
          storageKey={storageKey}
          sessionId={session}
          navigationKey={location.state.__TSR_key}
          restart={location.state.assistantRestart}
          prefill={prefill}
        />
      )}
    </section>
  )
}
