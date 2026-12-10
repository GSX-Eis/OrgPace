import { useQuery } from "@tanstack/react-query"
import { useMemo } from "react"
import { CapacityService, type WorkloadRequestPublic } from "@/client"
import { capacityKeys } from "@/components/Capacity/queries"
import { useCapacitySettings } from "@/components/Capacity/shared"
import { useOrg } from "./useOrg"
import { useReviews } from "./useReviews"

export function pendingApprovalGates(params: {
  orgId: string
  capacityEnabled: boolean
  canReview: boolean
}) {
  const hasOrg = Boolean(params.orgId)
  const cap = hasOrg && params.capacityEnabled
  return {
    reviews: hasOrg && params.canReview,
    workloads: cap && params.canReview,
  }
}

export function summarizePendingApprovals(params: {
  canReview: boolean
  capacityEnabled: boolean
  profileCount: number
  workloads?: readonly WorkloadRequestPublic[]
}) {
  const { canReview, capacityEnabled } = params
  const pendingWorkloads =
    capacityEnabled && canReview
      ? (params.workloads ?? []).filter((row) => row.status === "pending")
      : []
  const counts = {
    profile: canReview ? params.profileCount : 0,
    workload: pendingWorkloads.length,
  }
  return {
    pendingWorkloads,
    counts,
    totalCount: counts.profile + counts.workload,
  }
}

export type SectionQueryState = {
  isPending: boolean
  isError: boolean
  isSuccess: boolean
  refetch: () => Promise<unknown>
}

const EMPTY_QUERIES: readonly SectionQueryState[] = []

function useSectionQueryState(query: SectionQueryState): SectionQueryState {
  const { isPending, isError, isSuccess, refetch } = query
  return useMemo(
    () => ({ isPending, isError, isSuccess, refetch }),
    [isPending, isError, isSuccess, refetch],
  )
}

export function usePendingApprovals() {
  const { org, canReview } = useOrg()
  const orgId = org?.id ?? ""
  const capacity = useCapacitySettings(org?.id)
  const enabled = capacity.data?.enabled === true
  const gates = pendingApprovalGates({
    orgId,
    capacityEnabled: enabled,
    canReview,
  })
  const profile = useReviews(gates.reviews)
  const workloads = useQuery({
    queryKey: capacityKeys.workloadRequests(orgId),
    queryFn: async ({ signal }) =>
      (
        await CapacityService.listWorkloadRequests({
          path: { org_id: orgId },
          signal,
        })
      ).data,
    enabled: gates.workloads,
  })

  const profileState = useSectionQueryState(profile)
  const workloadsState = useSectionQueryState(workloads)

  const summary = useMemo(
    () =>
      summarizePendingApprovals({
        canReview,
        capacityEnabled: enabled,
        profileCount: profile.data?.count ?? 0,
        workloads: workloads.data?.data,
      }),
    [canReview, enabled, profile.data?.count, workloads.data?.data],
  )
  const profileQueries = useMemo(
    () => (gates.reviews ? [profileState] : EMPTY_QUERIES),
    [gates.reviews, profileState],
  )
  const workloadQueries = useMemo(
    () => (gates.workloads ? [workloadsState] : EMPTY_QUERIES),
    [gates.workloads, workloadsState],
  )
  return {
    capacity,
    profileData: gates.reviews ? profile.data : undefined,
    profileQueries,
    ...summary,
    workloadQueries,
  }
}
