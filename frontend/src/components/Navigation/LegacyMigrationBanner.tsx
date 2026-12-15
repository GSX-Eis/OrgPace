import { useLocation } from "@tanstack/react-router"
import { ArrowRight, Check, Copy, X } from "lucide-react"
import { useEffect, useState } from "react"
import { useTranslation } from "react-i18next"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  findLegacyAdminRedirect,
  LEGACY_ADMIN_SUNSET_DATE,
} from "@/lib/legacyAdminRedirects"

export function LegacyMigrationBanner() {
  const { t } = useTranslation()
  const location = useLocation()
  const migratedFrom = location.state.migratedFrom
  const canonicalPath = `${location.pathname}${location.searchStr}`
  const bannerKey = migratedFrom ? `${migratedFrom}=>${canonicalPath}` : ""
  const [dismissedKey, setDismissedKey] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    if (!copied) return
    const timer = window.setTimeout(() => setCopied(false), 2000)
    return () => window.clearTimeout(timer)
  }, [copied])

  if (!migratedFrom || dismissedKey === bannerKey) return null

  const entry = findLegacyAdminRedirect(migratedFrom)
  const space =
    entry?.space ??
    (location.pathname.startsWith("/admin/") ? "admin" : "daily")

  const handleCopy = async () => {
    try {
      await navigator.clipboard?.writeText(window.location.href)
      setCopied(true)
    } catch {
      setCopied(false)
    }
  }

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
            space === "admin"
              ? "border-amber-600/40 bg-amber-500/15 text-amber-800 dark:text-amber-200"
              : "border-primary/30 bg-primary/10 text-primary"
          }
        >
          {space === "admin"
            ? t("people.legacyMigration.spaceAdmin")
            : t("people.legacyMigration.spaceDaily")}
        </Badge>
        <span
          data-testid="legacy-migration-paths"
          className="inline-flex flex-wrap items-center gap-1 font-mono"
        >
          <span>{migratedFrom}</span>
          <ArrowRight className="size-3 shrink-0" aria-hidden="true" />
          <span className="font-semibold">{canonicalPath}</span>
        </span>
        <span className="text-muted-foreground">
          {t("people.legacyMigration.sunsetNotice", {
            date: LEGACY_ADMIN_SUNSET_DATE,
          })}
        </span>
      </div>
      <div className="flex shrink-0 items-center gap-1">
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="h-7 gap-1 px-2 text-xs"
          onClick={handleCopy}
        >
          {copied ? (
            <Check className="size-3.5" aria-hidden="true" />
          ) : (
            <Copy className="size-3.5" aria-hidden="true" />
          )}
          {copied
            ? t("people.legacyMigration.copied")
            : t("people.legacyMigration.copyLink")}
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="size-7"
          aria-label={t("people.legacyMigration.dismiss")}
          onClick={() => setDismissedKey(bannerKey)}
        >
          <X className="size-3.5" aria-hidden="true" />
        </Button>
      </div>
    </div>
  )
}
