import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useNavigate } from "@tanstack/react-router"
import { AlertTriangle, Check, ChevronDown, ChevronUp, X } from "lucide-react"
import { type ReactNode, useState } from "react"
import { useTranslation } from "react-i18next"
import {
  type ChangeSetApplied,
  type ChangeSetPublic,
  type SetupMilestonePublic,
  type SetupPublic,
  SetupService,
} from "@/client"
import { OneTimeOutputCards } from "@/components/AdminAssistant/ChangeSetCard"
import { capacityKeys } from "@/components/Capacity/queries"
import { useCapacitySettings } from "@/components/Capacity/shared"
import {
  SectionCard,
  WorkspacePage,
} from "@/components/Common/WorkbenchPrimitives"
import { SetupError } from "@/components/Setup/SetupError"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { LoadingButton } from "@/components/ui/loading-button"
import { useAdminAvailability } from "@/hooks/useAdminAvailability"
import { useOrg } from "@/hooks/useOrg"
import { useSetup } from "@/hooks/useSetup"
import { cn } from "@/lib/utils"
import { Day2Shelf } from "./Day2Shelf"
import { EmbeddedAiPod } from "./EmbeddedAiPod"
import {
  type EmployeeFieldKey,
  ManualDictionaryForm,
} from "./ManualDictionaryForm"
import { ManualGovernanceForm } from "./ManualGovernanceForm"
import { ManualOrgRosterForm } from "./ManualOrgRosterForm"
import { MilestoneModelCard } from "./MilestoneModelCard"
import { OnboardingCopilot } from "./OnboardingCopilot"

export type MilestoneKey = SetupMilestonePublic["key"]
export type PodMilestoneKey = Exclude<MilestoneKey, "model">

export const NEXT_MILESTONE: Record<MilestoneKey, MilestoneKey | null> = {
  model: "capabilities",
  capabilities: "organization",
  organization: "governance",
  governance: null,
}

const CIRC = 2 * Math.PI * 26
const AMBER =
  "flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-sm text-amber-800 dark:text-amber-300"
const BADGE_CLS: Record<SetupMilestonePublic["status"], string> = {
  completed:
    "bg-emerald-500/15 text-emerald-700 hover:bg-emerald-500/15 dark:text-emerald-300",
  skipped:
    "bg-amber-500/15 text-amber-700 hover:bg-amber-500/15 dark:text-amber-300",
  pending: "",
}
const STATUS_KEY: Record<SetupMilestonePublic["status"], string> = {
  completed: "statusCompleted",
  skipped: "statusSkipped",
  pending: "statusPending",
}

export function resolveEffectiveTab(
  aiReady: boolean,
  override?: "ai" | "manual",
): "ai" | "manual" {
  return aiReady ? (override ?? "ai") : "manual"
}

export function resolveExpandedMilestone(
  milestones: ReadonlyArray<SetupMilestonePublic>,
  manualExpanded: MilestoneKey | null | undefined,
): MilestoneKey | null {
  return manualExpanded !== undefined
    ? manualExpanded
    : (milestones.find((m) => m.status === "pending")?.key ?? null)
}

export function unwrapSetupRefetch(res: {
  isError?: boolean
  error?: unknown
  data?: SetupPublic
}): SetupPublic {
  if (res.isError) throw res.error ?? new Error("Setup refresh failed")
  if (!res.data) throw new Error("Setup refresh returned empty data")
  return res.data
}

export function selectCoreSkippableStepKeys(setup?: SetupPublic): string[] {
  if (!setup) return []
  const coreKeys = new Set(setup.milestones.flatMap((m) => m.step_keys))
  return setup.steps
    .filter((s) => coreKeys.has(s.key) && s.skippable && s.status === "pending")
    .map((s) => s.key)
}

export function resolveWorkspaceDestination(
  capacityEnabled: boolean | undefined,
  opts: { employeeId?: string | null; roles: ReadonlyArray<string> },
): { to: "/collab" } | { to: "/assistant"; search: { mode: "admin" } } {
  const canPlan = Boolean(
    capacityEnabled &&
      (opts.employeeId ||
        opts.roles.includes("org_admin") ||
        opts.roles.includes("dept_manager")),
  )
  return canPlan
    ? { to: "/collab" }
    : { to: "/assistant", search: { mode: "admin" } }
}

const toErr = (e: unknown): Error =>
  e instanceof Error ? e : new Error(String(e))

export async function skipStepsProgressively({
  initialSetup,
  stepKeys,
  skipStep,
  refetchSetup,
  onSync,
}: {
  initialSetup: SetupPublic
  stepKeys: ReadonlyArray<string>
  skipStep: (key: string) => Promise<SetupPublic>
  refetchSetup: () => Promise<SetupPublic>
  onSync: (latest: SetupPublic) => void
}): Promise<{ setup: SetupPublic; failedKey?: string; error?: Error }> {
  let latest = initialSetup
  for (const key of stepKeys) {
    try {
      latest = await skipStep(key)
      onSync(latest)
    } catch (error) {
      try {
        latest = await refetchSetup()
        onSync(latest)
      } catch {
        // Keep most recent synced authoritative setup if recovery GET fails.
      }
      return { setup: latest, failedKey: key, error: toErr(error) }
    }
  }
  return { setup: latest }
}

const asSetup = (res: unknown): SetupPublic | undefined => {
  const v = res && typeof res === "object" && "data" in res ? res.data : res
  return v && typeof v === "object" && "milestones" in v && "steps" in v
    ? (v as SetupPublic)
    : undefined
}

/** Authoritative progression: advance only after GET /setup confirms status === "completed". */
export async function advanceMilestoneAfterRefresh({
  milestoneKey,
  setupBefore,
  completeStep,
  refetchSetup,
}: {
  milestoneKey: PodMilestoneKey
  setupBefore?: SetupPublic
  completeStep: (stepKey: string) => Promise<unknown>
  refetchSetup: () => Promise<SetupPublic | undefined>
}): Promise<{
  advanced: boolean
  nextExpanded?: MilestoneKey | null
  setup?: SetupPublic
  error?: Error
}> {
  const m = setupBefore?.milestones.find((x) => x.key === milestoneKey)
  const stepMap = new Map(setupBefore?.steps.map((s) => [s.key, s.status]))
  const keys = m?.step_keys ?? []
  const completedKeys = new Set<string>()
  let stepError: Error | undefined
  if (milestoneKey === "governance") {
    for (const k of keys.length ? keys : ["approval_policy"]) {
      if (stepMap.get(k) !== "completed") {
        try {
          await completeStep(k)
          completedKeys.add(k)
        } catch (err) {
          stepError = toErr(err)
          break
        }
      }
    }
  } else {
    for (const k of keys) {
      if (stepMap.get(k) === "skipped") {
        try {
          await completeStep(k)
          completedKeys.add(k)
        } catch {
          // Remaining blockers keep the milestone pending after refresh.
        }
      }
    }
  }
  let refreshed: SetupPublic | undefined
  try {
    refreshed = await refetchSetup()
  } catch (err) {
    return { advanced: false, error: stepError ?? toErr(err) }
  }
  if (stepError !== undefined)
    return { advanced: false, setup: refreshed, error: stepError }
  const current = refreshed?.milestones.find((x) => x.key === milestoneKey)
  if (
    milestoneKey !== "governance" &&
    refreshed &&
    current?.status === "completed"
  ) {
    for (const k of current.step_keys) {
      if (!completedKeys.has(k)) {
        try {
          const persisted = asSetup(await completeStep(k))
          if (persisted) refreshed = persisted
        } catch (err) {
          return { advanced: false, setup: refreshed, error: toErr(err) }
        }
      }
    }
  }
  const latest = refreshed?.milestones.find((x) => x.key === milestoneKey)
  return refreshed && latest?.status === "completed"
    ? {
        advanced: true,
        nextExpanded: NEXT_MILESTONE[milestoneKey],
        setup: refreshed,
      }
    : { advanced: false, setup: refreshed }
}

const circleCls = (status: SetupMilestonePublic["status"], open: boolean) =>
  cn(
    "grid size-7 shrink-0 place-items-center rounded-full border-2 text-xs font-bold",
    status === "completed"
      ? "border-emerald-600 bg-emerald-600 text-white"
      : status === "skipped"
        ? "border-amber-500/60 bg-amber-500/15 text-amber-700 dark:text-amber-300"
        : open
          ? "border-primary bg-primary/10 text-primary"
          : "border-surface-border text-muted-foreground",
  )

export function OnboardingLaunchpad({
  orgId,
  orgName,
  employeeFields,
  renderAiPod,
}: {
  orgId: string
  orgName: string
  employeeFields?: ReadonlyArray<EmployeeFieldKey>
  renderAiPod?: (args: {
    milestoneKey: PodMilestoneKey
    orgId: string
    onApplied: () => Promise<void>
  }) => ReactNode
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const client = useQueryClient()
  const { roles, employeeId } = useOrg()
  const setup = useSetup()
  const availability = useAdminAvailability()
  const capacity = useCapacitySettings(orgId)
  const [manualExpanded, setManualExpanded] = useState<
    MilestoneKey | null | undefined
  >(undefined)
  const [tabOverrides, setTabOverrides] = useState<
    Partial<Record<PodMilestoneKey, "ai" | "manual">>
  >({})
  const [aiBlocked, setAiBlocked] = useState<PodMilestoneKey | null>(null)
  const [syncError, setSyncError] = useState<{
    key: PodMilestoneKey
    error: Error
  } | null>(null)
  const [oneTimeOutputs, setOneTimeOutputs] = useState<{
    orgId: string
    items: NonNullable<ChangeSetApplied["one_time"]>
  } | null>(null)
  const [manualIssuedNotice, setManualIssuedNotice] = useState<{
    orgId: string
    count: number
  } | null>(null)
  const visibleOneTime =
    oneTimeOutputs?.orgId === orgId ? oneTimeOutputs.items : null
  const visibleIssuedNotice =
    manualIssuedNotice?.orgId === orgId ? manualIssuedNotice : null

  const invalidate = () =>
    Promise.all(
      [
        ["admin-overview", orgId],
        ["admin-assistant-availability", orgId],
        ["conversation-history", orgId, true],
        capacityKeys.settings(orgId),
        ["onboarding-governance", orgId],
      ].map((queryKey) => client.invalidateQueries({ queryKey })),
    )

  const runSkip = async (stepKeys: string[]) => {
    if (!setup.data) throw new Error("Setup not loaded")
    setSyncError(null)
    const res = await skipStepsProgressively({
      initialSetup: setup.data,
      stepKeys,
      skipStep: async (key) =>
        (await SetupService.skipStep({ path: { org_id: orgId, key } })).data,
      refetchSetup: async () =>
        unwrapSetupRefetch(await setup.refetch({ throwOnError: true })),
      onSync: (latest) => client.setQueryData(["setup", orgId], latest),
    })
    await invalidate()
    if (res.error !== undefined) throw res.error
    return res.setup
  }

  const skipMilestone = useMutation({
    mutationFn: (m: SetupMilestonePublic) =>
      runSkip(
        setup.data?.steps
          .filter(
            (s) =>
              m.step_keys.includes(s.key) &&
              s.skippable &&
              s.status === "pending",
          )
          .map((s) => s.key) ?? [],
      ),
    onSuccess: async (_, m) => setManualExpanded(NEXT_MILESTONE[m.key]),
  })

  const enterWorkspace = useMutation({
    mutationFn: () => runSkip(selectCoreSkippableStepKeys(setup.data)),
    onSuccess: async (latest) => {
      if (!latest.completed) return
      const freshCap =
        (await capacity.refetch()).data ??
        client.getQueryData<{ enabled?: boolean }>(
          capacityKeys.settings(orgId),
        ) ??
        capacity.data
      await navigate({
        ...resolveWorkspaceDestination(freshCap?.enabled, {
          employeeId,
          roles,
        }),
        replace: true,
      })
    },
  })

  const lt = (k: string, p?: Record<string, string | number>) =>
    p
      ? t(`setup.onboarding.launchpad.${k}`, p)
      : t(`setup.onboarding.launchpad.${k}`)

  if (setup.isPending)
    return (
      <WorkspacePage variant="form">
        <p role="status" className="text-sm text-muted-foreground">
          {lt("loading")}
        </p>
      </WorkspacePage>
    )
  if (setup.isError || !setup.data) {
    return (
      <WorkspacePage variant="form" className="space-y-3">
        <SetupError error={setup.error} />
        <Button type="button" size="sm" onClick={() => void setup.refetch()}>
          {lt("retry")}
        </Button>
      </WorkspacePage>
    )
  }

  const data = setup.data
  const milestones = data.milestones
  const doneCount = milestones.filter((m) => m.status === "completed").length
  const aiLoading = data.model_status === "completed" && availability.isPending
  const aiReady =
    data.model_status === "completed" && availability.data?.available === true
  const modelDegraded =
    data.model_status === "skipped" ||
    (data.model_status === "completed" &&
      !aiLoading &&
      availability.data?.available === false)
  const aiTabAvailable = aiReady || aiLoading
  const expandedKey = resolveExpandedMilestone(milestones, manualExpanded)

  const handleCallback = async (milestoneKey: PodMilestoneKey) => {
    setSyncError(null)
    const res = await advanceMilestoneAfterRefresh({
      milestoneKey,
      setupBefore: setup.data,
      completeStep: (key) =>
        SetupService.completeStep({ path: { org_id: orgId, key } }),
      refetchSetup: async () =>
        unwrapSetupRefetch(await setup.refetch({ throwOnError: true })),
    })
    if (res.setup) client.setQueryData(["setup", orgId], res.setup)
    await invalidate()
    if (res.error !== undefined) {
      setSyncError({ key: milestoneKey, error: res.error })
      return
    }
    if (res.advanced && res.nextExpanded !== undefined) {
      setManualExpanded(res.nextExpanded)
    }
  }

  const handlePodApplied = async (
    podKey: PodMilestoneKey,
    _changeSet: ChangeSetPublic,
    oneTime: NonNullable<ChangeSetApplied["one_time"]>,
    canAdvance: boolean,
  ) => {
    if (oneTime.length) {
      setOneTimeOutputs((prev) => ({
        orgId,
        items: [...(prev?.orgId === orgId ? prev.items : []), ...oneTime],
      }))
    }
    if (!canAdvance) {
      // Lock the active milestone before ChangeSetCard's invalidateQueries() refetches GET /setup.
      setManualExpanded(podKey)
      await invalidate()
      return
    }
    await handleCallback(podKey)
  }

  const renderPodContent = (podKey: PodMilestoneKey, tab: "ai" | "manual") => {
    if (tab === "ai" && aiTabAvailable) {
      if (renderAiPod)
        return renderAiPod({
          milestoneKey: podKey,
          orgId,
          onApplied: () => handleCallback(podKey),
        })
      return (
        <EmbeddedAiPod
          orgId={orgId}
          milestoneKey={podKey}
          onApplied={(changeSet, oneTime, canAdvance) =>
            handlePodApplied(podKey, changeSet, oneTime, canAdvance)
          }
          onSwitchToManual={() =>
            setTabOverrides((prev) => ({ ...prev, [podKey]: "manual" }))
          }
        />
      )
    }
    if (podKey === "capabilities")
      return (
        <ManualDictionaryForm
          orgId={orgId}
          initialEmployeeFields={employeeFields}
          onCompleted={() => void handleCallback("capabilities")}
        />
      )
    if (podKey === "organization")
      return (
        <ManualOrgRosterForm
          orgId={orgId}
          onAccountsIssued={(count) => setManualIssuedNotice({ orgId, count })}
          onChanged={() => void handleCallback("organization")}
        />
      )
    return (
      <ManualGovernanceForm
        orgId={orgId}
        onCompleted={() => void handleCallback("governance")}
      />
    )
  }

  return (
    <WorkspacePage variant="form" className="max-w-5xl space-y-4">
      <SectionCard className="flex flex-wrap items-center justify-between gap-5 shadow-xs">
        <div className="min-w-0 flex-1 space-y-2">
          <div className="flex flex-wrap gap-1.5">
            <Badge className="bg-primary/10 text-primary hover:bg-primary/10">
              {lt("tierP0")}
            </Badge>
            <Badge variant="secondary">{lt("tierP1")}</Badge>
            <Badge variant="outline">{lt("tierP2")}</Badge>
          </div>
          <h1 className="text-xl font-semibold tracking-tight">
            {lt("heroTitle", { org: orgName })}
          </h1>
          <p className="text-sm leading-relaxed text-muted-foreground">
            {lt("heroSubtitle")}
          </p>
          <div className="flex flex-wrap gap-2 pt-1">
            <Button
              type="button"
              size="sm"
              onClick={() =>
                setManualExpanded(
                  milestones.find((m) => m.status === "pending")?.key ??
                    "model",
                )
              }
            >
              {lt("continueButton")}
            </Button>
            <LoadingButton
              type="button"
              size="sm"
              variant="outline"
              loading={enterWorkspace.isPending}
              disabled={!data.can_enter_workspace || enterWorkspace.isPending}
              onClick={() => enterWorkspace.mutate()}
            >
              {doneCount === 4
                ? lt("enterWorkspaceDone")
                : lt("enterWorkspaceSkipRest")}
            </LoadingButton>
          </div>
          <SetupError error={enterWorkspace.error ?? skipMilestone.error} />
        </div>
        <div className="flex items-center gap-3.5 rounded-lg border border-surface-border bg-surface-muted px-4 py-3">
          <svg
            aria-hidden="true"
            viewBox="0 0 64 64"
            className="size-14 -rotate-90"
          >
            <circle
              cx="32"
              cy="32"
              r="26"
              fill="none"
              strokeWidth="6"
              className="stroke-muted"
            />
            <circle
              cx="32"
              cy="32"
              r="26"
              fill="none"
              strokeWidth="6"
              strokeLinecap="round"
              strokeDasharray={CIRC}
              strokeDashoffset={CIRC * (1 - doneCount / 4)}
              className="stroke-primary transition-[stroke-dashoffset] duration-300"
            />
          </svg>
          <div>
            <div className="text-base font-bold tabular-nums">
              {lt("ringCount", { done: doneCount })}
            </div>
            <div className="text-xs text-muted-foreground">
              {doneCount === 4
                ? lt("ringReady")
                : lt("ringRemaining", { count: 4 - doneCount })}
            </div>
          </div>
        </div>
      </SectionCard>

      {modelDegraded && (
        <div role="status" className={AMBER}>
          <span className="flex items-center gap-2 font-medium">
            <AlertTriangle className="size-4 shrink-0" aria-hidden="true" />
            {lt("degradedBanner")}
          </span>
          <Button
            type="button"
            size="sm"
            onClick={() => setManualExpanded("model")}
          >
            {lt("degradedAction")}
          </Button>
        </div>
      )}

      {visibleIssuedNotice && (
        <SectionCard className="flex items-center justify-between gap-2 border-primary/30">
          <p role="status" className="text-sm text-primary">
            {t("setup.onboarding.roster.issuedStatus", {
              count: visibleIssuedNotice.count,
            })}
          </p>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-7 shrink-0"
            aria-label={t("common.actions.close")}
            onClick={() => setManualIssuedNotice(null)}
          >
            <X className="size-4" aria-hidden="true" />
          </Button>
        </SectionCard>
      )}

      {visibleOneTime && visibleOneTime.length > 0 && (
        <SectionCard className="space-y-2 border-primary/30">
          <div className="flex items-center justify-between gap-2">
            <span className="text-sm font-semibold">
              {lt("oneTimeOutputsTitle")}
            </span>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-7"
              aria-label={t("common.actions.close")}
              onClick={() => setOneTimeOutputs(null)}
            >
              <X className="size-4" aria-hidden="true" />
            </Button>
          </div>
          <OneTimeOutputCards oneTime={visibleOneTime} />
        </SectionCard>
      )}

      <div className="space-y-3">
        {milestones.map((m, idx) => {
          const open = expandedKey === m.key
          const podKey = m.key === "model" ? null : (m.key as PodMilestoneKey)
          const tab = podKey
            ? resolveEffectiveTab(aiTabAvailable, tabOverrides[podKey])
            : "manual"
          const skippable =
            podKey !== null &&
            m.skippable &&
            m.status === "pending" &&
            data.steps.some(
              (s) =>
                m.step_keys.includes(s.key) &&
                s.skippable &&
                s.status === "pending",
            )
          return (
            <section
              key={m.key}
              aria-label={lt(`milestones.${m.key}.title`)}
              className={cn(
                "overflow-hidden rounded-xl border bg-surface transition-colors",
                open
                  ? "border-primary/40 shadow-xs"
                  : m.status === "completed"
                    ? "border-emerald-500/30"
                    : "border-surface-border",
              )}
            >
              <button
                type="button"
                aria-expanded={open}
                onClick={() => setManualExpanded(open ? null : m.key)}
                className="flex w-full items-center justify-between gap-3 px-4 py-3.5 text-left hover:bg-surface-muted/60"
              >
                <div className="flex min-w-0 items-center gap-3">
                  <span className={circleCls(m.status, open)}>
                    {m.status === "completed" ? (
                      <Check className="size-3.5" aria-hidden="true" />
                    ) : (
                      idx + 1
                    )}
                  </span>
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold">
                        {lt(`milestones.${m.key}.title`)}
                      </span>
                      <Badge variant="outline" className="text-[11px]">
                        {lt(`milestones.${m.key}.badge`)}
                      </Badge>
                    </div>
                    <p className="mt-0.5 text-xs text-muted-foreground">
                      {lt(`milestones.${m.key}.subtitle`)}
                    </p>
                  </div>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  <Badge
                    variant={m.status === "pending" ? "secondary" : "default"}
                    className={BADGE_CLS[m.status]}
                  >
                    {lt(STATUS_KEY[m.status])}
                  </Badge>
                  {open ? (
                    <ChevronUp className="size-4 text-muted-foreground" />
                  ) : (
                    <ChevronDown className="size-4 text-muted-foreground" />
                  )}
                </div>
              </button>

              {open && (
                <div className="space-y-4 border-t border-surface-border bg-surface-muted/40 p-4">
                  {m.status === "pending" && m.blockers.length > 0 && (
                    <div
                      role="status"
                      className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-xs text-amber-800 dark:text-amber-300"
                    >
                      <p className="font-medium">
                        {lt("milestoneBlockersTitle")}
                      </p>
                      <ul className="mt-1 list-disc space-y-0.5 pl-4">
                        {m.blockers.map((blocker) => (
                          <li key={blocker}>{blocker}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {m.key === "model" ? (
                    <MilestoneModelCard
                      orgId={orgId}
                      modelStatus={data.model_status}
                      onCompleted={() => {
                        setAiBlocked(null)
                        setTabOverrides({})
                        setManualExpanded("capabilities")
                      }}
                      onSkipped={() => {
                        setTabOverrides({
                          capabilities: "manual",
                          organization: "manual",
                          governance: "manual",
                        })
                        setManualExpanded("capabilities")
                      }}
                    />
                  ) : (
                    podKey && (
                      <>
                        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-surface-border pb-3">
                          <div
                            role="tablist"
                            className="inline-flex rounded-lg border border-surface-border bg-surface-muted p-0.5"
                          >
                            {(["ai", "manual"] as const).map((mode) => (
                              <button
                                key={mode}
                                type="button"
                                role="tab"
                                aria-selected={tab === mode}
                                onClick={() => {
                                  if (mode === "ai" && !aiTabAvailable) {
                                    setAiBlocked(podKey)
                                    return
                                  }
                                  setAiBlocked(null)
                                  setTabOverrides((prev) => ({
                                    ...prev,
                                    [podKey]: mode,
                                  }))
                                }}
                                className={cn(
                                  "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-semibold transition-colors",
                                  tab === mode
                                    ? mode === "ai"
                                      ? "bg-surface text-primary shadow-xs"
                                      : "bg-surface text-foreground shadow-xs"
                                    : "text-muted-foreground hover:text-foreground",
                                )}
                              >
                                {lt(mode === "ai" ? "tabAi" : "tabManual")}
                              </button>
                            ))}
                          </div>
                          {skippable && (
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              disabled={skipMilestone.isPending}
                              onClick={() => skipMilestone.mutate(m)}
                            >
                              {lt(
                                podKey === "governance"
                                  ? "skipGovernance"
                                  : "skipMilestone",
                              )}
                            </Button>
                          )}
                        </div>
                        {aiBlocked === podKey && !aiTabAvailable && (
                          <div role="alert" className={AMBER}>
                            <span className="text-xs">
                              {lt("aiRequiresModel")}
                            </span>
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              onClick={() => setManualExpanded("model")}
                            >
                              {lt("goConfigModel")}
                            </Button>
                          </div>
                        )}
                        {renderPodContent(podKey, tab)}
                        {syncError?.key === podKey && (
                          <div className={AMBER}>
                            <div className="min-w-0 flex-1 space-y-1 text-xs">
                              <p className="font-medium">{lt("syncFailed")}</p>
                              <SetupError error={syncError.error} />
                            </div>
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              onClick={() => void handleCallback(podKey)}
                            >
                              {lt("retrySync")}
                            </Button>
                          </div>
                        )}
                      </>
                    )
                  )}
                </div>
              )}
            </section>
          )
        })}
      </div>

      <Day2Shelf />
      {aiReady && (
        <OnboardingCopilot
          key={orgId}
          orgId={orgId}
          modelStatus={data.model_status}
        />
      )}
    </WorkspacePage>
  )
}
