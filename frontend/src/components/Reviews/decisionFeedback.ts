import {
  onlineManager,
  type QueryClient,
  useQueryClient,
} from "@tanstack/react-query"
import { AxiosError } from "axios"
import type { TFunction } from "i18next"
import type { PatchOut, PendingReviews, WorkloadRequestList } from "@/client"
import { capacityKeys } from "@/components/Capacity/queries"
import useCustomToast from "@/hooks/useCustomToast"
import { handleError } from "@/utils"
import { REVOKE_NOTE } from "./GateControls"

export type DecidedItem = {
  kind: "profile" | "workload" | "collab"
  id: string
}
export type DecisionVerdict = "approved" | "rejected" | "mixed"

/** Cache entries behind the queue rows, the summary cards and the sidebar badge. */
const keys = {
  profile: (orgId: string) => ["reviews", orgId] as const,
  workload: capacityKeys.workloadRequests,
  collab: (orgId: string) =>
    ["collab", orgId, "pending-for-me", "workbench"] as const,
}

/**
 * Takes a decided row out of the pending caches at once. The in-flight poll is
 * cancelled first, so a stale response cannot put the row back.
 */
export async function settleDecision(
  client: QueryClient,
  orgId: string,
  { kind, id }: DecidedItem,
  verdict: DecisionVerdict,
) {
  const queryKey = keys[kind](orgId)
  await client.cancelQueries({ queryKey, exact: true })
  if (kind === "profile")
    client.setQueryData<PendingReviews>(queryKey, (old) => {
      if (!old) return old
      const data = old.data.filter((row) => row.id !== id)
      return { ...old, data, count: data.length }
    })
  else if (kind === "collab")
    client.setQueryData<PatchOut[]>(queryKey, (old) =>
      old?.filter((patch) => patch.id !== id),
    )
  // The capacity pages also list decided requests: change the status only.
  else
    client.setQueryData<WorkloadRequestList>(
      queryKey,
      (old) =>
        old && {
          ...old,
          data: old.data.map((row) =>
            row.id === id
              ? {
                  ...row,
                  status: verdict === "approved" ? "approved" : "returned",
                }
              : row,
          ),
        },
    )
}

/** Toast copy: what was decided, on what, and only the follow-up that really exists. */
export function decisionMessage(
  t: TFunction,
  verdict: DecisionVerdict,
  subject: string,
  revocable: keyof typeof REVOKE_NOTE,
) {
  return [
    t(`reviews.feedback.${verdict}`, { subject }),
    verdict !== "rejected" && t(REVOKE_NOTE[revocable]),
    verdict !== "approved" && t("reviews.feedback.returnedNote"),
  ]
    .filter(Boolean)
    .join(" ")
}

/** Fail fast while offline so approval mutations never pause and auto-send on reconnect. */
export function assertOnline() {
  if (!onlineManager.isOnline())
    throw new AxiosError("Network Error", AxiosError.ERR_NETWORK)
}

/** Success and failure feedback shared by every drawer decision. */
export function useDecisionFeedback(orgId: string) {
  const client = useQueryClient()
  const { showSuccessToast, showErrorToast } = useCustomToast()
  return {
    /** Row out of the lists, toast, drawer closed; the server re-read runs last and unawaited. */
    async decided(
      item: DecidedItem,
      verdict: DecisionVerdict,
      message: string,
      close: () => void,
    ) {
      await settleDecision(client, orgId, item, verdict)
      showSuccessToast(message)
      close()
      void client.invalidateQueries()
    },
    /** The drawer stays open with its input; lists and counts stay as they are. */
    failed: (error: Error) => handleError.call(showErrorToast, error),
  }
}
