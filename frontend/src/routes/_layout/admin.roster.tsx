import { createFileRoute, redirect } from "@tanstack/react-router"

export const Route = createFileRoute("/_layout/admin/roster")({
  beforeLoad: () => {
    throw redirect({
      to: "/assistant",
      state: { migratedFrom: "/admin/roster" },
      replace: true,
    })
  },
})
