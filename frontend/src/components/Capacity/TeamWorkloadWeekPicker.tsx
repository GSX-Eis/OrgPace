import { ChevronDown } from "lucide-react"
import { useEffect, useRef, useState } from "react"
import { useTranslation } from "react-i18next"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  MAX_WINDOW_DATE,
  MIN_WINDOW_DATE,
  toWindowMondayIso,
} from "./dateUtils"
import { weekLabel } from "./shared"

/** Jump the team window to any calendar date (the caller aligns it to its Monday). */
export function TeamWorkloadWeekPicker({
  start,
  onPick,
}: {
  start: string
  onPick: (date: string) => void
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [date, setDate] = useState("")
  const inputRef = useRef<HTMLInputElement>(null)
  useEffect(() => {
    if (!open) return
    const frame = requestAnimationFrame(() => inputRef.current?.focus())
    return () => cancelAnimationFrame(frame)
  }, [open])
  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger asChild>
        <Button
          size="sm"
          variant="outline"
          aria-label={t("capacity.team.weekPickerAria", {
            week: weekLabel(start),
          })}
        >
          {weekLabel(start)}
          <ChevronDown aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        <form
          className="flex items-end gap-1.5 p-1.5"
          // Keep typeahead and Tab inside the form; let Escape close the menu.
          onKeyDown={(event) => {
            if (event.key !== "Escape") event.stopPropagation()
          }}
          onSubmit={(event) => {
            event.preventDefault()
            if (!date || !toWindowMondayIso(date, 8)) return
            onPick(date)
            setOpen(false)
          }}
        >
          <div className="space-y-1">
            <Label htmlFor="team-week-date" className="text-xs">
              {t("capacity.team.jumpToDate")}
            </Label>
            <Input
              ref={inputRef}
              id="team-week-date"
              type="date"
              min={MIN_WINDOW_DATE}
              max={MAX_WINDOW_DATE}
              value={date}
              onChange={(event) => setDate(event.target.value)}
            />
          </div>
          <Button
            type="submit"
            size="sm"
            disabled={!date || !toWindowMondayIso(date, 8)}
          >
            {t("capacity.team.jumpBtn")}
          </Button>
        </form>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
