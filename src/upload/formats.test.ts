import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { SUPPORTED_EXTENSIONS, isVideoName } from './files'

/** The server's table: `"cr3": _raw("image/x-canon-cr3"),`. It decides, so the client must not know better. */
const table = readFileSync('server/src/openphotos/uploads/media.py', 'utf8')
const server = new Map(Array.from(table.matchAll(/^ {4}"(\w+)": _(photo|raw|video)\(/gm), (m) => [m[1]!, m[2]!]))

describe('the formats the client offers and the server takes', () => {
  it('are the same', () => {
    expect(server.size).toBeGreaterThan(40)
    expect([...SUPPORTED_EXTENSIONS].filter((e) => !server.has(e)), 'refused by the server').toEqual([])
    expect([...server.keys()].filter((e) => !SUPPORTED_EXTENSIONS.has(e)), 'skipped by the client').toEqual([])
  })

  it('are videos on both sides or on neither', () => {
    expect([...server].filter(([e, kind]) => isVideoName(`clip.${e}`) !== (kind === 'video'))).toEqual([])
  })

  it('include what DSLRs and video cameras write', () => {
    for (const e of ['hif', 'mxf', 'mpg', 'mpeg', 'mts', 'm2ts', 'braw', 'r3d', 'crm', 'nev', 'fff', 'mef', 'gpr']) {
      expect(server.has(e), e).toBe(true)
    }
  })
})
