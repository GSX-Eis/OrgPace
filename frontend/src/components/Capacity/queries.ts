import { type QueryClient, useQuery } from "@tanstack/react-query"
import { OrgsService } from "@/client"

/** Type-safe TanStack Query keys for the Capacity domain. */
export const capacityKeys = {
  all: (orgId: string) => ["capacity", orgId] as const,
  settings: (orgId?: string) => ["capacity-settings", orgId] as const,
  orgDepartments: (orgId: string) => ["org-departments", orgId] as const,
  workloadTeam: (orgId: string, fromWeek?: string) =>
    fromWeek === undefined
      ? (["capacity", orgId, "team"] as const)
      : (["capacity", orgId, "team", fromWeek] as const),
  workloadMe: (orgId: string) => ["capacity", orgId, "me"] as const,
  workloadRequests: (orgId: string) => ["capacity", orgId, "requests"] as const,
  carryOverPreview: (orgId: string, department?: string) =>
    department === undefined
      ? (["capacity", orgId, "carry-over-preview"] as const)
      : (["capacity", orgId, "carry-over-preview", department] as const),
  unavailabilityRoot: (orgId: string) =>
    ["capacity", orgId, "unavailability"] as const,
  unavailability: (
    orgId: string,
    employeeId: string,
    fromDate: string,
    toDate: string,
  ) =>
    [
      "capacity",
      orgId,
      "unavailability",
      employeeId,
      fromDate,
      toDate,
    ] as const,
  forecastPolicies: (orgId: string) =>
    ["capacity", orgId, "forecast-policies"] as const,
  forecastEvents: (orgId: string) =>
    ["capacity", orgId, "forecast-events"] as const,
} as const

/** Shared query for organization departments (used by forecast policy config). */
export function useOrgDepartments(orgId: string, enabled = true) {
  return useQuery({
    queryKey: capacityKeys.orgDepartments(orgId),
    enabled,
    queryFn: async () =>
      (await OrgsService.readDepartments({ path: { org_id: orgId } })).data
        .data,
  })
}

export function invalidateCapacityAll(client: QueryClient, orgId: string) {
  return client.invalidateQueries({ queryKey: capacityKeys.all(orgId) })
}

export function invalidateWorkloadMutation(
  client: QueryClient,
  orgId: string,
  options?: {
    inbox?: boolean
    unavailability?: boolean
    forecastConfig?: boolean
  },
) {
  const keys: (readonly unknown[])[] = [
    capacityKeys.workloadTeam(orgId),
    capacityKeys.workloadMe(orgId),
    capacityKeys.workloadRequests(orgId),
    capacityKeys.carryOverPreview(orgId),
  ]
  if (options?.unavailability) keys.push(capacityKeys.unavailabilityRoot(orgId))
  if (options?.forecastConfig) {
    keys.push(
      capacityKeys.forecastPolicies(orgId),
      capacityKeys.forecastEvents(orgId),
    )
  }
  if (options?.inbox) keys.push(["inbox", orgId])
  return Promise.all(
    keys.map((queryKey) => client.invalidateQueries({ queryKey })),
  )
}
