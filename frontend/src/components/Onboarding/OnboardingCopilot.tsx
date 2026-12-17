import { useMutation } from "@tanstack/react-query"
import { AxiosError } from "axios"
import { ArrowUp, Sparkles, Square, X } from "lucide-react"
import { useEffect, useId, useState } from "react"
import { useTranslation } from "react-i18next"
import type { AdminTurnInput, AdminTurnResponse, SetupPublic } from "@/client"
import { displayInput } from "@/components/AdminAssistant/AdminAssistantPanel"
import { useStreamingTurn } from "@/components/Chat/useStreamingTurn"
import { SetupError } from "@/components/Setup/SetupError"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { useAdminAvailability } from "@/hooks/useAdminAvailability"
import { useSetup } from "@/hooks/useSetup"
import { useSetupAssistantSession } from "./EmbeddedAiPod"

type CopilotEntry = {
  role: "user" | "assistant"
  text: string
}

const PRESET_TOPICS = ["e8Scope", "noPerfEval", "e21VsE51"] as const

function extractReplyText(response: AdminTurnResponse): string {
  return response.messages
    .map((m) => (m.type === "text" ? m.text : "title" in m ? m.title : ""))
    .filter(Boolean)
    .join("\n")
}

export function OnboardingCopilot({
  orgId,
  modelStatus,
}: {
  orgId: string
  modelStatus?: SetupPublic["model_status"]
}) {
  const { t } = useTranslation()
  const setup = useSetup()
  const availability = useAdminAvailability()
  const resolvedModelStatus = modelStatus ?? setup.data?.model_status
  const [open, setOpen] = useState(false)
  const [question, setQuestion] = useState("")
  const [entries, setEntries] = useState<CopilotEntry[]>([])
  const inputId = useId()
  const storageKey = `onboarding-copilot:${orgId}`

  const { sessionId, ensureSession, resetSession } =
    useSetupAssistantSession(orgId)
  const stream = useStreamingTurn<AdminTurnInput, AdminTurnResponse>({
    storageKey,
    sessionId,
    url: (id) => `/api/v1/admin-assistant/sessions/${id}/turns?org_id=${orgId}`,
    resolveSession: (signal) => ensureSession({ signal }),
    onComplete: (_id, user, response) => {
      const reply = extractReplyText(response)
      setEntries((prev) => [
        ...prev,
        { role: "user", text: user.payload.text },
        ...(reply ? [{ role: "assistant" as const, text: reply }] : []),
      ])
    },
  })
  const expired =
    stream.error instanceof AxiosError && stream.error.response?.status === 404
  useEffect(() => {
    if (expired) resetSession(sessionId)
  }, [expired, sessionId, resetSession])

  const ask = useMutation({
    mutationFn: (rawText: string) => {
      const payload = {
        text: rawText,
        page: "/admin/assistant" as const,
      }
      return stream.run(
        { text: payload.text, page: payload.page },
        displayInput(payload, t("adminAssistant.secretHidden")),
      )
    },
    onError: (err) => {
      if (err instanceof AxiosError && err.response?.status === 404) {
        resetSession(sessionId)
      }
    },
  })

  if (
    resolvedModelStatus !== "completed" ||
    availability.data?.available !== true
  )
    return null

  const ct = (k: string) => t(`setup.onboarding.copilot.${k}`)
  const busy = stream.isPending || ask.isPending

  const submitQuestion = (raw: string) => {
    const trimmed = raw.trim()
    if (!trimmed || busy) return
    void ask.mutateAsync(trimmed).catch(() => {})
  }

  return (
    <div className="fixed right-5 bottom-5 z-40 flex max-w-[calc(100vw-2rem)] flex-col items-end gap-2.5">
      {open && (
        <section
          aria-label={ct("panelAria")}
          className="w-80 max-w-[calc(100vw-2rem)] space-y-3 rounded-xl border border-primary/30 bg-surface p-3.5 shadow-lg"
        >
          <div className="flex items-center justify-between gap-2">
            <h2 className="flex items-center gap-1.5 text-sm font-semibold">
              <Sparkles className="size-4 text-primary" aria-hidden="true" />
              {ct("title")}
            </h2>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-7"
              aria-label={ct("closeAria")}
              onClick={() => setOpen(false)}
            >
              <X className="size-4" aria-hidden="true" />
            </Button>
          </div>

          <div
            role="log"
            aria-live="polite"
            className="max-h-56 space-y-2 overflow-y-auto rounded-lg border border-surface-border bg-surface-muted/50 p-2.5 text-xs leading-relaxed"
          >
            {entries.length === 0 &&
              !stream.pendingUserMessage &&
              !stream.text && (
                <p className="text-muted-foreground">{ct("intro")}</p>
              )}
            {entries.map((entry, idx) => (
              <div
                key={idx}
                className={
                  entry.role === "user"
                    ? "ml-auto w-fit max-w-[85%] rounded-lg bg-primary/10 px-2.5 py-1.5 font-medium text-foreground"
                    : "whitespace-pre-wrap text-foreground"
                }
              >
                {entry.text}
              </div>
            ))}
            {stream.pendingUserMessage && (
              <div className="ml-auto w-fit max-w-[85%] rounded-lg bg-primary/10 px-2.5 py-1.5 font-medium text-foreground">
                {stream.pendingUserMessage.payload.text}
              </div>
            )}
            {stream.text && (
              <p className="whitespace-pre-wrap text-foreground">
                {stream.text}
              </p>
            )}
            {busy && !stream.text && (
              <p role="status" className="text-muted-foreground">
                {t("adminAssistant.thinking")}
              </p>
            )}
          </div>

          <SetupError error={stream.error ?? ask.error} />

          <div className="flex flex-col gap-1.5">
            {PRESET_TOPICS.map((topic) => (
              <Button
                key={topic}
                type="button"
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={() => submitQuestion(ct(`presets.${topic}.prompt`))}
                className="h-auto justify-start whitespace-normal px-2.5 py-1.5 text-left text-xs font-normal"
              >
                {ct(`presets.${topic}.label`)}
              </Button>
            ))}
          </div>

          <form
            className="flex items-center gap-1.5"
            onSubmit={(event) => {
              event.preventDefault()
              if (!question.trim() || busy) return
              const next = question
              setQuestion("")
              submitQuestion(next)
            }}
          >
            <label htmlFor={inputId} className="sr-only">
              {ct("inputLabel")}
            </label>
            <Input
              id={inputId}
              value={question}
              disabled={busy}
              placeholder={ct("inputPlaceholder")}
              maxLength={2000}
              onChange={(event) => setQuestion(event.target.value)}
              className="h-8 text-xs"
            />
            {stream.isPending ? (
              <Button
                type="button"
                size="icon"
                className="size-8 shrink-0"
                aria-label={t("common.chat.stopAria")}
                onClick={stream.stop}
              >
                <Square className="size-3.5 fill-current" aria-hidden="true" />
              </Button>
            ) : (
              <Button
                type="submit"
                size="icon"
                className="size-8 shrink-0"
                aria-label={ct("sendAria")}
                disabled={busy || !question.trim()}
              >
                <ArrowUp className="size-3.5" aria-hidden="true" />
              </Button>
            )}
          </form>
        </section>
      )}

      <Button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        className="rounded-full shadow-md"
      >
        <Sparkles className="size-4" aria-hidden="true" />
        {ct("fabLabel")}
      </Button>
    </div>
  )
}
