import type { TFunction } from "i18next"
import { useTranslation } from "react-i18next"
import type { InboxKind, InboxPublic } from "@/client"
import { cn } from "@/lib/utils"
import { inboxTrack } from "./inboxTarget"

export const inboxKinds: InboxKind[] = [
  "capacity",
  "profile_edited",
  "initial_review",
  "question",
  "submitted",
  "status_changed",
  "admin_todos",
  "dictionary_changed",
  "review_requested",
  "decided",
]

export function kindLabel(kind: InboxKind, t: TFunction) {
  return t(`inbox.kinds.${kind}`)
}

export function KindBadge({ kind }: { kind: InboxKind }) {
  const { t } = useTranslation()
  return (
    <span
      className={cn(
        "rounded-full border px-2 py-0.5 text-xs leading-none",
        kind === "question" || kind === "initial_review"
          ? "border-primary/20 bg-primary/10 text-primary"
          : "border-surface-border bg-muted text-muted-foreground",
      )}
    >
      {kindLabel(kind, t)}
    </span>
  )
}

/** Tells approvals, self confirmation and collaboration work from read-only notices. */
export function TrackBadge({
  item,
}: {
  item: Pick<InboxPublic, "kind" | "target_type" | "done_at">
}) {
  const { t } = useTranslation()
  const track = inboxTrack(item)
  if (track === "notice") return null
  return (
    <span
      data-track={track}
      className={cn(
        "rounded-full border px-2 py-0.5 text-xs leading-none",
        track === "self_consent"
          ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
          : "border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300",
      )}
    >
      {t(`inbox.track.${track}`)}
    </span>
  )
}
