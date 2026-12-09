import { useMutation, useQueryClient } from "@tanstack/react-query"
import {
  type ComponentProps,
  type ReactNode,
  useEffect,
  useId,
  useState,
} from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import { CollabService, type PlanDocKind, type PlanDocOut } from "@/client"
import {
  collabErrorMessage,
  collabKeys,
} from "@/components/Collab/CollabWorkbench"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"

const DOC_KINDS: readonly PlanDocKind[] = ["plan", "adr", "decision", "note"]
const areaCls =
  "block min-h-20 w-full rounded-md border border-input bg-background p-2 text-sm"

export function usePlanI18n() {
  const { t } = useTranslation()
  const tp = (k: string, o?: Record<string, unknown>) =>
    o ? t(`collab.plan.${k}`, o) : t(`collab.plan.${k}`)
  return { t, tp }
}

export function PlanField({
  label,
  area,
  ...p
}: ComponentProps<typeof Input> & { label: string; area?: boolean }) {
  const id = useId()
  return (
    <div className="space-y-1">
      <label htmlFor={id} className="block font-medium">
        {label}
      </label>
      {area ? (
        <textarea
          id={id}
          name={p.name}
          rows={4}
          defaultValue={p.defaultValue as string | undefined}
          placeholder={p.placeholder}
          className={areaCls}
        />
      ) : (
        <Input id={id} {...p} />
      )}
    </div>
  )
}

export function PlanFormDialog(p: {
  open: boolean
  onOpenChange: (o: boolean) => void
  testId: string
  title: string
  subtitle?: string | false | null
  submitLabel: string
  cancelLabel?: string
  pending?: boolean
  errMsg?: string | null
  formKey?: string
  onSubmit: (fd: FormData) => void
  children: ReactNode
}) {
  const { t } = useTranslation()
  return (
    <Dialog open={p.open} onOpenChange={(v) => !p.pending && p.onOpenChange(v)}>
      <DialogContent data-testid={p.testId}>
        {p.open && (
          <form
            key={p.formKey}
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault()
              p.onSubmit(new FormData(e.currentTarget))
            }}
          >
            <DialogHeader>
              <DialogTitle>{p.title}</DialogTitle>
              {p.subtitle && (
                <p className="text-xs text-muted-foreground">{p.subtitle}</p>
              )}
            </DialogHeader>
            <div className="space-y-3 text-xs">
              {p.children}
              {p.errMsg && (
                <p role="alert" className="text-destructive">
                  {p.errMsg}
                </p>
              )}
            </div>
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={p.pending}
                onClick={() => p.onOpenChange(false)}
              >
                {p.cancelLabel ?? t("common.actions.cancel")}
              </Button>
              <Button type="submit" disabled={p.pending}>
                {p.submitLabel}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  )
}

export function ArchiveDecisionModal(p: {
  open: boolean
  onOpenChange: (open: boolean) => void
  orgId: string
  planGoalId: string
  defaultDocKind?: PlanDocKind
  defaultTitle?: string
  defaultContent?: string
  sourceProjectId?: string | null
  sourceProjectTitle?: string | null
  onCreated?: (doc: PlanDocOut) => void
}) {
  const { t, tp } = usePlanI18n()
  const qc = useQueryClient()
  const defKind = p.defaultDocKind ?? "decision"
  const [docKind, setDocKind] = useState<PlanDocKind>(defKind)
  const [errMsg, setErrMsg] = useState<string | null>(null)
  useEffect(() => {
    if (p.open) setDocKind(defKind)
  }, [p.open, defKind])
  const mutate = useMutation({
    mutationFn: async (fd: FormData) =>
      (
        await CollabService.createPlanDoc({
          path: { org_id: p.orgId, plan_goal_id: p.planGoalId },
          body: {
            title: String(fd.get("title") ?? "").trim(),
            doc_kind: docKind,
            content: String(fd.get("content") ?? "").trim(),
            source_project_id: p.sourceProjectId ?? null,
          },
        })
      ).data,
    onSuccess: async (doc) => {
      await qc.invalidateQueries({ queryKey: collabKeys.all(p.orgId) })
      toast.success(tp("docCreated"))
      p.onCreated?.(doc)
      p.onOpenChange(false)
    },
    onError: (err) => setErrMsg(collabErrorMessage(err, t)),
  })

  return (
    <PlanFormDialog
      open={p.open}
      onOpenChange={(v) => {
        if (!v) setErrMsg(null)
        p.onOpenChange(v)
      }}
      testId="archive-decision-modal"
      title={tp(p.sourceProjectId ? "archiveModalTitle" : "newDocModalTitle")}
      subtitle={
        p.sourceProjectTitle &&
        tp("sourceProjectTag", { title: p.sourceProjectTitle })
      }
      submitLabel={tp("docSubmit")}
      pending={mutate.isPending}
      errMsg={errMsg}
      formKey={`${defKind}-${p.defaultTitle ?? ""}`}
      onSubmit={(fd) => {
        if (!String(fd.get("title") ?? "").trim())
          return setErrMsg(tp("errTitleRequired"))
        setErrMsg(null)
        mutate.mutate(fd)
      }}
    >
      <PlanField
        label={tp("docTitleLabel")}
        name="title"
        defaultValue={p.defaultTitle ?? ""}
        placeholder={tp("docTitlePlaceholder")}
        required
      />
      <div className="space-y-1">
        <span className="block font-medium">{tp("docKindLabel")}</span>
        <Select
          value={docKind}
          onValueChange={(v) => setDocKind(v as PlanDocKind)}
        >
          <SelectTrigger aria-label={tp("docKindLabel")} size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {DOC_KINDS.map((k) => (
              <SelectItem key={k} value={k}>
                {tp(`docKinds.${k}`)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <PlanField
        area
        label={tp("docContentLabel")}
        name="content"
        defaultValue={p.defaultContent ?? ""}
        placeholder={tp("docContentPlaceholder")}
      />
    </PlanFormDialog>
  )
}
