import { equal } from "node:assert/strict"
import { spawnSync } from "node:child_process"
import path from "node:path"
import { test } from "node:test"
import i18n from "@/i18n"
import {
  foldedStatusCards,
  previewHistoryLabel,
  requestCardHistory,
} from "./requestCards"

const preview = {
  type: "preview_card",
  request_id: "request",
  revision: 2,
  items: [],
  actions: [
    { action: "confirm_submit", request_id: "request", revision: 2 } as const,
  ],
} as const

test("request history matches only cards with the same request ID", () => {
  const active = { ...preview, items: [], actions: [...preview.actions] }
  const older = { ...active, revision: 1 }
  const unrelated = { ...active, request_id: "unrelated" }
  const status = {
    type: "status_card" as const,
    id: preview.request_id,
    status: "pending_review",
    revision: 3,
    items: [],
    actions: [],
  }
  const history = requestCardHistory([older, unrelated, active, status])
  equal(previewHistoryLabel(older, history.get(older)), "已过期")
  equal(previewHistoryLabel(active, history.get(active)), "已提交")
  equal(previewHistoryLabel(unrelated, history.get(unrelated)), undefined)
  equal(history.has(status), false)

  const refreshed = { ...status }
  const withdrawn = { ...status, status: "withdrawn", revision: 4 }
  const afterWithdrawal = requestCardHistory([
    active,
    status,
    refreshed,
    withdrawn,
  ])
  equal(afterWithdrawal.get(status), withdrawn)
  equal(previewHistoryLabel(active, afterWithdrawal.get(active)), "已撤回")
  const folded = foldedStatusCards([
    older,
    unrelated,
    active,
    status,
    withdrawn,
  ])
  equal(folded.has(status), true)
  equal(folded.has(withdrawn), true)
  equal(folded.has(active), false)
})

test("a server-invalidated preview has a label even without a later card", () => {
  const invalidated = { ...preview, items: [], actions: [] }
  equal(previewHistoryLabel(invalidated, undefined), "已过期")
})

test("previewHistoryLabel switches with active i18n locale", async () => {
  const status = {
    type: "status_card" as const,
    id: preview.request_id,
    status: "pending_review",
    revision: 3,
    items: [],
    actions: [],
  }
  const previous = i18n.language
  await i18n.changeLanguage("en")
  try {
    const active = { ...preview, items: [], actions: [...preview.actions] }
    equal(previewHistoryLabel(active, status), "Submitted")
    equal(previewHistoryLabel({ ...active, actions: [] }, undefined), "Expired")
  } finally {
    await i18n.changeLanguage(previous)
  }
})

test("BotMessage renders retired fallback without throwing for legacy feasibility_card and project_draft_card", () => {
  const frontendDir = path.resolve(import.meta.dirname, "../../..")
  const script = `
    import { mock } from "bun:test"
    import { equal } from "node:assert/strict"
    import { createElement } from "react"
    import { renderToStaticMarkup } from "react-dom/server"

    const i18n = (await import("./src/i18n/index.ts")).default
    await i18n.changeLanguage("en")
    mock.module("react-i18next", () => ({
      useTranslation: () => ({ t: (k) => i18n.t(k) }),
    }))
    mock.module("@tanstack/react-router", () => ({
      Link: ({ children }) => createElement("a", null, children),
    }))

    const { BotMessage } = await import("./src/components/Bot/BotMessage.tsx")
    for (const type of ["feasibility_card", "project_draft_card"]) {
      const html = renderToStaticMarkup(
        createElement(BotMessage, {
          message: { type },
          disabled: false,
          onAction: () => {},
        }),
      )
      equal(
        html.replaceAll("&amp;", "&").includes(i18n.t("bot.legacyCardRetired")),
        true,
      )
    }
  `
  const result = spawnSync(process.execPath, ["-e", script], {
    cwd: frontendDir,
    encoding: "utf8",
  })
  equal(result.status, 0, result.stderr || result.stdout)
})
