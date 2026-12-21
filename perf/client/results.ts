import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'

const file = resolve(process.env.PERF_CLIENT_OUT ?? 'perf-results/client.json')

/** Merges one section into perf-results/client.json (tests run one at a time). */
export function record(section: string, value: unknown): void {
  let data: Record<string, unknown> = {}
  try {
    data = JSON.parse(readFileSync(file, 'utf8'))
  } catch {
    // first section
  }
  data.schema = 1
  data.commit = process.env.GITHUB_SHA?.slice(0, 12) ?? data.commit ?? 'local'
  data[section] = value
  mkdirSync(dirname(file), { recursive: true })
  writeFileSync(file, JSON.stringify(data, null, 1))
}
