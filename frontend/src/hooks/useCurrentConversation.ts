import { useSyncExternalStore } from "react"
import {
  getAssistantSession,
  selectAssistantSession,
  subscribeToAssistantTurns,
} from "@/components/Chat/assistantTurnStore"

function subscribe(callback: () => void) {
  const unsubscribe = subscribeToAssistantTurns(callback)
  if (typeof window === "undefined") return unsubscribe
  window.addEventListener("storage", callback)
  return () => {
    unsubscribe()
    window.removeEventListener("storage", callback)
  }
}

export function getCurrentConversation(key: string) {
  return (
    getAssistantSession(key) ??
    (typeof localStorage !== "undefined" ? localStorage.getItem(key) : null)
  )
}

export function useCurrentConversation(key: string | undefined) {
  return useSyncExternalStore(subscribe, () =>
    key ? getCurrentConversation(key) : null,
  )
}

export function rememberConversation(key: string, id: string) {
  selectAssistantSession(key, id)
  if (typeof localStorage !== "undefined") localStorage.setItem(key, id)
  if (typeof window !== "undefined") window.dispatchEvent(new Event("storage"))
}
