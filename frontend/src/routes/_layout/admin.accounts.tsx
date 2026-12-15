import { createFileRoute, redirect } from "@tanstack/react-router"
import { parseEmployeeFilter } from "@/lib/legacyAdminRedirects"

export const Route = createFileRoute("/_layout/admin/accounts")({
  validateSearch: (search: Record<string, unknown>): { filter?: string } => ({
    filter: parseEmployeeFilter(search.filter),
  }),
  beforeLoad: ({ search }) => {
    const filter = parseEmployeeFilter(search.filter)
    throw redirect({
      to: "/employees",
      search: filter ? { filter } : {},
      state: { migratedFrom: "/admin/accounts" },
      replace: true,
    })
  },
})
