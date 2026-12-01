import { equal } from "node:assert/strict"
import test from "node:test"
import {
  defaultParseSearch,
  defaultStringifySearch,
} from "@tanstack/react-router"
import { readRtEvent, shouldRunRtTrigger } from "./assistantSearch"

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
