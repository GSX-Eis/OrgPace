import { createFileRoute, Outlet, redirect } from "@tanstack/react-router"
import { resolveLegacyPeopleTarget } from "@/lib/legacyAdminRedirects"

export const Route = createFileRoute("/_layout/admin/people")({
  component: Outlet,
  validateSearch: (
    s: Record<string, unknown>,
  ): { tab?: string; filter?: string } => ({
    tab: typeof s.tab === "string" ? s.tab : undefined,
    filter: typeof s.filter === "string" ? s.filter : undefined,
  }),
  beforeLoad: ({ search, location }) => {
    if (location.pathname.replace(/\/$/, "") !== "/admin/people") return
    const t = resolveLegacyPeopleTarget(search)
    const state =
      t.to === "/assistant"
        ? { migratedFrom: "/admin/people", assistantRestart: Date.now() }
        : { migratedFrom: "/admin/people" }
    throw redirect(
      t.to === "/employees"
        ? { to: t.to, search: { filter: t.filter }, state, replace: true }
        : { to: t.to, state, replace: true },
    )
  },
})
