import {
  MutationCache,
  type Query,
  QueryCache,
  QueryClient,
} from "@tanstack/react-query"

// Exclude currentUser so LanguageSwitch does not race with a stale /users/me refetch before PATCH completes.
const isRefreshedOnLocaleChange = (query: Query) =>
  query.queryKey[0] !== "currentUser"

/** Build a QueryClient whose active queries refresh immediately on locale change. */
export function createLocaleQueryClient(onError: (error: Error) => void): {
  queryClient: QueryClient
  refreshForLocaleChange: () => void
} {
  const queryClient = new QueryClient({
    queryCache: new QueryCache({ onError }),
    mutationCache: new MutationCache({ onError }),
  })

  const refreshForLocaleChange = () => {
    for (const query of queryClient.getQueryCache().getAll()) {
      if (!isRefreshedOnLocaleChange(query)) continue
      if (
        query.state.fetchStatus === "fetching" &&
        query.state.data === undefined &&
        query.isActive() &&
        !query.isDisabled() &&
        !query.isStatic()
      ) {
        // TanStack Query's refetchQueries only cancels when data !== undefined; cancel silently so invalidateQueries starts a fresh request immediately.
        void query.cancel({ silent: true })
      }
    }
    void queryClient.invalidateQueries({
      predicate: isRefreshedOnLocaleChange,
    })
  }

  return { queryClient, refreshForLocaleChange }
}
