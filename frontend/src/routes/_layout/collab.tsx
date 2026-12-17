import { createFileRoute, Outlet, redirect } from "@tanstack/react-router"
import {
  type CollabTab,
  validateCollabSearch,
} from "@/components/CommandCenter/contextRouting"

export type { CollabTab }

export const Route = createFileRoute("/_layout/collab")({
  component: Outlet,
  validateSearch: validateCollabSearch,
  beforeLoad: ({ search, location }) => {
    if (location.pathname.replace(/\/$/, "") !== "/collab") return
    throw redirect({
      to: "/plan/schedule",
      search: validateCollabSearch(search),
      replace: true,
    })
  },
})
