import { equal } from "node:assert/strict"
import test from "node:test"
import {
  defaultParseSearch,
  defaultStringifySearch,
} from "@tanstack/react-router"
import {
  acceptRtTrigger,
  readRtEvent,
  shouldRunRtTrigger,
} from "./assistantSearch"

test("RT tokens survive router links and direct IM links", () => {
  for (const tok of [
    "1234567890123456",
    "123456789012e123",
    "abc123def456abcd",
    "0000000000000001",
  ]) {
    for (const raw of [
      defaultStringifySearch({ rt_event: tok }),
      `?rt_event=${tok}`,
    ]) {
      const p = (defaultParseSearch(raw) as Record<string, unknown>).rt_event
      equal(readRtEvent(p, raw), tok)
    }
  }
})

test("RT trigger lifecycle rejects stale scope, empty session, duplicate nonce, busy", () => {
  const [sA, sB] = ["o1|bot:1|g1|t1", "o1|adm:1|g1|t1"]
  const t = { text: "go", nonce: 2, scope: sA }
  const run = (c: Parameters<typeof shouldRunRtTrigger>[1]) =>
    shouldRunRtTrigger(t, c)
  equal(run({ scope: sA, lastNonce: 1, sessionId: "s1", busy: false }), true)
  for (const c of [
    { scope: sB, lastNonce: 0, sessionId: "s2", busy: false },
    { scope: undefined, lastNonce: 0, sessionId: "s1", busy: false },
    { scope: sA, lastNonce: 2, sessionId: "s1", busy: false },
    { scope: sA, lastNonce: 1, sessionId: undefined, busy: false },
    { scope: sA, lastNonce: 1, sessionId: "s1", busy: true },
  ])
    equal(run(c), false)
})

test("a busy click is discarded rather than queued", () => {
  const click = { text: "B", nonce: 1, scope: "o|bot|B|x" }
  const accepted = acceptRtTrigger(click, { busy: true, sessionId: "s1" })
  equal(accepted, undefined)
  equal(
    shouldRunRtTrigger(accepted, {
      scope: click.scope,
      lastNonce: 0,
      sessionId: "s1",
      busy: false,
    }),
    false,
  )
  equal(acceptRtTrigger(click, { busy: false, sessionId: "" }), undefined)
  const ready = acceptRtTrigger(click, { busy: false, sessionId: "s1" })
  equal(
    shouldRunRtTrigger(ready, {
      scope: click.scope,
      lastNonce: 0,
      sessionId: "s2",
      busy: false,
    }),
    false,
  )
  equal(
    shouldRunRtTrigger(ready, {
      scope: click.scope,
      lastNonce: 0,
      sessionId: "s1",
      busy: false,
    }),
    true,
  )
})
