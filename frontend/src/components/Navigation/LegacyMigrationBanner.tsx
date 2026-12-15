import { useLocation } from "@tanstack/react-router"
import { ArrowRight, Check, Copy, X } from "lucide-react"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { useCopyToClipboard } from "@/hooks/useCopyToClipboard"
import { useOrg } from "@/hooks/useOrg"
import {
  LEGACY_ADMIN_SUNSET_DATE,
  resolveLegacyMigrationLink,
} from "@/lib/legacyAdminRedirects"

export function LegacyMigrationBanner() {
  const { t } = useTranslation()
  const { roles } = useOrg()
  const { pathname, searchStr, state } = useLocation()
  const migratedFrom = state.migratedFrom
  const [dismissedKey, setDismissedKey] = useState<string | null>(null)
  const [copiedText, copy] = useCopyToClipboard()
  const [copyFailedKey, setCopyFailedKey] = useState<string | null>(null)
  if (!migratedFrom) return null

  const resolved = resolveLegacyMigrationLink({
    migratedFrom,
    pathname,
    searchStr,
    origin: typeof window !== "undefined" ? window.location.origin : "",
    isAdmin: roles.includes("org_admin"),
  })
  const key = `${migratedFrom}=>${resolved.displayCanonicalPath}`
  if (dismissedKey === key) return null

  const copied = copiedText === resolved.copyHref
  const CopyIcon = copied ? Check : Copy

  return (
    <div
      role="status"
      data-testid="legacy-migration-banner"
      className="flex flex-wrap items-center justify-between gap-2 border-b border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-foreground md:px-4"
    >
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <Badge
          variant="outline"
          data-testid="legacy-migration-space"
          className={
            resolved.space === "admin"
              ? "border-amber-600/40 bg-amber-500/15 text-amber-800 dark:text-amber-200"
              : "border-primary/30 bg-primary/10 text-primary"
          }
        >
          {t(
            resolved.space === "admin"
              ? "people.legacyMigration.spaceAdmin"
              : "people.legacyMigration.spaceDaily",
          )}
        </Badge>
        <span
          data-testid="legacy-migration-paths"
          className="inline-flex flex-wrap items-center gap-1 font-mono"
        >
          <span>{migratedFrom}</span>
          <ArrowRight className="size-3 shrink-0" aria-hidden="true" />
          <span className="font-semibold">{resolved.displayCanonicalPath}</span>
        </span>
        <span className="text-muted-foreground">
          {t("people.legacyMigration.sunsetNotice", {
            date: LEGACY_ADMIN_SUNSET_DATE,
          })}
        </span>
        {copyFailedKey === key && (
          <span
            data-testid="legacy-migration-copy-fallback"
            className="text-amber-800 dark:text-amber-200"
          >
            {resolved.fallbackDisplayHref ? (
              <>
                {t("people.legacyMigration.copyFailed")}{" "}
                <code className="font-mono underline">
                  {resolved.fallbackDisplayHref}
                </code>
              </>
            ) : (
              t("people.legacyMigration.copyFailedAddressBar")
            )}
          </span>
        )}
      </div>
      <div className="flex shrink-0 items-center gap-1">
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="h-7 gap-1 px-2 text-xs"
          onClick={async () =>
            setCopyFailedKey((await copy(resolved.copyHref)) ? null : key)
          }
        >
          <CopyIcon className="size-3.5" aria-hidden="true" />
          {t(
            copied
              ? "people.legacyMigration.copied"
              : "people.legacyMigration.copyLink",
          )}
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="size-7"
          aria-label={t("people.legacyMigration.dismiss")}
          onClick={() => setDismissedKey(key)}
        >
          <X className="size-3.5" aria-hidden="true" />
        </Button>
      </div>
    </div>
  )
}
