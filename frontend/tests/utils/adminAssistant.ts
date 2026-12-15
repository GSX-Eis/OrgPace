import { expect, type Page } from "@playwright/test"
import type { SetupPublic } from "../../src/client"

const manualPages = new WeakMap<Page, string>()

export async function openAdminAssistant(page: Page) {
  const current = new URL(page.url())
  if (
    current.pathname === "/assistant" &&
    current.searchParams.get("mode") === "admin"
  )
    return
  manualPages.set(page, page.url())
  const id = await page.evaluate(
    () =>
      Object.entries(localStorage).find(([key]) =>
        key.startsWith("admin-assistant:"),
      )?.[1],
  )
  if (id) await page.goto(`/admin/assistant?session=${id}`)
  else {
    // Leave the admin shell first; the daily sidebar (a drawer on mobile) holds the assistant link.
    const exit = page.getByTestId("exit-admin-space").first()
    const menu = page.getByRole("button", { name: "打开空间导航", exact: true })
    const link = page
      .getByRole("navigation", { name: "空间导航" })
      .getByRole("link", { name: "AI 助手", exact: true })
    // The header renders only after redirects settle, so the pathname is final here.
    await page.getByRole("banner").first().waitFor()
    if (/^\/(admin|onboarding)(\/|$)/.test(new URL(page.url()).pathname)) {
      await exit.click()
      await expect(page).toHaveURL(/\/assistant/)
    }
    if (new URL(page.url()).searchParams.get("mode") !== "admin") {
      if (await menu.isVisible()) await menu.click()
      await link.click()
    }
  }
  await expect(
    page.getByRole("heading", { name: "管理助手", exact: true }),
  ).toBeVisible()
}

export async function returnToManualPage(page: Page) {
  const target = manualPages.get(page)
  if (!target) throw new Error("Open the assistant from a manual page first")
  const url = new URL(target)
  const link = page.getByRole("link", { name: "打开对应页面", exact: true })
  const matching = link
    .and(page.locator(`a[href="${url.pathname}${url.search}"]`))
    .last()
  if (await matching.count()) await matching.click()
  else await page.goto(target)
}

export async function mockAdminMessages(page: Page) {
  const replies = new Map<string, unknown>()
  await page.route("**/admin-assistant/sessions/*/messages?*", (route) => {
    const id = new URL(route.request().url()).pathname.split("/")[5]
    const reply = replies.get(id)
    return route.fulfill({
      json: reply
        ? [
            {
              id: crypto.randomUUID(),
              role: "assistant",
              payload: reply,
              created_at: new Date().toISOString(),
            },
          ]
        : [],
    })
  })
  return (url: string, reply: unknown) =>
    replies.set(new URL(url).pathname.split("/")[5], reply)
}

export async function mockCompletedSetup(page: Page) {
  await page.route("**/orgs/*/setup", (route) =>
    route.fulfill({
      json: {
        completed: true,
        next_step_key: null,
        steps: [],
        milestones: [],
        model_status: "completed",
        can_enter_workspace: true,
        all_milestones_completed: true,
      } satisfies SetupPublic,
    }),
  )
}
