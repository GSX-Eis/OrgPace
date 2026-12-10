import { Search, X, Zap } from "lucide-react"
import { useEffect } from "react"
import { useTranslation } from "react-i18next"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import type { CommandCenterView } from "./contextRouting"
import { currentQuarter } from "./planUtils"

const ALL_QUARTERS = "__all__"

export function CommandCenterTopbar({
  activeView,
  quarter,
  quarters = [currentQuarter()],
  onQuarterChange,
  searchQuery = "",
  onSearchQueryChange,
  contextChip = null,
  onClearContext,
  onSwitchView,
  pendingSuggestionCount = 0,
  onAgentClick,
}: {
  activeView: CommandCenterView
  quarter?: string
  quarters?: readonly string[]
  onQuarterChange?: (next?: string) => void
  searchQuery?: string
  onSearchQueryChange?: (next: string) => void
  contextChip?: { kind: "goal" | "project"; id: string; label: string } | null
  onClearContext?: () => void
  onSwitchView: (view: CommandCenterView) => void
  pendingSuggestionCount?: number
  onAgentClick?: () => void
}) {
  const { t } = useTranslation()
  const opts =
    quarter && !quarters.includes(quarter) ? [quarter, ...quarters] : quarters
  useEffect(() => {
    if (activeView !== "collab") return
    try {
      sessionStorage.setItem("orgpace:cc:lastView", "collab")
    } catch {}
  }, [activeView])

  return (
    <div
      data-testid="command-center-topbar"
      className="flex flex-wrap items-center gap-2 rounded-lg border border-surface-border bg-surface px-3 py-2"
    >
      <fieldset
        aria-label={t("collab.commandCenter.viewSwitchAria")}
        className="m-0 inline-flex rounded-md border border-surface-border bg-muted/50 p-0.5"
      >
        {(["plan", "collab"] as const).map((v) => (
          <Button
            key={v}
            type="button"
            size="sm"
            variant={activeView === v ? "default" : "ghost"}
            aria-pressed={activeView === v}
            className="h-7 px-3 text-xs"
            onClick={() => onSwitchView(v)}
          >
            {t(
              v === "plan"
                ? "collab.commandCenter.tabPlan"
                : "collab.commandCenter.tabCollab",
            )}
          </Button>
        ))}
      </fieldset>
      <Select
        value={quarter || ALL_QUARTERS}
        onValueChange={(v) =>
          onQuarterChange?.(v === ALL_QUARTERS ? undefined : v)
        }
      >
        <SelectTrigger
          size="sm"
          aria-label={t("collab.commandCenter.quarterLabel")}
          data-testid="command-center-quarter-select"
          className="h-8 w-28 text-xs"
        >
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={ALL_QUARTERS}>
            {t("collab.commandCenter.allQuarters")}
          </SelectItem>
          {opts.map((qOpt) => (
            <SelectItem key={qOpt} value={qOpt}>
              {qOpt}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <div className="relative min-w-44 max-w-xs flex-1">
        <Search
          aria-hidden="true"
          className="pointer-events-none absolute top-2 left-2.5 size-3.5 text-muted-foreground"
        />
        <Input
          type="search"
          value={searchQuery}
          onChange={(e) => onSearchQueryChange?.(e.target.value)}
          placeholder={t("collab.commandCenter.searchPlaceholder")}
          aria-label={t("collab.commandCenter.searchAria")}
          className="h-8 pl-8 text-xs"
        />
      </div>
      {contextChip && (
        <Badge
          variant="secondary"
          data-testid="command-center-context-chip"
          className="gap-1.5 border border-primary/30 bg-primary/10 px-2.5 py-1 text-xs text-primary"
        >
          <span>
            {t(
              contextChip.kind === "goal"
                ? "collab.commandCenter.filterGoalChip"
                : "collab.commandCenter.focusProjectChip",
              { label: contextChip.label },
            )}
          </span>
          {onClearContext && (
            <button
              type="button"
              aria-label={t("collab.commandCenter.clearContext")}
              className="inline-flex size-4 items-center justify-center rounded-full hover:bg-primary/20"
              onClick={onClearContext}
            >
              <X aria-hidden="true" className="size-3" />
            </button>
          )}
        </Badge>
      )}
      <Button
        type="button"
        size="sm"
        variant="outline"
        aria-label={t("collab.commandCenter.agentEntryAria")}
        className="ml-auto h-8 gap-1.5 text-xs"
        onClick={() => (onAgentClick ? onAgentClick() : onSwitchView("collab"))}
      >
        <Zap aria-hidden="true" className="size-3.5 text-primary" />
        <span>{t("collab.commandCenter.agentEntry")}</span>
        {pendingSuggestionCount > 0 && (
          <Badge variant="secondary" className="h-4 px-1.5 text-[10px]">
            {pendingSuggestionCount}
          </Badge>
        )}
      </Button>
    </div>
  )
}
