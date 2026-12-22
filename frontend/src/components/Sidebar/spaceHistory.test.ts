import { equal } from "node:assert/strict"
import { test } from "node:test"
import { shouldShowHistory } from "./spaceHistory"

// NERE-2780 / M4: only /assistant may cap the nav groups with the history block.
test("shouldShowHistory is true only on the daily assistant page", () => {
  const cases: Array<[string, boolean, boolean]> = [
    ["daily", true, true], // /assistant
    ["daily", false, false], // /inbox, /reviews and other daily pages
    ["admin", true, false],
    ["settings", false, false],
  ]
  for (const [space, isAssistant, expected] of cases)
    equal(
      shouldShowHistory(space, isAssistant),
      expected,
      `${space}/${isAssistant}`,
    )
})
