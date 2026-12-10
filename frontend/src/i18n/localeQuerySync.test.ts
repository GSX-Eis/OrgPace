import { deepEqual, equal } from "node:assert/strict"
import { test } from "node:test"
import { QueryObserver } from "@tanstack/react-query"
import { createLocaleQueryClient } from "./localeQuerySync"

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

test("refreshForLocaleChange cancels pending initial read queries so stale responses cannot overwrite new locale, and skips currentUser", async () => {
  let locale = "zh-CN"
  const first = deferred<{ summary: string }>()
  const second = deferred<{ summary: string }>()
  const seenLocales: string[] = []
  let userCalls = 0
  const { queryClient, refreshForLocaleChange } = createLocaleQueryClient(
    () => {},
  )

  const observer = new QueryObserver(queryClient, {
    queryKey: ["admin-overview", "org-1"],
    queryFn: async () => {
      seenLocales.push(locale)
      return locale === "zh-CN" ? first.promise : second.promise
    },
  })
  const userObserver = new QueryObserver(queryClient, {
    queryKey: ["currentUser"],
    queryFn: async () => {
      userCalls += 1
      return { preferred_locale: "zh-CN" }
    },
  })
  const unsubscribe = observer.subscribe(() => {})
  const unsubUser = userObserver.subscribe(() => {})

  // First zh-CN request is in flight with no cached data yet.
  await Promise.resolve()
  deepEqual(seenLocales, ["zh-CN"])
  equal(userCalls, 1)
  equal(queryClient.getQueryData(["admin-overview", "org-1"]), undefined)

  // Switch to en before the initial request resolves.
  locale = "en"
  refreshForLocaleChange()
  await Promise.resolve()
  deepEqual(seenLocales, ["zh-CN", "en"])
  equal(userCalls, 1)

  // Resolve the new en request first, then let the delayed zh-CN request arrive later.
  second.resolve({ summary: "Not enabled" })
  await new Promise((r) => setTimeout(r, 10))
  deepEqual(queryClient.getQueryData(["admin-overview", "org-1"]), {
    summary: "Not enabled",
  })

  first.resolve({ summary: "尚未开启" })
  await new Promise((r) => setTimeout(r, 10))
  deepEqual(queryClient.getQueryData(["admin-overview", "org-1"]), {
    summary: "Not enabled",
  })

  unsubscribe()
  unsubUser()
  queryClient.clear()
})
