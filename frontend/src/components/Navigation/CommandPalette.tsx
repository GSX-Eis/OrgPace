import { useQuery } from "@tanstack/react-query"
import { useNavigate } from "@tanstack/react-router"
import { Search, ShieldAlert } from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { useTranslation } from "react-i18next"
import { CapacityService, EmployeesService } from "@/client"
import { useCapacitySettings } from "@/components/Capacity/shared"
import {
  employeeMatchCount,
  gotoStep,
  isImeEvent,
  isPeopleSettled,
  type LegacyHit,
  matchEntries,
  matchLegacy,
  matchRedactedSummaries,
  type PaletteEntry,
  resolvePaletteRole,
  shouldShowRedactedCard,
  visibleEntries,
  workloadBadge,
} from "@/components/Navigation/commandPaletteModel"
import {
  CMDK_OPEN_EVENT,
  resolveCanPlan,
} from "@/components/Sidebar/SpacePanel"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog"
import { useOrg } from "@/hooks/useOrg"
import { usePendingApprovals } from "@/hooks/usePendingApprovals"
import { cn } from "@/lib/utils"

type Row = {
  id: string
  label: string
  sub?: string
  href?: string
  migratedFrom?: string
  tag?: string
}

export function CommandPalette() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { org, roles, employeeId, managedDepartmentIds } = useOrg()
  const role = resolvePaletteRole(roles)
  const manages = role !== "employee"
  const canPlan = resolveCanPlan(
    useCapacitySettings(org?.id).data?.enabled,
    employeeId,
    manages,
  )
  const { totalCount: pending } = usePendingApprovals()
  // Cached results are keyed by the caller's scope, so a role or department change never reuses them.
  const scope = [org?.id, role, employeeId, [...managedDepartmentIds].sort()]
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState("")
  const [debounced, setDebounced] = useState("")
  const [cursor, setCursor] = useState(0)
  const armed = useRef<number | null>(null)

  const go = useCallback(
    (href: string, migratedFrom?: string) => {
      setOpen(false)
      // Split at the first `?` only: a parameter value may itself contain one.
      const cut = href.indexOf("?")
      const to = cut < 0 ? href : href.slice(0, cut)
      const search = Object.fromEntries(
        new URLSearchParams(cut < 0 ? "" : href.slice(cut + 1)),
      )
      // Same state the legacy routes set: the migration banner and admin assistant mode carry over,
      // and an assistant link without a session starts a fresh conversation.
      const state = migratedFrom
        ? to === "/assistant" && !search.session
          ? { migratedFrom, assistantRestart: Date.now() }
          : { migratedFrom }
        : undefined
      navigate({ to, search, state } as never)
    },
    [navigate],
  )

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (
        (e.metaKey || e.ctrlKey) &&
        !e.altKey &&
        e.key.toLowerCase() === "k"
      ) {
        e.preventDefault()
        setOpen((v) => !v)
        return
      }
      // The palette input is a typing target, so G-then-X is already inert while it has focus.
      if (e.repeat) return
      const r = gotoStep(
        armed.current,
        e,
        Date.now(),
        role,
        canPlan,
        Boolean(employeeId),
      )
      armed.current = r.armedAt
      if (r.href) go(r.href)
    }
    const onOpen = () => setOpen(true)
    window.addEventListener("keydown", onKey)
    window.addEventListener(CMDK_OPEN_EVENT, onOpen)
    return () => {
      window.removeEventListener("keydown", onKey)
      window.removeEventListener(CMDK_OPEN_EVENT, onOpen)
    }
  }, [role, canPlan, employeeId, go])

  // Every close path (Esc, overlay, Ctrl+K) clears the query, so reopening never shows a held result.
  useEffect(() => {
    if (!open) {
      setQuery("")
      setCursor(0)
    }
  }, [open])

  useEffect(() => {
    const id = setTimeout(() => setDebounced(query.trim()), 250)
    return () => clearTimeout(id)
  }, [query])

  const people = useQuery({
    queryKey: ["cmdk", "employees", ...scope, debounced],
    queryFn: async () =>
      (
        await EmployeesService.readEmployees({
          path: { org_id: org!.id },
          query: { q: debounced, limit: 5 },
        })
      ).data,
    enabled: open && Boolean(org && debounced),
    retry: false,
    // Never reuse an earlier result: a person moved out of the caller's scope must vanish at once.
    staleTime: 0,
    gcTime: 0,
  })
  // One request feeds both the server-redacted department cards and the managed employees' load tiers.
  const workloads = useQuery({
    queryKey: ["cmdk", "workloads", ...scope],
    queryFn: async () =>
      (
        await CapacityService.listWorkloads({
          path: { org_id: org!.id },
          query: { weeks: 1 },
        })
      ).data,
    enabled:
      open && canPlan && role === "dept_manager" && Boolean(org && debounced),
    retry: false,
    staleTime: 60_000,
  })

  const entries = useMemo(
    () => visibleEntries(role, employeeId, canPlan, pending),
    [role, employeeId, canPlan, pending],
  )
  const labelOf = (e: PaletteEntry) =>
    e.id === "dictionary"
      ? `${t(e.labelKey)}（${t("common.nav.readOnlyArchive")}）`
      : t(e.labelKey)
  const matched = matchEntries(entries, query, (e) => [
    labelOf(e),
    ...(e.keywordKeys ?? []).map((k) => t(k)),
  ])
  const legacy = matchLegacy(query, role)
  const settled = isPeopleSettled(people, debounced, query)
  const found = settled ? (people.data?.data ?? []) : []
  // Gate on the live module state: a cached aggregate must not outlive the module being switched off.
  const cards = canPlan
    ? matchRedactedSummaries(
        query,
        workloads.data?.redacted_department_summaries,
      )
    : []
  const weekOf = new Map(
    (canPlan ? (workloads.data?.data ?? []) : []).map((w) => [
      w.employee_id,
      w.weeks[0],
    ]),
  )
  const showCard = shouldShowRedactedCard({
    role,
    query,
    summaryMatches: cards.length,
    entryMatches: matched.length + legacy.length,
    employeeMatches: employeeMatchCount(settled, found.length),
  })

  const legacyRow = (h: LegacyHit): Row => ({
    id: `legacy:${h.legacyPath}`,
    label: `${h.legacyPath} → ${h.href}`,
    sub: `${t("common.nav.cmdk.legacy.space", {
      space: t(`common.nav.cmdk.legacy.spaces.${h.space}`),
    })}${h.note ? ` · ${t(`common.nav.cmdk.legacy.${h.note}`)}` : ""}`,
    href: h.selectable ? h.href : undefined,
    migratedFrom: h.migratedFrom,
    tag: t("common.nav.cmdk.legacy.check"),
  })
  const groups: { key: string; rows: Row[] }[] = [
    {
      key: "quick",
      rows: matched
        .filter((e) => e.group === "quick")
        .map((e) => ({ id: e.id, label: labelOf(e), href: e.href })),
    },
    {
      key: "employees",
      rows: found.map((e) => {
        const load = workloadBadge(weekOf.get(e.id))
        return {
          id: `emp:${e.id}`,
          label: e.display_name,
          sub: [
            e.employee_code,
            e.department?.name,
            load &&
              `${load.pct == null ? "" : `${load.pct}% `}${t(`common.nav.workloadTier.${load.tierKey}`)}`,
          ]
            .filter(Boolean)
            .join(" · "),
          href: `/employees/${e.id}`,
        }
      }),
    },
    { key: "legacy", rows: legacy.map(legacyRow) },
    {
      key: "lowFreq",
      rows: matched
        .filter((e) => e.group === "lowFreq")
        .map((e) => ({ id: e.id, label: labelOf(e), href: e.href })),
    },
  ].filter((g) => g.rows.length)
  const selectable = groups.flatMap((g) => g.rows).filter((r) => r.href)
  const active = selectable[Math.min(cursor, selectable.length - 1)]

  return (
    <Dialog
      open={open}
      onOpenChange={(v) => {
        setOpen(v)
        if (!v) {
          setQuery("")
          setCursor(0)
        }
      }}
    >
      <DialogContent
        showCloseButton={false}
        data-testid="command-palette"
        aria-describedby="cmdk-desc"
        className="top-[15%] max-h-[70dvh] translate-y-0 grid-rows-[auto_minmax(0,1fr)_auto] gap-0 overflow-hidden p-0 sm:max-w-xl"
      >
        <DialogTitle className="sr-only">
          {t("common.nav.cmdk.title")}
        </DialogTitle>
        <DialogDescription id="cmdk-desc" className="sr-only">
          {t("common.nav.cmdk.readOnlyNotice")}
        </DialogDescription>
        <div className="flex items-center gap-2 border-b px-3">
          <Search
            className="size-4 shrink-0 text-muted-foreground"
            aria-hidden
          />
          <input
            autoFocus
            role="combobox"
            aria-expanded="true"
            aria-controls="cmdk-list"
            aria-activedescendant={active ? `cmdk-${active.id}` : undefined}
            data-testid="cmdk-input"
            value={query}
            placeholder={t("common.nav.cmdkPlaceholder")}
            onChange={(e) => {
              setQuery(e.target.value)
              setCursor(0)
            }}
            onKeyDown={(e) => {
              if (isImeEvent(e)) return
              if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault()
                const n = selectable.length
                if (n)
                  setCursor(
                    (c) => (c + (e.key === "ArrowDown" ? 1 : n - 1)) % n,
                  )
              } else if (e.key === "Enter" && active?.href) {
                e.preventDefault()
                go(active.href, active.migratedFrom)
              }
            }}
            className="h-12 min-w-0 flex-1 bg-transparent text-sm outline-none"
          />
          <kbd className="rounded border px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
            ESC
          </kbd>
        </div>
        <div
          id="cmdk-list"
          role="listbox"
          className="min-h-0 flex-1 space-y-2 overflow-y-auto p-2"
        >
          {showCard && (
            <section
              data-testid="cmdk-redacted-card"
              className="rounded-md border border-amber-500/40 bg-amber-500/10 p-2.5 text-xs"
            >
              <p className="flex items-center gap-1.5 font-semibold text-amber-900 dark:text-amber-200">
                <ShieldAlert className="size-3.5" aria-hidden />
                {t("common.nav.cmdk.redacted.title")}
              </p>
              <p className="mt-1 text-amber-900/80 dark:text-amber-200/80">
                {t("common.nav.cmdk.redacted.body")}
              </p>
              {cards.map((c) => (
                <p key={c.path} className="mt-1 font-medium">
                  {c.path}
                  {c.range &&
                    ` · ${t("common.nav.cmdk.redacted.range", { range: c.range })}`}
                  {c.borrowable > 0 &&
                    ` · ${t("common.nav.cmdk.redacted.borrow", { count: c.borrowable })}`}
                </p>
              ))}
            </section>
          )}
          {groups.map((g) => (
            <div key={g.key}>
              <p className="px-2 pb-1 text-[11px] font-medium text-muted-foreground">
                {t(`common.nav.cmdk.groups.${g.key}`)}
              </p>
              {g.rows.map((r) => (
                <div
                  key={r.id}
                  id={`cmdk-${r.id}`}
                  role="option"
                  tabIndex={-1}
                  aria-selected={r === active}
                  aria-disabled={!r.href}
                  data-testid="cmdk-option"
                  data-href={r.href}
                  onClick={() => r.href && go(r.href, r.migratedFrom)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && r.href) go(r.href, r.migratedFrom)
                  }}
                  onMouseMove={() => {
                    const i = selectable.indexOf(r)
                    if (i >= 0) setCursor(i)
                  }}
                  className={cn(
                    "flex items-center gap-2 rounded-md px-2 py-1.5 text-sm",
                    r.href ? "cursor-pointer" : "cursor-default opacity-70",
                    r === active && "bg-accent",
                  )}
                >
                  <div className="min-w-0 flex-1">
                    <p className="truncate">{r.label}</p>
                    {r.sub && (
                      <p className="truncate text-xs text-muted-foreground">
                        {r.sub}
                      </p>
                    )}
                  </div>
                  {r.tag && (
                    <span className="shrink-0 rounded border px-1.5 text-[10px] text-muted-foreground">
                      {r.tag}
                    </span>
                  )}
                </div>
              ))}
            </div>
          ))}
          {!showCard && groups.length === 0 && (
            <p className="px-2 py-4 text-center text-xs text-muted-foreground">
              {t("common.nav.cmdk.empty")}
            </p>
          )}
        </div>
        <div className="space-y-0.5 border-t bg-muted/40 px-3 py-2 text-[11px] text-muted-foreground">
          <p data-testid="cmdk-role-filter">
            {t("common.nav.cmdk.roleFilter", {
              role: t(`common.nav.cmdk.roles.${role}`),
            })}
          </p>
          <p data-testid="cmdk-readonly-notice">
            {t("common.nav.cmdk.readOnlyNotice")}
          </p>
        </div>
      </DialogContent>
    </Dialog>
  )
}
