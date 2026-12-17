import { useQueryClient } from "@tanstack/react-query"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { ApprovalRowDrawer } from "@/components/Reviews/ApprovalRowDrawer"
import { Button } from "@/components/ui/button"
import { useOrg } from "@/hooks/useOrg"
import { useApprovalWorkbench } from "@/hooks/usePendingApprovals"

/**
 * Opens the shared 420px review drawer for a pending request from the inbox.
 * The row comes from the same queue as /reviews, so a viewer without approval
 * rights, or a request someone else already decided, gets no button.
 */
export function InboxReviewDrawer({
  orgId,
  rowKey,
  onDecided,
}: {
  orgId: string
  rowKey: string
  /** Called once the decision was saved, before the queue refreshes. */
  onDecided: () => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const { roles } = useOrg()
  const queue = useApprovalWorkbench()
  const [open, setOpen] = useState(false)
  const row = queue.rows.find((r) => r.key === rowKey)
  if (!row) return null
  return (
    <>
      <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
        {t("inbox.approvalDetail.openDrawer")}
      </Button>
      <ApprovalRowDrawer
        row={open ? row : null}
        orgId={orgId}
        revocable={roles.includes("org_admin") ? "admin" : "request"}
        onClose={() => setOpen(false)}
        onDecided={() => {
          setOpen(false)
          onDecided()
          void client.invalidateQueries()
        }}
      />
    </>
  )
}
