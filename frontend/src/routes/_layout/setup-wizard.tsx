import { createFileRoute, redirect } from "@tanstack/react-router"

export const Route = createFileRoute("/_layout/setup-wizard")({
  beforeLoad: () => {
    throw redirect({ to: "/onboarding", replace: true })
  },
})
