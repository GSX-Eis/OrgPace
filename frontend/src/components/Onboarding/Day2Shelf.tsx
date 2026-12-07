import { Link } from "@tanstack/react-router"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { SectionCard } from "@/components/Common/WorkbenchPrimitives"
import { Badge } from "@/components/ui/badge"

const CARD =
  "block rounded-lg border border-surface-border bg-surface-muted/60 p-3 text-left transition-colors hover:border-primary/50 hover:bg-surface"

export function Day2Shelf() {
  const { t } = useTranslation()
  const [mcpOpen, setMcpOpen] = useState(false)
  const card = (key: string) => (
    <>
      <strong className="block text-xs font-semibold text-foreground">
        {t(`setup.onboarding.day2.${key}Title`)}
      </strong>
      <span className="mt-1 block text-xs leading-relaxed text-muted-foreground">
        {t(`setup.onboarding.day2.${key}Desc`)}
      </span>
    </>
  )
  return (
    <SectionCard
      aria-label={t("setup.onboarding.day2.aria")}
      className="space-y-3 border-dashed"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="secondary">{t("setup.onboarding.day2.badge")}</Badge>
          <span className="text-sm font-semibold">
            {t("setup.onboarding.day2.heading")}
          </span>
        </div>
        <span className="text-xs text-muted-foreground">
          {t("setup.onboarding.day2.hint")}
        </span>
      </div>
      <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
        <Link to="/admin/data-ai" search={{ tab: "sources" }} className={CARD}>
          {card("sources")}
        </Link>
        <Link to="/admin/data-ai" search={{ tab: "im" }} className={CARD}>
          {card("im")}
        </Link>
        <button
          type="button"
          onClick={() => setMcpOpen((v) => !v)}
          aria-expanded={mcpOpen}
          className={CARD}
        >
          {card("mcp")}
        </button>
        <Link to="/admin/rules" search={{ tab: "capacity" }} className={CARD}>
          {card("capacity")}
        </Link>
      </div>
      {mcpOpen && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-surface-border bg-surface-muted px-3 py-2 text-xs text-muted-foreground"
        >
          <span>{t("setup.onboarding.day2.mcpHint")}</span>
          <Link
            to="/settings"
            search={{ section: "integrations" }}
            className="font-medium text-primary underline"
          >
            {t("setup.onboarding.day2.mcpLink")}
          </Link>
        </div>
      )}
    </SectionCard>
  )
}
