import { createFileRoute, Outlet, redirect } from "@tanstack/react-router"
import { resolveLegacyPeopleTarget } from "@/lib/legacyAdminRedirects"

export const Route = createFileRoute("/_layout/admin/people")({
  component: Outlet,
  validateSearch: (
    search: Record<string, unknown>,
  ): { tab?: string; filter?: string } => ({
    tab: typeof search.tab === "string" ? search.tab : undefined,
    filter: typeof search.filter === "string" ? search.filter : undefined,
  }),
  beforeLoad: ({ search, location }) => {
    if (location.pathname.replace(/\/$/, "") !== "/admin/people") return
    const target = resolveLegacyPeopleTarget(search)
    if (target.to === "/org-chart") {
      throw redirect({
        to: "/org-chart",
        state: { migratedFrom: "/admin/people" },
        replace: true,
      })
    }
    if (target.to === "/assistant") {
      throw redirect({
        to: "/assistant",
        state: { migratedFrom: "/admin/people" },
        replace: true,
      })
    }
    throw redirect({
      to: "/employees",
      search: { filter: target.filter },
      state: { migratedFrom: "/admin/people" },
      replace: true,
    })
  },
})
