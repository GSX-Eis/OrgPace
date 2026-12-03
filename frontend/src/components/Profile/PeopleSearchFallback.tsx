import { hashKey, useQuery } from "@tanstack/react-query"
import { Link } from "@tanstack/react-router"
import { useState } from "react"
import { useTranslation } from "react-i18next"
import {
  CapabilitiesService,
  type OrganizationPublic,
  OrgsService,
  PeopleSearchService,
  type peopleSearchSearchPeopleData,
} from "@/client"
import { timezoneLabel } from "@/components/Admin/OrganizationTimezoneSettings"
import { SetupError } from "@/components/Setup/SetupError"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { record } from "./fields"
import { LevelBadge } from "./LevelBadge"
import { labels } from "./labels"
import { StatusBadge } from "./StatusBadge"

type Filters = peopleSearchSearchPeopleData["query"]

export type EmployeeFilterField = NonNullable<
  OrganizationPublic["employee_fields"]
>[number]

export const EMPLOYEE_FILTER_FIELDS: readonly EmployeeFilterField[] = [
  "job_family",
  "work_location",
  "hire_date",
]

export const INITIAL_PEOPLE_SEARCH_FILTERS: Filters = { capability_key: "" }

const statuses = ["confirmed", "tentative", "disputed"] as const
const pageSize = 50

export function visibleEmployeeFilterFields(
  employeeFields?: ReadonlyArray<EmployeeFilterField>,
): EmployeeFilterField[] {
  if (!employeeFields?.length) return []
  const enabled = new Set(employeeFields)
  return EMPLOYEE_FILTER_FIELDS.filter((field) => enabled.has(field))
}

export function applyPeopleSearchFilterChange(
  current: Filters,
  key: keyof Filters,
  value: string | boolean | Filters["statuses"] | undefined,
): Filters {
  if (key === "capability_key") {
    return {
      ...current,
      capability_key: typeof value === "string" ? value : "",
      minimum_level: undefined,
      include_ungraded: undefined,
    }
  }
  if (key === "minimum_level") {
    const nextLevel = typeof value === "string" && value ? value : undefined
    return {
      ...current,
      minimum_level: nextLevel,
      include_ungraded: nextLevel ? current.include_ungraded : undefined,
    }
  }
  if (key === "include_ungraded") {
    return {
      ...current,
      include_ungraded:
        current.minimum_level && value === true ? true : undefined,
    }
  }
  return { ...current, [key]: value || undefined }
}

export function buildPeopleSearchQuery(
  filters: Filters,
  employeeFields?: ReadonlyArray<EmployeeFilterField>,
  skip = 0,
  limit = pageSize,
): Filters {
  const enabled = new Set(visibleEmployeeFilterFields(employeeFields))
  const trim = (val?: string | null) => val?.trim() || undefined
  return {
    capability_key: filters.capability_key,
    minimum_level: filters.minimum_level || undefined,
    include_ungraded:
      filters.minimum_level && filters.include_ungraded ? true : undefined,
    department_id: filters.department_id || undefined,
    statuses: filters.statuses?.length ? filters.statuses : undefined,
    evidence_from: filters.evidence_from || undefined,
    evidence_to: filters.evidence_to || undefined,
    job_family: enabled.has("job_family")
      ? trim(filters.job_family)
      : undefined,
    work_location: enabled.has("work_location")
      ? trim(filters.work_location)
      : undefined,
    hire_date_from: enabled.has("hire_date")
      ? filters.hire_date_from || undefined
      : undefined,
    hire_date_to: enabled.has("hire_date")
      ? filters.hire_date_to || undefined
      : undefined,
    skip,
    limit,
  }
}

export function hasActivePeopleSearchFilters(filters: Filters): boolean {
  return Boolean(
    filters.capability_key ||
      filters.minimum_level ||
      filters.include_ungraded ||
      filters.department_id ||
      filters.statuses?.length ||
      filters.evidence_from ||
      filters.evidence_to ||
      filters.job_family?.trim() ||
      filters.work_location?.trim() ||
      filters.hire_date_from ||
      filters.hire_date_to,
  )
}

export function PeopleSearchFallback({
  orgId,
  timezone,
  initiallyOpen,
  isOrgAdmin,
  managedDepartmentIds,
  employeeFields,
}: {
  orgId: string
  timezone: string
  initiallyOpen: boolean
  isOrgAdmin: boolean
  managedDepartmentIds: string[]
  employeeFields?: OrganizationPublic["employee_fields"]
}) {
  const { t } = useTranslation()
  const [filters, setFilters] = useState<Filters>(INITIAL_PEOPLE_SEARCH_FILTERS)
  const [query, setQuery] = useState<Filters>()
  const enabledFields = visibleEmployeeFilterFields(employeeFields)
  const path = { org_id: orgId }
  const capabilities = useQuery({
    queryKey: ["capabilities", orgId],
    queryFn: async () =>
      (await CapabilitiesService.readCapabilities({ path })).data,
  })
  const departments = useQuery({
    queryKey: ["departments", orgId],
    queryFn: async () => (await OrgsService.readDepartments({ path })).data,
  })
  const results = useQuery({
    queryKey: [
      "people-search",
      orgId,
      isOrgAdmin ? "org_admin" : managedDepartmentIds,
      query,
    ],
    queryFn: async () =>
      (await PeopleSearchService.searchSearchPeople({ path, query: query! }))
        .data,
    enabled: !!query,
  })
  const rubric = capabilities.data?.data.find(
    (capability) => capability.key === filters.capability_key,
  )?.level_rubric
  const levels =
    record(rubric) && Array.isArray(rubric.levels)
      ? rubric.levels.filter(record)
      : []
  const departmentOptions = departments.data?.data.filter(
    ({ id }) => isOrgAdmin || managedDepartmentIds.includes(id),
  )
  const fields = [
    {
      key: "capability_key",
      label: t("people.findPeople.capabilityRequired"),
      options: capabilities.data?.data.map(({ key, name }) => ({
        key,
        label: name,
      })),
    },
    {
      key: "minimum_level",
      label: t("people.findPeople.minimumLevel"),
      options: levels.map(({ key, label }) => ({
        key: String(key),
        label: String(label || key),
      })),
    },
    {
      key: "department_id",
      label: t("people.findPeople.departmentWithChildren"),
      options: departmentOptions?.map(({ id, name }) => ({
        key: id,
        label: name,
      })),
    },
    {
      key: "statuses",
      label: t("people.findPeople.assessmentStatus"),
      options: statuses.map((key) => ({
        key,
        label: labels.assessment_status[key].label,
      })),
    },
  ] as const
  const timeZone = results.data?.timezone ?? timezone
  const skip = query?.skip ?? 0
  const error = capabilities.error || departments.error || results.error
  const headers = [
    t("people.findPeople.headers.name"),
    t("people.findPeople.headers.department"),
    t("people.findPeople.headers.capability"),
    t("people.findPeople.headers.level"),
    t("people.findPeople.headers.status"),
    t("people.findPeople.headers.statement"),
    t("people.findPeople.headers.evidenceCount"),
    t("people.findPeople.headers.latestEvidenceDate"),
  ]

  return (
    <details
      open={initiallyOpen}
      className="max-h-[60%] shrink-0 overflow-y-auto border-b bg-muted/20 px-4 py-3 md:px-6"
    >
      <summary className="cursor-pointer text-sm font-semibold">
        {t("people.findPeople.summary")}
      </summary>
      <p className="mt-2 text-sm text-muted-foreground">
        {t("people.findPeople.fallbackNotice")}
      </p>
      <form
        aria-label={t("people.findPeople.formAria")}
        className="mt-3 flex flex-wrap items-end gap-3"
        onSubmit={(event) => {
          event.preventDefault()
          const search = buildPeopleSearchQuery(
            filters,
            enabledFields,
            0,
            pageSize,
          )
          if (hashKey([search]) === hashKey([query])) void results.refetch()
          else setQuery(search)
        }}
      >
        {fields.map(({ key, label, options }) => (
          <div key={key} className="min-w-36 flex-1 space-y-1">
            <label
              htmlFor={`people-search-${key}`}
              className="text-xs font-medium"
            >
              {label}
            </label>
            <select
              id={`people-search-${key}`}
              className="block h-9 w-full rounded-md border bg-background px-2 text-sm disabled:opacity-50"
              value={
                (key === "statuses" ? filters.statuses?.[0] : filters[key]) ??
                ""
              }
              required={key === "capability_key"}
              disabled={key === "minimum_level" && levels.length === 0}
              onChange={(event) => {
                const value = event.target.value
                if (key === "statuses") {
                  setFilters(
                    applyPeopleSearchFilterChange(
                      filters,
                      "statuses",
                      statuses.filter((status) => status === value),
                    ),
                  )
                } else {
                  setFilters(applyPeopleSearchFilterChange(filters, key, value))
                }
              }}
            >
              <option value="">
                {key === "capability_key"
                  ? t("people.findPeople.selectCapability")
                  : t("people.findPeople.any")}
              </option>
              {options?.map((option) => (
                <option key={option.key} value={option.key}>
                  {option.label}
                </option>
              ))}
            </select>
          </div>
        ))}
        <label
          htmlFor="people-search-include_ungraded"
          className="flex h-9 items-center gap-2 text-xs font-medium select-none"
        >
          <Checkbox
            id="people-search-include_ungraded"
            checked={Boolean(filters.minimum_level && filters.include_ungraded)}
            disabled={!filters.minimum_level}
            onCheckedChange={(checked) =>
              setFilters((current) =>
                applyPeopleSearchFilterChange(
                  current,
                  "include_ungraded",
                  checked === true,
                ),
              )
            }
          />
          <span>{t("people.findPeople.includeUngraded")}</span>
        </label>
        {(["job_family", "work_location"] as const)
          .filter((field) => enabledFields.includes(field))
          .map((field) => (
            <div key={field} className="min-w-36 flex-1 space-y-1">
              <label
                htmlFor={`people-search-${field}`}
                className="text-xs font-medium"
              >
                {t(
                  field === "job_family"
                    ? "people.findPeople.jobFamily"
                    : "people.findPeople.workLocation",
                )}
              </label>
              <Input
                id={`people-search-${field}`}
                type="text"
                maxLength={50}
                placeholder={t("people.findPeople.any")}
                value={filters[field] ?? ""}
                onChange={(event) =>
                  setFilters((current) =>
                    applyPeopleSearchFilterChange(
                      current,
                      field,
                      event.target.value,
                    ),
                  )
                }
              />
            </div>
          ))}
        {enabledFields.includes("hire_date") && (
          <div className="flex flex-wrap gap-3">
            {(
              [
                ["hire_date_from", t("people.findPeople.hireDateFrom")],
                ["hire_date_to", t("people.findPeople.hireDateTo")],
              ] as const
            ).map(([key, label]) => (
              <div key={key} className="space-y-1">
                <label
                  htmlFor={`people-search-${key}`}
                  className="text-xs font-medium"
                >
                  {label}
                </label>
                <Input
                  id={`people-search-${key}`}
                  type="date"
                  value={filters[key] ?? ""}
                  onChange={(event) =>
                    setFilters((current) =>
                      applyPeopleSearchFilterChange(
                        current,
                        key,
                        event.target.value,
                      ),
                    )
                  }
                />
              </div>
            ))}
          </div>
        )}
        <fieldset className="flex flex-wrap gap-3">
          <legend className="text-xs text-muted-foreground">
            {t("people.findPeople.orgTimezonePrefix", {
              timezone: timezoneLabel(timeZone),
            })}
          </legend>
          {(
            [
              ["evidence_from", t("people.findPeople.evidenceFrom")],
              ["evidence_to", t("people.findPeople.evidenceTo")],
            ] as const
          ).map(([key, label]) => (
            <div key={key} className="space-y-1">
              <label
                htmlFor={`people-search-${key}`}
                className="text-xs font-medium"
              >
                {label}
              </label>
              <Input
                id={`people-search-${key}`}
                type="date"
                value={filters[key] ?? ""}
                onChange={(event) =>
                  setFilters((current) =>
                    applyPeopleSearchFilterChange(
                      current,
                      key,
                      event.target.value,
                    ),
                  )
                }
              />
            </div>
          ))}
        </fieldset>
        <div className="flex items-center gap-2">
          <Button
            type="submit"
            disabled={!filters.capability_key || results.isFetching}
          >
            {t("people.findPeople.search")}
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={!hasActivePeopleSearchFilters(filters) && !query}
            onClick={() => {
              setFilters(INITIAL_PEOPLE_SEARCH_FILTERS)
              setQuery(undefined)
            }}
          >
            {t("people.findPeople.resetFilters")}
          </Button>
        </div>
      </form>
      {error && (
        <div className="mt-3 space-y-2">
          <SetupError error={error} />
          <Button
            variant="outline"
            onClick={() => {
              if (capabilities.isError) void capabilities.refetch()
              if (departments.isError) void departments.refetch()
              if (results.isError) void results.refetch()
            }}
          >
            {t("people.findPeople.retry")}
          </Button>
        </div>
      )}
      {results.isFetching && (
        <p role="status" className="mt-3 text-sm">
          {t("people.findPeople.searching")}
        </p>
      )}
      {results.data && (
        <section
          aria-label={t("people.findPeople.resultsAria")}
          className="mt-3 space-y-2"
        >
          <p role="status" className="text-sm text-muted-foreground">
            {t("people.findPeople.foundCount", { count: results.data.count })}
          </p>
          {results.data.data.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              {t("people.findPeople.emptyHint")}
            </p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  {headers.map((label) => (
                    <TableHead key={label}>{label}</TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {results.data.data.map((row) => (
                  <TableRow key={row.employee_id}>
                    <TableCell>
                      <Link
                        className="font-medium text-primary underline-offset-4 hover:underline"
                        to="/employees/$employeeId"
                        params={{ employeeId: row.employee_id }}
                      >
                        {row.display_name}
                      </Link>
                    </TableCell>
                    <TableCell>{row.department_name || "—"}</TableCell>
                    <TableCell>{row.capability_name}</TableCell>
                    <TableCell>
                      <LevelBadge
                        rubric={
                          capabilities.data?.data.find(
                            (capability) =>
                              capability.key === row.capability_key,
                          )?.level_rubric
                        }
                        level={row.level}
                        fallbackLabel={row.level_name}
                      />
                    </TableCell>
                    <TableCell>
                      <StatusBadge
                        kind="assessment_status"
                        value={row.status}
                      />
                    </TableCell>
                    <TableCell className="min-w-48 whitespace-normal">
                      {row.statement}
                    </TableCell>
                    <TableCell>{row.evidence_count}</TableCell>
                    <TableCell>{row.latest_evidence_date ?? "—"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
          {query && results.data.count > pageSize && (
            <div className="flex justify-end gap-2">
              <Button
                variant="outline"
                size="sm"
                disabled={skip === 0}
                onClick={() => setQuery({ ...query, skip: skip - pageSize })}
              >
                {t("people.findPeople.prevPage")}
              </Button>
              <Button
                variant="outline"
                size="sm"
                disabled={skip + pageSize >= results.data.count}
                onClick={() => setQuery({ ...query, skip: skip + pageSize })}
              >
                {t("people.findPeople.nextPage")}
              </Button>
            </div>
          )}
        </section>
      )}
    </details>
  )
}
