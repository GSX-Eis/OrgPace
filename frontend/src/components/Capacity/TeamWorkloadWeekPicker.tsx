import { ChevronDown } from "lucide-react"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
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
        <div className="flex items-end gap-1.5 p-1.5">
          <div className="space-y-1">
            <Label htmlFor="team-week-date" className="text-xs">
              {t("capacity.team.jumpToDate")}
            </Label>
            <Input
              id="team-week-date"
              type="date"
              value={date}
              // Menu typeahead must not swallow keystrokes typed into the date field.
              onKeyDown={(event) => event.stopPropagation()}
              onChange={(event) => setDate(event.target.value)}
            />
          </div>
          <Button
            size="sm"
            disabled={!date}
            onClick={() => {
              onPick(date)
              setOpen(false)
            }}
          >
            {t("capacity.team.jumpBtn")}
          </Button>
        </div>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
