import { createFileRoute, redirect } from "@tanstack/react-router"
import { validateCollabSearch } from "@/components/CommandCenter/contextRouting"

export const Route = createFileRoute("/_layout/collab/project/$projectId")({
  validateSearch: validateCollabSearch,
  beforeLoad: ({ params, search }) => {
    throw redirect({
      to: "/plan/schedule",
      search: {
        ...validateCollabSearch(search),
        project: params.projectId,
      },
      replace: true,
    })
  },
})
