import type {
  AppealPublic,
  PatchOut,
  ReviewSummary,
  WorkloadRequestPublic,
} from "@/client"

export const APPROVAL_BUCKETS = [
  "all",
  "self_consent",
  "appeals",
  "delegated",
] as const
export type ApprovalBucket = (typeof APPROVAL_BUCKETS)[number]

/** Older deep links filter by item kind; they stay valid but get no card. */
export type ApprovalFilter = ApprovalBucket | "profile" | "workload"

/** Unknown `type` values fall back to the full queue. */
export const parseApprovalFilter = (v: unknown): ApprovalFilter | undefined =>
  [...APPROVAL_BUCKETS, "profile", "workload"].includes(v as string) &&
  v !== "all"
    ? (v as ApprovalFilter)
    : undefined

export type RiskKey =
  | "safe"
  | "feedback"
  | "blocked"
  | "workload"
  | "elastic"
  | "overCap"
  | "unverified"
  | "collab"
  | "critical"
  | "appeal"
  | "ownAppeal"

type Base = {
  key: string
  id: string
  risk: RiskKey
  /** Original manager when the viewer acts through the reporting line. */
  actingForName: string | null
  /** Only the server decides low-risk batch eligibility. */
  safeBatchEligible: boolean
  /** The viewer may act on the row (own appeals never). */
  decidable: boolean
  isOwnAppeal: boolean
  selfConsent: boolean
  createdAt: string | null
}
export type ApprovalRow = Base &
  (
    | { kind: "profile"; source: ReviewSummary }
    | { kind: "workload"; source: WorkloadRequestPublic }
    | { kind: "collab"; source: PatchOut }
    | { kind: "appeal"; source: AppealPublic }
  )

const REGULAR_CAP = 70

function profileRow(r: ReviewSummary): ApprovalRow {
  const safe =
    r.safe_batch_eligible === true && r.can_decide && !r.has_employee_feedback
  return {
    kind: "profile",
    source: r,
    key: `profile:${r.id}`,
    id: r.id,
    risk: safe ? "safe" : r.has_employee_feedback ? "feedback" : "blocked",
    actingForName: r.acting_for_name ?? null,
    safeBatchEligible: safe,
    decidable: r.can_decide,
    isOwnAppeal: false,
    selfConsent: false,
    createdAt: r.submitted_at,
  }
}

/** Tier by the worst week of requested plus platform load, like the 420px drawer; no baseline means unverified. */
function workloadRisk(r: WorkloadRequestPublic): RiskKey {
  const total = r.projected_max_total_percent
  if (total != null && total > 100) return "overCap"
  if (total == null || r.has_platform_baseline === false) return "unverified"
  return total > REGULAR_CAP ? "elastic" : "workload"
}

function workloadRow(r: WorkloadRequestPublic): ApprovalRow {
  const risk = workloadRisk(r)
  return {
    kind: "workload",
    source: r,
    key: `workload:${r.id}`,
    id: r.id,
    risk,
    actingForName: r.on_behalf_of_name ?? null,
    safeBatchEligible: false,
    decidable: risk !== "overCap",
    isOwnAppeal: false,
    selfConsent: false,
    createdAt: r.created_at,
  }
}

function collabRow(p: PatchOut): ApprovalRow {
  return {
    kind: "collab",
    source: p,
    key: `collab:${p.id}`,
    id: p.id,
    risk: (p.displaced_projects ?? []).some((d) => d.is_critical_path)
      ? "critical"
      : "collab",
    actingForName: p.acting_for_name ?? null,
    safeBatchEligible: false,
    decidable: true,
    isOwnAppeal: false,
    selfConsent: (p.my_pending_roles ?? []).includes("self_consent"),
    createdAt: p.created_at,
  }
}

function appealRow(a: AppealPublic, employeeId?: string | null): ApprovalRow {
  const own = Boolean(employeeId) && a.employee_id === employeeId
  return {
    kind: "appeal",
    source: a,
    key: `appeal:${a.id}`,
    id: a.id,
    risk: own ? "ownAppeal" : "appeal",
    actingForName: null,
    safeBatchEligible: false,
    decidable: !own,
    isOwnAppeal: own,
    selfConsent: false,
    createdAt: a.created_at,
  }
}

/** One queue model for profile, workload, collaboration and appeal items, oldest first. */
export function buildApprovalRows(input: {
  profiles?: readonly ReviewSummary[]
  workloads?: readonly WorkloadRequestPublic[]
  patches?: readonly PatchOut[]
  appeals?: readonly AppealPublic[]
  employeeId?: string | null
}): ApprovalRow[] {
  const rows = [
    ...(input.profiles ?? []).map(profileRow),
    ...(input.workloads ?? [])
      .filter((r) => r.status === "pending")
      .map(workloadRow),
    ...(input.patches ?? [])
      .filter((p) => p.status === "pending")
      .map(collabRow),
    ...(input.appeals ?? [])
      .filter((a) => a.status === "open")
      .map((a) => appealRow(a, input.employeeId)),
  ]
  return rows.sort(
    (a, b) =>
      (a.createdAt ?? "9999").localeCompare(b.createdAt ?? "9999") ||
      a.key.localeCompare(b.key),
  )
}

/** One safe batch holds at most this many requests. Same as `BatchApproveInput.items` max_length in the backend. */
export const SAFE_BATCH_MAX = 50

/**
 * The server allows one request per employee in a safe batch, so a 24h revoke
 * can restore the original version. A tickable row of an employee that already
 * has a ticked row is locked.
 */
export const sharesBatchEmployee = (
  row: ApprovalRow,
  rows: readonly ApprovalRow[],
  selected: ReadonlySet<string>,
) =>
  row.kind === "profile" &&
  row.safeBatchEligible &&
  !selected.has(row.key) &&
  rows.some(
    (o) =>
      o.kind === "profile" &&
      o.safeBatchEligible &&
      o.key !== row.key &&
      selected.has(o.key) &&
      o.source.subject_employee_id === row.source.subject_employee_id,
  )

export const matchesBucket = (row: ApprovalRow, bucket: ApprovalFilter) =>
  bucket === "all" ||
  bucket === row.kind ||
  (bucket === "self_consent" && row.selfConsent) ||
  (bucket === "appeals" && row.kind === "appeal") ||
  (bucket === "delegated" && row.actingForName !== null)

export function summarizeRows(rows: readonly ApprovalRow[]) {
  const count = (bucket: ApprovalBucket) =>
    rows.filter((r) => matchesBucket(r, bucket)).length
  return {
    all: rows.length,
    decidable: rows.filter((r) => r.decidable).length,
    safe: rows.filter((r) => r.safeBatchEligible).length,
    self_consent: count("self_consent"),
    appeals: count("appeals"),
    delegated: count("delegated"),
  }
}

const DAY = 86_400_000

/** Whole days an item has waited; the server sets no deadline. */
export function waitedDays(createdAt: string | null, now: number) {
  const ms = createdAt ? Date.parse(createdAt) : Number.NaN
  return Number.isNaN(ms) ? null : Math.max(0, Math.floor((now - ms) / DAY))
}
