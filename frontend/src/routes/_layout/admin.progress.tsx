import { createFileRoute, redirect } from "@tanstack/react-router"

export const Route = createFileRoute("/_layout/admin/progress")({
  beforeLoad: () => {
    throw redirect({
      to: "/assistant",
      state: { migratedFrom: "/admin/progress", assistantRestart: Date.now() },
      replace: true,
    })
  },
})
