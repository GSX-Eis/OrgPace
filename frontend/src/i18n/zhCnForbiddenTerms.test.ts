import { equal } from "node:assert/strict"
import { readdirSync, readFileSync } from "node:fs"
import { join } from "node:path"
import { test } from "node:test"
import { fileURLToPath } from "node:url"

// NERE-2780: frozen ontology D7/D8 forbids these drifted terms in zh-CN copy.
const FORBIDDEN = ["待确认", "争议", "送审", "档案", "异议", "协作与负荷"]
const DIR = fileURLToPath(new URL("./locales/zh-CN", import.meta.url))

test("zh-CN locale files contain no forbidden drift terms", () => {
  const hits: string[] = []
  for (const file of readdirSync(DIR).filter((f) => f.endsWith(".json")))
    readFileSync(join(DIR, file), "utf8")
      .split("\n")
      .forEach((line, i) => {
        for (const term of FORBIDDEN)
          if (line.includes(term)) hits.push(`${file}:${i + 1} ${term}`)
      })
  equal(hits.length, 0, hits.join("\n"))
})
