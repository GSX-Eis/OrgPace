import { createFileRoute, redirect } from "@tanstack/react-router"

export const Route = createFileRoute("/_layout/admin/drafting")({
  beforeLoad: () => {
    throw redirect({
      to: "/admin/data-ai",
      search: { tab: "model" },
      state: { migratedFrom: "/admin/drafting" },
      replace: true,
    })
  },
})
