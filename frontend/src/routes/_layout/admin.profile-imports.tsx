import { createFileRoute, redirect } from "@tanstack/react-router"

export const Route = createFileRoute("/_layout/admin/profile-imports")({
  beforeLoad: () => {
    throw redirect({
      to: "/assistant",
      state: {
        migratedFrom: "/admin/profile-imports",
        assistantRestart: Date.now(),
      },
      replace: true,
    })
  },
})
