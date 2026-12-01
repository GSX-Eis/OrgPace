export type RtTriggerState = { text: string; nonce: number; scope: string }

/** Prefer unwrapped router string; fall back to raw URL only for non-string parses. */
export function readRtEvent(p: unknown, raw?: string): string | undefined {
  if (typeof p === "string" && p.length > 0) return p
  return (raw && new URLSearchParams(raw).get("rt_event")) || undefined
}

export function shouldRunRtTrigger(
  t: RtTriggerState | undefined,
  p: {
    scope?: string
    lastNonce: number
    sessionId?: string | null
    busy: boolean
  },
): t is RtTriggerState {
  return Boolean(
    t &&
      p.scope &&
      t.scope === p.scope &&
      t.nonce > p.lastNonce &&
      p.sessionId &&
      !p.busy,
  )
}
