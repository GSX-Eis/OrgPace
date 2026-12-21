import { useQuery } from "@tanstack/react-query"
import { useMemo } from "react"
import {
  AppealsService,
  CapacityService,
  CollabService,
  ReviewDelegationsService,
  type WorkloadRequestPublic,
} from "@/client"
import { capacityKeys } from "@/components/Capacity/queries"
import { useCapacitySettings } from "@/components/Capacity/shared"
import {
  buildApprovalRows,
  summarizeRows,
} from "@/components/Reviews/approvalRows"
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

export function useMyAppeals(orgId?: string, enabled = true) {
  return useQuery({
    queryKey: ["my-appeals", orgId],
    queryFn: async ({ signal }) =>
      (
        await AppealsService.listMyAppeals({
          path: { org_id: orgId! },
          signal,
        })
      ).data,
    enabled: Boolean(orgId) && enabled,
  })
}

/**
 * Unified approval queue: profile, workload, collaboration and appeal items.
 * Every source keeps its own permission gate. Delegations are read-only:
 * `GET /me/review-delegations` is the only delegation call this page makes.
 */
export function useApprovalWorkbench() {
  const pending = usePendingApprovals()
  const { org, roles, canReview, employeeId } = useOrg()
  const orgId = org?.id ?? ""
  // The server answers 404 for collaboration while planning and load are off.
  const collabOn = Boolean(orgId) && pending.capacity.data?.enabled === true
  const patches = useQuery({
    queryKey: ["collab", orgId, "pending-for-me", "workbench"],
    queryFn: async ({ signal }) =>
      (
        await CollabService.listCollabPatches({
          path: { org_id: orgId },
          query: { pending_for_me: true },
          signal,
        })
      ).data,
    enabled: collabOn,
    retry: false,
    refetchInterval: 30000,
  })
  const isOrgAdmin = roles.includes("org_admin")
  const appeals = useQuery({
    queryKey: ["disputes", orgId, undefined],
    queryFn: async ({ signal }) =>
      (await AppealsService.listDisputes({ path: { org_id: orgId }, signal }))
        .data,
    enabled: Boolean(orgId) && isOrgAdmin,
  })
  const myAppeals = useMyAppeals(orgId, Boolean(orgId) && !isOrgAdmin)
  const delegations = useQuery({
    queryKey: ["review-delegations", orgId],
    queryFn: async ({ signal }) =>
      (
        await ReviewDelegationsService.delegationsReadDelegations({
          path: { org_id: orgId },
          signal,
        })
      ).data,
    enabled: Boolean(orgId) && canReview,
    retry: false,
  })
  const patchState = useSectionQueryState(patches)
  const appealState = useSectionQueryState(appeals)
  const myAppealState = useSectionQueryState(myAppeals)
  // Each source keeps its own state, so one slow or failed source never hides the others.
  const queries = useMemo(
    () => ({
      profile: pending.profileQueries,
      workload: [pending.capacity, ...pending.workloadQueries],
      collab: collabOn ? [pending.capacity, patchState] : [pending.capacity],
      appeal: isOrgAdmin
        ? [appealState]
        : orgId
          ? [myAppealState]
          : EMPTY_QUERIES,
    }),
    [
      pending.capacity,
      pending.profileQueries,
      pending.workloadQueries,
      patchState,
      collabOn,
      appealState,
      myAppealState,
      isOrgAdmin,
      orgId,
    ],
  )
  const rows = useMemo(
    () =>
      buildApprovalRows({
        profiles: pending.profileData?.data,
        workloads: pending.pendingWorkloads,
        patches: collabOn ? patches.data : undefined,
        appeals: isOrgAdmin ? appeals.data : undefined,
        employeeId,
      }),
    [
      pending.profileData?.data,
      pending.pendingWorkloads,
      collabOn,
      patches.data,
      appeals.data,
      isOrgAdmin,
      employeeId,
    ],
  )
  const myAppealsList = useMemo(
    () => (isOrgAdmin ? [] : (myAppeals.data ?? [])),
    [isOrgAdmin, myAppeals.data],
  )
  const myOpenAppealsCount = useMemo(
    () => myAppealsList.filter((a) => a.status === "open").length,
    [myAppealsList],
  )
  const myAppealsStatus: "loading" | "error" | "ready" =
    !isOrgAdmin && orgId && myAppeals.data === undefined
      ? myAppeals.isError
        ? "error"
        : myAppeals.isPending
          ? "loading"
          : "ready"
      : "ready"
  return {
    rows,
    counts: useMemo(() => summarizeRows(rows), [rows]),
    queries,
    delegates: delegations.data?.auto_delegates ?? [],
    myAppeals: myAppealsList,
    myOpenAppealsCount,
    myAppealsStatus,
    isOrgAdmin,
  }
}
