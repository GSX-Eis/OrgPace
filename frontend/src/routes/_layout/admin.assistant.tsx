import { createFileRoute, redirect } from "@tanstack/react-router"
import { validateAssistantSearch } from "@/lib/legacyAdminRedirects"

export const Route = createFileRoute("/_layout/admin/assistant")({
  validateSearch: validateAssistantSearch,
  beforeLoad: ({ search }) => {
    throw redirect({
      to: "/assistant",
      search: { prompt: search.prompt, session: search.session },
      state: search.session
        ? { migratedFrom: "/admin/assistant" }
        : { migratedFrom: "/admin/assistant", assistantRestart: Date.now() },
      replace: true,
    })
  },
})
