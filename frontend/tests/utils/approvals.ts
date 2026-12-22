import { expect, type Page } from "@playwright/test"

/** One row of the /reviews queue; `id` is the request id. */
export const queueRow = (
  page: Page,
  kind: "profile" | "workload" | "collab" | "appeal",
  id: string,
) => page.getByTestId(`approval-row-${kind}:${id}`)

/** A profile request opens in the 420px drawer first; its link leads to the review page. */
export async function openProfileReview(page: Page, id: string) {
  await queueRow(page, "profile", id).getByRole("button").first().click()
  await page.locator(`a[href="/reviews/${id}"]`).click()
  await expect(page).toHaveURL(`/reviews/${id}`)
  // The URL changes before the queue and the drawer unmount.
  await expect(queueRow(page, "profile", id)).toHaveCount(0)
  await expect(page.locator(`a[href="/reviews/${id}"]`)).toHaveCount(0)
}
